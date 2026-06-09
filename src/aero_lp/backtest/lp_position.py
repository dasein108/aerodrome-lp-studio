"""Concentrated-liquidity LP position model — backtest valuation primitive.

Models an Aerodrome CL position with the correct value function for
in-range / out-of-range states, inventory tracking, and tick math. Pure
mechanics: no strategy, no signals — feed it a price and it returns position
value, token split, and drift. Pair it with your own price path + rebalance
rule to build a backtest (see examples/backtest_lp.py).
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class LPPosition:
    """A concentrated-liquidity LP position."""

    center_price: float
    lower_price: float
    upper_price: float
    range_width_ticks: int
    tick_spacing: int
    capital_usd: float
    entry_price: float
    entry_ts: float  # unix timestamp
    is_staked: bool

    @property
    def tick_size_pct(self) -> float:
        return 1.0001 ** self.tick_spacing - 1.0

    def in_range(self, price: float) -> bool:
        return self.lower_price <= price <= self.upper_price

    def drift_ticks(self, price: float) -> int:
        """Ticks outside range. 0 if in range."""
        if self.in_range(price):
            return 0
        if price < self.lower_price:
            ratio = self.lower_price / price
        else:
            ratio = price / self.upper_price
        return max(0, int(math.log(ratio) / math.log(1.0001 ** self.tick_spacing)))

    def value_at(self, price: float) -> float:
        """LP value using CL formula.

        For price p in [pL, pH]:
          L = capital / (sqrt(pH) - sqrt(pL)) (approx, assuming entry at center)
          x = L * (1/sqrt(p) - 1/sqrt(pH))   # token0
          y = L * (sqrt(p) - sqrt(pL))         # token1
          V = x * p + y

        Below pL: 100% token0 → V = x_max * p
        Above pH: 100% token1 → V = y_max
        """
        sqrt_pl = math.sqrt(self.lower_price)
        sqrt_ph = math.sqrt(self.upper_price)

        # Liquidity from initial capital deployed at entry
        sqrt_entry = math.sqrt(self.entry_price)
        sqrt_entry = max(sqrt_pl, min(sqrt_ph, sqrt_entry))
        # L derived from capital = x*entry_price + y at entry
        denom = (sqrt_entry - sqrt_pl) + self.entry_price * (1.0 / sqrt_entry - 1.0 / sqrt_ph)
        if denom <= 0:
            return self.capital_usd  # degenerate range
        L = self.capital_usd / denom

        if price <= self.lower_price:
            # 100% token0
            x = L * (1.0 / sqrt_pl - 1.0 / sqrt_ph)
            return x * price
        elif price >= self.upper_price:
            # 100% token1
            y = L * (sqrt_ph - sqrt_pl)
            return y
        else:
            sqrt_p = math.sqrt(price)
            x = L * (1.0 / sqrt_p - 1.0 / sqrt_ph)
            y = L * (sqrt_p - sqrt_pl)
            return x * price + y

    def token0_fraction(self, price: float) -> float:
        """Fraction of position value in token0. 1.0 at lower bound, 0.0 at upper."""
        if price <= self.lower_price:
            return 1.0
        if price >= self.upper_price:
            return 0.0

        sqrt_p = math.sqrt(price)
        sqrt_pl = math.sqrt(self.lower_price)
        sqrt_ph = math.sqrt(self.upper_price)

        x_val = price * (1.0 / sqrt_p - 1.0 / sqrt_ph)
        y_val = sqrt_p - sqrt_pl
        total = x_val + y_val
        return x_val / total if total > 0 else 0.5


def create_position(
    price: float,
    capital_usd: float,
    range_width_ticks: int,
    tick_spacing: int,
    ts: float,
    is_staked: bool = True,
    direction: str = "neutral",
    offset_pct: float = 0.0,
) -> LPPosition:
    """Create a new LP position.

    Args:
        direction: "bull" places range above spot, "bear" below, "neutral" centered.
        offset_pct: fraction of range to offset (0.0=edge at spot, 0.5=half overlap).
                    Only used when direction != "neutral".
    """
    tick_pct = 1.0001 ** tick_spacing - 1.0
    half_range = (1.0 + tick_pct) ** range_width_ticks - 1.0
    full_range = half_range * 2  # approximate full width as fraction of price

    if direction == "bull":
        # Range above spot: lower edge at spot (with optional overlap)
        overlap = full_range * offset_pct
        lower = price / (1.0 + overlap)
        upper = lower * (1.0 + full_range)
    elif direction == "bear":
        # Range below spot: upper edge at spot (with optional overlap)
        overlap = full_range * offset_pct
        upper = price * (1.0 + overlap)
        lower = upper / (1.0 + full_range)
    else:
        # Centered (original behavior)
        lower = price / (1.0 + half_range)
        upper = price * (1.0 + half_range)

    center = (lower + upper) / 2.0

    return LPPosition(
        center_price=center,
        lower_price=lower,
        upper_price=upper,
        range_width_ticks=range_width_ticks,
        tick_spacing=tick_spacing,
        capital_usd=capital_usd,
        entry_price=price,
        entry_ts=ts,
        is_staked=is_staked,
    )


def hodl_value(initial_capital: float, entry_price: float, current_price: float,
               initial_token0_frac: float = 0.5) -> float:
    """HODL baseline: hold initial portfolio without LP."""
    token0_usd = initial_capital * initial_token0_frac
    token1_usd = initial_capital * (1 - initial_token0_frac)
    token0_amount = token0_usd / entry_price
    return token0_amount * current_price + token1_usd

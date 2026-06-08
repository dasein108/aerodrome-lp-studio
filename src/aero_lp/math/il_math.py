"""
Impermanent Loss calculator for concentrated liquidity positions.

Computes IL as the difference between LP position value and HODL value,
accounting for the concentrated range (tick_lower, tick_upper).

Formula based on the standard CL IL derivation:
  IL = (V_lp / V_hodl) - 1

Where:
  V_lp   = value of LP position at current price
  V_hodl = value of initial deposit if held (not LPed)
"""

import math
from dataclasses import dataclass


@dataclass
class ILResult:
    """Impermanent loss calculation result."""
    il_pct: float               # IL as percentage (negative = loss, e.g., -0.5 = -0.5%)
    lp_value_ratio: float       # V_lp / V_hodl (< 1 means IL)
    entry_price: float          # Price at entry (token1/token0)
    current_price: float        # Current price
    price_change_pct: float     # Price change from entry (%)
    in_range: bool              # Is current price within LP range


def compute_concentrated_il(
    entry_price: float,
    current_price: float,
    price_lower: float,
    price_upper: float,
) -> ILResult:
    """Compute impermanent loss for a concentrated liquidity position.

    Uses the exact CL IL formula. All prices in the same units (token1/token0).

    Args:
        entry_price: Price when position was opened.
        current_price: Current market price.
        price_lower: Lower bound of LP range.
        price_upper: Upper bound of LP range.

    Returns:
        ILResult with IL percentage and breakdown.
    """
    if entry_price <= 0 or current_price <= 0 or price_lower <= 0 or price_upper <= 0:
        return ILResult(0.0, 1.0, entry_price, current_price, 0.0, True)
    if price_lower >= price_upper:
        return ILResult(0.0, 1.0, entry_price, current_price, 0.0, True)

    sqrt_entry = math.sqrt(entry_price)
    sqrt_current = math.sqrt(current_price)
    sqrt_lower = math.sqrt(price_lower)
    sqrt_upper = math.sqrt(price_upper)

    # Clamp entry price to range for initial deposit calculation
    sqrt_entry_clamped = max(sqrt_lower, min(sqrt_upper, sqrt_entry))

    # Initial deposit amounts (per unit liquidity):
    # amount0 = L * (1/sqrt_entry_clamped - 1/sqrt_upper)
    # amount1 = L * (sqrt_entry_clamped - sqrt_lower)
    # We normalize L=1 for ratio calculation
    init_amount0 = (1.0 / sqrt_entry_clamped - 1.0 / sqrt_upper)
    init_amount1 = (sqrt_entry_clamped - sqrt_lower)

    # HODL value at current price (hold initial amounts)
    hodl_value = init_amount0 * current_price + init_amount1

    if hodl_value <= 0:
        return ILResult(0.0, 1.0, entry_price, current_price, 0.0, True)

    # Current LP amounts:
    sqrt_current_clamped = max(sqrt_lower, min(sqrt_upper, sqrt_current))
    in_range = price_lower <= current_price <= price_upper

    curr_amount0 = (1.0 / sqrt_current_clamped - 1.0 / sqrt_upper)
    curr_amount1 = (sqrt_current_clamped - sqrt_lower)

    # LP value at current price
    lp_value = curr_amount0 * current_price + curr_amount1

    # IL ratio and percentage
    lp_value_ratio = lp_value / hodl_value
    il_pct = (lp_value_ratio - 1.0) * 100.0
    price_change_pct = ((current_price / entry_price) - 1.0) * 100.0

    return ILResult(
        il_pct=round(il_pct, 6),
        lp_value_ratio=round(lp_value_ratio, 8),
        entry_price=entry_price,
        current_price=current_price,
        price_change_pct=round(price_change_pct, 4),
        in_range=in_range,
    )


def compute_il_from_ticks(
    entry_tick: int,
    current_tick: int,
    tick_lower: int,
    tick_upper: int,
    decimals0: int = 18,
    decimals1: int = 18,
) -> ILResult:
    """Compute IL using tick values (convenience wrapper).

    Converts ticks to prices and delegates to compute_concentrated_il.
    """
    decimal_adj = 10 ** (decimals0 - decimals1)
    entry_price = (1.0001 ** entry_tick) * decimal_adj
    current_price = (1.0001 ** current_tick) * decimal_adj
    price_lower = (1.0001 ** tick_lower) * decimal_adj
    price_upper = (1.0001 ** tick_upper) * decimal_adj

    return compute_concentrated_il(entry_price, current_price, price_lower, price_upper)

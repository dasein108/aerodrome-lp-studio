"""Portfolio-level Greeks for concentrated liquidity positions."""

from dataclasses import dataclass, field
from typing import Dict, List, Optional

from .tick_math import tick_to_sqrt_price_x96
from .greeks import compute_greeks, vega_proxy

DEFAULT_SIGMA = 0.80  # 80% annualized vol


@dataclass
class LPGreeks:
    """Greeks for a single LP position."""
    token_id: int
    pair: str
    delta: float
    gamma: float
    vega_proxy: float
    in_range: bool
    amount0: float
    amount1: float
    sym0: str
    sym1: str


@dataclass
class LPPortfolioGreeks:
    """Aggregated Greeks across multiple LP positions."""
    positions: List[LPGreeks]
    net_delta: Dict[str, float] = field(default_factory=dict)
    net_gamma: Dict[str, float] = field(default_factory=dict)
    net_vega: Dict[str, float] = field(default_factory=dict)
    total_value_usd: float = 0.0


def compute_lp_greeks(position: Dict, sigma: float = DEFAULT_SIGMA) -> LPGreeks:
    """Compute Greeks for a single LP position dict (from AerodromeFetcher).

    Args:
        position: Dict with keys: token_id, pair, tick_lower, tick_upper,
                  current_tick, liquidity, dec0, dec1, amount0, amount1,
                  current_price, in_range, sym0, sym1
        sigma: Annualized volatility for vega proxy
    """
    tick_lower = position["tick_lower"]
    tick_upper = position["tick_upper"]
    current_tick = position["current_tick"]
    in_range = position.get("in_range", tick_lower <= current_tick < tick_upper)

    sqrt_cur = tick_to_sqrt_price_x96(current_tick)
    sqrt_lo = tick_to_sqrt_price_x96(tick_lower)
    sqrt_hi = tick_to_sqrt_price_x96(tick_upper)

    delta, gamma = compute_greeks(
        liquidity=position["liquidity"],
        sqrt_price_x96=sqrt_cur,
        sqrt_lower_x96=sqrt_lo,
        sqrt_upper_x96=sqrt_hi,
        decimals0=position["dec0"],
        price_scale=position["current_price"],
        in_range=in_range,
    )

    vp = vega_proxy(gamma, position["current_price"], sigma)

    return LPGreeks(
        token_id=position.get("token_id", 0),
        pair=position.get("pair", f"{position.get('sym0', '?')}/{position.get('sym1', '?')}"),
        delta=delta,
        gamma=gamma,
        vega_proxy=vp,
        in_range=in_range,
        amount0=position.get("amount0", 0.0),
        amount1=position.get("amount1", 0.0),
        sym0=position.get("sym0", ""),
        sym1=position.get("sym1", ""),
    )


def compute_lp_portfolio_greeks(
    positions: List[Dict],
    prices_usd: Dict[str, float],
    sigmas: Optional[Dict[str, float]] = None,
) -> LPPortfolioGreeks:
    """Aggregate Greeks across multiple LP positions.

    Args:
        positions: List of position dicts from AerodromeFetcher
        prices_usd: USD prices per token symbol (e.g. {"WETH": 2012, "cbBTC": 66900, "USDC": 1})
        sigmas: Annualized vol per token symbol (defaults to 0.80 for all)
    """
    if sigmas is None:
        sigmas = {}

    lp_greeks_list: List[LPGreeks] = []
    net_delta: Dict[str, float] = {}
    net_gamma: Dict[str, float] = {}
    net_vega: Dict[str, float] = {}
    total_value_usd = 0.0

    for pos in positions:
        sym0 = pos.get("sym0", "")
        sigma = sigmas.get(sym0, DEFAULT_SIGMA)

        g = compute_lp_greeks(pos, sigma=sigma)
        lp_greeks_list.append(g)

        # Delta is in token0 terms — attribute to token0 symbol
        net_delta[sym0] = net_delta.get(sym0, 0.0) + g.delta
        net_gamma[sym0] = net_gamma.get(sym0, 0.0) + g.gamma
        net_vega[sym0] = net_vega.get(sym0, 0.0) + g.vega_proxy

        # Also track token1 amounts as delta (holding token1 = long token1)
        sym1 = pos.get("sym1", "")
        if sym1 and g.amount1 > 0:
            net_delta[sym1] = net_delta.get(sym1, 0.0) + g.amount1

        # USD value
        price0 = prices_usd.get(sym0, 0.0)
        price1 = prices_usd.get(sym1, 0.0)
        total_value_usd += g.amount0 * price0 + g.amount1 * price1

    return LPPortfolioGreeks(
        positions=lp_greeks_list,
        net_delta=net_delta,
        net_gamma=net_gamma,
        net_vega=net_vega,
        total_value_usd=total_value_usd,
    )

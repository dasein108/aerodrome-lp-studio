"""LP revenue models — AERO emissions and swap fees.

Ported verbatim from the production simulator so backtests reconcile with the live
desk's engine. Two emission models + a fee model. Mechanics only — the *inputs*
(gauge AERO/day, pool TVL, APR) come from on-chain reads (`GaugeMonitor`) or your
assumptions; the formulas here are fixed.

Key fact: staked CL positions earn **AERO emissions only** (fees accrue to veAERO
voters); an *unstaked* position earns swap **fees**. So use `emission_*` when staked,
`fee_income` when not — never both on the same position.
"""

from __future__ import annotations


def emission_income_liquidity_share(
    lp_value_usd: float,
    range_width_ticks: int,
    gauge_aero_per_day: float,
    aero_price_usd: float,
    pool_staked_tvl_active_usd: float,
) -> float:
    """AERO emission income for ONE hour, scaled by the position's share of active-tick
    liquidity. This is why yield is range-dependent (~40-80%): in CL, liquidity density
    ∝ capital / range_width, so a tighter range claims a bigger slice of the gauge's
    fixed AERO/day → higher effective APR.

        our_density  = lp_value / (2 * range_width_ticks)   # narrower => higher density
        share        = our_density / (our_density + pool_density)
        emission/hr  = gauge_aero_per_day * aero_price * share / 24
    """
    our_density = lp_value_usd / max(1.0, 2.0 * range_width_ticks)
    pool_density = pool_staked_tvl_active_usd
    share = our_density / (our_density + pool_density) if (our_density + pool_density) > 0 else 0.0
    return (gauge_aero_per_day * aero_price_usd * share) / 24.0


def emission_income_flat_apr(aero_apr: float, capital_usd: float) -> float:
    """AERO emission income for ONE hour at a flat annual APR (fallback when gauge
    TVL data isn't available). emission/hr = apr * capital / 8760."""
    return (aero_apr * capital_usd) / 8760.0


def fee_income(
    lp_value_usd: float,
    range_width_ticks: int,
    price_change_frac: float,
    fee_rate_bps: float,
    unstaked_tax: float = 0.0,
) -> float:
    """Swap-fee income for one step on an UNSTAKED position. Fees scale with realized
    price movement through the range (a proxy for swap volume crossing your ticks):

        capital_per_tick = lp_value / (2 * range_width_ticks)
        fee = |Δprice/price| * capital_per_tick * fee_rate_bps / 10_000 * (1 - tax)
    """
    capital_per_tick = lp_value_usd / max(1, range_width_ticks * 2)
    fee = abs(price_change_frac) * capital_per_tick * fee_rate_bps / 10000.0
    return fee * (1.0 - unstaked_tax)

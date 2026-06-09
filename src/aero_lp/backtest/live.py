"""Feed backtests with the ACTUAL APR from a live LP — no guessing.

Reads on-chain emission economics from a real staked position via GaugeMonitor and
returns the numbers the revenue models need. Use this instead of hardcoding
`gauge_aero_per_day` / APR — the live value is range- and time-specific (a tight
sniper range can read 150-200%+; a wide range single digits).

    from aero_lp import GaugeMonitor
    from aero_lp.backtest import live_position_apr, live_gauge_inputs, emission_income_flat_apr

    gm = GaugeMonitor(rpc_url=BASE_RPC_URL)
    live = live_position_apr(gm, token_id=1144393, gauge="0x61E0B104...")
    print(f"live APR {live['apr_pct']:.0f}%")          # the real, measured APR
    # then in the backtest loop:
    #   emissions += emission_income_flat_apr(live['apr_pct'] / 100, position_value)

`gm` is duck-typed — anything exposing `get_position_pnl(token_id, gauge)` and
`get_reward_rate(gauge)` works; this module imports no web3 itself.
"""

from __future__ import annotations


def live_position_apr(gm, token_id: int, gauge: str) -> dict:
    """The actual emission APR of a live staked position, read on-chain.

    APR = aero_per_day_usd * 365 / position_value_usd — exactly what the desk's
    `predicted_apr_pct` reports. Use the returned `apr_pct` with
    `emission_income_flat_apr(apr_pct/100, capital)` to backtest at the real yield.
    """
    pnl = gm.get_position_pnl(token_id, gauge)
    aero_price = pnl.aero_per_day_usd / pnl.aero_per_day if pnl.aero_per_day > 0 else 0.0
    apr = (pnl.aero_per_day_usd * 365 / pnl.position_value_usd) if pnl.position_value_usd > 0 else 0.0
    return {
        "apr_pct": apr * 100,
        "aero_per_day_usd": pnl.aero_per_day_usd,
        "position_value_usd": pnl.position_value_usd,
        "aero_price_usd": aero_price,
        "in_range": pnl.in_range,
    }


def live_gauge_inputs(gm, token_id: int, gauge: str, range_width_ticks: int) -> dict:
    """Inputs for `emission_income_liquidity_share`, back-solved from a live position.

    Use this (instead of the flat APR) when your backtest sweeps DIFFERENT range
    widths — the liquidity-share model then rescales APR with concentration, anchored
    to the live pool. `range_width_ticks` must be the width used for the *live*
    position so the implied pool TVL is self-consistent.

    Returns: {gauge_aero_per_day, aero_price_usd, pool_staked_tvl_active_usd}.
    """
    pnl = gm.get_position_pnl(token_id, gauge)
    emd = gm.get_reward_rate(gauge)
    aero_price = pnl.aero_per_day_usd / pnl.aero_per_day if pnl.aero_per_day > 0 else 0.0
    share = pnl.aero_per_day / emd.aero_per_day if emd.aero_per_day > 0 else 0.0
    our_density = pnl.position_value_usd / (2.0 * range_width_ticks)
    pool_tvl = our_density * (1.0 / share - 1.0) if share > 0 else 0.0
    return {
        "gauge_aero_per_day": emd.aero_per_day,
        "aero_price_usd": aero_price,
        "pool_staked_tvl_active_usd": pool_tvl,
    }

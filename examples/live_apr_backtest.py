"""Backtest at the ACTUAL live APR — fetch it from a real LP, don't guess.

Reads the real emission APR of a staked position on-chain (GaugeMonitor), then runs
the S1 backtest using that yield instead of a hardcoded constant. Needs BASE_RPC_URL
and the token_id + gauge of a live staked position.

    BASE_RPC_URL=https://mainnet.base.org python examples/live_apr_backtest.py
"""
from __future__ import annotations

import os

import numpy as np

from aero_lp.backtest import (
    create_position, emission_income_flat_apr, live_position_apr, live_gauge_inputs,
    pair_price_path,
)

# A live staked position to read APR from (defaults: the S1 WETH/cbBTC sniper).
TOKEN_ID = int(os.environ.get("LP_TOKEN_ID", "1144393"))
GAUGE = os.environ.get("LP_GAUGE", "0x61E0B10423a0009C3f83ab4313813d29437d0817")
CAPITAL = 10_000.0
TICK_SPACING, WIDTH = 10, 12        # match the live position's geometry
H = 48                               # 2-day backtest


def run() -> None:
    rpc = os.environ.get("BASE_RPC_URL")
    if not rpc:
        print("Set BASE_RPC_URL (and optionally LP_TOKEN_ID / LP_GAUGE) to run.")
        return

    from aero_lp import GaugeMonitor
    gm = GaugeMonitor(rpc_url=rpc)

    live = live_position_apr(gm, TOKEN_ID, GAUGE)
    apr = live["apr_pct"] / 100.0
    print(f"LIVE position {TOKEN_ID}: APR {live['apr_pct']:.0f}%  "
          f"(${live['aero_per_day_usd']:.2f} AERO/day on ${live['position_value_usd']:.2f}, "
          f"AERO ${live['aero_price_usd']:.3f}, in_range={live['in_range']})")
    # For range-sweeps, use the liquidity-share inputs instead:
    gi = live_gauge_inputs(gm, TOKEN_ID, GAUGE, WIDTH)
    print(f"  liquidity-share inputs: gauge {gi['gauge_aero_per_day']:.0f} AERO/day, "
          f"active-tick TVL ${gi['pool_staked_tvl_active_usd']:,.0f}")

    # Backtest the real recent WETH/cbBTC window at the REAL APR (flat — same range as live).
    try:
        prices = [float(x) for x in pair_price_path("WETH", "cbBTC", "1h", H)]
        print(f"prices: real Bybit klines ({len(prices)} candles)")
    except Exception as e:  # noqa: BLE001
        print(f"prices: Bybit unreachable ({type(e).__name__}); using synthetic GBM")
        rng = np.random.default_rng(0)
        prices = list(3000.0 * np.exp(np.cumsum(rng.normal(-0.5 * 0.004**2, 0.004, H))))
    pos = create_position(float(prices[0]), CAPITAL, WIDTH, TICK_SPACING, 0.0)
    emis = 0.0
    for p in prices:
        p = float(p)
        if not pos.in_range(p):
            pos = create_position(p, pos.value_at(p), WIDTH, TICK_SPACING, 0.0)
        if pos.in_range(p):
            emis += emission_income_flat_apr(apr, pos.value_at(p))
    net = (pos.value_at(float(prices[-1])) + emis - CAPITAL) / CAPITAL * 100
    print(f"\nbacktest (2d ranging @ live {live['apr_pct']:.0f}% APR): net {net:+.2f}%  "
          f"(emissions +{emis / CAPITAL * 100:.2f}%)")


if __name__ == "__main__":
    run()

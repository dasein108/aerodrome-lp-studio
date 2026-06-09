"""Walk-forward backtest — run S1 over MANY windows, not one path.

One price path = one number (noise). This slices a long real-price history into many
overlapping windows and runs the S1 rule over each, printing the *distribution* of
net returns — so you can see whether any single result (e.g. a live week) is typical
or a lucky tail.

    python examples/walk_forward.py
"""
from __future__ import annotations

import numpy as np

from aero_lp.backtest import (
    create_position, emission_income_liquidity_share, pair_price_path,
    sliding_windows, bootstrap_windows, summarize,
)

TOKEN0, TOKEN1 = "WETH", "cbBTC"
CAPITAL, TICK_SPACING, WIDTH = 10_000.0, 50, 10
GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD = 8000.0, 0.50, 60_000.0
HISTORY_HOURS = 1000          # long path to slice (Bybit single-request cap)
WINDOW, STRIDE = 168, 24      # 7-day windows, step 1 day


def _emis_hr(v: float) -> float:
    return emission_income_liquidity_share(v, WIDTH, GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD)


def run_s1(prices: list[float]) -> float:
    """Net return % for one window: neutral range, re-center on OOR, + emissions − gas."""
    pos = create_position(float(prices[0]), CAPITAL, WIDTH, TICK_SPACING, 0.0)
    emis = gas = 0.0
    for price in prices:
        price = float(price)
        if not pos.in_range(price):
            pos = create_position(price, pos.value_at(price), WIDTH, TICK_SPACING, 0.0)
            gas += 0.05
        if pos.in_range(price):
            emis += _emis_hr(pos.value_at(price))
    return (pos.value_at(float(prices[-1])) + emis - CAPITAL) / CAPITAL * 100


def load_history() -> list[float]:
    try:
        p = pair_price_path(TOKEN0, TOKEN1, "1h", HISTORY_HOURS)
        print(f"history: real Bybit klines ({len(p)} candles)")
        return p
    except Exception as e:  # noqa: BLE001
        print(f"history: Bybit unreachable ({type(e).__name__}); using synthetic GBM")
        rng = np.random.default_rng(42)
        return list(0.0303 * np.exp(np.cumsum(rng.normal(-0.5 * 0.008**2, 0.008, HISTORY_HOURS))))


def main() -> None:
    prices = load_history()
    sliding = sliding_windows(prices, WINDOW, STRIDE)
    boot = bootstrap_windows(prices, WINDOW, n_samples=120, noise_bps=10.0)
    print(f"{TOKEN0}/{TOKEN1}  S1  {WINDOW}h windows  (±5% range)\n")
    for name, windows in (("sliding", sliding), ("bootstrap", boot)):
        s = summarize([run_s1(w) for w in windows])
        print(f"{name:10} n={s['n']:>3}  mean {s['mean']:+.2f}%  median {s['median']:+.2f}%  "
              f"p5 {s['p5']:+.2f}%  p95 {s['p95']:+.2f}%  win-rate {s['win_rate']*100:.0f}%")
    print("\nA single window is one draw from this spread — judge live results against the distribution,")
    print("not a point estimate. (Window slicing is mechanics; regime labelling is the alpha.)")


if __name__ == "__main__":
    main()

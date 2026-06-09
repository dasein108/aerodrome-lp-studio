"""Minimal LP backtest for WETH/cbBTC — mechanics only.

Walks a synthetic price path through the CL valuation primitive
(`aero_lp.backtest.LPPosition`), books IL vs a HODL baseline, accrues AERO emission
income while staked & in-range, charges gas on each rebalance, applies a *trivial*
"rebalance when out of range" rule, writes a dashboard-readable `snapshots.jsonl`,
and scores the run with `aero_dashboard.SessionAnalyzer`.

What's real here: the position valuation, IL accounting, and the metrics. What's an
ASSUMPTION/STUB you replace with your edge: the price path (use real candles), the
emission APR (read it live from `GaugeMonitor`), and the rebalance rule (when/how
wide to re-place — the alpha). Run:

    python examples/backtest_lp.py
    streamlit run src/aero_dashboard/app.py     # then point the loader at the output dir
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from aero_lp.backtest import (
    LPPosition, create_position, hodl_value, emission_income_liquidity_share, pair_price_path,
)
from aero_dashboard import SessionAnalyzer

OUT_DIR = Path(__file__).parent / "sample-snapshots" / "backtest-demo"

# --- knobs (all yours to change) ---
TOKEN0, TOKEN1 = "WETH", "cbBTC"   # price path = token1 per token0, fetched from Bybit
PAIR = f"{TOKEN0}-{TOKEN1}"
CAPITAL_USD = 10_000.0
TICK_SPACING = 50            # CL50
RANGE_WIDTH_TICKS = 10       # half-width = 10×tick_spacing ticks → ~±5% range
N_STEPS = 240                # hourly steps = 10 days
VOL_PER_STEP = 0.012         # synthetic-fallback vol (used only if Bybit unreachable)
DRIFT_PER_STEP = 0.0
SYNTH_ENTRY = 0.0303         # fallback start price (cbBTC per WETH)
# AERO emissions — concentration-scaled (range-dependent APR), matching the live engine.
# These come from GaugeMonitor on-chain; the defaults below are representative. For the
# REAL APR of a live position, fetch it instead of guessing (see examples/live_apr_backtest.py):
#   from aero_lp import GaugeMonitor
#   from aero_lp.backtest import live_gauge_inputs
#   gi = live_gauge_inputs(GaugeMonitor(rpc_url=...), token_id, gauge, RANGE_WIDTH_TICKS)
#   GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD = (
#       gi["gauge_aero_per_day"], gi["aero_price_usd"], gi["pool_staked_tvl_active_usd"])
GAUGE_AERO_PER_DAY = 8000.0  # total AERO/day emitted by the gauge
AERO_PRICE_USD = 0.50
POOL_TVL_USD = 60_000.0      # staked TVL in the active tick range
GAS_PER_REBALANCE_USD = 0.05  # Base L2 — sub-gwei, cheap
SEED = 42


def synthetic_path(p0: float, n: int, vol: float, drift: float, seed: int) -> list[float]:
    """GBM fallback — used only when Bybit is unreachable."""
    rng = np.random.default_rng(seed)
    shocks = rng.normal(drift - 0.5 * vol**2, vol, size=n)
    return list(p0 * np.exp(np.cumsum(shocks)))


def load_prices() -> list[float]:
    """Real Bybit price path for the pair; falls back to synthetic GBM if offline."""
    try:
        prices = pair_price_path(TOKEN0, TOKEN1, "1h", N_STEPS)
        print(f"prices: real Bybit klines ({len(prices)} candles)")
        return prices
    except Exception as e:  # noqa: BLE001 — offline / API hiccup → synthetic fallback
        print(f"prices: Bybit unreachable ({type(e).__name__}); using synthetic GBM")
        return synthetic_path(SYNTH_ENTRY, N_STEPS, VOL_PER_STEP, DRIFT_PER_STEP, SEED)


def run() -> None:
    prices = load_prices()
    entry_price = float(prices[0])
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

    pos: LPPosition = create_position(
        price=entry_price, capital_usd=CAPITAL_USD,
        range_width_ticks=RANGE_WIDTH_TICKS, tick_spacing=TICK_SPACING,
        ts=t0.timestamp(),
    )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    snap_path = OUT_DIR / "snapshots.jsonl"
    rebalances = 0
    cum_gas = 0.0
    cum_emissions = 0.0

    with open(snap_path, "w") as f:
        for i, price in enumerate(prices):
            price = float(price)
            ts = t0 + timedelta(hours=i)

            # STUB RULE (alpha goes here): re-center whenever price leaves the range.
            if not pos.in_range(price):
                pos = create_position(
                    price=price, capital_usd=pos.value_at(price),
                    range_width_ticks=RANGE_WIDTH_TICKS, tick_spacing=TICK_SPACING,
                    ts=ts.timestamp(),
                )
                rebalances += 1
                cum_gas += GAS_PER_REBALANCE_USD

            lp_value = pos.value_at(price)
            in_range = pos.in_range(price)
            # AERO emissions accrue only while staked AND in-range, scaled by the
            # position's share of active-tick liquidity (tighter range → higher APR).
            if in_range:
                cum_emissions += emission_income_liquidity_share(
                    lp_value, RANGE_WIDTH_TICKS, GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD)

            hodl = hodl_value(CAPITAL_USD, entry_price, price)
            il_usd = lp_value - hodl                       # LP vs hold (negative = IL drag)
            equity = lp_value + cum_emissions - cum_gas    # net: principal ± IL + AERO − gas

            f.write(json.dumps({
                "ts": ts.isoformat(),
                "iteration": i,
                "price": round(price, 6),
                "equity_usd": round(equity, 2),
                "net_pnl_usd": round(equity - CAPITAL_USD, 2),
                "deposited_value_usd": CAPITAL_USD,
                "position_value_usd": round(lp_value, 2),
                "il_usd": round(il_usd, 2),
                "emissions_usd": round(cum_emissions, 2),
                "in_range": in_range,
            }) + "\n")

    # Implied entry APR from the concentration-scaled model (range-dependent).
    implied_apr = emission_income_liquidity_share(
        CAPITAL_USD, RANGE_WIDTH_TICKS, GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD
    ) * 24 * 365 / CAPITAL_USD
    range_pct = ((1.0001 ** TICK_SPACING) ** RANGE_WIDTH_TICKS - 1) * 100

    # Score the run with the same analyzer used on paper/live data.
    s = SessionAnalyzer.load(OUT_DIR, strategy="backtest", pair=PAIR).summary()
    print(f"{PAIR}  CL{TICK_SPACING}  ${CAPITAL_USD:,.0f}  {len(prices)}h  implied emission APR {implied_apr:.0%} "
          f"(concentration-scaled, ±{range_pct:.0f}% range)")
    print(f"wrote {len(prices)} snapshots → {snap_path}")
    print(f"net return    {s.return_pct:+.2f}%   (emissions ${cum_emissions:,.2f}  −  IL  −  gas ${cum_gas:.2f})")
    print(f"sharpe (est)  {s.sharpe_estimate:.2f}")
    print(f"max drawdown  {s.max_drawdown_pct:.2f}%")
    print(f"time in range {s.time_in_range_pct:.1f}%")
    print(f"rebalances    {rebalances}")
    print(f"price         {s.price_start:.5f} → {s.price_end:.5f}  (lo {s.price_low:.5f} hi {s.price_high:.5f})")


if __name__ == "__main__":
    run()

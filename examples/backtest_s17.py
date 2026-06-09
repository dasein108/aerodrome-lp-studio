"""S17-style directional LP backtest for WETH/cbBTC — mechanics only.

Where the S1 demo (backtest_lp.py) holds a *neutral, centered* range and blindly
re-centers on every out-of-range, this S17 variant adds the two directional
mechanics:

  1. ASYMMETRIC range placement — `create_position(direction=..., offset_pct=...)`
     leans the range the way a signal points (bull = above spot, bear = below).
  2. TP / SL exit — close to cash on a stop instead of re-centering into a trend,
     re-enter when the signal flips.

What's real: the CL valuation, IL, emissions, asymmetric placement, and exit
mechanics. What's an ASSUMPTION/STUB you replace with your edge (the alpha): the
directional signal (here a trivial momentum-vs-SMA), the TP/SL thresholds, and the
emission APR. Run:

    python examples/backtest_s17.py
    streamlit run src/aero_dashboard/app.py     # point the loader at the output dir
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

OUT_DIR = Path(__file__).parent / "sample-snapshots" / "backtest-s17"

# --- knobs (all yours to change) ---
TOKEN0, TOKEN1 = "WETH", "cbBTC"   # price path = token1 per token0, fetched from Bybit
PAIR = f"{TOKEN0}-{TOKEN1}"
CAPITAL_USD = 10_000.0
TICK_SPACING = 50            # CL50
RANGE_WIDTH_TICKS = 10       # half-width = 10×tick_spacing ticks → ~±5% range
OFFSET_PCT = 0.25            # how far to lean the range when directional (0=edge at spot)
N_STEPS = 240                # hourly steps = 10 days
VOL_PER_STEP = 0.012         # synthetic-fallback vol (used only if Bybit unreachable)
DRIFT_PER_STEP = 0.0
SYNTH_ENTRY = 0.0303         # fallback start price (cbBTC per WETH)
SMA_WINDOW = 12              # momentum lookback (stub signal)
TP_PCT = 0.03                # +3% take-profit on position PnL  ← tuned alpha
SL_PCT = 0.03                # -3% stop-loss                    ← tuned alpha
# AERO emissions — concentration-scaled (range-dependent). From GaugeMonitor on-chain.
GAUGE_AERO_PER_DAY = 8000.0
AERO_PRICE_USD = 0.50
POOL_TVL_USD = 60_000.0
GAS_PER_ACTION_USD = 0.05    # Base L2 — sub-gwei, cheap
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
        return [float(p) for p in prices]
    except Exception as e:  # noqa: BLE001 — offline → synthetic fallback
        print(f"prices: Bybit unreachable ({type(e).__name__}); using synthetic GBM")
        return synthetic_path(SYNTH_ENTRY, N_STEPS, VOL_PER_STEP, DRIFT_PER_STEP, SEED)


def signal(prices: list[float], i: int) -> str:
    """STUB directional signal (replace with your edge): price vs trailing SMA."""
    if i < SMA_WINDOW:
        return "neutral"
    sma = sum(prices[i - SMA_WINDOW:i]) / SMA_WINDOW
    if prices[i] > sma * 1.002:
        return "bull"
    if prices[i] < sma * 0.998:
        return "bear"
    return "neutral"


def open_position(price: float, capital: float, direction: str, ts: float) -> LPPosition:
    return create_position(
        price=price, capital_usd=capital,
        range_width_ticks=RANGE_WIDTH_TICKS, tick_spacing=TICK_SPACING, ts=ts,
        direction=direction, offset_pct=OFFSET_PCT if direction != "neutral" else 0.0,
    )


def run() -> None:
    prices = load_prices()
    entry_price = float(prices[0])
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

    pos: LPPosition | None = open_position(entry_price, CAPITAL_USD, signal(prices, 0), t0.timestamp())
    entry_value = CAPITAL_USD          # position value at last (re)entry, for TP/SL
    cash = 0.0                          # USD sitting out after a stop, awaiting re-entry
    emis = gas = 0.0
    rebalances = exits = 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    snap_path = OUT_DIR / "snapshots.jsonl"

    with open(snap_path, "w") as f:
        for i, price in enumerate(prices):
            price = float(price)
            ts = t0 + timedelta(hours=i)
            sig = signal(prices, i)

            if pos is not None:
                lp_value = pos.value_at(price)
                pnl_pct = (lp_value - entry_value) / entry_value

                # TP / SL exit (the S17 mechanic): close to cash instead of re-centering.
                if pnl_pct >= TP_PCT or pnl_pct <= -SL_PCT:
                    cash = lp_value
                    gas += GAS_PER_ACTION_USD
                    pos = None
                    exits += 1
                # else if drifted out of range, re-place leaning with the signal.
                elif not pos.in_range(price):
                    pos = open_position(price, lp_value, sig, ts.timestamp())
                    entry_value = lp_value
                    gas += GAS_PER_ACTION_USD
                    rebalances += 1
            else:
                # Sitting in cash after a stop — re-enter when the signal is directional.
                if sig != "neutral":
                    pos = open_position(price, cash, sig, ts.timestamp())
                    entry_value = cash
                    cash = 0.0
                    gas += GAS_PER_ACTION_USD

            in_range = pos.in_range(price) if pos is not None else False
            if in_range:
                emis += emission_income_liquidity_share(
                    pos.value_at(price), RANGE_WIDTH_TICKS, GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD)

            lp_value = pos.value_at(price) if pos is not None else cash
            hodl = hodl_value(CAPITAL_USD, entry_price, price)
            equity = lp_value + emis - gas

            f.write(json.dumps({
                "ts": ts.isoformat(),
                "iteration": i,
                "price": round(price, 6),
                "equity_usd": round(equity, 2),
                "net_pnl_usd": round(equity - CAPITAL_USD, 2),
                "deposited_value_usd": CAPITAL_USD,
                "position_value_usd": round(lp_value, 2),
                "il_usd": round(lp_value - hodl, 2),
                "emissions_usd": round(emis, 2),
                "in_range": in_range,
                "in_position": pos is not None,
                "signal": sig,
            }) + "\n")

    implied_apr = emission_income_liquidity_share(
        CAPITAL_USD, RANGE_WIDTH_TICKS, GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD
    ) * 24 * 365 / CAPITAL_USD
    s = SessionAnalyzer.load(OUT_DIR, strategy="s17-directional", pair=PAIR).summary()
    print(f"{PAIR}  CL{TICK_SPACING}  ${CAPITAL_USD:,.0f}  {len(prices)}h  S17 directional (offset {OFFSET_PCT:.0%}, "
          f"TP +{TP_PCT:.0%}/SL -{SL_PCT:.0%}, implied APR {implied_apr:.0%})")
    print(f"wrote {len(prices)} snapshots → {snap_path}")
    print(f"net return    {s.return_pct:+.2f}%   (emissions ${emis:,.2f}  −  IL  −  gas ${gas:.2f})")
    print(f"sharpe (est)  {s.sharpe_estimate:.2f}")
    print(f"max drawdown  {s.max_drawdown_pct:.2f}%")
    print(f"time in range {s.time_in_range_pct:.1f}%")
    print(f"rebalances    {rebalances}   stop/TP exits {exits}")
    print(f"price         {s.price_start:.5f} → {s.price_end:.5f}  (lo {s.price_low:.5f} hi {s.price_high:.5f})")


if __name__ == "__main__":
    run()

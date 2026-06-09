"""Compare S1 (sniper) vs S17 (directional) vs HODL — WETH/USDC, mechanics only.

Runs both LP rules and a 50/50 HODL baseline over the SAME synthetic price path,
across a few market regimes, and prints net return + return vs HODL. Same engine
as backtest_lp.py / backtest_s17.py; the signal, TP/SL, and emission APR are the
stubs you replace with your edge.

    python examples/backtest_compare.py
"""
from __future__ import annotations

import numpy as np

from aero_lp.backtest import (
    LPPosition, create_position, hodl_value, emission_income_liquidity_share, pair_price_path,
)

# --- pair / sizing (WETH/USDC: token0=WETH, token1=USDC, price = USDC per WETH) ---
TOKEN0, TOKEN1 = "WETH", "USDC"
PAIR = f"{TOKEN0}-{TOKEN1}"
SYNTH_ENTRY = 3000.0      # fallback start price (USDC per WETH)
CAPITAL = 10_000.0
TICK_SPACING = 50
WIDTH_TICKS = 10          # ~±5% range
OFFSET_PCT = 0.25         # S17 directional lean
SMA_WINDOW = 12
TP_PCT = SL_PCT = 0.03    # S17 exits (alpha stub)
# AERO emissions — concentration-scaled (range-dependent APR), from GaugeMonitor on-chain.
GAUGE_AERO_PER_DAY = 8000.0
AERO_PRICE_USD = 0.50
POOL_TVL_USD = 60_000.0
GAS = 0.05                # per action, Base L2
N = 240                   # hourly steps = 10 days


def _emission_hr(lp_value: float) -> float:
    return emission_income_liquidity_share(
        lp_value, WIDTH_TICKS, GAUGE_AERO_PER_DAY, AERO_PRICE_USD, POOL_TVL_USD)


def path(seed: int, vol: float, drift: float) -> list[float]:
    rng = np.random.default_rng(seed)
    return list(SYNTH_ENTRY * np.exp(np.cumsum(rng.normal(drift - 0.5 * vol**2, vol, N))))


def _signal(prices: list[float], i: int) -> str:
    if i < SMA_WINDOW:
        return "neutral"
    sma = sum(prices[i - SMA_WINDOW:i]) / SMA_WINDOW
    return "bull" if prices[i] > sma * 1.002 else "bear" if prices[i] < sma * 0.998 else "neutral"


def _open(price: float, cap: float, direction: str) -> LPPosition:
    return create_position(price, cap, WIDTH_TICKS, TICK_SPACING, 0.0,
                           direction=direction, offset_pct=OFFSET_PCT if direction != "neutral" else 0.0)


def run_s1(prices: list[float]) -> float:
    """Neutral centered range, re-center on out-of-range."""
    pos = _open(prices[0], CAPITAL, "neutral")
    emis = gas = 0.0
    for price in prices:
        price = float(price)
        if not pos.in_range(price):
            pos = _open(price, pos.value_at(price), "neutral")
            gas += GAS
        if pos.in_range(price):
            emis += _emission_hr(pos.value_at(price))
    return pos.value_at(float(prices[-1])) + emis - gas


def run_s17(prices: list[float]) -> float:
    """Directional placement + TP/SL exit to cash, re-enter on signal."""
    pos: LPPosition | None = _open(prices[0], CAPITAL, _signal(prices, 0))
    entry = CAPITAL
    cash = emis = gas = 0.0
    for i, price in enumerate(prices):
        price = float(price)
        sig = _signal(prices, i)
        if pos is not None:
            v = pos.value_at(price)
            if abs(v - entry) / entry >= (TP_PCT if v >= entry else SL_PCT):
                cash, pos = v, None
                gas += GAS
            elif not pos.in_range(price):
                pos, entry = _open(price, v, sig), v
                gas += GAS
        elif sig != "neutral":
            pos, entry, cash = _open(price, cash, sig), cash, 0.0
            gas += GAS
        if pos is not None and pos.in_range(price):
            emis += _emission_hr(pos.value_at(price))
    final = pos.value_at(float(prices[-1])) if pos is not None else cash
    return final + emis - gas


def net_pct(equity: float) -> float:
    return (equity - CAPITAL) / CAPITAL * 100


def _row(label: str, p: list[float], entry: float) -> None:
    move = (p[-1] / entry - 1) * 100
    hodl = net_pct(hodl_value(CAPITAL, entry, float(p[-1])))
    s1, s17 = net_pct(run_s1(p)), net_pct(run_s17(p))
    print(f"{label:16} {move:+6.1f}% {hodl:+7.2f}% {s1:+7.2f}% {s1 - hodl:+7.2f}% "
          f"{s17:+7.2f}% {s17 - hodl:+8.2f}%")


def main() -> None:
    implied_apr = _emission_hr(CAPITAL) * 24 * 365 / CAPITAL
    print(f"{PAIR}  CL{TICK_SPACING}  ${CAPITAL:,.0f}  {N}h  (±5% range, concentration-scaled "
          f"implied APR {implied_apr:.0%}, S17 TP/SL ±{TP_PCT:.0%})\n")
    print(f"{'window':16} {'move%':>7} {'HODL%':>8} {'S1%':>8} {'S1-HODL':>8} {'S17%':>8} {'S17-HODL':>9}")
    print("-" * 72)
    try:
        # PRIMARY: the actual recent Bybit window for this pair.
        p = [float(x) for x in pair_price_path(TOKEN0, TOKEN1, "1h", N)]
        _row("LIVE Bybit", p, p[0])
        print("\n(real market window; for what-if regimes run offline)")
    except Exception as e:  # noqa: BLE001 — offline → synthetic regimes
        print(f"(Bybit unreachable: {type(e).__name__} — showing synthetic regimes instead)")
        for label, seed, vol, drift in [
            ("trending down", 42, 0.012, 0.0),
            ("ranging/flat", 2, 0.004, 0.0),
            ("trending up", 0, 0.010, 0.0008),
        ]:
            _row(label, path(seed, vol, drift), SYNTH_ENTRY)
    print("\nHODL = 50/50 held (no LP). Positive 'X-HODL' = LP beat holding.")
    print("Signal / TP-SL / emission APR are stubs — replace with your edge.")


if __name__ == "__main__":
    main()

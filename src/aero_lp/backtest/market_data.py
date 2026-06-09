"""Real price paths for backtests — Bybit klines, no API key, no heavy deps.

Maps an Aerodrome LP pair to a Bybit price series and fetches it from the **public**
`/v5/market/kline` endpoint (market data needs no auth). Three resolution kinds,
mirroring the live desk's `PairMapper`:

  - direct    X / stable      → that symbol            (WETH/USDC  → ETHUSDT)
  - cross     listed cross    → the cross perp         (WETH/cbBTC → ETHBTCUSDT)
  - synthetic neither listed  → ratio of two USDT legs (a/b per timestamp)

`price = token1 per token0`, so a WETH(token0)/USDC(token1) path is ETHUSDT and a
WETH/cbBTC path is ETH/BTC (cbBTC tracks BTC). Use `pair_price_path(...)` as a
drop-in for a synthetic GBM path in any backtest.
"""

from __future__ import annotations

import requests

_BYBIT_KLINE_URL = "https://api.bybit.com/v5/market/kline"
_INTERVAL = {"1m": "1", "5m": "5", "15m": "15", "30m": "30", "1h": "60", "4h": "240", "1d": "D"}

_STABLES = {"USDC", "USDT", "USDE", "USDBC", "DAI", "DOLA"}
_TOKEN_TO_BYBIT = {
    "AERO": "AEROUSDT", "BTC": "BTCUSDT", "CBBTC": "BTCUSDT", "ETH": "ETHUSDT",
    "TBTC": "BTCUSDT", "WBTC": "BTCUSDT", "WETH": "ETHUSDT", "CBETH": "ETHUSDT",
}
# Cross-pairs Bybit lists directly (real liquidity beats a synthesized ratio).
_CROSS_PAIRS = {("ETH", "BTC"): "ETHBTCUSDT"}


def _underlying(symbol: str) -> str:
    s = symbol.upper()
    if s in _STABLES:
        return s
    if s in {"WETH", "CBETH"}:
        return "ETH"
    if s in {"WBTC", "CBBTC", "TBTC"}:
        return "BTC"
    return s


def resolve_symbols(token0: str, token1: str) -> dict:
    """Resolve an LP pair to Bybit symbol(s). Returns {kind, symbol_a, symbol_b, invert}."""
    sym0, sym1 = _TOKEN_TO_BYBIT.get(token0.upper()), _TOKEN_TO_BYBIT.get(token1.upper())
    stable0, stable1 = token0.upper() in _STABLES, token1.upper() in _STABLES
    if sym0 and stable1:
        return {"kind": "direct", "symbol_a": sym0, "symbol_b": None, "invert": False}
    if stable0 and sym1:
        return {"kind": "direct", "symbol_a": sym1, "symbol_b": None, "invert": True}
    u0, u1 = _underlying(token0), _underlying(token1)
    if (u0, u1) in _CROSS_PAIRS:
        return {"kind": "cross", "symbol_a": _CROSS_PAIRS[(u0, u1)], "symbol_b": None, "invert": False}
    if (u1, u0) in _CROSS_PAIRS:
        return {"kind": "cross", "symbol_a": _CROSS_PAIRS[(u1, u0)], "symbol_b": None, "invert": True}
    if sym0 and sym1 and sym0 != sym1:
        return {"kind": "synthetic", "symbol_a": sym0, "symbol_b": sym1, "invert": False}
    raise ValueError(f"cannot map pair {token0}/{token1} to Bybit symbols")


def fetch_closes(symbol: str, interval: str = "1h", hours: int = 240) -> list[float]:
    """Closing prices (chronological) for a Bybit linear symbol. Public endpoint, no key.

    Single request → up to 1000 candles; `hours` is clamped to that.
    """
    resp = requests.get(_BYBIT_KLINE_URL, params={
        "category": "linear", "symbol": symbol,
        "interval": _INTERVAL.get(interval, interval), "limit": min(hours, 1000),
    }, timeout=15)
    resp.raise_for_status()
    rows = resp.json().get("result", {}).get("list", [])
    # Bybit returns newest-first: [start_ms, open, high, low, close, volume, turnover]
    return [float(r[4]) for r in reversed(rows)]


def pair_price_path(token0: str, token1: str, interval: str = "1h", hours: int = 240) -> list[float]:
    """Real price path (token1 per token0) for an LP pair from Bybit. Drop-in for a
    synthetic path. Handles direct / inverse / cross / synthetic-ratio resolution."""
    r = resolve_symbols(token0, token1)
    a = fetch_closes(r["symbol_a"], interval, hours)
    if r["kind"] == "synthetic":
        b = fetch_closes(r["symbol_b"], interval, hours)
        n = min(len(a), len(b))
        path = [a[i] / b[i] for i in range(n) if b[i] > 0]      # ratio per timestamp
    else:
        path = [1.0 / p for p in a if p > 0] if r["invert"] else [p for p in a if p > 0]
    if not path:
        raise RuntimeError(f"no klines returned for {token0}/{token1} ({r['symbol_a']})")
    return path

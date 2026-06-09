"""Walk-forward windowing — turn one long price path into many backtest windows.

A single path gives one number (noise). Slicing it into overlapping windows (or
bootstrap-resampling them) and running a strategy over each gives a *distribution* —
which is what tells you whether a live result is typical or a lucky tail.

Regime-stripped port of the desk's `build_sliding_scenarios` / `build_bootstrap_scenarios`:
operates on a plain `list[float]` price path (no pandas, no regime/RSI enrichment — that
labelling is the alpha). Pair with `pair_price_path(...)` for real Bybit data.

    from aero_lp.backtest import pair_price_path, sliding_windows, summarize
    prices = pair_price_path("WETH", "USDC", "1h", 1000)
    rets = [my_strategy(w) for w in sliding_windows(prices, window=168, stride=24)]
    print(summarize(rets))     # mean / median / p5 / p95 / win_rate across windows
"""

from __future__ import annotations

import numpy as np


def sliding_windows(prices: list[float], window: int, stride: int = 24) -> list[list[float]]:
    """Overlapping fixed-length windows across the path. window/stride are in steps
    (hours if the path is hourly). Mirrors build_sliding_scenarios."""
    if window <= 0 or stride <= 0:
        raise ValueError("window and stride must be positive")
    out, i, n = [], 0, len(prices)
    while i + window <= n:
        out.append([float(p) for p in prices[i:i + window]])
        i += stride
    return out


def bootstrap_windows(
    prices: list[float],
    window: int,
    n_samples: int = 80,
    noise_bps: float = 10.0,
    seed: int = 42,
) -> list[list[float]]:
    """Random windows with small multiplicative price noise, for robustness sampling.
    Mirrors build_bootstrap_scenarios. Returns [] if the path is shorter than window."""
    n = len(prices)
    max_start = n - window
    if max_start < 1:
        return []
    rng = np.random.default_rng(seed)
    arr = np.asarray(prices, dtype=float)
    out = []
    for _ in range(n_samples):
        start = int(rng.integers(0, max_start + 1))
        w = arr[start:start + window]
        noise = 1.0 + rng.normal(0.0, noise_bps / 10000.0, len(w))
        out.append([float(x) for x in (w * noise)])
    return out


def summarize(values: list[float]) -> dict:
    """Distribution of a per-window metric (e.g. net return %). Empty → all-zero dict."""
    if not values:
        return {"n": 0, "mean": 0.0, "median": 0.0, "p5": 0.0, "p95": 0.0,
                "min": 0.0, "max": 0.0, "win_rate": 0.0}
    a = np.asarray(values, dtype=float)
    return {
        "n": int(a.size),
        "mean": float(a.mean()),
        "median": float(np.median(a)),
        "p5": float(np.percentile(a, 5)),
        "p95": float(np.percentile(a, 95)),
        "min": float(a.min()),
        "max": float(a.max()),
        "win_rate": float((a > 0).mean()),
    }

"""S2 / Sharpe-hedge backtest — delta-neutral LP (LP + perp short).

A delta-neutral LP holds the LP position AND shorts perps to neutralize price
exposure. The hedge ratio h trades IL-reduction against funding drag; the
Sharpe-optimal h* (Hane 2026 closed form, `compute_h_star`) maximizes Sharpe and
clamps at 0.70. This sweeps h ∈ {0 unhedged, h* sharpe-optimal, 1 full} over real
WETH/cbBTC leg prices (ETHUSDT × BTCUSDT) and reports return + realized Sharpe —
the same three scenarios the dashboard's sample-snapshots show.

    python examples/backtest_s2_hedge.py
"""
from __future__ import annotations

import numpy as np

from aero_lp.backtest import (
    fetch_closes, simulate_hedged_lp, compute_h_star, HedgeSolverInputs, annualized_vol_corr,
)

V0 = 30_000.0
FUNDING_APR = 0.10           # annualized perp funding paid by the short
REWARD_APR = 0.30            # AERO emissions on the LP (flat, for the demo)
HOURS = 240                  # 10 days
HEDGE_MODE = "dual_leg"      # WETH/cbBTC: both legs volatile


def load_legs() -> tuple[list[float], list[float]]:
    try:
        pa = [float(x) for x in fetch_closes("ETHUSDT", "1h", HOURS)]   # WETH ≡ ETH
        pb = [float(x) for x in fetch_closes("BTCUSDT", "1h", HOURS)]   # cbBTC ≡ BTC
        n = min(len(pa), len(pb))
        print(f"prices: real Bybit klines ({n} candles)")
        return pa[:n], pb[:n]
    except Exception as e:  # noqa: BLE001
        print(f"prices: Bybit unreachable ({type(e).__name__}); using synthetic GBM")
        rng = np.random.default_rng(42)
        # Correlated ETH/BTC (ρ≈0.8) at realistic hourly vol, so the hedge behaves like live.
        va, vb, rho = 0.0055, 0.0045, 0.8
        cov = [[va**2, rho * va * vb], [rho * va * vb, vb**2]]
        shocks = rng.multivariate_normal([0.0, 0.0], cov, HOURS)
        pa = list(3000.0 * np.exp(np.cumsum(shocks[:, 0])))
        pb = list(99000.0 * np.exp(np.cumsum(shocks[:, 1])))
        return pa, pb


def stats(equity: list[float]) -> tuple[float, float, float]:
    """(net return %, annualized vol %, annualized Sharpe) from an equity curve."""
    eq = np.asarray(equity, float)
    ret = (eq[-1] / eq[0] - 1.0) * 100.0
    r = np.diff(eq) / eq[:-1]
    vol = float(r.std() * np.sqrt(8760) * 100)
    sharpe = float(r.mean() / r.std() * np.sqrt(8760)) if r.std() > 0 else 0.0
    return ret, vol, sharpe


def main() -> None:
    pa, pb = load_legs()
    sa, sb, rho = annualized_vol_corr(pa, pb)

    # Sharpe-optimal h* from the closed-form solver.
    res = compute_h_star(HedgeSolverInputs(
        sigma_a=sa, sigma_b=sb, rho=rho, horizon_years=HOURS / 8760.0,
        V0=V0, R=REWARD_APR * V0, C=V0, r_f=0.0, c_a=FUNDING_APR, c_b=FUNDING_APR,
    ))
    h_star = res.h_star_clamped
    print(f"\nvol σ_a {sa:.0%} σ_b {sb:.0%}  ρ {rho:+.2f}  →  Sharpe-optimal h* = {h_star:.2f}"
          f"{' (clamped)' if res.diagnostics.get('clamped') else ''}\n")

    print(f"{'hedge':22} {'h':>5} {'net%':>8} {'ann.vol':>8} {'Sharpe':>8}")
    print("-" * 56)
    for label, h in [("unhedged", 0.0), ("sharpe-optimal h*", h_star), ("full hedge", 1.0)]:
        eq = simulate_hedged_lp(pa, pb, V0=V0, h=h, funding_apr=FUNDING_APR,
                                reward_apr=REWARD_APR, hedge_mode=HEDGE_MODE)
        ret, vol, sharpe = stats(eq)
        print(f"{label:22} {h:>5.2f} {ret:+7.2f}% {vol:>7.1f}% {sharpe:+7.2f}")
    print("\nHigher h → lower vol (hedge offsets price exposure) but more funding drag.")
    print("h* maximizes expected Sharpe (Hane 2026), clamped at 0.70. Solver = published")
    print("mechanics; the live vol / funding / reward inputs are the edge.")


if __name__ == "__main__":
    main()

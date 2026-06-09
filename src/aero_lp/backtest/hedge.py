"""Sharpe-optimal hedge ratio for delta-neutral LP under liquidation constraints.

Implements the closed-form framework from Hane (2026), arXiv:2603.19716:
"Optimal Hedge Ratio for Delta-Neutral Liquidity Provision under Liquidation Constraints".

The LP holds value `V_LP = V0 * sqrt(p_A * p_B)` (constant-product). A short position of
size `h * V0 / 2` per leg is opened (via collateralized borrow in the paper, via perps
or option collars in our adaptation). The Sharpe ratio of dollar P&L is maximized over
`h`, optionally subject to a liquidation-probability constraint.

Public API:
    HedgeSolverInputs    — input dataclass
    HedgeSolverResult    — solver output dataclass
    compute_h_star       — closed-form Sharpe-optimal h, clamped to [min_h, max_h]
    liquidation_probability — first-passage approximation Pr(LTV >= ell_max in [0, T])
    cl_concentration_factor — kappa = 1 / (1 - sqrt(p_lower / p_upper)) for CL ranges

The framework assumes zero drift on token prices (paper Section 4) — analytically
convenient and conservative in bull markets. All inputs are annualized scalars.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class HedgeSolverInputs:
    """Inputs for the hedge-ratio solver.

    All rates and volatilities are annualized. ``horizon_years`` is the optimization
    horizon T (paper baseline 0.25 = 90d).
    """

    sigma_a: float
    sigma_b: float
    rho: float
    horizon_years: float
    V0: float
    R: float
    C: float
    r_f: float
    c_a: float
    c_b: float

    def __post_init__(self) -> None:
        if self.sigma_a <= 0 or self.sigma_b <= 0:
            raise ValueError("Volatilities must be positive")
        if not -1.0 < self.rho < 1.0:
            raise ValueError("Correlation must be in (-1, 1)")
        if self.horizon_years <= 0:
            raise ValueError("Horizon must be positive")
        if self.V0 <= 0 or self.C <= 0:
            raise ValueError("V0 and C must be positive")


@dataclass
class HedgeSolverResult:
    """Result of the hedge-ratio computation."""

    h_star_clamped: float
    h_star_raw: float
    h_mv: float
    v_GG: float
    v_AA: float
    v_GA: float
    phi: float
    expected_pnl_at_h_star: float
    expected_var_at_h_star: float
    sharpe_at_h_star: float
    diagnostics: dict[str, Any] = field(default_factory=dict)


def _variance_components(
    sigma_a: float, sigma_b: float, rho: float, T: float
) -> tuple[float, float, float, float]:
    """Compute (v_GG, v_AA, v_GA, phi) from paper Eqs. 13–15.

    Closed-form lognormal moments under zero-drift GBM. See paper Section 4.4 +
    Appendix A for derivations.
    """
    sa2 = sigma_a * sigma_a
    sb2 = sigma_b * sigma_b
    cross = rho * sigma_a * sigma_b

    phi = (sa2 + sb2 - 2.0 * cross) / 8.0

    v_GG = math.exp(cross * T) - math.exp(-2.0 * phi * T)

    v_AA = 0.25 * (
        math.exp(sa2 * T)
        + math.exp(sb2 * T)
        + 2.0 * math.exp(cross * T)
        - 4.0
    )

    exp_p_a32_p_b12 = math.exp((3.0 * sa2 - sb2 + 6.0 * cross) * T / 8.0)
    exp_p_a12_p_b32 = math.exp((-sa2 + 3.0 * sb2 + 6.0 * cross) * T / 8.0)
    v_GA = 0.5 * (exp_p_a32_p_b12 + exp_p_a12_p_b32 - 2.0 * math.exp(-phi * T))

    return v_GG, v_AA, v_GA, phi


def compute_h_star(
    inputs: HedgeSolverInputs,
    *,
    min_h: float = 0.0,
    max_h: float = 0.70,
) -> HedgeSolverResult:
    """Solve for the Sharpe-optimal hedge ratio.

    Implements paper Theorem 4 (Eq. 20):

        h* = (mu_0 * v_GA - c * v_GG) / (mu_0 * v_AA - c * v_GA)

    where::

        mu_0 = V0 * (exp(-phi * T) - 1) + R * T + C * r_f * T
        c    = V0 * (c_a + c_b) * T / 2

    The unconstrained h* is then clamped to ``[min_h, max_h]``. The default
    ``max_h = 0.70`` reflects the empirical Sharpe cliff observed across all
    tested pairs in paper Section 7.4 — a soft policy bound that protects
    against funding/borrow spikes that would push the FOC toward 1.

    When the denominator is non-positive or ``mu_0 <= 0`` (degenerate parameters
    where the FOC is unreliable), the solver falls back to a Sharpe grid-search
    over h ∈ [0, 1] and flags the regime in ``diagnostics``. (``h_mv``, the
    minimum-variance hedge, is reported in the result for reference but is not
    the fallback.)

    Args:
        inputs: Solver inputs (validated in dataclass).
        min_h: Hard lower clamp.
        max_h: Hard upper clamp (default 0.70 per paper Section 7).

    Returns:
        HedgeSolverResult with clamped + raw h, variance components, expected
        Sharpe at the clamped optimum, and diagnostics dict.
    """
    if not 0.0 <= min_h <= max_h <= 1.0:
        raise ValueError("Require 0 <= min_h <= max_h <= 1")

    T = inputs.horizon_years
    v_GG, v_AA, v_GA, phi = _variance_components(
        inputs.sigma_a, inputs.sigma_b, inputs.rho, T
    )

    mu_0 = (
        inputs.V0 * (math.exp(-phi * T) - 1.0)
        + inputs.R * T
        + inputs.C * inputs.r_f * T
    )
    c = inputs.V0 * (inputs.c_a + inputs.c_b) * T / 2.0

    h_mv = v_GA / v_AA if v_AA > 0 else 0.0

    diagnostics: dict[str, Any] = {}

    denom = mu_0 * v_AA - c * v_GA
    foc_reliable = denom > 0.0 and mu_0 > 0.0

    if foc_reliable:
        h_raw = (mu_0 * v_GA - c * v_GG) / denom
    else:
        h_raw = _grid_search_sharpe(
            inputs.V0, mu_0, c, v_GG, v_AA, v_GA, min_h=0.0, max_h=1.0
        )
        diagnostics["foc_unreliable"] = True
        if mu_0 <= 0.0:
            diagnostics["unprofitable_at_h0"] = True
        if denom <= 0.0:
            diagnostics["denom_nonpositive"] = True

    h_clamped = max(min_h, min(max_h, h_raw))
    if h_clamped != h_raw:
        diagnostics["clamped"] = True
        diagnostics["clamp_side"] = "max" if h_raw > max_h else "min"

    if foc_reliable and c >= mu_0:
        diagnostics["high_hedge_cost"] = True

    expected_pnl = mu_0 - c * h_clamped
    expected_var = inputs.V0 * inputs.V0 * (
        v_GG + h_clamped * h_clamped * v_AA - 2.0 * h_clamped * v_GA
    )
    expected_std = math.sqrt(max(expected_var, 0.0))
    sharpe = expected_pnl / expected_std if expected_std > 0 else float("inf")

    return HedgeSolverResult(
        h_star_clamped=h_clamped,
        h_star_raw=h_raw,
        h_mv=h_mv,
        v_GG=v_GG,
        v_AA=v_AA,
        v_GA=v_GA,
        phi=phi,
        expected_pnl_at_h_star=expected_pnl,
        expected_var_at_h_star=expected_var,
        sharpe_at_h_star=sharpe,
        diagnostics=diagnostics,
    )


def liquidation_probability(
    h: float,
    inputs: HedgeSolverInputs,
    *,
    ell_max: float = 0.80,
) -> float:
    """Approximate liquidation probability over [0, T] via first-passage time.

    Implements paper Proposition 6 (Eq. 27) using the moment-matched GBM
    approximation for ``Z_t = p_A(t) + p_B(t)``::

        Pr(tau <= T) ~= Phi(-(b + sigma_tilde^2/2 * T) / (sigma_tilde * sqrt(T)))
                       + (LTV_0 / ell_max) * Phi(-(b - sigma_tilde^2/2 * T)
                                                  / (sigma_tilde * sqrt(T)))

    where ``b = ln(ell_max / LTV_0)`` and ``sigma_tilde`` is the volatility of
    the equally-weighted portfolio Z, given by Eq. 26 (small-T limit).

    Returns 0.0 when ``h == 0`` (no debt → no liquidation).

    Validated against paper Table 5 (Phase 0 unit tests).
    """
    if h <= 0.0:
        return 0.0
    if not 0.0 < ell_max <= 1.0:
        raise ValueError("ell_max must be in (0, 1]")

    T = inputs.horizon_years
    LTV_0 = h * inputs.V0 / inputs.C
    if LTV_0 >= ell_max:
        return 1.0

    b = math.log(ell_max / LTV_0)

    sa2 = inputs.sigma_a * inputs.sigma_a
    sb2 = inputs.sigma_b * inputs.sigma_b
    cross = inputs.rho * inputs.sigma_a * inputs.sigma_b
    eq26_num = math.exp(sa2 * T) + math.exp(sb2 * T) + 2.0 * math.exp(cross * T)
    sigma_tilde2 = math.log(eq26_num / 4.0) / T
    sigma_tilde = math.sqrt(sigma_tilde2)

    drift = sigma_tilde2 / 2.0
    sqrt_T = math.sqrt(T)
    denom = sigma_tilde * sqrt_T

    z1 = -(b + drift * T) / denom
    z2 = -(b - drift * T) / denom

    p = _norm_cdf(z1) + (LTV_0 / ell_max) * _norm_cdf(z2)
    return min(max(p, 0.0), 1.0)


def _norm_cdf(x: float) -> float:
    """Standard normal CDF using the error function."""
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def _grid_search_sharpe(
    V0: float,
    mu_0: float,
    c: float,
    v_GG: float,
    v_AA: float,
    v_GA: float,
    *,
    min_h: float = 0.0,
    max_h: float = 1.0,
    n_points: int = 101,
) -> float:
    """Argmax Sharpe over a uniform grid; used when the analytical FOC degenerates.

    Cheap (101 points × ~10 flops) and robust against negative ``mu_0`` /
    negative-curvature regimes that violate the second-order condition.
    """
    best_h = min_h
    best_sharpe = -float("inf")
    step = (max_h - min_h) / (n_points - 1) if n_points > 1 else 0.0
    for i in range(n_points):
        h = min_h + i * step
        mean = mu_0 - c * h
        var = V0 * V0 * (v_GG + h * h * v_AA - 2.0 * h * v_GA)
        if var <= 0.0:
            continue
        sharpe = mean / math.sqrt(var)
        if sharpe > best_sharpe:
            best_sharpe = sharpe
            best_h = h
    return best_h


def cl_concentration_factor(
    p_lower: float, p_upper: float, p_current: float | None = None
) -> float:
    """Concentrated-liquidity inflation factor.

    For a Uniswap V3 / Aerodrome CL position in [p_lower, p_upper]::

        kappa = 1 / (1 - sqrt(p_lower / p_upper))

    Used to inflate effective volatility when applying full-range formulas to
    a CL position: ``sigma_eff = kappa * sigma`` (approximation; rigorous
    re-derivation of v_GG/v_AA/v_GA for CL is open work).

    Args:
        p_lower: Lower price bound of the CL range.
        p_upper: Upper price bound of the CL range.
        p_current: Current price (unused; reserved for OOR-aware future logic).

    Returns:
        kappa >= 1. Wider ranges → kappa near 1; tight ranges → large kappa.
    """
    if p_lower <= 0 or p_upper <= 0 or p_upper <= p_lower:
        raise ValueError("Require 0 < p_lower < p_upper")
    ratio = math.sqrt(p_lower / p_upper)
    denom = 1.0 - ratio
    if denom <= 0.0:
        return float("inf")
    return 1.0 / denom


__all__ = [
    "HedgeSolverInputs",
    "HedgeSolverResult",
    "compute_h_star",
    "liquidation_probability",
    "cl_concentration_factor",
]


# ─── Hedged-LP simulation (delta-neutral S2 / Sharpe-hedge) ────────────────────
# Constant-product LP + perp short legs + funding, ported from the live paper bot.
# Use with compute_h_star above to pick the hedge ratio; sweep h to reproduce the
# unhedged (h=0) / sharpe-optimal (h≈0.7) / full (h=1) comparison.


def constant_product_value(V0: float, p_a: float, p_a0: float, p_b: float, p_b0: float) -> float:
    """Full-range constant-product LP value: V0 · sqrt((p_a/p_a0)·(p_b/p_b0))."""
    return V0 * math.sqrt((p_a / p_a0) * (p_b / p_b0))


def annualized_vol_corr(p_a: list[float], p_b: list[float]) -> tuple[float, float, float]:
    """(sigma_a, sigma_b, rho) annualized from hourly closes — inputs for compute_h_star."""
    import numpy as np

    la = np.diff(np.log(np.asarray(p_a, float)))
    lb = np.diff(np.log(np.asarray(p_b, float)))
    n = min(len(la), len(lb))
    if n < 2:                       # need ≥2 returns for a std/corr — avoid NaN poisoning the solver
        return 0.0, 0.0, 0.0
    la, lb = la[:n], lb[:n]
    ann = math.sqrt(8760.0)
    sa, sb = float(la.std() * ann), float(lb.std() * ann)
    rho = float(np.corrcoef(la, lb)[0, 1])
    return sa, sb, max(-0.999, min(0.999, rho))


def simulate_hedged_lp(
    p_a: list[float],
    p_b: list[float],
    *,
    V0: float = 10_000.0,
    h: float = 0.0,
    funding_apr: float = 0.10,
    reward_apr: float = 0.0,
    hedge_mode: str = "dual_leg",
    hours_per_step: float = 1.0,
) -> list[float]:
    """Equity curve for a delta-neutral LP over price paths of both legs.

    LP value is constant-product; each step a perp short of ``h·V_LP/2`` per hedged
    leg books ``-notional·(price/prev − 1)`` and pays funding. ``dual_leg`` hedges both
    tokens (WETH/cbBTC), ``single_leg`` only token A (WETH/USDC, B stable). Returns the
    equity series (len == len(p_a)); equity = V_LP + hedge_pnl − funding + rewards.
    """
    pa0, pb0 = float(p_a[0]), float(p_b[0])
    legs = 2 if hedge_mode == "dual_leg" else 1
    cum_hedge = cum_funding = cum_reward = 0.0
    equity = [V0]
    for i in range(1, len(p_a)):
        pa, pb, pap, pbp = float(p_a[i]), float(p_b[i]), float(p_a[i - 1]), float(p_b[i - 1])
        v_now = constant_product_value(V0, pa, pa0, pb, pb0)
        short = h * v_now / 2.0
        cum_hedge += -short * (pa / pap - 1.0)
        if hedge_mode == "dual_leg":
            cum_hedge += -short * (pb / pbp - 1.0)
        cum_funding += short * funding_apr * (hours_per_step / 8760.0) * legs
        cum_reward += reward_apr * v_now * (hours_per_step / 8760.0)
        equity.append(v_now + cum_hedge - cum_funding + cum_reward)
    return equity


__all__ += ["constant_product_value", "annualized_vol_corr", "simulate_hedged_lp"]

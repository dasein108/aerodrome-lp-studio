"""Offline smoke tests for the fused studio — toolkit primitives + dashboard render."""
import importlib
from pathlib import Path


def test_aero_lp_primitives():
    import aero_lp
    from aero_lp import AerodromeExecutor, GaugeMonitor, SLIPSTREAM_V3_CONTRACTS
    assert aero_lp.__version__
    assert SLIPSTREAM_V3_CONTRACTS["nfpm"].startswith("0x")
    assert AerodromeExecutor(dry_run=True) is not None
    assert GaugeMonitor is not None


def test_il_math():
    from aero_lp.math import compute_il_from_ticks, ILResult
    r = compute_il_from_ticks(0, 2000, -1000, 1000)
    assert isinstance(r, ILResult) and r.il_pct <= 0.0


def test_no_strategy_alpha():
    for alpha in ("sniper_bot", "snipe_engine", "vol_range", "base_strategy"):
        try:
            importlib.import_module(f"aero_lp.aerodrome.{alpha}")
            raise AssertionError(f"alpha leaked: {alpha}")
        except ModuleNotFoundError:
            pass


def test_dashboard_loaders():
    from aero_dashboard.data import load_snapshots
    samples = Path(__file__).resolve().parents[1] / "examples" / "sample-snapshots"
    df = load_snapshots(str(samples / "sharpe-optimal-hedge"))
    assert not df.empty and "equity_usd" in df.columns


def test_glue_imports():
    from aero_dashboard.live import live_positions_frame  # noqa: F401


def test_backtest_primitive():
    from aero_lp.backtest import LPPosition, create_position, hodl_value
    pos = create_position(price=20.0, capital_usd=10_000.0,
                          range_width_ticks=10, tick_spacing=50, ts=0.0)
    assert isinstance(pos, LPPosition)
    assert pos.in_range(20.0) and not pos.in_range(40.0)
    assert pos.value_at(20.0) > 0
    # leaving the range converts to a single token → value diverges from HODL (IL)
    assert pos.value_at(30.0) != hodl_value(10_000.0, 20.0, 30.0)


def test_revenue_models():
    # Golden values reconciled bit-for-bit against the production engine
    # (regime_volatile_lp) — guards the ported formulas against drift.
    from aero_lp.backtest import (
        emission_income_flat_apr, emission_income_liquidity_share, fee_income,
    )
    assert abs(emission_income_flat_apr(0.40, 10_000) - 0.40 * 10_000 / 8760) < 1e-9
    # liquidity share: our_density=10000/(2*200)=25, share=25/200025
    exp = 5000.0 * 0.50 * (25 / 200_025) / 24
    assert abs(emission_income_liquidity_share(10_000, 200, 5000.0, 0.50, 200_000) - exp) < 1e-9
    # tighter range -> strictly higher emission (concentration scaling)
    tight = emission_income_liquidity_share(10_000, 5, 5000.0, 0.50, 200_000)
    wide = emission_income_liquidity_share(10_000, 50, 5000.0, 0.50, 200_000)
    assert tight > wide > 0
    # fee: capital_per_tick=10000/20=500, fee=0.01*500*30/1e4*0.9
    assert abs(fee_income(10_000, 10, 0.01, 30, 0.10) - 0.01 * 500 * 30 / 10_000 * 0.9) < 1e-9


def test_live_apr_helpers():
    # Duck-typed gm built from the real S1 snapshot (2026-06-08) → must reproduce ~192% APR.
    from aero_lp.backtest import live_position_apr, live_gauge_inputs

    class _PnL:
        aero_per_day = 5.0969
        aero_per_day_usd = 5.0969 * 0.322
        position_value_usd = 311.66
        in_range = True

    class _Emd:
        aero_per_day = 12036.97

    class _GM:
        def get_position_pnl(self, t, g): return _PnL()
        def get_reward_rate(self, g): return _Emd()

    gm = _GM()
    live = live_position_apr(gm, 1144393, "0xGAUGE")
    assert 188 < live["apr_pct"] < 196               # live snapshot read 192%
    assert abs(live["aero_price_usd"] - 0.322) < 1e-6
    gi = live_gauge_inputs(gm, 1144393, "0xGAUGE", range_width_ticks=12)
    assert gi["gauge_aero_per_day"] == 12036.97
    assert gi["pool_staked_tvl_active_usd"] > 0       # back-solved active-tick TVL


def test_pair_resolution():
    # Offline: pair → Bybit symbol mapping (no network). Mirrors the live PairMapper.
    import pytest
    from aero_lp.backtest import resolve_symbols
    assert resolve_symbols("WETH", "USDC") == {
        "kind": "direct", "symbol_a": "ETHUSDT", "symbol_b": None, "invert": False}
    assert resolve_symbols("USDC", "WETH")["invert"] is True            # inverse
    cross = resolve_symbols("WETH", "cbBTC")
    assert cross["kind"] == "cross" and cross["symbol_a"] == "ETHBTCUSDT"
    assert resolve_symbols("cbBTC", "WETH")["invert"] is True
    assert resolve_symbols("AERO", "WETH")["kind"] == "synthetic"       # ratio of two USDT legs
    with pytest.raises(ValueError):
        resolve_symbols("USDC", "USDT")                                 # both stable → unmappable


def test_walk_forward_windows():
    from aero_lp.backtest import sliding_windows, bootstrap_windows, summarize
    prices = [float(i) for i in range(1, 501)]            # 500 steps
    sw = sliding_windows(prices, window=168, stride=24)
    assert len(sw) == (500 - 168) // 24 + 1               # 14 overlapping windows
    assert all(len(w) == 168 for w in sw)
    bw = bootstrap_windows(prices, window=168, n_samples=10, seed=1)
    assert len(bw) == 10 and all(len(w) == 168 for w in bw)
    assert bootstrap_windows(prices, window=999, n_samples=5) == []   # too short → empty
    s = summarize([1.0, -1.0, 2.0, 3.0])
    assert s["n"] == 4 and s["win_rate"] == 0.75 and s["max"] == 3.0
    assert summarize([])["n"] == 0


def test_hedge_solver_and_sim():
    import numpy as np
    from aero_lp.backtest import (
        HedgeSolverInputs, compute_h_star, simulate_hedged_lp, constant_product_value,
    )
    # Sharpe-optimal h clamps to [0, 0.70] (the sample snapshots' h_actual=0.7).
    res = compute_h_star(HedgeSolverInputs(
        sigma_a=0.5, sigma_b=0.4, rho=0.8, horizon_years=0.25,
        V0=10_000, R=0.0, C=10_000, r_f=0.0, c_a=0.1, c_b=0.1))
    assert 0.0 <= res.h_star_clamped <= 0.70
    # constant-product: flat prices → principal unchanged.
    assert abs(constant_product_value(10_000, 5.0, 5.0, 7.0, 7.0) - 10_000) < 1e-9
    # full hedge lowers equity variance vs unhedged.
    rng = np.random.default_rng(0)
    pa = list(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 200))))
    pb = list(100 * np.exp(np.cumsum(rng.normal(0, 0.02, 200))))
    eq0 = simulate_hedged_lp(pa, pb, h=0.0, funding_apr=0.0)
    eq1 = simulate_hedged_lp(pa, pb, h=1.0, funding_apr=0.0)
    assert np.std(np.diff(eq1)) < np.std(np.diff(eq0))


def test_session_analyzer():
    from aero_dashboard import SessionAnalyzer
    samples = Path(__file__).resolve().parents[1] / "examples" / "sample-snapshots"
    s = SessionAnalyzer.load(samples / "sharpe-optimal-hedge", strategy="t", pair="p").summary()
    assert s.duration_hours > 0 and "session_id" in s.to_dict()


def test_dashboard_renders_headless():
    from streamlit.testing.v1 import AppTest
    app = Path(__file__).resolve().parents[1] / "src" / "aero_dashboard" / "app.py"
    at = AppTest.from_file(str(app)).run(timeout=30)
    assert not at.exception
    assert len(at.metric) >= 1

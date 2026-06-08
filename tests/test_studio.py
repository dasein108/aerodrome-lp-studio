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


def test_dashboard_renders_headless():
    from streamlit.testing.v1 import AppTest
    app = Path(__file__).resolve().parents[1] / "src" / "aero_dashboard" / "app.py"
    at = AppTest.from_file(str(app)).run(timeout=30)
    assert not at.exception
    assert len(at.metric) >= 1

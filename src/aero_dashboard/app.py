"""lp-dashboard — a Streamlit dashboard that renders LP-strategy performance from
append-only JSONL snapshots. Runs offline on bundled sample data.

    streamlit run -m aero_dashboard            # or: streamlit run src/aero_dashboard/app.py

Point it at live logs instead of the samples with:
    LP_DASHBOARD_DATA=/path/to/logs streamlit run src/aero_dashboard/app.py
where that dir contains <strategy>/snapshots.jsonl (the schema quant-desk-common writes).
"""

import os
from pathlib import Path

import streamlit as st

from aero_dashboard.data import load_snapshots, load_state
from aero_dashboard.components.equity_curve import render_equity_curve
from aero_dashboard.components.metrics_card import render_metrics

_DEFAULT_SAMPLES = Path(__file__).resolve().parents[2] / "examples" / "sample-snapshots"
DATA_DIR = Path(os.environ.get("LP_DASHBOARD_DATA", _DEFAULT_SAMPLES))


def _strategies(root: Path) -> list[str]:
    if not root.exists():
        return []
    return sorted(p.name for p in root.iterdir() if (p / "snapshots.jsonl").exists())


def main() -> None:
    st.set_page_config(page_title="LP Dashboard", layout="wide", initial_sidebar_state="expanded")
    st.title("LP Strategy Dashboard")
    st.caption(
        "Renders LP performance from append-only JSONL snapshots (the same schema backtest and live "
        "emit). Reading bundled sample data — set `LP_DASHBOARD_DATA` to point at your own logs."
    )

    strategies = _strategies(DATA_DIR)
    if not strategies:
        st.error(f"No snapshots found under {DATA_DIR}. Expected <strategy>/snapshots.jsonl.")
        return

    choice = st.sidebar.selectbox("Strategy", strategies)
    st.sidebar.caption(f"Data dir: `{DATA_DIR}`")
    log_dir = str(DATA_DIR / choice)

    snapshots = load_snapshots(log_dir)
    state = load_state(log_dir)

    st.subheader(choice)
    render_metrics(snapshots, state)
    render_equity_curve(snapshots, title="Equity & Drawdown")

    if "h_actual" in snapshots.columns:
        st.subheader("Hedge ratio over time")
        st.line_chart(snapshots.set_index("ts")["h_actual"])

    with st.expander("Raw snapshots (tail)"):
        st.dataframe(snapshots.tail(50), use_container_width=True)


if __name__ == "__main__":
    main()

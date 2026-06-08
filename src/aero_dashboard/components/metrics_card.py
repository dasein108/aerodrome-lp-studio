"""Key metrics card — st.metric grid."""

import pandas as pd
import streamlit as st


def render_metrics(snapshots: pd.DataFrame, state: dict):
    """Display key strategy metrics in a grid.

    Args:
        snapshots: DataFrame with equity_usd, il_usd, in_range, etc.
        state: current_state.json dict.
    """
    if snapshots.empty:
        st.warning("No snapshot data for metrics.")
        return

    latest = snapshots.iloc[-1]
    first = snapshots.iloc[0]

    equity = latest.get("equity_usd", 0)
    deposited = latest.get("deposited_value_usd") or first.get("equity_usd", 0)

    pnl_usd = equity - deposited if deposited else 0
    pnl_pct = (pnl_usd / deposited * 100) if deposited else 0

    # Sharpe (annualized from snapshot returns)
    sharpe = _compute_sharpe(snapshots)

    # Max drawdown
    rolling_max = snapshots["equity_usd"].cummax()
    drawdown = (snapshots["equity_usd"] - rolling_max) / rolling_max
    max_dd_pct = drawdown.min() * 100

    # IL
    il_usd = latest.get("il_usd", 0)

    # Time in range
    if "in_range" in snapshots.columns:
        tir = snapshots["in_range"].mean() * 100
    else:
        tir = None

    # Rebalance count
    rebalances = latest.get(
        "rebalance_count", state.get("stats", {}).get("rebalances", "—")
    )

    col1, col2, col3, col4, col5, col6 = st.columns(6)
    col1.metric("PnL", f"${pnl_usd:+.2f}", f"{pnl_pct:+.1f}%")
    col2.metric("Equity", f"${equity:,.2f}")
    col3.metric("Sharpe", f"{sharpe:.2f}" if sharpe is not None else "—")
    col4.metric("Max DD", f"{max_dd_pct:.1f}%")
    col5.metric("IL", f"${il_usd:.2f}")
    if tir is not None:
        col6.metric("In Range", f"{tir:.0f}%")
    else:
        col6.metric("Rebalances", str(rebalances))


def _compute_sharpe(snapshots: pd.DataFrame) -> float | None:
    """Annualized Sharpe from equity series. Returns None if insufficient data."""
    if len(snapshots) < 10 or "equity_usd" not in snapshots.columns:
        return None
    returns = snapshots["equity_usd"].pct_change().dropna()
    if returns.std() == 0:
        return None
    # Estimate periods per year from timestamp spacing
    if "ts" in snapshots.columns and len(snapshots) > 1:
        avg_delta = (snapshots["ts"].iloc[-1] - snapshots["ts"].iloc[0]) / len(
            snapshots
        )
        periods_per_year = (
            pd.Timedelta(days=365) / avg_delta
            if avg_delta.total_seconds() > 0
            else 8760
        )
    else:
        periods_per_year = 8760  # assume hourly
    sharpe = (returns.mean() / returns.std()) * (periods_per_year**0.5)
    return float(sharpe)

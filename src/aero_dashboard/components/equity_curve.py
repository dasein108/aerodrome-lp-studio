"""Equity curve and drawdown — separate charts with shared time axis."""

import pandas as pd
import plotly.graph_objects as go
import streamlit as st


def render_equity_curve(snapshots: pd.DataFrame, title: str = "Equity & Drawdown"):
    """Two separate charts: equity line, then drawdown bars. Shared x-axis visually.

    Args:
        snapshots: DataFrame with ts, equity_usd columns. Optional: net_pnl_usd.
    """
    if snapshots.empty or "equity_usd" not in snapshots.columns:
        st.warning("No snapshot data for equity curve.")
        return

    df = snapshots.copy()
    df["rolling_max"] = df["equity_usd"].cummax()
    df["drawdown_pct"] = (
        (df["equity_usd"] - df["rolling_max"]) / df["rolling_max"]
    ) * 100

    # Equity chart
    fig_eq = go.Figure()
    fig_eq.add_trace(
        go.Scatter(
            x=df["ts"],
            y=df["equity_usd"],
            mode="lines",
            name="Equity",
            line=dict(color="#00cc66", width=2),
        )
    )
    if "net_pnl_usd" in df.columns:
        fig_eq.add_trace(
            go.Scatter(
                x=df["ts"],
                y=df["net_pnl_usd"],
                mode="lines",
                name="Net PnL",
                line=dict(color="#3399ff", width=1, dash="dot"),
            )
        )
    fig_eq.update_layout(
        title=f"{title} — Equity (USD)",
        height=350,
        margin=dict(l=50, r=20, t=40, b=10),
        yaxis_title="USD",
        showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    st.plotly_chart(fig_eq, use_container_width=True)

    # Drawdown chart
    fig_dd = go.Figure()
    fig_dd.add_trace(
        go.Scatter(
            x=df["ts"],
            y=df["drawdown_pct"],
            mode="lines",
            name="Drawdown",
            line=dict(color="#ff5050", width=1.5),
            fill="tozeroy",
            fillcolor="rgba(255, 80, 80, 0.15)",
        )
    )
    fig_dd.update_layout(
        title=f"{title} — Drawdown (%)",
        height=250,
        margin=dict(l=50, r=20, t=40, b=30),
        yaxis_title="%",
    )
    st.plotly_chart(fig_dd, use_container_width=True)

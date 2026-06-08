"""Price chart with LP range overlay and predicted APR series."""

from dataclasses import dataclass
from datetime import datetime
from typing import Optional

import pandas as pd
import plotly.graph_objects as go
import streamlit as st


@dataclass
class LPRange:
    """Time-bounded LP price range for chart overlay."""

    lower: float
    upper: float
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    label: str = ""
    apr_pct: Optional[float] = None


@dataclass
class HedgeLine:
    """Perp hedge entry price for chart overlay."""

    price: float
    side: str  # "Buy" or "Sell"
    label: str = ""


def render_price_chart(
    klines: pd.DataFrame,
    ranges: list[LPRange] | None = None,
    current_range: LPRange | tuple[float, float] | None = None,
    previous_range: LPRange | tuple[float, float] | None = None,
    apr_series: pd.DataFrame | None = None,
    tp_level: float | None = None,
    sl_level: float | None = None,
    hedge: HedgeLine | None = None,
    title: str = "Price",
):
    """Candlestick + LP range rectangles + optional APR overlay (right axis).

    `ranges` (preferred): list of LPRange in chronological order. The last range
    with end=None is treated as current; earlier ones are rendered as "previous"
    (dashed, blue). All others styled by `is_current` flag derived from end=None.

    `current_range`/`previous_range` retained for back-compat.

    `apr_series` should have columns ["ts", "predicted_apr_pct"]; rendered on
    a secondary y-axis (right) so the LP rectangles stay on the price axis.
    """
    if klines.empty:
        st.warning("No price data available.")
        return

    fig = go.Figure()

    fig.add_trace(
        go.Candlestick(
            x=klines["timestamp"],
            open=klines["open"],
            high=klines["high"],
            low=klines["low"],
            close=klines["close"],
            name="Price",
        )
    )

    chart_start = klines["timestamp"].min()
    chart_end = klines["timestamp"].max()

    # Prefer `ranges` list; fall back to current/previous pair
    range_list: list[LPRange] = []
    if ranges:
        range_list = list(ranges)
    else:
        if previous_range:
            range_list.append(_coerce_range(previous_range, "Prev Range"))
        if current_range:
            range_list.append(_coerce_range(current_range, "LP Range"))

    for r in range_list:
        is_current = r.end is None
        _add_range(fig, r, chart_start, chart_end, is_current=is_current)

    if (
        apr_series is not None
        and not apr_series.empty
        and "predicted_apr_pct" in apr_series.columns
    ):
        ts_col = "ts" if "ts" in apr_series.columns else "timestamp"
        fig.add_trace(
            go.Scatter(
                x=apr_series[ts_col],
                y=apr_series["predicted_apr_pct"],
                mode="lines",
                name="Predicted APR (%)",
                line=dict(color="#FF8C00", width=1.5),
                yaxis="y2",
            )
        )

    if tp_level is not None:
        fig.add_hline(
            y=tp_level,
            line_dash="dot",
            line_color="green",
            annotation_text=f"TP {tp_level:.2f}",
            annotation_position="top right",
        )

    if sl_level is not None:
        fig.add_hline(
            y=sl_level,
            line_dash="dot",
            line_color="red",
            annotation_text=f"SL {sl_level:.2f}",
            annotation_position="bottom right",
        )

    if hedge is not None and hedge.price > 0:
        color = "#22c55e" if hedge.side == "Buy" else "#ef4444"
        label = hedge.label or f"Hedge {hedge.side} @ {hedge.price:.5f}"
        fig.add_hline(
            y=hedge.price,
            line_dash="dash",
            line_color=color,
            line_width=2,
            annotation_text=label,
            annotation_position="top right",
            annotation_font_color=color,
        )

    layout_kwargs = dict(
        title=title,
        xaxis_title="Time",
        yaxis_title="Price",
        xaxis_rangeslider_visible=False,
        height=480,
        margin=dict(l=50, r=50, t=40, b=30),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
    )
    if apr_series is not None and not apr_series.empty:
        layout_kwargs["yaxis2"] = dict(
            title="Predicted APR (%)",
            overlaying="y",
            side="right",
            showgrid=False,
        )
    fig.update_layout(**layout_kwargs)

    st.plotly_chart(fig, use_container_width=True)


def _coerce_range(rng, default_label: str) -> LPRange:
    if isinstance(rng, LPRange):
        return rng
    return LPRange(lower=rng[0], upper=rng[1], label=default_label)


def _add_range(
    fig: go.Figure,
    rng: LPRange,
    chart_start: datetime,
    chart_end: datetime,
    is_current: bool,
):
    """Add an LP range rectangle to the chart."""
    if is_current:
        fill = "rgba(0, 200, 100, 0.14)"
        border = "rgba(0, 200, 100, 0.7)"
        dash = None
        default_label = "LP Range (current)"
    else:
        fill = "rgba(100, 100, 255, 0.06)"
        border = "rgba(100, 100, 255, 0.4)"
        dash = "dash"
        default_label = "LP Range"

    label = rng.label or default_label
    if rng.apr_pct is not None:
        label = f"{label} · {rng.apr_pct:.0f}% APR"

    x0 = rng.start if rng.start and rng.start >= chart_start else chart_start
    x1 = rng.end if rng.end and rng.end <= chart_end else chart_end
    # Current range (end=None) started after last kline → clamp x0 so a thin
    # marker still renders at the chart's right edge instead of being dropped.
    if is_current and x0 >= x1:
        x0 = chart_end - (chart_end - chart_start) * 0.01
    if x0 >= x1:
        return

    fig.add_shape(
        type="rect",
        x0=x0,
        x1=x1,
        y0=rng.lower,
        y1=rng.upper,
        fillcolor=fill,
        line=dict(color=border, width=1, dash=dash),
        xref="x",
        yref="y",
        layer="below",
    )
    fig.add_annotation(
        x=x0,
        y=rng.upper,
        text=label,
        showarrow=False,
        font=dict(size=9, color=border),
        xanchor="left",
        yanchor="bottom",
    )

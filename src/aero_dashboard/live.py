"""Glue: pull live LP positions via aero_lp and shape them for the dashboard.

This is what fuses the two halves — the toolkit reads the chain, the dashboard
renders the result, same DataFrame contract as the offline snapshots. Needs an RPC
(and a token_id/gauge); the default demo runs offline on bundled samples instead.
"""
from datetime import datetime, timezone

import pandas as pd

from aero_lp import GaugeMonitor


def live_positions_frame(rpc_url: str, positions: list[dict]) -> pd.DataFrame:
    """positions: [{"token_id": int, "gauge": "0x..", "deposited_usd": float}, ...]
    Returns a snapshot-shaped DataFrame the dashboard components render directly."""
    gm = GaugeMonitor(rpc_url=rpc_url)
    now = datetime.now(timezone.utc)
    rows = []
    for p in positions:
        pnl = gm.get_position_pnl(p["token_id"], p["gauge"])
        rows.append({
            "ts": now,
            "token_id": p["token_id"],
            "equity_usd": pnl.position_value_usd + pnl.aero_earned_usd,
            "deposited_value_usd": p.get("deposited_usd", pnl.position_value_usd),
            "il_pct": pnl.il_pct,
            "in_range": pnl.in_range,
            "aero_per_day": pnl.aero_per_day,
        })
    return pd.DataFrame(rows)

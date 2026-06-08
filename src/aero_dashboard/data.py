"""Data loaders — read state, snapshots, events from strategy log dirs.

Reads the append-only JSONL that bots (and backtests) emit via the shared
observability schema (see the `quant-desk-common` package). No network, no
exchange client — point it at a directory of `snapshots.jsonl` / `*.jsonl` /
`current_state.json` and it returns DataFrames.
"""

import json
import logging
from collections import deque
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

# Caps to avoid OOM on large logs.
_MAX_SNAPSHOT_LINES = 5000
_MAX_EVENT_LINES = 5000


def load_state(log_dir: str) -> dict:
    """Load current_state.json from a strategy log dir."""
    p = Path(log_dir) / "current_state.json"
    if not p.exists():
        return {}
    try:
        text = p.read_text().strip()
        return json.loads(text) if text else {}
    except (json.JSONDecodeError, OSError) as e:
        logger.warning("Failed to read state %s: %s", p, e)
        return {}


def _read_jsonl_tail(path: Path, max_lines: int) -> list[dict]:
    """Read the last `max_lines` parseable rows from a JSONL file."""
    if not path.exists():
        return []
    rows: deque = deque(maxlen=max_lines)
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    return list(rows)


def load_snapshots(log_dir: str) -> pd.DataFrame:
    """Load snapshots.jsonl → DataFrame (last N snapshots), ts-sorted."""
    for p in (Path(log_dir) / "paper" / "snapshots.jsonl", Path(log_dir) / "snapshots.jsonl"):
        rows = _read_jsonl_tail(p, _MAX_SNAPSHOT_LINES)
        if rows:
            df = pd.DataFrame(rows)
            if "ts" in df.columns:
                df["ts"] = pd.to_datetime(df["ts"], utc=True, format="ISO8601", errors="coerce")
                df = df.dropna(subset=["ts"]).sort_values("ts").reset_index(drop=True)
            return df
    return pd.DataFrame()


def load_events(log_dir: str, event_type: str | None = None) -> pd.DataFrame:
    """Load JSONL events (excluding snapshots.jsonl), optionally filtered by event."""
    rows: list[dict] = []
    for f in sorted(Path(log_dir).glob("*.jsonl"), reverse=True):
        if f.name == "snapshots.jsonl":
            continue
        for line in f.read_text().splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if event_type and obj.get("event") != event_type:
                continue
            rows.append(obj)
        if len(rows) >= _MAX_EVENT_LINES:
            break
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    ts_col = "timestamp" if "timestamp" in df.columns else "ts" if "ts" in df.columns else None
    if ts_col:
        df[ts_col] = pd.to_datetime(df[ts_col], utc=True, format="ISO8601", errors="coerce")
        df = df.dropna(subset=[ts_col]).sort_values(ts_col).reset_index(drop=True)
    return df

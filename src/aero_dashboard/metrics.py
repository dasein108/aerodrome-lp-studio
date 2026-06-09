"""
Session Analyzer for LP Strategy Observability
───────────────────────────────────────────────

Reads snapshots.jsonl, events.jsonl, and positions.json to compute:
- Session summary (return, drawdown, Sharpe, range utilization)
- Equity curve (time series from snapshots)
- Rebalance efficiency (IL saved vs gas spent per rebalance)

Works with backtest output, paper, and live data — anything that writes the
same snapshot schema the dashboard renders.

Usage:
    analyzer = SessionAnalyzer.load(Path("examples/sample-snapshots/sharpe-optimal-hedge"))
    summary = analyzer.summary()
    curve = analyzer.equity_curve()
    efficiency = analyzer.rebalance_efficiency()
"""

import json
import math
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional


@dataclass
class SessionSummary:
    """Complete session analysis."""

    session_id: str
    strategy: str
    pair: str
    mode: str
    duration_hours: float
    initial_capital_usd: float
    final_equity_usd: float
    return_pct: float
    annualized_return_pct: float
    sharpe_estimate: float
    # Positions
    total_positions: int
    closed_positions: int
    active_positions: int
    avg_hold_hours: float
    avg_pnl_per_position: float
    # Rebalances
    rebalance_count: int
    total_gas_usd: float
    avg_gas_per_rebalance: float
    avg_aero_earned_between_rebalances: float
    # Emissions
    total_aero: float
    total_aero_usd: float
    avg_daily_aero: float
    capture_efficiency: float
    # Risk
    max_drawdown_usd: float
    max_drawdown_pct: float
    rolling_drawdown_pct: float
    kill_switch_state: str
    time_in_range_pct: float
    longest_out_of_range_min: float
    # Market
    price_start: float
    price_end: float
    price_high: float
    price_low: float

    def to_dict(self) -> dict:
        return {
            "session_id": self.session_id,
            "strategy": self.strategy,
            "pair": self.pair,
            "mode": self.mode,
            "duration_hours": round(self.duration_hours, 1),
            "initial_capital_usd": round(self.initial_capital_usd, 2),
            "final_equity_usd": round(self.final_equity_usd, 2),
            "return_pct": round(self.return_pct, 2),
            "annualized_return_pct": round(self.annualized_return_pct, 1),
            "sharpe_estimate": round(self.sharpe_estimate, 2),
            "positions": {
                "total": self.total_positions,
                "closed": self.closed_positions,
                "active": self.active_positions,
                "avg_hold_hours": round(self.avg_hold_hours, 1),
                "avg_pnl_per_position": round(self.avg_pnl_per_position, 2),
            },
            "rebalances": {
                "count": self.rebalance_count,
                "total_gas_usd": round(self.total_gas_usd, 2),
                "avg_gas_per_rebalance": round(self.avg_gas_per_rebalance, 4),
                "avg_aero_earned_between_rebalances": round(self.avg_aero_earned_between_rebalances, 4),
            },
            "emissions": {
                "total_aero": round(self.total_aero, 4),
                "total_aero_usd": round(self.total_aero_usd, 2),
                "avg_daily_aero": round(self.avg_daily_aero, 2),
                "capture_efficiency": round(self.capture_efficiency, 4),
            },
            "risk": {
                "max_drawdown_usd": round(self.max_drawdown_usd, 2),
                "max_drawdown_pct": round(self.max_drawdown_pct, 2),
                "rolling_drawdown_pct": round(self.rolling_drawdown_pct, 6),
                "kill_switch_state": self.kill_switch_state,
                "time_in_range_pct": round(self.time_in_range_pct, 1),
                "longest_out_of_range_min": round(self.longest_out_of_range_min, 1),
            },
            "market": {
                "price_start": round(self.price_start, 6),
                "price_end": round(self.price_end, 6),
                "price_high": round(self.price_high, 6),
                "price_low": round(self.price_low, 6),
            },
        }


class SessionAnalyzer:
    """Analyzes LP strategy session data from log files.

    Args:
        log_dir: Directory containing snapshots.jsonl, events.jsonl, positions.json.
        strategy: Strategy name (e.g., "sniper").
        pair: Pair name (e.g., "WETH-cbBTC").
    """

    def __init__(
        self,
        log_dir: Path,
        strategy: str = "unknown",
        pair: str = "unknown",
    ):
        self.log_dir = Path(log_dir)
        self.strategy = strategy
        self.pair = pair
        self._snapshots: list[dict] = []
        self._events: list[dict] = []
        self._positions_data: Optional[dict] = None

    @classmethod
    def load(
        cls,
        log_dir: Path,
        strategy: str = "unknown",
        pair: str = "unknown",
    ) -> "SessionAnalyzer":
        """Load all data from a log directory."""
        analyzer = cls(log_dir, strategy, pair)
        analyzer._load_snapshots()
        analyzer._load_events()
        analyzer._load_positions()
        return analyzer

    def _load_snapshots(self):
        path = self.log_dir / "snapshots.jsonl"
        if not path.exists():
            return
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        self._snapshots.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass

    def _load_events(self):
        path = self.log_dir / "events.jsonl"
        if not path.exists():
            return
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        self._events.append(json.loads(line))
                    except json.JSONDecodeError:
                        pass

    def _load_positions(self):
        path = self.log_dir / "positions.json"
        if not path.exists():
            return
        try:
            text = path.read_text().strip()
            if not text:
                return
            self._positions_data = json.loads(text)
        except (json.JSONDecodeError, OSError):
            return

    def equity_curve(self) -> list[dict]:
        """Extract equity time series from snapshots.

        Returns list of {ts, iteration, equity_usd, net_pnl_usd, price}.
        """
        return [
            {
                "ts": s.get("ts", ""),
                "iteration": s.get("iteration", 0),
                "equity_usd": s.get("equity_usd", 0),
                "net_pnl_usd": s.get("net_pnl_usd", 0),
                "price": s.get("price", 0),
                "in_range": s.get("in_range", False),
            }
            for s in self._snapshots
        ]

    def rebalance_efficiency(self) -> list[dict]:
        """Analyze each rebalance event for efficiency.

        For each rebalance: gas cost, position value before/after (from nearest snapshots).
        """
        rebalances = [e for e in self._events if e.get("event") == "rebalance"]
        results = []

        for reb in rebalances:
            data = reb.get("data", {})
            ts = reb.get("timestamp", "")

            # Find nearest snapshots before and after this rebalance
            snap_before = None
            snap_after = None
            for s in self._snapshots:
                if s.get("ts", "") <= ts:
                    snap_before = s
                elif snap_after is None:
                    snap_after = s

            entry = {
                "timestamp": ts,
                "old_token_id": data.get("old_token_id"),
                "new_token_id": data.get("new_token_id"),
                "old_range": data.get("old_range"),
                "new_range": data.get("new_range"),
                "steps": data.get("steps"),
                "gas_used": data.get("total_gas_used", 0),
            }

            if snap_before:
                entry["value_before_usd"] = snap_before.get("position_value_usd", 0)
                entry["il_before_usd"] = snap_before.get("il_usd", 0)
                entry["in_range_before"] = snap_before.get("in_range", False)
            if snap_after:
                entry["value_after_usd"] = snap_after.get("position_value_usd", 0)
                entry["il_after_usd"] = snap_after.get("il_usd", 0)
                entry["in_range_after"] = snap_after.get("in_range", True)

            results.append(entry)

        return results

    def summary(self) -> SessionSummary:
        """Compute full session summary from all data sources."""
        snaps = self._snapshots
        events = self._events
        positions = self._positions_data or {}

        # Duration
        if snaps:
            ts_first = snaps[0].get("ts", "")
            ts_last = snaps[-1].get("ts", "")
            try:
                t0 = datetime.fromisoformat(ts_first)
                t1 = datetime.fromisoformat(ts_last)
                duration_hours = max((t1 - t0).total_seconds() / 3600, 0.001)
            except Exception:
                duration_hours = 0.001
        else:
            duration_hours = 0.001

        # Capital
        initial_capital = snaps[0].get("equity_usd", 0) if snaps else 0
        final_equity = snaps[-1].get("equity_usd", 0) if snaps else 0
        if initial_capital > 0:
            return_pct = ((final_equity - initial_capital) / initial_capital) * 100
            annualized = return_pct * (8760 / duration_hours) if duration_hours > 0 else 0
        else:
            return_pct = 0
            annualized = 0

        # Sharpe from snapshot returns
        sharpe = 0.0
        if len(snaps) > 2:
            equities = [s.get("equity_usd", 0) for s in snaps]
            returns = []
            for i in range(1, len(equities)):
                if equities[i - 1] > 0:
                    returns.append((equities[i] - equities[i - 1]) / equities[i - 1])
            if returns:
                mean_r = sum(returns) / len(returns)
                var_r = sum((r - mean_r) ** 2 for r in returns) / len(returns)
                std_r = math.sqrt(var_r) if var_r > 0 else 0.001
                # Annualize: assume each snapshot is ~5 minutes apart
                snapshots_per_year = 8760 * 12  # ~5 min intervals
                sharpe = (mean_r / std_r) * math.sqrt(snapshots_per_year)

        # Positions
        active_positions = positions.get("active", {})
        closed_positions = positions.get("closed", [])
        total_pos = len(active_positions) + len(closed_positions)

        avg_hold = 0.0
        avg_pnl = 0.0
        total_aero = 0.0
        total_aero_usd = 0.0
        total_gas = 0.0
        total_rebalances = 0

        for p in list(active_positions.values()) + closed_positions:
            total_aero += p.get("accrued_aero", 0)
            total_aero_usd += p.get("accrued_aero_usd", 0)
            total_gas += p.get("total_gas_simulated_usd", 0)
            total_rebalances += p.get("rebalance_count", 0)

        if closed_positions:
            hold_times = []
            pnls = []
            for p in closed_positions:
                hold_h = (p.get("exit_time", 0) - p.get("entry_time", 0)) / 3600
                hold_times.append(hold_h)
                pnls.append(p.get("pnl_usd", 0))
            avg_hold = sum(hold_times) / len(hold_times) if hold_times else 0
            avg_pnl = sum(pnls) / len(pnls) if pnls else 0

        avg_daily_aero = total_aero * (24 / duration_hours) if duration_hours > 0 else 0

        # Emission capture efficiency: actual vs theoretical max
        capture_eff = 0.0
        if snaps:
            total_theoretical = 0.0
            for s in snaps:
                rate = s.get("emission_rate_aero_per_day", 0)
                share = s.get("position_share", 0)
                # Each snapshot represents ~snapshot_interval cycles of poll_interval seconds
                # Approximate: each snapshot covers ~5 minutes
                theoretical_per_snap = rate * share * (5 / 1440)
                total_theoretical += theoretical_per_snap
            if total_theoretical > 0:
                capture_eff = total_aero / total_theoretical

        # Drawdown from equity curve
        max_dd_usd = 0.0
        max_dd_pct = 0.0
        if snaps:
            peak = snaps[0].get("equity_usd", 0)
            for s in snaps:
                eq = s.get("equity_usd", 0)
                if eq > peak:
                    peak = eq
                dd = eq - peak
                if dd < max_dd_usd:
                    max_dd_usd = dd
                    max_dd_pct = (dd / peak * 100) if peak > 0 else 0

        risk_signals = [e.get("data", {}) for e in events if e.get("event") == "risk_control_signals"]
        last_risk = risk_signals[-1] if risk_signals else {}
        rolling_drawdown_pct = float(last_risk.get("rolling_drawdown_pct", 0.0) or 0.0)
        kill_switch_state = str(last_risk.get("kill_switch_state", "none") or "none")

        # Range utilization
        in_range_count = sum(1 for s in snaps if s.get("in_range", False))
        time_in_range = (in_range_count / len(snaps) * 100) if snaps else 0

        # Longest out-of-range streak
        longest_oor = 0
        current_oor = 0
        for s in snaps:
            if not s.get("in_range", True):
                current_oor += 1
                longest_oor = max(longest_oor, current_oor)
            else:
                current_oor = 0
        # Approximate minutes (each snapshot ≈ snapshot_interval × poll_interval seconds)
        longest_oor_min = longest_oor * 5  # rough estimate

        # Prices
        prices = [s.get("price", 0) for s in snaps if s.get("price", 0) > 0]

        # Mode detection
        mode = "paper" if "paper" in str(self.log_dir) else "live"

        # Session ID
        ts_str = snaps[0].get("ts", "")[:19].replace(":", "").replace("-", "").replace("T", "_") if snaps else "unknown"
        session_id = f"{self.strategy}_{self.pair}_{ts_str}"

        return SessionSummary(
            session_id=session_id,
            strategy=self.strategy,
            pair=self.pair,
            mode=mode,
            duration_hours=duration_hours,
            initial_capital_usd=initial_capital,
            final_equity_usd=final_equity,
            return_pct=return_pct,
            annualized_return_pct=annualized,
            sharpe_estimate=sharpe,
            total_positions=total_pos,
            closed_positions=len(closed_positions),
            active_positions=len(active_positions),
            avg_hold_hours=avg_hold,
            avg_pnl_per_position=avg_pnl,
            rebalance_count=total_rebalances,
            total_gas_usd=total_gas,
            avg_gas_per_rebalance=total_gas / total_rebalances if total_rebalances > 0 else 0,
            avg_aero_earned_between_rebalances=total_aero_usd / total_rebalances if total_rebalances > 0 else 0,
            total_aero=total_aero,
            total_aero_usd=total_aero_usd,
            avg_daily_aero=avg_daily_aero,
            capture_efficiency=capture_eff,
            max_drawdown_usd=max_dd_usd,
            max_drawdown_pct=max_dd_pct,
            rolling_drawdown_pct=rolling_drawdown_pct,
            kill_switch_state=kill_switch_state,
            time_in_range_pct=time_in_range,
            longest_out_of_range_min=longest_oor_min,
            price_start=prices[0] if prices else 0,
            price_end=prices[-1] if prices else 0,
            price_high=max(prices) if prices else 0,
            price_low=min(prices) if prices else 0,
        )

    def save_session(self, output_dir: Optional[Path] = None) -> Path:
        """Generate and save session summary JSON.

        Returns path to the saved file.
        """
        s = self.summary()
        out_dir = output_dir or (self.log_dir / "sessions")
        out_dir.mkdir(parents=True, exist_ok=True)

        filename = f"{s.session_id}.json"
        filepath = out_dir / filename
        with open(filepath, "w") as f:
            json.dump(s.to_dict(), f, indent=2)

        return filepath

    @staticmethod
    def compare(run1_dir: Path, run2_dir: Path) -> dict:
        """Compare two session runs side by side."""
        a1 = SessionAnalyzer.load(run1_dir)
        a2 = SessionAnalyzer.load(run2_dir)
        s1 = a1.summary()
        s2 = a2.summary()

        def _diff(v1, v2):
            if isinstance(v1, (int, float)) and isinstance(v2, (int, float)):
                return round(v2 - v1, 4)
            return None

        return {
            "run1": {"path": str(run1_dir), "summary": s1.to_dict()},
            "run2": {"path": str(run2_dir), "summary": s2.to_dict()},
            "diff": {
                "return_pct": _diff(s1.return_pct, s2.return_pct),
                "annualized_return_pct": _diff(s1.annualized_return_pct, s2.annualized_return_pct),
                "sharpe_estimate": _diff(s1.sharpe_estimate, s2.sharpe_estimate),
                "max_drawdown_pct": _diff(s1.max_drawdown_pct, s2.max_drawdown_pct),
                "time_in_range_pct": _diff(s1.time_in_range_pct, s2.time_in_range_pct),
                "rebalance_count": _diff(s1.rebalance_count, s2.rebalance_count),
                "total_gas_usd": _diff(s1.total_gas_usd, s2.total_gas_usd),
                "total_aero_usd": _diff(s1.total_aero_usd, s2.total_aero_usd),
                "capture_efficiency": _diff(s1.capture_efficiency, s2.capture_efficiency),
            },
        }

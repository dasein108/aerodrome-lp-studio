"""Unified CLI for Aerodrome LP research and operations.

All commands that perform work return a JSON envelope:

    {"success": true, "data": ..., "timestamp": "..."}

Live write operations are dry-run by default. Pass ``--execute`` to submit
transactions. The CLI is intentionally thin: it validates CLI arguments, calls
the existing ``aero_lp`` primitives, and serializes the result.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import shutil
import sys
import textwrap
from dataclasses import asdict, is_dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np

from aero_dashboard import SessionAnalyzer
from aero_dashboard.live import live_positions_frame

from . import (
    AerodromeExecutor,
    GaugeMonitor,
    MintParams,
    PoolDiscovery,
    SLIPSTREAM_V3_CONTRACTS,
    TOKEN_ADDRESSES,
)
from .aerodrome import SwapParams
from .aerodrome.fetcher import AerodromeFetcher
from .backtest import (
    HedgeSolverInputs,
    compute_h_star,
    create_position,
    emission_income_liquidity_share,
    fetch_closes,
    hodl_value,
    pair_price_path,
    simulate_hedged_lp,
    sliding_windows,
    summarize,
    annualized_vol_corr,
)
from .math.portfolio_greeks import compute_lp_portfolio_greeks


class HelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    """Show defaults while preserving multiline examples."""


COMMAND_SPECS: dict[str, dict[str, Any]] = {
    "tokens": {
        "purpose": "List known token symbols and Base token addresses.",
        "reads_chain": False,
        "writes_chain": False,
        "required": [],
        "optional": [],
        "key_outputs": ["tokens"],
        "next_actions": ["pools", "rank-pools", "mint"],
        "example": "aero-lp tokens",
    },
    "pools": {
        "purpose": "Discover Aerodrome Slipstream pools for a token pair.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["token0", "token1"],
        "optional": ["--rpc-url", "--tick-spacing"],
        "units": {"tick_spacing": "integer CL tick spacing; repeat flag to test several"},
        "key_outputs": ["pools[].pool", "pools[].tick_spacing", "pools[].token0", "pools[].token1"],
        "common_failures": ["missing RPC", "bad token symbol/address", "no deployed pool"],
        "next_actions": ["rank-pools", "pool-state"],
        "example": "aero-lp pools WETH cbBTC --tick-spacing 50",
    },
    "pool-state": {
        "purpose": "Read current pool tick, sqrt price, liquidity, and derived pool state.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["pool"],
        "optional": ["--rpc-url"],
        "key_outputs": ["tick", "sqrt_price_x96", "liquidity", "price"],
        "next_actions": ["suggest-range", "mint", "rebalance"],
        "example": "aero-lp pool-state 0xPOOL",
    },
    "rank-pools": {
        "purpose": "Rank pair pools by live gauge/emission efficiency.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["token0", "token1"],
        "optional": ["--rpc-url", "--tick-spacing"],
        "key_outputs": ["ranks[].pool", "ranks[].gauge", "ranks[].aero_per_day", "ranks[].score"],
        "decision_rule": "Prefer pools with live gauge, sufficient TVL, and positive emissions; never rank on emissions alone.",
        "next_actions": ["pool-state", "suggest-range"],
        "example": "aero-lp rank-pools WETH cbBTC --tick-spacing 50",
    },
    "suggest-range": {
        "purpose": "Return centered tick bounds around the current pool tick for a target width.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["pool"],
        "optional": ["--rpc-url", "--width-bps"],
        "units": {"width_bps": "basis points around current price; 500 = about 5% total width"},
        "key_outputs": ["tick_lower", "tick_upper", "price_lower", "price_upper", "current_tick"],
        "decision_rule": "Use as a candidate range, then validate with backtest/walk-forward before capital allocation.",
        "next_actions": ["backtest neutral", "backtest directional", "mint", "rebalance"],
        "example": "aero-lp suggest-range 0xPOOL --width-bps 500",
    },
    "position-pnl": {
        "purpose": "Read a live LP NFT's value, in-range state, emissions, and IL/PnL diagnostics.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["token_id", "--gauge"],
        "optional": ["--rpc-url", "--entry-tick"],
        "key_outputs": ["in_range", "position_value_usd", "il_pct", "aero_per_day", "aero_per_day_usd"],
        "next_actions": ["should-rebalance", "live-apr", "claim", "rebalance", "close"],
        "example": "aero-lp position-pnl 123 --gauge 0xGAUGE",
    },
    "should-rebalance": {
        "purpose": "Compute a cost-benefit rebalance recommendation for a live LP NFT.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["token_id", "--gauge"],
        "optional": ["--rpc-url"],
        "key_outputs": ["recommendation", "reason", "hours_to_breakeven"],
        "decision_rule": "Treat recommendation as a gate; still require range design and dry-run before live rebalance.",
        "next_actions": ["suggest-range", "rebalance"],
        "example": "aero-lp should-rebalance 123 --gauge 0xGAUGE",
    },
    "live-apr": {
        "purpose": "Read live fee/emission APR inputs for an LP NFT and optionally range-sweep inputs.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["token_id", "--gauge"],
        "optional": ["--rpc-url", "--range-width-ticks"],
        "key_outputs": ["apr", "emissions", "fees", "gauge_inputs"],
        "next_actions": ["position-pnl", "should-rebalance"],
        "example": "aero-lp live-apr 123 --gauge 0xGAUGE --range-width-ticks 10",
    },
    "session-summary": {
        "purpose": "Score a snapshot folder with dashboard metrics.",
        "reads_chain": False,
        "writes_chain": False,
        "required": ["path"],
        "optional": ["--strategy", "--pair"],
        "key_outputs": ["return", "sharpe", "max_drawdown", "time_in_range", "rebalance_efficiency"],
        "next_actions": ["compare", "walk-forward"],
        "example": "aero-lp session-summary /tmp/aero-neutral --strategy neutral --pair WETH-cbBTC",
    },
    "dashboard-frame": {
        "purpose": "Build dashboard-ready rows for one or more live positions.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["position"],
        "optional": ["--rpc-url"],
        "input_format": "position is token_id:gauge, repeatable",
        "key_outputs": ["rows[]"],
        "example": "aero-lp dashboard-frame 123:0xGAUGE 456:0xGAUGE2",
    },
    "greeks": {
        "purpose": "Compute portfolio-level LP Greeks for a wallet's Aerodrome positions.",
        "reads_chain": True,
        "writes_chain": False,
        "required": ["wallet"],
        "optional": ["--rpc-url", "--gauge", "--price"],
        "input_format": "--price is SYMBOL=USD_PRICE and may be repeated",
        "key_outputs": ["delta", "gamma", "vega", "positions"],
        "example": "aero-lp greeks 0xWALLET --price WETH=3000 --price cbBTC=100000",
    },
    "mint": {
        "purpose": "Mint a concentrated-liquidity LP NFT. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["--token0", "--token1", "--tick-spacing", "--tick-lower", "--tick-upper", "--amount0", "--amount1"],
        "optional": ["--amount0-min", "--amount1-min", "--rpc-url", "--slippage-bps", "--execute"],
        "units": {"amount0": "raw base units", "amount1": "raw base units"},
        "safety": "Always run without --execute first and compare token addresses, ticks, and raw amounts.",
        "key_outputs": ["mode", "result.tx", "result.token_id", "result.calldata"],
        "next_actions": ["stake", "position-pnl"],
        "example": "aero-lp mint --token0 WETH --token1 cbBTC --tick-spacing 50 --tick-lower -100 --tick-upper 100 --amount0 100000000000000000 --amount1 10000",
    },
    "stake": {
        "purpose": "Stake an LP NFT into a gauge. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_id", "--gauge"],
        "optional": ["--rpc-url", "--execute"],
        "safety": "Verify NFT ownership and gauge/pool match before --execute.",
        "key_outputs": ["mode", "result"],
        "next_actions": ["position-pnl", "live-apr"],
        "example": "aero-lp stake 123 --gauge 0xGAUGE",
    },
    "unstake": {
        "purpose": "Unstake an LP NFT from a gauge. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_id", "--gauge"],
        "optional": ["--rpc-url", "--execute"],
        "key_outputs": ["mode", "result"],
        "next_actions": ["claim", "close"],
        "example": "aero-lp unstake 123 --gauge 0xGAUGE",
    },
    "claim": {
        "purpose": "Claim gauge rewards for an LP NFT. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_id", "--gauge"],
        "optional": ["--rpc-url", "--execute"],
        "key_outputs": ["mode", "result"],
        "example": "aero-lp claim 123 --gauge 0xGAUGE",
    },
    "close": {
        "purpose": "Remove liquidity and collect tokens from an LP NFT. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_id"],
        "optional": ["--rpc-url", "--execute"],
        "safety": "If staked, unstake first or use emergency-exit with gauge.",
        "key_outputs": ["mode", "result"],
        "example": "aero-lp close 123",
    },
    "rebalance": {
        "purpose": "Close/redeploy an LP NFT into new tick bounds. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_id", "--tick-lower", "--tick-upper"],
        "optional": ["--gauge", "--min-swap-usd", "--max-deploy-usd", "--rpc-url", "--execute"],
        "safety": "A live rebalance can create a new token_id; update state immediately.",
        "key_outputs": ["mode", "result.old_token_id", "result.new_token_id", "result.tx"],
        "next_actions": ["position-pnl", "stake"],
        "example": "aero-lp rebalance 123 --tick-lower -100 --tick-upper 100 --gauge 0xGAUGE",
    },
    "emergency-exit": {
        "purpose": "Unstake if needed and close an LP NFT. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_id"],
        "optional": ["--gauge", "--rpc-url", "--execute"],
        "safety": "Use for urgent exit or uncertain staked state; review dry-run carefully.",
        "key_outputs": ["mode", "result"],
        "example": "aero-lp emergency-exit 123 --gauge 0xGAUGE",
    },
    "wrap": {
        "purpose": "Wrap ETH to WETH or auto-wrap while reserving ETH for gas. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": [],
        "optional": ["--amount-wei", "--reserve-wei", "--rpc-url", "--execute"],
        "units": {"amount_wei": "wei", "reserve_wei": "wei kept unwrapped for gas"},
        "key_outputs": ["mode", "result"],
        "example": "aero-lp wrap --amount-wei 100000000000000000",
    },
    "swap": {
        "purpose": "Swap exact input through Aerodrome. Dry-run by default.",
        "reads_chain": True,
        "writes_chain": True,
        "required": ["token_in", "token_out", "amount_in", "--tick-spacing"],
        "optional": ["--amount-out-min", "--rpc-url", "--slippage-bps", "--execute"],
        "units": {"amount_in": "raw base units", "amount_out_min": "raw base units"},
        "safety": "Never leave amount-out-min at 0 for live execution unless user explicitly accepts that risk.",
        "key_outputs": ["mode", "result"],
        "example": "aero-lp swap WETH cbBTC 100000000000000000 --tick-spacing 50 --amount-out-min 1",
    },
    "backtest neutral": {
        "purpose": "Simulate centered LP range with re-centering when out of range.",
        "reads_chain": False,
        "writes_chain": False,
        "required": [],
        "optional": ["--token0", "--token1", "--hours", "--capital", "--range-width-ticks", "--out-dir"],
        "key_outputs": ["return_pct", "sharpe_estimate", "max_drawdown_pct", "time_in_range_pct", "rebalances", "emissions_usd", "gas_usd", "price_source"],
        "decision_rule": "Use as baseline; synthetic price_source is only a mechanics check.",
        "example": "aero-lp backtest neutral --token0 WETH --token1 cbBTC --hours 240 --capital 10000",
    },
    "backtest directional": {
        "purpose": "Simulate a signal-biased LP range with take-profit/stop-loss exits.",
        "reads_chain": False,
        "writes_chain": False,
        "required": [],
        "optional": ["--offset-pct", "--sma-window", "--take-profit-pct", "--stop-loss-pct"],
        "key_outputs": ["return_pct", "sharpe_estimate", "max_drawdown_pct", "time_in_range_pct", "exits", "rebalances", "price_source"],
        "decision_rule": "Only prefer over neutral when improvement survives walk-forward or repeated windows.",
        "example": "aero-lp backtest directional --token0 WETH --token1 cbBTC --offset-pct 0.25",
    },
    "backtest hedge": {
        "purpose": "Estimate hedge ratio and compare unhedged, optimal, and full-hedge scenarios.",
        "reads_chain": False,
        "writes_chain": False,
        "required": [],
        "optional": ["--symbol-a", "--symbol-b", "--hours", "--capital", "--funding-apr", "--reward-apr"],
        "key_outputs": ["h_star", "rho", "sigma_a", "sigma_b", "scenarios[]", "solver", "price_source"],
        "decision_rule": "Treat h_star as sizing input, not an execution instruction; funding and venue risk remain external.",
        "example": "aero-lp backtest hedge --symbol-a ETHUSDT --symbol-b BTCUSDT --capital 30000",
    },
    "compare": {
        "purpose": "Run neutral and directional backtests with the same assumptions.",
        "reads_chain": False,
        "writes_chain": False,
        "required": [],
        "optional": ["same options as neutral/directional"],
        "key_outputs": ["neutral", "directional"],
        "example": "aero-lp compare --token0 WETH --token1 cbBTC --hours 240",
    },
    "walk-forward": {
        "purpose": "Slice a long path into windows to estimate robustness of neutral LP assumptions.",
        "reads_chain": False,
        "writes_chain": False,
        "required": [],
        "optional": ["--hours", "--window", "--stride", "--capital", "--range-width-ticks"],
        "key_outputs": ["windows", "return_pct_summary", "price_source"],
        "decision_rule": "Use distribution of windows for capital allocation; avoid decisions from one lucky path.",
        "example": "aero-lp walk-forward --token0 WETH --token1 cbBTC --hours 1000 --window 168 --stride 24",
    },
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_default(obj: Any) -> Any:
    if is_dataclass(obj):
        return asdict(obj)
    if hasattr(obj, "to_dict"):
        return obj.to_dict()
    if isinstance(obj, Path):
        return str(obj)
    if isinstance(obj, tuple):
        return list(obj)
    if isinstance(obj, np.generic):
        return obj.item()
    raise TypeError(f"object of type {type(obj).__name__} is not JSON serializable")


def envelope(data: Any, success: bool = True) -> dict[str, Any]:
    return {"success": success, "data": data, "timestamp": _now()}


def emit(data: Any, success: bool = True) -> None:
    print(json.dumps(envelope(data, success=success), default=_json_default, sort_keys=True))


def token_arg(token: str) -> str:
    return TOKEN_ADDRESSES.get(token.upper(), token)


def parse_tick_spacings(values: list[int] | None) -> list[int] | None:
    return values if values else None


def executor_from_args(args: argparse.Namespace) -> AerodromeExecutor:
    return AerodromeExecutor(
        rpc_url=getattr(args, "rpc_url", None),
        private_key=getattr(args, "private_key", None),
        dry_run=not getattr(args, "execute", False),
        slippage_bps=getattr(args, "slippage_bps", 50),
        nfpm_address=getattr(args, "nfpm", SLIPSTREAM_V3_CONTRACTS["nfpm"]),
        cl_factory_address=getattr(args, "cl_factory", SLIPSTREAM_V3_CONTRACTS["cl_factory"]),
        swap_router_address=getattr(args, "swap_router", SLIPSTREAM_V3_CONTRACTS["swap_router"]),
        quoter_address=getattr(args, "quoter", SLIPSTREAM_V3_CONTRACTS["quoter_v2"]),
    )


def synthetic_path(p0: float, n: int, vol: float = 0.012, seed: int = 42) -> list[float]:
    rng = np.random.default_rng(seed)
    shocks = rng.normal(-0.5 * vol**2, vol, size=n)
    return list(p0 * np.exp(np.cumsum(shocks)))


def load_pair_prices(
    token0: str,
    token1: str,
    interval: str,
    hours: int,
    fallback_price: float,
) -> tuple[list[float], str]:
    try:
        return [float(p) for p in pair_price_path(token0, token1, interval, hours)], "bybit"
    except Exception as exc:  # noqa: BLE001 - deterministic fallback for offline research
        return synthetic_path(fallback_price, hours), f"synthetic:{type(exc).__name__}"


def equity_stats(equity: list[float]) -> dict[str, float]:
    eq = np.asarray(equity, dtype=float)
    if len(eq) < 2:
        return {"return_pct": 0.0, "max_drawdown_pct": 0.0, "sharpe_estimate": 0.0}
    returns = np.diff(eq) / eq[:-1]
    peak = np.maximum.accumulate(eq)
    dd = (eq - peak) / peak
    sharpe = float(returns.mean() / returns.std() * math.sqrt(8760)) if returns.std() > 0 else 0.0
    return {
        "return_pct": float((eq[-1] / eq[0] - 1.0) * 100),
        "max_drawdown_pct": float(abs(dd.min()) * 100),
        "sharpe_estimate": sharpe,
    }


def run_neutral_backtest(args: argparse.Namespace) -> dict[str, Any]:
    prices, source = load_pair_prices(
        args.token0, args.token1, args.interval, args.hours, args.synthetic_entry
    )
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    pos = create_position(
        price=prices[0],
        capital_usd=args.capital,
        range_width_ticks=args.range_width_ticks,
        tick_spacing=args.tick_spacing,
        ts=t0.timestamp(),
    )
    equity: list[float] = []
    snapshots: list[dict[str, Any]] = []
    emissions = 0.0
    gas = 0.0
    rebalances = 0
    in_range_count = 0

    for i, price in enumerate(prices):
        ts = t0 + timedelta(hours=i)
        if not pos.in_range(price):
            pos = create_position(
                price=price,
                capital_usd=pos.value_at(price),
                range_width_ticks=args.range_width_ticks,
                tick_spacing=args.tick_spacing,
                ts=ts.timestamp(),
            )
            rebalances += 1
            gas += args.gas_per_rebalance
        lp_value = pos.value_at(price)
        in_range = pos.in_range(price)
        in_range_count += int(in_range)
        if in_range:
            emissions += emission_income_liquidity_share(
                lp_value,
                args.range_width_ticks,
                args.gauge_aero_per_day,
                args.aero_price,
                args.pool_tvl,
            )
        net = lp_value + emissions - gas
        equity.append(net)
        snapshots.append(
            {
                "ts": ts.isoformat(),
                "iteration": i,
                "price": round(float(price), 8),
                "equity_usd": round(net, 2),
                "net_pnl_usd": round(net - args.capital, 2),
                "deposited_value_usd": args.capital,
                "position_value_usd": round(lp_value, 2),
                "il_usd": round(lp_value - hodl_value(args.capital, prices[0], price), 2),
                "emissions_usd": round(emissions, 2),
                "in_range": in_range,
            }
        )
    if args.out_dir:
        write_snapshots(Path(args.out_dir), snapshots)
    stats = equity_stats(equity)
    return {
        "strategy": "neutral",
        "pair": f"{args.token0}/{args.token1}",
        "price_source": source,
        "hours": len(prices),
        "capital_usd": args.capital,
        "tick_spacing": args.tick_spacing,
        "range_width_ticks": args.range_width_ticks,
        "return_pct": round(stats["return_pct"], 4),
        "sharpe_estimate": round(stats["sharpe_estimate"], 4),
        "max_drawdown_pct": round(stats["max_drawdown_pct"], 4),
        "time_in_range_pct": round(in_range_count / len(prices) * 100, 4),
        "rebalances": rebalances,
        "emissions_usd": round(emissions, 4),
        "gas_usd": round(gas, 4),
        "price_start": float(prices[0]),
        "price_end": float(prices[-1]),
        "out_dir": args.out_dir,
    }


def directional_signal(prices: list[float], i: int, window: int) -> str:
    if i < window:
        return "neutral"
    sma = sum(prices[i - window : i]) / window
    if prices[i] > sma * 1.002:
        return "bull"
    if prices[i] < sma * 0.998:
        return "bear"
    return "neutral"


def run_directional_backtest(args: argparse.Namespace) -> dict[str, Any]:
    prices, source = load_pair_prices(
        args.token0, args.token1, args.interval, args.hours, args.synthetic_entry
    )
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)

    def open_pos(price: float, capital: float, direction: str, ts: float):
        return create_position(
            price=price,
            capital_usd=capital,
            range_width_ticks=args.range_width_ticks,
            tick_spacing=args.tick_spacing,
            ts=ts,
            direction=direction,
            offset_pct=args.offset_pct if direction != "neutral" else 0.0,
        )

    pos = open_pos(prices[0], args.capital, "neutral", t0.timestamp())
    entry_value = args.capital
    cash = 0.0
    emissions = 0.0
    gas = 0.0
    rebalances = 0
    exits = 0
    in_range_count = 0
    equity: list[float] = []
    snapshots: list[dict[str, Any]] = []

    for i, price in enumerate(prices):
        ts = t0 + timedelta(hours=i)
        sig = directional_signal(prices, i, args.sma_window)
        if pos is not None:
            lp_value = pos.value_at(price)
            pnl_pct = (lp_value - entry_value) / entry_value
            if pnl_pct >= args.take_profit_pct or pnl_pct <= -args.stop_loss_pct:
                cash = lp_value
                pos = None
                gas += args.gas_per_action
                exits += 1
            elif not pos.in_range(price):
                pos = open_pos(price, lp_value, sig, ts.timestamp())
                entry_value = lp_value
                gas += args.gas_per_action
                rebalances += 1
        else:
            if sig != "neutral":
                pos = open_pos(price, cash, sig, ts.timestamp())
                entry_value = cash
                cash = 0.0
                gas += args.gas_per_action
        in_range = bool(pos and pos.in_range(price))
        in_range_count += int(in_range)
        if in_range and pos is not None:
            emissions += emission_income_liquidity_share(
                pos.value_at(price),
                args.range_width_ticks,
                args.gauge_aero_per_day,
                args.aero_price,
                args.pool_tvl,
            )
        lp_value = pos.value_at(price) if pos is not None else cash
        net = lp_value + emissions - gas
        equity.append(net)
        snapshots.append(
            {
                "ts": ts.isoformat(),
                "iteration": i,
                "price": round(float(price), 8),
                "equity_usd": round(net, 2),
                "net_pnl_usd": round(net - args.capital, 2),
                "deposited_value_usd": args.capital,
                "position_value_usd": round(lp_value, 2),
                "il_usd": round(lp_value - hodl_value(args.capital, prices[0], price), 2),
                "emissions_usd": round(emissions, 2),
                "in_range": in_range,
                "in_position": pos is not None,
                "signal": sig,
            }
        )
    if args.out_dir:
        write_snapshots(Path(args.out_dir), snapshots)
    stats = equity_stats(equity)
    return {
        "strategy": "directional",
        "pair": f"{args.token0}/{args.token1}",
        "price_source": source,
        "hours": len(prices),
        "capital_usd": args.capital,
        "tick_spacing": args.tick_spacing,
        "range_width_ticks": args.range_width_ticks,
        "offset_pct": args.offset_pct,
        "take_profit_pct": args.take_profit_pct,
        "stop_loss_pct": args.stop_loss_pct,
        "return_pct": round(stats["return_pct"], 4),
        "sharpe_estimate": round(stats["sharpe_estimate"], 4),
        "max_drawdown_pct": round(stats["max_drawdown_pct"], 4),
        "time_in_range_pct": round(in_range_count / len(prices) * 100, 4),
        "rebalances": rebalances,
        "exits": exits,
        "emissions_usd": round(emissions, 4),
        "gas_usd": round(gas, 4),
        "out_dir": args.out_dir,
    }


def run_hedge_backtest(args: argparse.Namespace) -> dict[str, Any]:
    try:
        pa = [float(x) for x in fetch_closes(args.symbol_a, args.interval, args.hours)]
        pb = [float(x) for x in fetch_closes(args.symbol_b, args.interval, args.hours)]
        source = "bybit"
    except Exception as exc:  # noqa: BLE001
        rng = np.random.default_rng(args.seed)
        cov = [[0.0055**2, 0.8 * 0.0055 * 0.0045], [0.8 * 0.0055 * 0.0045, 0.0045**2]]
        shocks = rng.multivariate_normal([0.0, 0.0], cov, args.hours)
        pa = list(3000.0 * np.exp(np.cumsum(shocks[:, 0])))
        pb = list(99000.0 * np.exp(np.cumsum(shocks[:, 1])))
        source = f"synthetic:{type(exc).__name__}"
    n = min(len(pa), len(pb))
    pa, pb = pa[:n], pb[:n]
    sa, sb, rho = annualized_vol_corr(pa, pb)
    solver = compute_h_star(
        HedgeSolverInputs(
            sigma_a=sa,
            sigma_b=sb,
            rho=rho,
            horizon_years=n / 8760.0,
            V0=args.capital,
            R=args.reward_apr * args.capital,
            C=args.capital,
            r_f=0.0,
            c_a=args.funding_apr,
            c_b=args.funding_apr,
        )
    )
    scenarios = []
    for label, h in [("unhedged", 0.0), ("sharpe_optimal", solver.h_star_clamped), ("full", 1.0)]:
        eq = simulate_hedged_lp(
            pa,
            pb,
            V0=args.capital,
            h=h,
            funding_apr=args.funding_apr,
            reward_apr=args.reward_apr,
            hedge_mode=args.hedge_mode,
        )
        s = equity_stats(eq)
        scenarios.append(
            {
                "label": label,
                "hedge_ratio": round(float(h), 6),
                "return_pct": round(s["return_pct"], 4),
                "max_drawdown_pct": round(s["max_drawdown_pct"], 4),
                "sharpe_estimate": round(s["sharpe_estimate"], 4),
            }
        )
    return {
        "strategy": "hedge",
        "price_source": source,
        "hours": n,
        "capital_usd": args.capital,
        "symbol_a": args.symbol_a,
        "symbol_b": args.symbol_b,
        "sigma_a": round(sa, 6),
        "sigma_b": round(sb, 6),
        "rho": round(rho, 6),
        "h_star": round(solver.h_star_clamped, 6),
        "solver": asdict(solver),
        "scenarios": scenarios,
    }


def write_snapshots(out_dir: Path, snapshots: list[dict[str, Any]]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "snapshots.jsonl").open("w") as fh:
        for row in snapshots:
            fh.write(json.dumps(row, sort_keys=True) + "\n")


def cmd_tokens(args: argparse.Namespace) -> None:
    emit({"tokens": TOKEN_ADDRESSES})


def cmd_pools(args: argparse.Namespace) -> None:
    disc = PoolDiscovery(args.rpc_url)
    pools = disc.find_pools(args.token0, args.token1, parse_tick_spacings(args.tick_spacing))
    emit({"pools": pools})


def cmd_pool_state(args: argparse.Namespace) -> None:
    emit(PoolDiscovery(args.rpc_url).get_pool_state(args.pool))


def cmd_rank_pools(args: argparse.Namespace) -> None:
    gm = GaugeMonitor(args.rpc_url)
    ranks = gm.rank_pools_by_emission(
        token_arg(args.token0), token_arg(args.token1), parse_tick_spacings(args.tick_spacing)
    )
    emit({"ranks": ranks})


def cmd_suggest_range(args: argparse.Namespace) -> None:
    emit(PoolDiscovery(args.rpc_url).suggest_range(args.pool, width_bps=args.width_bps))


def cmd_position_pnl(args: argparse.Namespace) -> None:
    emit(GaugeMonitor(args.rpc_url).get_position_pnl(args.token_id, args.gauge, args.entry_tick))


def cmd_should_rebalance(args: argparse.Namespace) -> None:
    emit(GaugeMonitor(args.rpc_url).should_rebalance(args.token_id, args.gauge))


def cmd_live_apr(args: argparse.Namespace) -> None:
    from .backtest import live_position_apr, live_gauge_inputs

    gm = GaugeMonitor(args.rpc_url)
    data = live_position_apr(gm, args.token_id, args.gauge)
    if args.range_width_ticks:
        data["gauge_inputs"] = live_gauge_inputs(gm, args.token_id, args.gauge, args.range_width_ticks)
    emit(data)


def cmd_session_summary(args: argparse.Namespace) -> None:
    emit(SessionAnalyzer.load(args.path, strategy=args.strategy, pair=args.pair).summary())


def cmd_dashboard_frame(args: argparse.Namespace) -> None:
    refs = [{"token_id": tid, "gauge": gauge} for tid, gauge in args.position]
    df = live_positions_frame(args.rpc_url, refs)
    emit({"rows": df.to_dict(orient="records")})


def cmd_greeks(args: argparse.Namespace) -> None:
    fetcher = AerodromeFetcher(args.rpc_url)
    positions = fetcher.get_all_positions(args.wallet, args.gauge or None)
    prices = {}
    if args.price:
        for item in args.price:
            sym, value = item.split("=", 1)
            prices[sym] = float(value)
    emit(compute_lp_portfolio_greeks(positions, prices))


def cmd_mint(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    result = ex.mint_position(
        MintParams(
            token0=token_arg(args.token0),
            token1=token_arg(args.token1),
            tick_spacing=args.tick_spacing,
            tick_lower=args.tick_lower,
            tick_upper=args.tick_upper,
            amount0_desired=args.amount0,
            amount1_desired=args.amount1,
            amount0_min=args.amount0_min,
            amount1_min=args.amount1_min,
        )
    )
    emit({"mode": "live" if args.execute else "dry_run", "result": result})


def cmd_stake(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    emit({"mode": "live" if args.execute else "dry_run", "result": ex.stake(args.token_id, args.gauge)})


def cmd_unstake(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    emit({"mode": "live" if args.execute else "dry_run", "result": ex.unstake(args.token_id, args.gauge)})


def cmd_claim(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    emit(
        {"mode": "live" if args.execute else "dry_run", "result": ex.claim_rewards(args.token_id, args.gauge)}
    )


def cmd_close(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    emit({"mode": "live" if args.execute else "dry_run", "result": ex.close_position(args.token_id)})


def cmd_rebalance(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    emit(
        {
            "mode": "live" if args.execute else "dry_run",
            "result": ex.rebalance(
                args.token_id,
                args.tick_lower,
                args.tick_upper,
                gauge_address=args.gauge,
                min_swap_usd=args.min_swap_usd,
                max_deploy_usd=args.max_deploy_usd,
            ),
        }
    )


def cmd_emergency_exit(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    emit(
        {
            "mode": "live" if args.execute else "dry_run",
            "result": ex.emergency_exit(args.token_id, gauge_address=args.gauge),
        }
    )


def cmd_wrap(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    result = ex.auto_wrap_eth(args.reserve_wei) if args.amount_wei is None else ex.wrap_eth(args.amount_wei)
    emit({"mode": "live" if args.execute else "dry_run", "result": result})


def cmd_swap(args: argparse.Namespace) -> None:
    ex = executor_from_args(args)
    result = ex.swap_exact_input(
        SwapParams(
            token_in=token_arg(args.token_in),
            token_out=token_arg(args.token_out),
            amount_in=args.amount_in,
            tick_spacing=args.tick_spacing,
            amount_out_min=args.amount_out_min,
        )
    )
    emit({"mode": "live" if args.execute else "dry_run", "result": result})


def cmd_backtest(args: argparse.Namespace) -> None:
    if args.backtest_kind == "neutral":
        emit(run_neutral_backtest(args))
    elif args.backtest_kind == "directional":
        emit(run_directional_backtest(args))
    elif args.backtest_kind == "hedge":
        emit(run_hedge_backtest(args))
    else:
        raise ValueError(f"unknown backtest kind {args.backtest_kind}")


def cmd_compare(args: argparse.Namespace) -> None:
    neutral = argparse.Namespace(**vars(args), backtest_kind="neutral")
    directional = argparse.Namespace(**vars(args), backtest_kind="directional")
    emit({"neutral": run_neutral_backtest(neutral), "directional": run_directional_backtest(directional)})


def cmd_walk_forward(args: argparse.Namespace) -> None:
    prices, source = load_pair_prices(
        args.token0, args.token1, args.interval, args.hours, args.synthetic_entry
    )
    returns = []
    for window in sliding_windows(prices, window=args.window, stride=args.stride):
        scoped = argparse.Namespace(**vars(args), hours=len(window), out_dir=None)
        # Avoid refetching by computing a lightweight neutral window return.
        pos = create_position(
            price=window[0],
            capital_usd=args.capital,
            range_width_ticks=args.range_width_ticks,
            tick_spacing=args.tick_spacing,
            ts=0,
        )
        equity = []
        gas = 0.0
        emissions = 0.0
        for price in window:
            if not pos.in_range(price):
                pos = create_position(
                    price=price,
                    capital_usd=pos.value_at(price),
                    range_width_ticks=scoped.range_width_ticks,
                    tick_spacing=scoped.tick_spacing,
                    ts=0,
                )
                gas += scoped.gas_per_rebalance
            lp_value = pos.value_at(price)
            if pos.in_range(price):
                emissions += emission_income_liquidity_share(
                    lp_value,
                    scoped.range_width_ticks,
                    scoped.gauge_aero_per_day,
                    scoped.aero_price,
                    scoped.pool_tvl,
                )
            equity.append(lp_value + emissions - gas)
        returns.append((equity[-1] / equity[0] - 1.0) * 100 if len(equity) > 1 else 0.0)
    emit(
        {
            "strategy": "neutral_walk_forward",
            "pair": f"{args.token0}/{args.token1}",
            "price_source": source,
            "window": args.window,
            "stride": args.stride,
            "windows": len(returns),
            "return_pct_summary": summarize(returns),
        }
    )


def classify_error(exc: Exception) -> dict[str, Any]:
    message = str(exc)
    lowered = message.lower()
    if any(term in lowered for term in ["connection", "timeout", "rpc", "endpoint", "network"]):
        return {
            "category": "network_or_rpc",
            "likely_causes": [
                "BASE_RPC_URL is missing or unreachable",
                "RPC provider is rate-limiting or timing out",
                "public market-data endpoint is unavailable",
            ],
            "fix": "Run `aero-lp doctor --rpc-url <url>` and retry with an explicit --rpc-url.",
        }
    if any(term in lowered for term in ["private key", "keystore", "password", "sign"]):
        return {
            "category": "wallet_or_keystore",
            "likely_causes": [
                "KEYSTORE_PASSWORD or KEYSTORE_PATH is missing",
                "keystore cannot decrypt",
                "private key override is malformed",
            ],
            "fix": "Run `python -m aero_lp.aerodrome.cli_keystore info` and `verify`.",
        }
    if any(term in lowered for term in ["insufficient", "balance", "allowance", "fund"]):
        return {
            "category": "balance_or_allowance",
            "likely_causes": [
                "wallet lacks ETH for gas",
                "wallet lacks pair token balance",
                "token allowance is insufficient",
            ],
            "fix": "Check wallet balances, token decimals, and dry-run output before retrying.",
        }
    if any(term in lowered for term in ["revert", "execution reverted", "call_exception"]):
        return {
            "category": "contract_revert",
            "likely_causes": [
                "wrong pool/gauge/NFT combination",
                "tick bounds are invalid for tick spacing",
                "slippage or min amount is too strict",
            ],
            "fix": "Re-run pool-state, verify gauge ownership, and dry-run with the same inputs.",
        }
    if any(term in lowered for term in ["invalid", "argument", "required", "choice"]):
        return {
            "category": "input_validation",
            "likely_causes": [
                "missing required flag",
                "bad token symbol/address",
                "amount is not in raw base units",
            ],
            "fix": "Run `aero-lp schema <command>` or `<command> --help` and rebuild the command.",
        }
    return {
        "category": "unknown",
        "likely_causes": ["unexpected runtime failure"],
        "fix": "Inspect the command, run `aero-lp doctor`, then retry the dry-run.",
    }


def cmd_schema(args: argparse.Namespace) -> None:
    if args.command_name:
        name = " ".join(args.command_name)
        spec = COMMAND_SPECS.get(name)
        if spec is None:
            emit(
                {
                    "error": f"unknown command schema: {name}",
                    "available": sorted(COMMAND_SPECS),
                },
                success=False,
            )
            return
        emit({"command": name, "schema": spec})
        return
    emit({"commands": COMMAND_SPECS})


def cmd_doctor(args: argparse.Namespace) -> None:
    rpc_url = args.rpc_url or os.environ.get("BASE_RPC_URL")
    keystore_path = os.environ.get("KEYSTORE_PATH", "base_wallet.json")
    entrypoint = shutil.which("aero-lp") or (sys.argv[0] if Path(sys.argv[0]).name == "aero-lp" else None)
    checks: list[dict[str, Any]] = [
        {"name": "python", "ok": True, "value": sys.executable},
        {"name": "aero_lp_import", "ok": True, "value": "imported"},
        {"name": "aero_lp_entrypoint", "ok": entrypoint is not None, "value": entrypoint},
        {"name": "known_tokens", "ok": bool(TOKEN_ADDRESSES), "value": sorted(TOKEN_ADDRESSES)},
        {"name": "base_rpc_url", "ok": bool(rpc_url), "value": rpc_url or None},
        {"name": "keystore_path", "ok": Path(keystore_path).exists(), "value": keystore_path},
        {
            "name": "keystore_password",
            "ok": bool(os.environ.get("KEYSTORE_PASSWORD")),
            "value": "set" if os.environ.get("KEYSTORE_PASSWORD") else "missing",
        },
    ]
    if args.check_rpc and rpc_url:
        try:
            PoolDiscovery(rpc_url).get_pool_state(args.pool) if args.pool else PoolDiscovery(rpc_url)
            checks.append({"name": "rpc_probe", "ok": True, "value": "connected"})
        except Exception as exc:  # noqa: BLE001
            checks.append(
                {
                    "name": "rpc_probe",
                    "ok": False,
                    "value": str(exc),
                    "diagnosis": classify_error(exc),
                }
            )
    emit(
        {
            "ok": all(check["ok"] for check in checks if check["name"] != "keystore_password"),
            "checks": checks,
            "notes": [
                "keystore_password is required only for live writes",
                "all write commands are dry-run unless --execute is present",
            ],
        }
    )


def add_common_rpc(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--rpc-url", default=None, help="Base RPC URL; falls back to BASE_RPC_URL/defaults")


def add_write_flags(parser: argparse.ArgumentParser) -> None:
    add_common_rpc(parser)
    parser.add_argument("--execute", action="store_true", help="Submit live tx; default is dry-run")
    parser.add_argument("--private-key", default=None, help="Private key override; prefer keystore env")
    parser.add_argument("--slippage-bps", type=int, default=50)
    parser.add_argument("--nfpm", default=SLIPSTREAM_V3_CONTRACTS["nfpm"])
    parser.add_argument("--cl-factory", default=SLIPSTREAM_V3_CONTRACTS["cl_factory"])
    parser.add_argument("--swap-router", default=SLIPSTREAM_V3_CONTRACTS["swap_router"])
    parser.add_argument("--quoter", default=SLIPSTREAM_V3_CONTRACTS["quoter_v2"])


def add_backtest_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--token0", default="WETH")
    parser.add_argument("--token1", default="cbBTC")
    parser.add_argument("--interval", default="1h")
    parser.add_argument("--hours", type=int, default=240)
    parser.add_argument("--capital", type=float, default=10_000.0)
    parser.add_argument("--tick-spacing", type=int, default=50)
    parser.add_argument("--range-width-ticks", type=int, default=10)
    parser.add_argument("--gauge-aero-per-day", type=float, default=8000.0)
    parser.add_argument("--aero-price", type=float, default=0.50)
    parser.add_argument("--pool-tvl", type=float, default=60_000.0)
    parser.add_argument("--synthetic-entry", type=float, default=0.0303)
    parser.add_argument("--out-dir", default=None)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aero-lp",
        description="Aerodrome LP CLI for research, dry-run operations, and live LP management.",
        formatter_class=HelpFormatter,
        epilog=textwrap.dedent(
            """\
            Agent workflow:
              1. Run `aero-lp doctor` to check environment assumptions.
              2. Run `aero-lp schema <command>` for parameter/output contracts.
              3. Use read/backtest commands for evidence.
              4. Run write commands without --execute first.
              5. Add --execute only after explicit user approval.
            """
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("doctor", help="Check CLI, RPC, token, and keystore readiness")
    add_common_rpc(p)
    p.add_argument("--check-rpc", action="store_true", help="Probe RPC connectivity")
    p.add_argument("--pool", help="Optional pool address for an RPC read probe")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("schema", help="Return agent-readable command contracts")
    p.add_argument("command_name", nargs="*", help="Command name, e.g. `backtest neutral`")
    p.set_defaults(func=cmd_schema)

    p = sub.add_parser("tokens", help="List known token addresses")
    p.set_defaults(func=cmd_tokens)

    p = sub.add_parser("pools", help="Find pools for a pair")
    add_common_rpc(p)
    p.add_argument("token0")
    p.add_argument("token1")
    p.add_argument("--tick-spacing", type=int, action="append")
    p.set_defaults(func=cmd_pools)

    p = sub.add_parser("pool-state", help="Read pool state")
    add_common_rpc(p)
    p.add_argument("pool")
    p.set_defaults(func=cmd_pool_state)

    p = sub.add_parser("rank-pools", help="Rank pools by emission efficiency")
    add_common_rpc(p)
    p.add_argument("token0")
    p.add_argument("token1")
    p.add_argument("--tick-spacing", type=int, action="append")
    p.set_defaults(func=cmd_rank_pools)

    p = sub.add_parser("suggest-range", help="Suggest centered LP range")
    add_common_rpc(p)
    p.add_argument("pool")
    p.add_argument("--width-bps", type=int, default=500)
    p.set_defaults(func=cmd_suggest_range)

    p = sub.add_parser("position-pnl", help="Read LP PnL/emissions")
    add_common_rpc(p)
    p.add_argument("token_id", type=int)
    p.add_argument("--gauge", required=True)
    p.add_argument("--entry-tick", type=int)
    p.set_defaults(func=cmd_position_pnl)

    p = sub.add_parser("should-rebalance", help="Cost-benefit rebalance recommendation")
    add_common_rpc(p)
    p.add_argument("token_id", type=int)
    p.add_argument("--gauge", required=True)
    p.set_defaults(func=cmd_should_rebalance)

    p = sub.add_parser("live-apr", help="Read live position APR inputs")
    add_common_rpc(p)
    p.add_argument("token_id", type=int)
    p.add_argument("--gauge", required=True)
    p.add_argument("--range-width-ticks", type=int)
    p.set_defaults(func=cmd_live_apr)

    p = sub.add_parser("session-summary", help="Score snapshots with dashboard SessionAnalyzer")
    p.add_argument("path")
    p.add_argument("--strategy", default="session")
    p.add_argument("--pair", default="unknown")
    p.set_defaults(func=cmd_session_summary)

    p = sub.add_parser("dashboard-frame", help="Build dashboard rows for live positions")
    add_common_rpc(p)
    p.add_argument("position", nargs="+", type=lambda s: (int(s.split(":", 1)[0]), s.split(":", 1)[1]))
    p.set_defaults(func=cmd_dashboard_frame)

    p = sub.add_parser("greeks", help="Compute LP portfolio Greeks for a wallet")
    add_common_rpc(p)
    p.add_argument("wallet")
    p.add_argument("--gauge", action="append")
    p.add_argument("--price", action="append", help="Token price, e.g. WETH=3000")
    p.set_defaults(func=cmd_greeks)

    p = sub.add_parser("mint", help="Mint LP NFT; dry-run unless --execute")
    add_write_flags(p)
    p.add_argument("--token0", required=True)
    p.add_argument("--token1", required=True)
    p.add_argument("--tick-spacing", type=int, required=True)
    p.add_argument("--tick-lower", type=int, required=True)
    p.add_argument("--tick-upper", type=int, required=True)
    p.add_argument("--amount0", type=int, required=True)
    p.add_argument("--amount1", type=int, required=True)
    p.add_argument("--amount0-min", type=int, default=0)
    p.add_argument("--amount1-min", type=int, default=0)
    p.set_defaults(func=cmd_mint)

    for name, func in [
        ("stake", cmd_stake),
        ("unstake", cmd_unstake),
        ("claim", cmd_claim),
    ]:
        p = sub.add_parser(name, help=f"{name} LP NFT; dry-run unless --execute")
        add_write_flags(p)
        p.add_argument("token_id", type=int)
        p.add_argument("--gauge", required=True)
        p.set_defaults(func=func)

    p = sub.add_parser("close", help="Close LP NFT; dry-run unless --execute")
    add_write_flags(p)
    p.add_argument("token_id", type=int)
    p.set_defaults(func=cmd_close)

    p = sub.add_parser("rebalance", help="Rebalance LP NFT; dry-run unless --execute")
    add_write_flags(p)
    p.add_argument("token_id", type=int)
    p.add_argument("--tick-lower", type=int, required=True)
    p.add_argument("--tick-upper", type=int, required=True)
    p.add_argument("--gauge")
    p.add_argument("--min-swap-usd", type=float, default=5.0)
    p.add_argument("--max-deploy-usd", type=float, default=0.0)
    p.set_defaults(func=cmd_rebalance)

    p = sub.add_parser("emergency-exit", help="Unstake and close LP; dry-run unless --execute")
    add_write_flags(p)
    p.add_argument("token_id", type=int)
    p.add_argument("--gauge")
    p.set_defaults(func=cmd_emergency_exit)

    p = sub.add_parser("wrap", help="Wrap ETH to WETH; dry-run unless --execute")
    add_write_flags(p)
    p.add_argument("--amount-wei", type=int)
    p.add_argument("--reserve-wei", type=int, default=5 * 10**15)
    p.set_defaults(func=cmd_wrap)

    p = sub.add_parser("swap", help="Swap tokens; dry-run unless --execute")
    add_write_flags(p)
    p.add_argument("token_in")
    p.add_argument("token_out")
    p.add_argument("amount_in", type=int)
    p.add_argument("--tick-spacing", type=int, required=True)
    p.add_argument("--amount-out-min", type=int, default=0)
    p.set_defaults(func=cmd_swap)

    p = sub.add_parser("backtest", help="Run offline research backtests")
    bt = p.add_subparsers(dest="backtest_kind", required=True)
    for kind in ("neutral", "directional"):
        bp = bt.add_parser(kind)
        add_backtest_common(bp)
        bp.add_argument("--gas-per-rebalance", type=float, default=0.05)
        bp.add_argument("--gas-per-action", type=float, default=0.05)
        bp.add_argument("--offset-pct", type=float, default=0.25)
        bp.add_argument("--sma-window", type=int, default=12)
        bp.add_argument("--take-profit-pct", type=float, default=0.03)
        bp.add_argument("--stop-loss-pct", type=float, default=0.03)
        bp.set_defaults(func=cmd_backtest)
    bp = bt.add_parser("hedge")
    bp.add_argument("--symbol-a", default="ETHUSDT")
    bp.add_argument("--symbol-b", default="BTCUSDT")
    bp.add_argument("--interval", default="1h")
    bp.add_argument("--hours", type=int, default=240)
    bp.add_argument("--capital", type=float, default=30_000.0)
    bp.add_argument("--funding-apr", type=float, default=0.10)
    bp.add_argument("--reward-apr", type=float, default=0.30)
    bp.add_argument("--hedge-mode", default="dual_leg")
    bp.add_argument("--seed", type=int, default=42)
    bp.set_defaults(func=cmd_backtest)

    p = sub.add_parser("compare", help="Compare neutral vs directional LP")
    add_backtest_common(p)
    p.add_argument("--gas-per-rebalance", type=float, default=0.05)
    p.add_argument("--gas-per-action", type=float, default=0.05)
    p.add_argument("--offset-pct", type=float, default=0.25)
    p.add_argument("--sma-window", type=int, default=12)
    p.add_argument("--take-profit-pct", type=float, default=0.03)
    p.add_argument("--stop-loss-pct", type=float, default=0.03)
    p.set_defaults(func=cmd_compare)

    p = sub.add_parser("walk-forward", help="Run neutral LP walk-forward windows")
    add_backtest_common(p)
    p.add_argument("--gas-per-rebalance", type=float, default=0.05)
    p.add_argument("--window", type=int, default=168)
    p.add_argument("--stride", type=int, default=24)
    p.set_defaults(func=cmd_walk_forward)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        args.func(args)
        return 0
    except Exception as exc:  # noqa: BLE001 - CLI returns structured errors
        command = getattr(args, "command", None)
        if command == "backtest":
            command = f"backtest {getattr(args, 'backtest_kind', '')}".strip()
        emit(
            {
                "error": {
                    "type": type(exc).__name__,
                    "message": str(exc),
                    "command": command,
                    "diagnosis": classify_error(exc),
                    "schema_hint": f"aero-lp schema {command}" if command else "aero-lp schema",
                }
            },
            success=False,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

"""
Scan initialized tick liquidity around the current price using multicall.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

from web3 import Web3

from .fetcher import CL_POOL_ABI
from .multicall import McCall, encode_call, make_decoder, multicall
from .pool_discovery import PoolDiscovery

_CACHE_TTL_SECONDS = 300
_BATCH_SIZE = 200
_TICKS_ABI = next(item for item in CL_POOL_ABI if item.get("name") == "ticks")


@dataclass(frozen=True)
class TickData:
    tick: int
    liquidity_gross: int
    liquidity_net: int
    staked_liquidity_net: int
    initialized: bool


@dataclass(frozen=True)
class TickLiquidityMap:
    pool_address: str
    current_tick: int
    tick_spacing: int
    radius: int
    ticks: list[TickData]

    def concentration_around(self, center: int, width: int) -> float:
        lower = center - (width * self.tick_spacing)
        upper = center + ((width + 1) * self.tick_spacing)
        total = sum(tick.liquidity_gross for tick in self.ticks if tick.initialized)
        if total <= 0:
            return 0.0
        in_range = sum(
            tick.liquidity_gross
            for tick in self.ticks
            if tick.initialized and lower <= tick.tick <= upper
        )
        return in_range / total

    def staked_depth_at(self, lower: int, upper: int) -> int:
        return sum(
            abs(tick.staked_liquidity_net)
            for tick in self.ticks
            if tick.initialized and lower <= tick.tick <= upper
        )

    def suggest_center(self, width: int, max_distance_ticks: int = 0) -> int:
        """Find the center tick with least competing staked liquidity.

        Only considers centers that keep the full position in range
        (current_tick inside [center - width*spacing, center + (width+1)*spacing]).
        If ``max_distance_ticks`` > 0, additionally clamp candidates within
        that many tick-spacings from ``current_tick``.
        """
        aligned = self._aligned_tick(self.current_tick)
        candidates = sorted({aligned} | {tick.tick for tick in self.ticks})
        if not candidates:
            return aligned

        # Clamp: only consider centers whose resulting range contains current_tick.
        # A position at ``center`` spans [center - width*ts, center + (width+1)*ts).
        # current_tick must be inside that range, so:
        #   center - width*ts <= current_tick < center + (width+1)*ts
        #   center >= current_tick - width*ts       (lower bound on center)
        #   center <= current_tick + width*ts        (upper bound — simplified)
        max_offset = width * self.tick_spacing
        if max_distance_ticks > 0:
            max_offset = min(max_offset, max_distance_ticks * self.tick_spacing)
        lower_bound = self.current_tick - max_offset
        upper_bound = self.current_tick + max_offset
        viable = [c for c in candidates if lower_bound <= c <= upper_bound]
        if not viable:
            return aligned

        best_center = viable[0]
        best_score: tuple[int, int, int] | None = None
        for center in viable:
            lower = center - (width * self.tick_spacing)
            upper = center + ((width + 1) * self.tick_spacing)
            staked_depth = self.staked_depth_at(lower, upper)
            pool_depth = sum(
                tick.liquidity_gross
                for tick in self.ticks
                if tick.initialized and lower <= tick.tick <= upper
            )
            distance = abs(center - self.current_tick)
            score = (staked_depth, pool_depth, distance)
            if best_score is None or score < best_score:
                best_center = center
                best_score = score
        return best_center

    def _aligned_tick(self, tick: int) -> int:
        return (tick // self.tick_spacing) * self.tick_spacing


class TickLiquidityScanner:
    """Fetch initialized tick liquidity around the active price."""

    def __init__(self, rpc_url: str | None = None):
        self._discovery = PoolDiscovery(rpc_url)
        self.w3 = self._discovery.w3
        self._cache: dict[tuple[str, int], tuple[float, TickLiquidityMap]] = {}

    def scan(self, pool_address: str, radius: int | None = None) -> TickLiquidityMap:
        state = self._discovery.get_pool_state(pool_address)
        scan_radius = radius if radius is not None else self._default_radius(state.tick_spacing)
        cache_key = (Web3.to_checksum_address(pool_address), scan_radius)
        cached = self._cache.get(cache_key)
        now = time.time()
        if cached and now - cached[0] < _CACHE_TTL_SECONDS:
            return cached[1]

        aligned_center = (state.current_tick // state.tick_spacing) * state.tick_spacing
        tick_values = [
            aligned_center + (offset * state.tick_spacing)
            for offset in range(-scan_radius, scan_radius + 1)
        ]

        calls = [
            McCall(
                state.pool_address,
                encode_call(self.w3, state.pool_address, _TICKS_ABI, [tick]),
                make_decoder(self.w3, _TICKS_ABI),
            )
            for tick in tick_values
        ]

        results = []
        for start in range(0, len(calls), _BATCH_SIZE):
            results.extend(multicall(self.w3, calls[start:start + _BATCH_SIZE]))

        ticks: list[TickData] = []
        for tick_value, raw in zip(tick_values, results):
            if not raw:
                continue
            ticks.append(
                TickData(
                    tick=tick_value,
                    liquidity_gross=int(raw[0]),
                    liquidity_net=int(raw[1]),
                    staked_liquidity_net=int(raw[2]),
                    initialized=bool(raw[9]),
                )
            )

        tick_map = TickLiquidityMap(
            pool_address=state.pool_address,
            current_tick=state.current_tick,
            tick_spacing=state.tick_spacing,
            radius=scan_radius,
            ticks=[tick for tick in ticks if tick.initialized],
        )
        self._cache[cache_key] = (now, tick_map)
        return tick_map

    def _default_radius(self, tick_spacing: int) -> int:
        if tick_spacing <= 1:
            return 500
        return 50

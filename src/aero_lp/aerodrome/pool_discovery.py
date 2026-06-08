"""
Aerodrome Pool Discovery & Range Management

Find pools, get pool state, suggest ranges, and detect rebalance conditions.
"""

import logging
from dataclasses import dataclass
from typing import Optional

from web3 import Web3

from .contracts import (
    SLIPSTREAM_CONTRACTS,
    SLIPSTREAM_V3_CONTRACTS,
    TOKEN_ADDRESSES,
    CL100_POOL_ABI,
)
from .fetcher import build_web3_bulk, CL_FACTORY, CL_FACTORY_ABI, NFPM_ABI, NFPM_ADDR, ZERO_ADDR
from .cache import warm_token_cache, warm_pool_cache, fetch_slot0_batch, get_token_info, get_pool_info
from .cl_math import tick_to_price, sqrt_price_to_price, should_invert_price_display
from .multicall import multicall, encode_call, make_decoder, McCall
from ..math import tick_to_sqrt_price_x96, amounts_from_liquidity_decimals

logger = logging.getLogger(__name__)

# Standard tick spacings on Aerodrome Slipstream. CL10 (spacing 10) hosts the
# post-migration WETH/cbBTC pool — it was historically absent here, which made
# the richest pool invisible to `pools` / `rank-pools`.
DEFAULT_TICK_SPACINGS = [1, 10, 50, 100, 200, 2000]

# CLFactories to scan. The initial deployment plus the 2026 "migration" factory
# that hosts the high-APR CL10/CL1 WETH/cbBTC pools. getPool on the wrong factory
# returns an empty stub, so both must be queried to enumerate live pools.
_DISCOVERY_FACTORIES = [
    CL_FACTORY,
    Web3.to_checksum_address(SLIPSTREAM_V3_CONTRACTS["cl_factory"]),
]

# Well-known token symbols → addresses (case-insensitive)
_SYMBOL_TO_ADDR: dict[str, str] = {}
for _sym, _addr in TOKEN_ADDRESSES.items():
    _SYMBOL_TO_ADDR[_sym.upper()] = _addr
    _SYMBOL_TO_ADDR[_sym.lower()] = _addr
    _SYMBOL_TO_ADDR[_sym] = _addr


@dataclass(frozen=True)
class PoolState:
    """Current state of a Slipstream pool."""
    pool_address: str
    token0: str
    token1: str
    token0_symbol: str
    token1_symbol: str
    tick_spacing: int
    current_tick: int
    sqrt_price_x96: int
    price: float  # token1 per token0 (decimal-adjusted)
    liquidity: int  # Active liquidity at current tick
    fee_bps: float  # Fee in basis points (from pool cache or default)


@dataclass(frozen=True)
class RangeSuggestion:
    """Suggested tick range for a new LP position."""
    tick_lower: int
    tick_upper: int
    price_lower: float
    price_upper: float
    width_bps: int
    tick_spacing: int


class PoolDiscovery:
    """Discover and analyze Aerodrome Slipstream pools.

    Args:
        rpc_url: Base RPC endpoint.
    """

    def __init__(self, rpc_url: str | None = None):
        # RPC: BULK — pool discovery is read-only; pool addresses are
        # immutable so calls here are highly cacheable. Free tier first.
        self.w3 = build_web3_bulk(rpc_url)
        self.factory = self.w3.eth.contract(address=CL_FACTORY, abi=CL_FACTORY_ABI)

    def resolve_token(self, token: str) -> str:
        """Resolve token symbol or address to checksummed address."""
        if token in _SYMBOL_TO_ADDR:
            return Web3.to_checksum_address(_SYMBOL_TO_ADDR[token])
        if token.upper() in _SYMBOL_TO_ADDR:
            return Web3.to_checksum_address(_SYMBOL_TO_ADDR[token.upper()])
        return Web3.to_checksum_address(token)

    def find_pools(
        self,
        token0: str,
        token1: str,
        tick_spacings: Optional[list[int]] = None,
    ) -> list[PoolState]:
        """Find all Slipstream pools for a token pair.

        Args:
            token0: Token address or symbol (e.g., "WETH" or "0x4200...")
            token1: Token address or symbol
            tick_spacings: Tick spacings to check. Defaults to all standard ones.

        Returns:
            List of PoolState for each pool that exists (non-zero address).
        """
        addr0 = self.resolve_token(token0)
        addr1 = self.resolve_token(token1)

        # Ensure correct ordering
        if int(addr0, 16) > int(addr1, 16):
            addr0, addr1 = addr1, addr0

        spacings = tick_spacings or DEFAULT_TICK_SPACINGS

        # Batch query via multicall across every known CLFactory.
        # RPC: BULK — getPool is fully immutable per (factory, token0, token1, ts)
        # tuple. Cacheable forever — TODO move into persistent cache.
        calls = [
            McCall(
                factory,
                encode_call(self.w3, factory, CL_FACTORY_ABI[0], [addr0, addr1, ts]),
                make_decoder(self.w3, CL_FACTORY_ABI[0]),
            )
            for factory in _DISCOVERY_FACTORIES
            for ts in spacings
        ]
        results = multicall(self.w3, calls)

        # Filter non-zero pools, dedupe across factories (an empty stub on one
        # factory must not mask the live pool on another at the same spacing).
        pool_addrs = []
        pool_spacings = []
        seen: set[str] = set()
        combos = [(f, ts) for f in _DISCOVERY_FACTORIES for ts in spacings]
        for (_factory, ts), result in zip(combos, results):
            if result and result != ZERO_ADDR:
                addr = Web3.to_checksum_address(result)
                if addr in seen:
                    continue
                seen.add(addr)
                pool_addrs.append(addr)
                pool_spacings.append(ts)

        if not pool_addrs:
            return []

        # Warm caches
        warm_token_cache(self.w3, [addr0, addr1])
        # RPC: BULK — block_number for slot0 cache TTL keying.
        current_block = self.w3.eth.block_number
        slot0_data = fetch_slot0_batch(self.w3, pool_addrs, current_block)

        # Get liquidity for each pool
        liq_abi = {
            "name": "liquidity", "type": "function", "stateMutability": "view",
            "inputs": [], "outputs": [{"type": "uint128"}],
        }
        liq_calls = [
            McCall(addr, encode_call(self.w3, addr, liq_abi, []), make_decoder(self.w3, liq_abi))
            for addr in pool_addrs
        ]
        liq_results = multicall(self.w3, liq_calls)

        # Get token info
        t0_info = get_token_info(addr0) or ("???", 18)
        t1_info = get_token_info(addr1) or ("???", 18)

        pools = []
        for i, (addr, ts) in enumerate(zip(pool_addrs, pool_spacings)):
            slot0 = slot0_data.get(addr)
            if not slot0:
                continue
            sqrt_price, tick = slot0

            # Calculate price with proper decimals
            d0, d1 = t0_info[1], t1_info[1]
            price = (sqrt_price / (2**96)) ** 2 * (10 ** (d0 - d1))

            liquidity = int(liq_results[i]) if liq_results[i] is not None else 0

            # Default fee mapping (approximate)
            fee_map = {1: 1, 50: 5, 100: 5, 200: 30, 2000: 100}
            fee_bps = fee_map.get(ts, 30)

            pools.append(PoolState(
                pool_address=addr,
                token0=addr0,
                token1=addr1,
                token0_symbol=t0_info[0],
                token1_symbol=t1_info[0],
                tick_spacing=ts,
                current_tick=tick,
                sqrt_price_x96=sqrt_price,
                price=price,
                liquidity=liquidity,
                fee_bps=fee_bps,
            ))

        # Sort by liquidity descending
        pools.sort(key=lambda p: p.liquidity, reverse=True)
        return pools

    def get_pool_state(self, pool_address: str) -> PoolState:
        """Get current state of a specific pool."""
        pool_address = Web3.to_checksum_address(pool_address)

        # Aerodrome Slipstream slot0 returns 6 fields (no feeProtocol/unlocked)
        pool_abi = [
            {"name": "slot0", "type": "function", "stateMutability": "view",
             "inputs": [], "outputs": [
                 {"name": "sqrtPriceX96", "type": "uint160"},
                 {"name": "tick", "type": "int24"},
                 {"name": "observationIndex", "type": "uint16"},
                 {"name": "observationCardinality", "type": "uint16"},
                 {"name": "observationCardinalityNext", "type": "uint16"},
                 {"name": "unlocked", "type": "bool"},
             ]},
            {"name": "token0", "type": "function", "stateMutability": "view",
             "inputs": [], "outputs": [{"type": "address"}]},
            {"name": "token1", "type": "function", "stateMutability": "view",
             "inputs": [], "outputs": [{"type": "address"}]},
            {"name": "tickSpacing", "type": "function", "stateMutability": "view",
             "inputs": [], "outputs": [{"type": "int24"}]},
            {"name": "liquidity", "type": "function", "stateMutability": "view",
             "inputs": [], "outputs": [{"type": "uint128"}]},
        ]
        pool = self.w3.eth.contract(address=pool_address, abi=pool_abi)

        # Use raw eth_call for slot0 to handle varying return sizes
        # RPC: BULK — get_pool_state used by monitoring (S17 evaluate path).
        # Stale 1–2 blocks fine for tick decision; executor re-reads fresh
        # from hot tier immediately before mint.
        slot0_data = self.w3.eth.call({"to": pool_address, "data": "0x3850c7bd"})
        # Decode first 2 fields: sqrtPriceX96 (uint160) and tick (int24)
        sqrt_price = int.from_bytes(slot0_data[0:32], "big")
        tick_raw = int.from_bytes(slot0_data[32:64], "big")
        if tick_raw >= 2**255:
            tick_raw -= 2**256

        # RPC: BULK — token0/token1/tickSpacing are immutable; cacheable.
        token0 = pool.functions.token0().call()
        token1 = pool.functions.token1().call()
        ts = pool.functions.tickSpacing().call()
        liq = pool.functions.liquidity().call()

        warm_token_cache(self.w3, [token0, token1])
        t0_info = get_token_info(token0) or ("???", 18)
        t1_info = get_token_info(token1) or ("???", 18)

        sqrt_price = sqrt_price
        tick = tick_raw
        d0, d1 = t0_info[1], t1_info[1]
        price = (sqrt_price / (2**96)) ** 2 * (10 ** (d0 - d1))

        fee_map = {1: 1, 50: 5, 100: 5, 200: 30, 2000: 100}

        return PoolState(
            pool_address=pool_address,
            token0=token0,
            token1=token1,
            token0_symbol=t0_info[0],
            token1_symbol=t1_info[0],
            tick_spacing=ts,
            current_tick=tick,
            sqrt_price_x96=sqrt_price,
            price=price,
            liquidity=liq,
            fee_bps=fee_map.get(ts, 30),
        )

    def find_best_pool(self, token0: str, token1: str) -> Optional[PoolState]:
        """Find the pool with highest liquidity for a pair."""
        pools = self.find_pools(token0, token1)
        return pools[0] if pools else None

    def suggest_range(
        self,
        pool_address: str,
        width_bps: int = 500,
    ) -> RangeSuggestion:
        """Suggest a tick range centered on current price.

        Args:
            pool_address: Pool to base range on.
            width_bps: Total range width in basis points (500 = 5% total, ±2.5%).

        Returns:
            RangeSuggestion with aligned ticks and prices.
        """
        state = self.get_pool_state(pool_address)
        ts = state.tick_spacing

        # Calculate tick offset: price moves ~0.01% per tick
        # width_bps / 2 gives one-sided width
        # Each tick is ~1 bps (log(1.0001) ≈ 0.01%)
        half_width_ticks = width_bps // 2

        # Align to tick spacing
        tick_lower = ((state.current_tick - half_width_ticks) // ts) * ts
        tick_upper = ((state.current_tick + half_width_ticks) // ts + 1) * ts

        # Ensure we have at least 1 tick spacing
        if tick_upper <= tick_lower:
            tick_upper = tick_lower + ts

        # Get token decimals for price conversion
        t0_info = get_token_info(state.token0) or ("???", 18)
        t1_info = get_token_info(state.token1) or ("???", 18)
        d0, d1 = t0_info[1], t1_info[1]

        price_lower = 1.0001 ** tick_lower * (10 ** (d0 - d1))
        price_upper = 1.0001 ** tick_upper * (10 ** (d0 - d1))

        return RangeSuggestion(
            tick_lower=tick_lower,
            tick_upper=tick_upper,
            price_lower=price_lower,
            price_upper=price_upper,
            width_bps=width_bps,
            tick_spacing=ts,
        )

    def should_rebalance(
        self,
        pool_address: str,
        tick_lower: int,
        tick_upper: int,
        threshold_bps: int = 200,
    ) -> bool:
        """Check if current price is close enough to range edge to warrant rebalance.

        Returns True if price is within threshold_bps of either edge.
        """
        state = self.get_pool_state(pool_address)
        tick = state.current_tick

        # Out of range entirely
        if tick <= tick_lower or tick >= tick_upper:
            return True

        range_width = tick_upper - tick_lower
        distance_to_lower = tick - tick_lower
        distance_to_upper = tick_upper - tick

        # Threshold as fraction of range
        threshold_ticks = threshold_bps  # ~1 bps per tick

        return distance_to_lower < threshold_ticks or distance_to_upper < threshold_ticks

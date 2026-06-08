"""
Aerodrome Gauge Emission Monitor
────────────────────────────────

Fetch emission rates, staked liquidity in active ticks, and rank pools
by emission efficiency. Core data layer for the AERO Emission Sniper.

Reuses:
- Voter.gauges(pool) from contracts.py
- Price oracle from voter_data.py
- Multicall infrastructure
- PoolDiscovery for pool lookups
"""

import logging
from dataclasses import dataclass
from typing import Optional

from web3 import Web3

from .cache import get_token_info, warm_token_cache
from .cl_math import tick_to_price
from .contracts import (
    AERODROME_CONTRACTS,
    CL100_POSITION_MANAGER_ABI,
    GAUGE_ABI,
    TOKEN_ADDRESSES,
    VOTER_ABI,
)
from .fetcher import build_web3_bulk, NFPM_ADDR
from .multicall import McCall, encode_call, make_decoder, multicall
from .pool_discovery import PoolDiscovery, PoolState
from ..math.il_math import compute_il_from_ticks

logger = logging.getLogger(__name__)

SECONDS_PER_DAY = 86400
SECONDS_PER_WEEK = 7 * SECONDS_PER_DAY
SECONDS_PER_YEAR = 365.25 * SECONDS_PER_DAY
ZERO_ADDR = "0x0000000000000000000000000000000000000000"

# ABI fragments for gauge/pool calls not in existing ABIs
_REWARD_RATE_ABI = {
    "name": "rewardRate", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "uint256"}],
}
_TOTAL_SUPPLY_ABI = {
    "name": "totalSupply", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "uint256"}],
}
_STAKED_LIQUIDITY_ABI = {
    "name": "stakedLiquidity", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "uint128"}],
}
_LIQUIDITY_ABI = {
    "name": "liquidity", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "uint128"}],
}
_IS_ALIVE_ABI = {
    "name": "isAlive", "type": "function", "stateMutability": "view",
    "inputs": [{"name": "_gauge", "type": "address"}],
    "outputs": [{"type": "bool"}],
}


@dataclass
class GaugeEmissionData:
    """Emission data for a single gauge."""
    gauge_address: str
    pool_address: str
    reward_rate_raw: int          # AERO per second (18 decimals)
    aero_per_second: float
    aero_per_day: float
    aero_per_week: float
    aero_per_day_usd: float
    aero_per_week_usd: float
    total_staked_liquidity: int   # Gauge totalSupply (NFT liquidity units)
    is_alive: bool


@dataclass
class ActiveTickLiquidity:
    """Staked liquidity breakdown for a pool's active tick."""
    pool_address: str
    gauge_address: str
    current_tick: int
    current_price: float
    staked_liquidity: int         # Staked liquidity in active tick
    total_liquidity: int          # Total active liquidity (staked + unstaked)
    staked_fraction: float        # staked / total (0-1)


@dataclass
class PoolEmissionRank:
    """Pool ranked by emission efficiency."""
    pool_address: str
    gauge_address: str
    token0_symbol: str
    token1_symbol: str
    tick_spacing: int
    current_tick: int
    current_price: float
    # Emission data
    aero_per_second: float
    aero_per_day: float
    aero_per_day_usd: float
    # Liquidity data
    staked_liquidity: int         # In active tick
    total_liquidity: int          # Total active
    # Efficiency score
    efficiency: float             # aero_per_second / staked_liquidity (higher = better)
    is_alive: bool


class GaugeMonitor:
    """Monitor Aerodrome gauge emission rates and staked liquidity.

    Args:
        rpc_url: Base RPC endpoint.
    """

    def __init__(self, rpc_url: str | None = None):
        # RPC: BULK — every-cycle PnL/emission polling. Reward rates change
        # at epoch flip (weekly) — heavy stale-tolerance. Routes via free
        # public tier; biggest single Alchemy CU saver.
        self.w3 = build_web3_bulk(rpc_url)
        self._voter = self.w3.eth.contract(
            address=Web3.to_checksum_address(AERODROME_CONTRACTS["voter"]),
            abi=VOTER_ABI + [_IS_ALIVE_ABI],
        )
        self._pool_discovery = PoolDiscovery(rpc_url)
        self._price_cache: dict[str, float] = {}

    def _get_aero_price(self) -> float:
        """Get AERO/USD price. Uses voter_data price oracle."""
        if self._price_cache:
            return self._price_cache.get("aero", 0.0)
        # Import here to avoid circular — voter_data has the price oracle
        from .voter_data import _warm_price_cache
        _warm_price_cache(self.w3, self._price_cache)
        aero_addr = TOKEN_ADDRESSES["AERO"].lower()
        aero_price = self._price_cache.get(aero_addr, 0.0)
        self._price_cache["aero"] = aero_price
        return aero_price

    def get_gauge_for_pool(self, pool_address: str) -> Optional[str]:
        """Look up gauge address for a pool via Voter.gauges(pool)."""
        pool_address = Web3.to_checksum_address(pool_address)
        # RPC: BULK — pool→gauge mapping is immutable. Cacheable forever.
        gauge = self._voter.functions.gauges(pool_address).call()
        if gauge == ZERO_ADDR:
            return None
        return Web3.to_checksum_address(gauge)

    def get_gauges_batch(self, pool_addresses: list[str]) -> list[Optional[str]]:
        """Batch lookup gauge addresses for multiple pools."""
        voter_addr = AERODROME_CONTRACTS["voter"]
        calls = [
            McCall(
                voter_addr,
                encode_call(self.w3, voter_addr, VOTER_ABI[0], [Web3.to_checksum_address(p)]),
                make_decoder(self.w3, VOTER_ABI[0]),
            )
            for p in pool_addresses
        ]
        results = multicall(self.w3, calls)
        gauges = []
        for r in results:
            if r and r != ZERO_ADDR:
                gauges.append(Web3.to_checksum_address(r))
            else:
                gauges.append(None)
        return gauges

    def get_reward_rate(self, gauge_address: str) -> GaugeEmissionData:
        """Fetch emission data for a single gauge.

        Returns GaugeEmissionData with AERO/sec, /day, /week and USD values.
        """
        gauge_address = Web3.to_checksum_address(gauge_address)
        aero_price = self._get_aero_price()

        # Multicall: rewardRate + totalSupply + pool address
        gauge_pool_abi = {
            "name": "pool", "type": "function", "stateMutability": "view",
            "inputs": [], "outputs": [{"type": "address"}],
        }
        calls = [
            McCall(gauge_address, encode_call(self.w3, gauge_address, _REWARD_RATE_ABI, []),
                   make_decoder(self.w3, _REWARD_RATE_ABI)),
            McCall(gauge_address, encode_call(self.w3, gauge_address, _TOTAL_SUPPLY_ABI, []),
                   make_decoder(self.w3, _TOTAL_SUPPLY_ABI)),
            McCall(gauge_address, encode_call(self.w3, gauge_address, gauge_pool_abi, []),
                   make_decoder(self.w3, gauge_pool_abi)),
        ]
        results = multicall(self.w3, calls)

        reward_rate_raw = int(results[0]) if results[0] is not None else 0
        total_supply = int(results[1]) if results[1] is not None else 0
        pool_addr = results[2] if results[2] else ZERO_ADDR

        # Check if gauge is alive
        is_alive = True
        try:
            # RPC: BULK — gauge alive flag flips rarely (governance vote).
            # Could be cached with 1h TTL.
            is_alive = self._voter.functions.isAlive(gauge_address).call()
        except Exception:
            pass

        aero_per_sec = reward_rate_raw / 1e18
        aero_per_day = aero_per_sec * SECONDS_PER_DAY
        aero_per_week = aero_per_sec * SECONDS_PER_WEEK

        return GaugeEmissionData(
            gauge_address=gauge_address,
            pool_address=Web3.to_checksum_address(pool_addr) if pool_addr != ZERO_ADDR else ZERO_ADDR,
            reward_rate_raw=reward_rate_raw,
            aero_per_second=aero_per_sec,
            aero_per_day=aero_per_day,
            aero_per_week=aero_per_week,
            aero_per_day_usd=aero_per_day * aero_price,
            aero_per_week_usd=aero_per_week * aero_price,
            total_staked_liquidity=total_supply,
            is_alive=is_alive,
        )

    def get_reward_rates_batch(self, gauge_addresses: list[str]) -> list[GaugeEmissionData]:
        """Batch fetch emission data for multiple gauges via multicall."""
        if not gauge_addresses:
            return []

        aero_price = self._get_aero_price()
        gauge_pool_abi = {
            "name": "pool", "type": "function", "stateMutability": "view",
            "inputs": [], "outputs": [{"type": "address"}],
        }

        # Build multicall: 3 calls per gauge (rewardRate, totalSupply, pool)
        calls = []
        for g in gauge_addresses:
            g = Web3.to_checksum_address(g)
            calls.append(McCall(g, encode_call(self.w3, g, _REWARD_RATE_ABI, []),
                                make_decoder(self.w3, _REWARD_RATE_ABI)))
            calls.append(McCall(g, encode_call(self.w3, g, _TOTAL_SUPPLY_ABI, []),
                                make_decoder(self.w3, _TOTAL_SUPPLY_ABI)))
            calls.append(McCall(g, encode_call(self.w3, g, gauge_pool_abi, []),
                                make_decoder(self.w3, gauge_pool_abi)))

        results = multicall(self.w3, calls)

        # Also batch isAlive checks
        voter_addr = AERODROME_CONTRACTS["voter"]
        alive_calls = [
            McCall(
                voter_addr,
                encode_call(self.w3, voter_addr, _IS_ALIVE_ABI,
                            [Web3.to_checksum_address(g)]),
                make_decoder(self.w3, _IS_ALIVE_ABI),
            )
            for g in gauge_addresses
        ]
        alive_results = multicall(self.w3, alive_calls)

        emissions = []
        for i, g in enumerate(gauge_addresses):
            base = i * 3
            reward_rate_raw = int(results[base]) if results[base] is not None else 0
            total_supply = int(results[base + 1]) if results[base + 1] is not None else 0
            pool_addr = results[base + 2] if results[base + 2] else ZERO_ADDR

            is_alive = bool(alive_results[i]) if alive_results[i] is not None else True

            aero_per_sec = reward_rate_raw / 1e18
            aero_per_day = aero_per_sec * SECONDS_PER_DAY
            aero_per_week = aero_per_sec * SECONDS_PER_WEEK

            emissions.append(GaugeEmissionData(
                gauge_address=Web3.to_checksum_address(g),
                pool_address=Web3.to_checksum_address(pool_addr) if pool_addr != ZERO_ADDR else ZERO_ADDR,
                reward_rate_raw=reward_rate_raw,
                aero_per_second=aero_per_sec,
                aero_per_day=aero_per_day,
                aero_per_week=aero_per_week,
                aero_per_day_usd=aero_per_day * aero_price,
                aero_per_week_usd=aero_per_week * aero_price,
                total_staked_liquidity=total_supply,
                is_alive=is_alive,
            ))

        return emissions

    def get_active_tick_liquidity(self, pool_address: str, gauge_address: str) -> ActiveTickLiquidity:
        """Get staked vs total liquidity in the active tick of a pool.

        Uses pool.stakedLiquidity() (Slipstream-specific) for staked amount
        and pool.liquidity() for total active liquidity.
        """
        pool_address = Web3.to_checksum_address(pool_address)
        gauge_address = Web3.to_checksum_address(gauge_address)

        # Multicall: slot0 + stakedLiquidity + liquidity
        slot0_abi = {
            "name": "slot0", "type": "function", "stateMutability": "view",
            "inputs": [], "outputs": [
                {"name": "sqrtPriceX96", "type": "uint160"},
                {"name": "tick", "type": "int24"},
                {"name": "observationIndex", "type": "uint16"},
                {"name": "observationCardinality", "type": "uint16"},
                {"name": "observationCardinalityNext", "type": "uint16"},
                {"name": "unlocked", "type": "bool"},
            ],
        }

        calls = [
            McCall(pool_address, encode_call(self.w3, pool_address, slot0_abi, []),
                   make_decoder(self.w3, slot0_abi)),
            McCall(pool_address, encode_call(self.w3, pool_address, _STAKED_LIQUIDITY_ABI, []),
                   make_decoder(self.w3, _STAKED_LIQUIDITY_ABI)),
            McCall(pool_address, encode_call(self.w3, pool_address, _LIQUIDITY_ABI, []),
                   make_decoder(self.w3, _LIQUIDITY_ABI)),
        ]
        results = multicall(self.w3, calls)

        # Parse slot0 — multicall returns tuple for multi-output
        slot0 = results[0]
        if isinstance(slot0, (list, tuple)):
            sqrt_price_x96, current_tick = int(slot0[0]), int(slot0[1])
        else:
            # Fallback: raw call
            # RPC: BULK — slot0 fallback for liquidity-display path. Used by
            # PnL computation (not pre-tx). See cache.fetch_slot0_batch
            # for the cached primary path.
            slot0_data = self.w3.eth.call({"to": pool_address, "data": "0x3850c7bd"})
            sqrt_price_x96 = int.from_bytes(slot0_data[0:32], "big")
            current_tick = int.from_bytes(slot0_data[32:64], "big")
            if current_tick >= 2**255:
                current_tick -= 2**256

        staked_liq = int(results[1]) if results[1] is not None else 0
        total_liq = int(results[2]) if results[2] is not None else 0

        # Get token decimals for price
        pool_state = self._pool_discovery.get_pool_state(pool_address)
        current_price = pool_state.price

        staked_frac = staked_liq / total_liq if total_liq > 0 else 0.0

        return ActiveTickLiquidity(
            pool_address=pool_address,
            gauge_address=gauge_address,
            current_tick=current_tick,
            current_price=current_price,
            staked_liquidity=staked_liq,
            total_liquidity=total_liq,
            staked_fraction=staked_frac,
        )

    def rank_pools_by_emission(
        self,
        token0: str,
        token1: str,
        tick_spacings: Optional[list[int]] = None,
    ) -> list[PoolEmissionRank]:
        """Find all pools for a pair and rank by emission efficiency.

        Efficiency = aero_per_second / staked_liquidity_in_active_tick.
        Higher efficiency means more AERO per unit of capital staked in range.

        Args:
            token0: Token symbol or address.
            token1: Token symbol or address.
            tick_spacings: Optional filter. Defaults to all standard spacings.

        Returns:
            List of PoolEmissionRank sorted by efficiency (highest first).
        """
        # 1. Find all pools
        pools = self._pool_discovery.find_pools(token0, token1, tick_spacings)
        if not pools:
            logger.warning("No pools found for %s/%s", token0, token1)
            return []

        # 2. Look up gauges for each pool
        pool_addrs = [p.pool_address for p in pools]
        gauges = self.get_gauges_batch(pool_addrs)

        # Filter pools with active gauges
        pool_gauge_pairs: list[tuple[PoolState, str]] = []
        for pool, gauge in zip(pools, gauges):
            if gauge:
                pool_gauge_pairs.append((pool, gauge))

        if not pool_gauge_pairs:
            logger.warning("No gauges found for %s/%s pools", token0, token1)
            return []

        # 3. Batch fetch emission data
        gauge_addrs = [g for _, g in pool_gauge_pairs]
        emissions = self.get_reward_rates_batch(gauge_addrs)

        # 4. Batch fetch staked liquidity per pool
        aero_price = self._get_aero_price()
        rankings = []

        for (pool, gauge_addr), emission in zip(pool_gauge_pairs, emissions):
            # Get staked liquidity in active tick
            try:
                staked_liq_data = self.get_active_tick_liquidity(pool.pool_address, gauge_addr)
                staked_liq = staked_liq_data.staked_liquidity
                total_liq = staked_liq_data.total_liquidity
            except Exception as e:
                logger.warning("Failed to get active tick liq for %s: %s", pool.pool_address[:10], e)
                staked_liq = 0
                total_liq = pool.liquidity

            # Efficiency: AERO per second per unit of staked liquidity
            efficiency = emission.aero_per_second / staked_liq if staked_liq > 0 else float("inf")

            rankings.append(PoolEmissionRank(
                pool_address=pool.pool_address,
                gauge_address=gauge_addr,
                token0_symbol=pool.token0_symbol,
                token1_symbol=pool.token1_symbol,
                tick_spacing=pool.tick_spacing,
                current_tick=pool.current_tick,
                current_price=pool.price,
                aero_per_second=emission.aero_per_second,
                aero_per_day=emission.aero_per_day,
                aero_per_day_usd=emission.aero_per_day * aero_price,
                staked_liquidity=staked_liq,
                total_liquidity=total_liq,
                efficiency=efficiency,
                is_alive=emission.is_alive,
            ))

        # Sort by efficiency (highest first), but filter out dead gauges
        rankings.sort(key=lambda r: r.efficiency if r.is_alive else 0, reverse=True)
        return rankings

    def find_staked_token(
        self,
        gauge_address: str,
        wallet: Optional[str] = None,
    ) -> Optional[int]:
        """Find the staked token ID for a wallet in a gauge.

        Uses CLGauge.stakedValues(wallet) to enumerate all staked positions,
        returns the first one (most strategies have exactly one position per gauge).

        Args:
            gauge_address: CLGauge address.
            wallet: Wallet address. If None, uses the executor's wallet from env.

        Returns:
            Token ID if found, None if no staked position.
        """
        gauge_address = Web3.to_checksum_address(gauge_address)

        if not wallet:
            import os
            # Try to get wallet from keystore or env
            try:
                from .executor import AerodromeExecutor
                executor = AerodromeExecutor(dry_run=True)
                wallet = executor.address
            except Exception:
                logger.warning("find_staked_token: no wallet available")
                return None

        wallet = Web3.to_checksum_address(wallet)

        staked_values_abi = {
            "name": "stakedValues", "type": "function", "stateMutability": "view",
            "inputs": [{"type": "address", "name": "depositor"}],
            "outputs": [{"type": "uint256[]"}],
        }
        gauge_c = self.w3.eth.contract(address=gauge_address, abi=[staked_values_abi])
        try:
            token_ids = gauge_c.functions.stakedValues(wallet).call()
        except Exception as e:
            logger.warning("stakedValues call failed for gauge %s: %s", gauge_address[:10], e)
            return None

        if not token_ids:
            return None

        if len(token_ids) > 1:
            logger.warning(
                "Multiple staked tokens in gauge %s: %s — using first",
                gauge_address[:10], token_ids,
            )

        return int(token_ids[0])

    def get_position_pnl(
        self,
        token_id: int,
        gauge_address: str,
        entry_tick: Optional[int] = None,
        nfpm_address: Optional[str] = None,
    ) -> "PositionPnL":
        """Calculate full PnL breakdown for a staked position.

        If entry_tick is not provided, uses the midpoint of the position range
        as a proxy (assumes entry at center of range).

        Args:
            token_id: NFT position token ID.
            gauge_address: CLGauge address where position is staked.
            entry_tick: Tick at time of entry (optional).
            nfpm_address: NFPM address (auto-detected from gauge if omitted).
        """
        gauge_address = Web3.to_checksum_address(gauge_address)

        # Resolve NFPM from gauge
        if not nfpm_address:
            gauge_nft_abi = {
                "name": "nft", "type": "function", "stateMutability": "view",
                "inputs": [], "outputs": [{"type": "address"}],
            }
            gauge_c = self.w3.eth.contract(address=gauge_address, abi=[gauge_nft_abi])
            # RPC: BULK — gauge→NFPM mapping is immutable per-gauge.
            nfpm_address = gauge_c.functions.nft().call()

        nfpm = self.w3.eth.contract(
            address=Web3.to_checksum_address(nfpm_address),
            abi=CL100_POSITION_MANAGER_ABI,
        )

        # Get position data from NFPM
        # RPC: BULK — PnL polling read. Bot uses this to decide rebalance,
        # but rebalance() in executor re-reads pos fresh on hot tier. Stale
        # 1–2 blocks here just means PnL display lags slightly.
        pos = nfpm.functions.positions(token_id).call()
        # positions returns: (nonce, operator, token0, token1, tickSpacing,
        #                     tickLower, tickUpper, liquidity, feeGrowth0, feeGrowth1, owed0, owed1)
        token0_addr = pos[2]
        token1_addr = pos[3]
        tick_spacing = pos[4]
        tick_lower = pos[5]
        tick_upper = pos[6]
        liquidity = pos[7]

        # Resolve pool from the GAUGE (deployment-agnostic). factory.getPool()
        # uses a fixed-deployment (v1) factory and returns the wrong pool for
        # migrated (v3) pairs, which zeroes the staked-liquidity share →
        # aero_per_day / predicted_apr / liquidity_share all read 0. The gauge
        # always points to its own pool, regardless of deployment.
        _gauge_pool_abi = {
            "name": "pool", "type": "function", "stateMutability": "view",
            "inputs": [], "outputs": [{"type": "address"}],
        }
        pool_addr = self.w3.eth.contract(
            address=Web3.to_checksum_address(gauge_address),
            abi=[_gauge_pool_abi],
        ).functions.pool().call()

        pool_state = self._pool_discovery.get_pool_state(pool_addr)
        current_tick = pool_state.current_tick

        # Token info for decimals
        warm_token_cache(self.w3, [token0_addr, token1_addr])
        t0_info = get_token_info(token0_addr) or ("???", 18)
        t1_info = get_token_info(token1_addr) or ("???", 18)

        # IL calculation
        if entry_tick is None:
            entry_tick = (tick_lower + tick_upper) // 2
        il = compute_il_from_ticks(entry_tick, current_tick, tick_lower, tick_upper,
                                   t0_info[1], t1_info[1])

        # Position value (amounts at current price)
        from ..math import amounts_from_liquidity_decimals, tick_to_sqrt_price_x96
        amount0, amount1 = amounts_from_liquidity_decimals(
            liquidity, pool_state.sqrt_price_x96, tick_lower, tick_upper,
            t0_info[1], t1_info[1],
        )

        # Get token prices for USD value
        aero_price = self._get_aero_price()
        from .voter_data import _get_token_price_usd
        t0_price = _get_token_price_usd(self.w3, token0_addr, self._price_cache)
        t1_price = _get_token_price_usd(self.w3, token1_addr, self._price_cache)
        position_value_usd = amount0 * t0_price + amount1 * t1_price

        # Pending AERO rewards — earned(address account, uint256 tokenId)
        earned_abi = {
            "name": "earned", "type": "function", "stateMutability": "view",
            "inputs": [{"name": "account", "type": "address"}, {"name": "tokenId", "type": "uint256"}],
            "outputs": [{"type": "uint256"}],
        }
        gauge_c = self.w3.eth.contract(address=gauge_address, abi=[earned_abi])
        aero_earned = 0.0
        # Try to resolve staker wallet (cached to avoid keystore decrypt every cycle)
        try:
            if not hasattr(self, "_cached_wallet_address"):
                from .keystore import get_default_wallet_address
                self._cached_wallet_address = get_default_wallet_address()
            staker = self._cached_wallet_address
            # RPC: BULK — pending AERO earned for display/PnL.
            earned_raw = gauge_c.functions.earned(staker, token_id).call()
            aero_earned = earned_raw / 1e18
        except Exception:
            pass

        # Emission data for this gauge
        emission = self.get_reward_rate(gauge_address)

        # Estimate position's share of emissions
        staked_liq_data = self.get_active_tick_liquidity(pool_addr, gauge_address)
        in_range = tick_lower <= current_tick < tick_upper
        if in_range and staked_liq_data.staked_liquidity > 0:
            share = liquidity / staked_liq_data.staked_liquidity
            aero_per_day_position = emission.aero_per_day * share
        else:
            share = 0.0
            aero_per_day_position = 0.0

        return PositionPnL(
            token_id=token_id,
            gauge_address=gauge_address,
            pool_address=pool_addr,
            token0_symbol=t0_info[0],
            token1_symbol=t1_info[0],
            tick_lower=tick_lower,
            tick_upper=tick_upper,
            current_tick=current_tick,
            in_range=in_range,
            amount0=round(amount0, 8),
            amount1=round(amount1, 8),
            position_value_usd=round(position_value_usd, 2),
            il_pct=il.il_pct,
            aero_earned=round(aero_earned, 6),
            aero_earned_usd=round(aero_earned * aero_price, 2),
            aero_per_day=round(aero_per_day_position, 4),
            aero_per_day_usd=round(aero_per_day_position * aero_price, 2),
            liquidity_share=round(share, 6),
            gauge_aero_per_day=round(emission.aero_per_day, 4),
        )

    def should_rebalance(
        self,
        token_id: int,
        gauge_address: str,
        nfpm_address: Optional[str] = None,
    ) -> "RebalanceRecommendation":
        """Determine if a position should be rebalanced based on cost-benefit.

        Compares:
        - AERO lost per hour while out of range
        - Estimated rebalance gas cost in USD
        """
        pnl = self.get_position_pnl(token_id, gauge_address, nfpm_address=nfpm_address)

        # Gas cost estimate: 8-step rebalance on Base
        # unstake + decreaseLiquidity + collect + approve0 + approve1 + mint + approve_nft + stake
        # ~450K-600K gas total on Base at ~0.01 gwei L2 fee
        try:
            # RPC: BULK — gas price for breakeven estimate, not pre-tx.
            # Base L2 gas is sub-gwei and stable; could be cached 30s.
            gas_price = self.w3.eth.gas_price  # in wei
        except Exception:
            gas_price = 10_000_000  # 0.01 gwei fallback

        estimated_gas = 550_000  # conservative estimate for 8-step rebalance
        rebalance_cost_eth = (gas_price * estimated_gas) / 1e18
        from .voter_data import _get_token_price_usd
        eth_price = _get_token_price_usd(self.w3, TOKEN_ADDRESSES["WETH"], self._price_cache)
        rebalance_cost_usd = rebalance_cost_eth * eth_price

        # AERO lost per hour while out of range.
        # When in range: no loss (earning normally).
        # When out of range: estimate what we'd earn if in range using gauge emission
        # rate × our last-known liquidity share (share is 0 when OOR because
        # get_position_pnl sets it to 0; use gauge_aero_per_day as upper bound).
        aero_price = self._get_aero_price()
        if pnl.in_range:
            aero_lost_per_hour = 0.0
        else:
            # Use pnl.aero_per_day if available (nonzero when share was computed);
            # otherwise fall back to a fraction of gauge rate as conservative estimate.
            if pnl.aero_per_day > 0:
                aero_lost_per_hour = pnl.aero_per_day / 24
            else:
                # OOR: share is 0. Estimate ~0.1% of gauge as our likely share
                # (small position in a deep pool). This is a rough heuristic;
                # the rebalance_cost_usd <= 0.01 check dominates on Base anyway.
                aero_lost_per_hour = pnl.gauge_aero_per_day * 0.001 / 24
        aero_lost_per_hour_usd = aero_lost_per_hour * aero_price

        # Hours to break even on rebalance cost
        hours_to_breakeven = (rebalance_cost_usd / aero_lost_per_hour_usd
                              if aero_lost_per_hour_usd > 0 else float("inf"))

        # Recommendation
        if pnl.in_range:
            recommendation = "hold"
            reason = "Position is in range, earning emissions"
        elif rebalance_cost_usd <= 0.01:
            recommendation = "rebalance"
            reason = f"Out of range, rebalance cost negligible (${rebalance_cost_usd:.4f})"
        elif hours_to_breakeven < 1.0:
            recommendation = "rebalance"
            reason = f"Break even in {hours_to_breakeven:.1f}h — worth the gas"
        elif hours_to_breakeven < 4.0:
            recommendation = "rebalance"
            reason = f"Break even in {hours_to_breakeven:.1f}h — moderate cost"
        elif hours_to_breakeven < 24.0:
            recommendation = "wait"
            reason = f"Break even in {hours_to_breakeven:.1f}h — consider waiting for range return"
        else:
            recommendation = "skip"
            reason = f"Break even in {hours_to_breakeven:.1f}h — gas cost too high vs emissions"

        return RebalanceRecommendation(
            token_id=token_id,
            in_range=pnl.in_range,
            current_tick=pnl.current_tick,
            tick_lower=pnl.tick_lower,
            tick_upper=pnl.tick_upper,
            aero_per_day=pnl.aero_per_day,
            aero_lost_per_hour=round(aero_lost_per_hour, 4),
            aero_lost_per_hour_usd=round(aero_lost_per_hour_usd, 4),
            rebalance_cost_usd=round(rebalance_cost_usd, 4),
            hours_to_breakeven=round(hours_to_breakeven, 2),
            recommendation=recommendation,
            reason=reason,
        )


@dataclass
class PositionPnL:
    """Full PnL breakdown for a staked emission farming position."""
    token_id: int
    gauge_address: str
    pool_address: str
    token0_symbol: str
    token1_symbol: str
    tick_lower: int
    tick_upper: int
    current_tick: int
    in_range: bool
    amount0: float
    amount1: float
    position_value_usd: float
    il_pct: float
    aero_earned: float            # Pending unclaimed AERO
    aero_earned_usd: float
    aero_per_day: float           # Estimated daily AERO for this position
    aero_per_day_usd: float
    liquidity_share: float        # Position share of staked liquidity in active tick
    gauge_aero_per_day: float     # Total gauge daily emissions


@dataclass
class RebalanceRecommendation:
    """Cost-benefit analysis for rebalancing a position."""
    token_id: int
    in_range: bool
    current_tick: int
    tick_lower: int
    tick_upper: int
    aero_per_day: float
    aero_lost_per_hour: float
    aero_lost_per_hour_usd: float
    rebalance_cost_usd: float
    hours_to_breakeven: float
    recommendation: str           # "hold" | "rebalance" | "wait" | "skip"
    reason: str

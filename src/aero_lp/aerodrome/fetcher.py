"""
Aerodrome Slipstream Position Fetcher
──────────────────────────────────────

High-performance implementation based on aero_WORKING2.py:
• Multicall3 batching reduces RPC calls by 10-100x
• Sugar contract gets all unstaked positions in 1 call
• Intelligent caching (static + TTL)
• Proper CL100 math and fee calculations
"""

import time
from typing import List, Dict, Optional
from web3 import Web3

from .multicall import multicall, encode_call, make_decoder, McCall
from .rpc import build_web3, build_web3_hot, build_web3_bulk  # noqa: F401  (re-exported)
from .sugar_client import SugarClient
from .cache import (
    warm_token_cache, warm_pool_cache, fetch_slot0_batch,
    get_token_info, get_pool_info
)
from .cl_math import (
    get_amounts_from_liquidity, sqrt_price_to_price, tick_to_price,
    calculate_fees_from_ticks, should_invert_price_display, format_price
)

# Contract addresses
CL_FACTORY = Web3.to_checksum_address("0x5e7BB104d84c7CB9B682AaC2F3d509f5F406809A")
NFPM_ADDR = Web3.to_checksum_address("0x827922686190790b37229fd06084350E74485b72")
ZERO_ADDR = "0x0000000000000000000000000000000000000000"

# ABIs
NFPM_ABI = [{
    "name": "positions", "type": "function", "stateMutability": "view",
    "inputs": [{"name": "tokenId", "type": "uint256"}],
    "outputs": [
        {"name": "nonce", "type": "uint96"},
        {"name": "operator", "type": "address"},
        {"name": "token0", "type": "address"},
        {"name": "token1", "type": "address"},
        {"name": "tickSpacing", "type": "int24"},
        {"name": "tickLower", "type": "int24"},
        {"name": "tickUpper", "type": "int24"},
        {"name": "liquidity", "type": "uint128"},
        {"name": "feeGrowthInside0LastX128", "type": "uint256"},
        {"name": "feeGrowthInside1LastX128", "type": "uint256"},
        {"name": "tokensOwed0", "type": "uint128"},
        {"name": "tokensOwed1", "type": "uint128"},
    ]
}]

CL_GAUGE_ABI = [
    {"name": "stakedValues", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "depositor", "type": "address"}],
     "outputs": [{"name": "staked", "type": "uint256[]"}]},
    {"name": "earned", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "account", "type": "address"}, {"name": "tokenId", "type": "uint256"}],
     "outputs": [{"name": "", "type": "uint256"}]},
]

CL_POOL_ABI = [
    {"name": "feeGrowthGlobal0X128", "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"type": "uint256"}]},
    {"name": "feeGrowthGlobal1X128", "type": "function", "stateMutability": "view",
     "inputs": [], "outputs": [{"type": "uint256"}]},
    {"name": "ticks", "type": "function", "stateMutability": "view",
     "inputs": [{"name": "tick", "type": "int24"}],
     "outputs": [
         {"name": "liquidityGross", "type": "uint128"},
         {"name": "liquidityNet", "type": "int128"},
         {"name": "stakedLiquidityNet", "type": "int128"},
         {"name": "feeGrowthOutside0X128", "type": "uint256"},
         {"name": "feeGrowthOutside1X128", "type": "uint256"},
         {"name": "rewardGrowthOutsideX128", "type": "uint256"},
         {"name": "tickCumulativeOutside", "type": "int56"},
         {"name": "secondsPerLiquidityOutsideX128", "type": "uint160"},
         {"name": "secondsOutside", "type": "uint32"},
         {"name": "initialized", "type": "bool"},
     ]},
]

CL_FACTORY_ABI = [{
    "name": "getPool", "type": "function", "stateMutability": "view",
    "inputs": [
        {"name": "tokenA", "type": "address"},
        {"name": "tokenB", "type": "address"},
        {"name": "tickSpacing", "type": "int24"},
    ],
    "outputs": [{"name": "", "type": "address"}],
}]


class AerodromeFetcher:
    """Aerodrome position fetcher with maximum performance optimizations."""

    def __init__(self, rpc_url: str | None = None, call_delay: float = 0.1):
        # RPC: BULK — fetcher does heavy multicall reads (positions, slots,
        # gauge state); not on the pre-tx critical path. Routes via free tier.
        self.w3 = build_web3_bulk(rpc_url)
        self.call_delay = call_delay
        self.sugar_client = SugarClient(self.w3)
        self.factory = self.w3.eth.contract(address=CL_FACTORY, abi=CL_FACTORY_ABI)
        
        if not self.w3.is_connected():
            raise ConnectionError("Unable to connect to Base network")
    
    def get_all_positions(self, owner: str, gauge_addresses: List[str] = None) -> List[Dict]:
        """
        Get all positions (staked + unstaked) with maximum efficiency.
        
        Args:
            owner: Address to analyze
            gauge_addresses: List of gauge addresses to check for staked positions
                           If None, will discover from common pools
        
        Returns:
            List of position dictionaries with comprehensive data
        """
        if gauge_addresses is None:
            gauge_addresses = self._discover_gauge_addresses()
        
        # Fetch unstaked positions via Sugar (can OOG on some RPC nodes)
        try:
            unstaked = self._fetch_unstaked_positions(owner)
        except Exception:
            unstaked = []
        
        # Fetch staked positions via multicall3 batches
        staked = self._fetch_staked_positions(owner, gauge_addresses)

        return unstaked + staked
    
    def _discover_gauge_addresses(self) -> List[str]:
        """Discover gauge addresses from common Base token pairs."""
        # Common Base tokens
        WETH = Web3.to_checksum_address("0x4200000000000000000000000000000000000006")
        cbBTC = Web3.to_checksum_address("0xcbB7C0000aB88B473b1f5aFd9ef808440eed33Bf")
        USDC = Web3.to_checksum_address("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913")
        
        pairs = [
            (WETH, cbBTC, 1, "WETH/cbBTC CL1"),
            (WETH, cbBTC, 100, "WETH/cbBTC CL100"),
            (USDC, WETH, 1, "USDC/WETH CL1"),
            (USDC, WETH, 100, "USDC/WETH CL100"),
            (USDC, WETH, 200, "USDC/WETH CL200"),
            (USDC, cbBTC, 100, "USDC/cbBTC CL100"),
        ]
        
        pool_addresses = []
        for token0, token1, tick_spacing, label in pairs:
            try:
                # RPC: BULK — pool address discovery, fully cacheable, immutable.
                pool_addr = self.factory.functions.getPool(token0, token1, tick_spacing).call()
                time.sleep(self.call_delay)
                if pool_addr != ZERO_ADDR:
                    pool_addresses.append(pool_addr)
            except Exception:
                continue
        
        # Get gauge addresses for pools
        warm_pool_cache(self.w3, pool_addresses)
        gauge_addresses = []
        for pool_addr in pool_addresses:
            pool_info = get_pool_info(pool_addr)
            if pool_info and pool_info["gauge"] != ZERO_ADDR:
                gauge_addresses.append(pool_info["gauge"])
        
        return gauge_addresses
    
    def _fetch_unstaked_positions(self, owner: str) -> List[Dict]:
        """Fetch unstaked positions via Sugar contract."""
        sugar_positions = self.sugar_client.get_unstaked_positions(owner)
        processed_positions = []

        # RPC: BULK — block_number used for slot0 cache TTL keying.
        # 1-block stale OK (cache window is multi-block anyway).
        current_block = self.w3.eth.block_number
        
        for pos in sugar_positions:
            pool_addr = pos["pool_addr"]
            
            # Warm caches for this pool
            warm_pool_cache(self.w3, [pool_addr])
            pool_info = get_pool_info(pool_addr)
            if not pool_info:
                continue
            
            # Warm token cache
            token0 = pool_info["token0"]
            token1 = pool_info["token1"]
            warm_token_cache(self.w3, [token0, token1])
            
            token0_info = get_token_info(token0)
            token1_info = get_token_info(token1)
            if not token0_info or not token1_info:
                continue
            
            # Get current slot0 data
            slot0_data = fetch_slot0_batch(self.w3, [pool_addr], current_block)
            if pool_addr not in slot0_data:
                continue
            
            sqrt_price_x96, current_tick = slot0_data[pool_addr]
            
            # Process position data
            symbol0, decimals0 = token0_info
            symbol1, decimals1 = token1_info
            
            # Convert raw amounts to human-readable
            amount0 = pos["amount0_raw"] / (10 ** decimals0)
            amount1 = pos["amount1_raw"] / (10 ** decimals1)
            uncollected0 = pos["earned0_raw"] / (10 ** decimals0)
            uncollected1 = pos["earned1_raw"] / (10 ** decimals1)
            pending_aero = pos["emissions_earned_raw"] / 1e18
            
            # Calculate prices and ratios
            current_price = sqrt_price_to_price(sqrt_price_x96, decimals0, decimals1)
            price_lower = tick_to_price(pos["tick_lower"], decimals0, decimals1)
            price_upper = tick_to_price(pos["tick_upper"], decimals0, decimals1)
            
            value0 = amount0 * current_price
            value1 = amount1
            total_value = value0 + value1
            ratio0 = (value0 / total_value * 100) if total_value > 0 else 0
            ratio1 = (value1 / total_value * 100) if total_value > 0 else 0
            
            in_range = pos["tick_lower"] <= current_tick < pos["tick_upper"]
            
            processed_positions.append({
                "token_id": pos["token_id"],
                "pool": pool_addr,
                "pair": f"{symbol0}/{symbol1}",
                "sym0": symbol0, "dec0": decimals0, "token0_addr": token0,
                "sym1": symbol1, "dec1": decimals1,
                "fee_pct": pool_info["fee"] / 10_000,
                "staked": False,
                "gauge": pool_info["gauge"],
                "in_range": in_range,
                "current_tick": current_tick,
                "current_price": current_price,
                "tick_lower": pos["tick_lower"], "price_lower": price_lower,
                "tick_upper": pos["tick_upper"], "price_upper": price_upper,
                "liquidity": pos["liquidity"],
                "amount0": amount0, "ratio0": ratio0,
                "amount1": amount1, "ratio1": ratio1,
                "uncollected0": uncollected0,
                "uncollected1": uncollected1,
                "pending_aero": pending_aero,
            })
        
        return processed_positions
    
    def _fetch_staked_positions(self, owner: str, gauge_addresses: List[str]) -> List[Dict]:
        """Fetch staked positions using optimized multicall batching."""
        owner_cs = Web3.to_checksum_address(owner)
        # RPC: BULK — block_number for cache TTL, stale-tolerant.
        current_block = self.w3.eth.block_number
        
        # Step 1: Collect all staked token IDs
        staked_ids = []  # (token_id, gauge_addr)
        for gauge_addr in gauge_addresses:
            gauge = self.w3.eth.contract(address=Web3.to_checksum_address(gauge_addr), abi=CL_GAUGE_ABI)
            try:
                # RPC: BULK — staked token list per gauge; changes only on stake/unstake.
                token_ids = gauge.functions.stakedValues(owner_cs).call()
                time.sleep(self.call_delay)
                for token_id in token_ids:
                    staked_ids.append((token_id, gauge_addr))
            except Exception:
                continue
        
        if not staked_ids:
            return []
        
        # Step 2: Batch A - Get position data from NFPM
        pos_abi = NFPM_ABI[0]
        calls_a = [
            McCall(NFPM_ADDR, encode_call(self.w3, NFPM_ADDR, pos_abi, [token_id]), make_decoder(self.w3, pos_abi))
            for token_id, _ in staked_ids
        ]
        nfpm_results = multicall(self.w3, calls_a)
        
        # Step 3: Determine pool addresses and warm caches
        pool_map = {}  # token_id -> pool_addr
        for (token_id, _), pos_result in zip(staked_ids, nfpm_results):
            if pos_result is None:
                continue
            
            _, _, token0, token1, tick_spacing, _, _, _, _, _, _, _ = pos_result
            # RPC: BULK — getPool is fully immutable (factory deterministic).
            # Could be cached forever; currently per-call. Optimization candidate.
            pool_addr = self.factory.functions.getPool(
                Web3.to_checksum_address(token0),
                Web3.to_checksum_address(token1),
                int(tick_spacing),
            ).call()
            pool_map[token_id] = pool_addr
        
        unique_pools = list(set(pool_map.values()))
        
        # Warm caches
        warm_pool_cache(self.w3, unique_pools)
        all_tokens = []
        for pool_addr in unique_pools:
            pool_info = get_pool_info(pool_addr)
            if pool_info:
                all_tokens.extend([pool_info["token0"], pool_info["token1"]])
        warm_token_cache(self.w3, all_tokens)
        
        # Step 4: Batch B - Get slot0 and fee growth global data
        slot0_data = fetch_slot0_batch(self.w3, unique_pools, current_block)
        
        fg0_abi = next(x for x in CL_POOL_ABI if x["name"] == "feeGrowthGlobal0X128")
        fg1_abi = next(x for x in CL_POOL_ABI if x["name"] == "feeGrowthGlobal1X128")
        calls_b = []
        for pool_addr in unique_pools:
            pool_addr_cs = Web3.to_checksum_address(pool_addr)
            calls_b.append(McCall(pool_addr_cs, encode_call(self.w3, pool_addr_cs, fg0_abi, []), make_decoder(self.w3, fg0_abi)))
            calls_b.append(McCall(pool_addr_cs, encode_call(self.w3, pool_addr_cs, fg1_abi, []), make_decoder(self.w3, fg1_abi)))
        
        fg_results = multicall(self.w3, calls_b)
        fee_growth_map = {}  # pool_addr -> (fg0, fg1)
        for i, pool_addr in enumerate(unique_pools):
            fg0 = fg_results[i * 2]
            fg1 = fg_results[i * 2 + 1]
            if fg0 is not None and fg1 is not None:
                fee_growth_map[Web3.to_checksum_address(pool_addr)] = (int(fg0), int(fg1))
        
        # Step 5: Batch C - Get tick data and earned rewards
        ticks_abi = next(x for x in CL_POOL_ABI if x["name"] == "ticks")
        earned_abi = next(x for x in CL_GAUGE_ABI if x["name"] == "earned")
        calls_c = []
        
        for (token_id, gauge_addr), pos_result in zip(staked_ids, nfpm_results):
            if pos_result is None:
                continue
            
            pool_addr = Web3.to_checksum_address(pool_map.get(token_id, ""))
            tick_lower = int(pos_result[5])
            tick_upper = int(pos_result[6])
            
            # Tick data calls
            calls_c.append(McCall(pool_addr, encode_call(self.w3, pool_addr, ticks_abi, [tick_lower]), make_decoder(self.w3, ticks_abi)))
            calls_c.append(McCall(pool_addr, encode_call(self.w3, pool_addr, ticks_abi, [tick_upper]), make_decoder(self.w3, ticks_abi)))
            
            # Earned AERO call
            gauge_cs = Web3.to_checksum_address(gauge_addr)
            calls_c.append(McCall(gauge_cs, encode_call(self.w3, gauge_cs, earned_abi, [owner_cs, token_id]), make_decoder(self.w3, earned_abi)))
        
        c_results = multicall(self.w3, calls_c)
        
        # Step 6: Process results into position objects
        positions = []
        c_idx = 0
        
        for (token_id, gauge_addr), pos_result in zip(staked_ids, nfpm_results):
            if pos_result is None:
                c_idx += 3
                continue
            
            tick_lower_data = c_results[c_idx]
            tick_upper_data = c_results[c_idx + 1]
            earned_aero = c_results[c_idx + 2]
            c_idx += 3
            
            # Extract position data
            _, _, token0, token1, _, tick_lower, tick_upper, liquidity, fee_growth_inside0_last, fee_growth_inside1_last, _, _ = pos_result
            tick_lower = int(tick_lower)
            tick_upper = int(tick_upper)
            liquidity = int(liquidity)
            
            pool_addr = Web3.to_checksum_address(pool_map.get(token_id, ""))
            pool_info = get_pool_info(pool_addr)
            if not pool_info:
                continue
            
            token0_info = get_token_info(pool_info["token0"])
            token1_info = get_token_info(pool_info["token1"])
            if not token0_info or not token1_info:
                continue
            
            symbol0, decimals0 = token0_info
            symbol1, decimals1 = token1_info
            
            # Get price data
            if pool_addr not in slot0_data:
                continue
            sqrt_price_x96, current_tick = slot0_data[pool_addr]
            
            # Calculate amounts
            amount0, amount1 = get_amounts_from_liquidity(
                liquidity, sqrt_price_x96, tick_lower, tick_upper, decimals0, decimals1
            )
            
            # Calculate fees if tick data is available
            fees0, fees1 = 0.0, 0.0
            if (tick_lower_data is not None and tick_upper_data is not None and 
                pool_addr in fee_growth_map):
                
                fg0, fg1 = fee_growth_map[pool_addr]
                fees0, fees1 = calculate_fees_from_ticks(
                    liquidity, fg0, fg1, tick_lower_data, tick_upper_data,
                    tick_lower, tick_upper, current_tick,
                    int(fee_growth_inside0_last), int(fee_growth_inside1_last),
                    decimals0, decimals1
                )
            
            # Calculate prices and ratios
            current_price = sqrt_price_to_price(sqrt_price_x96, decimals0, decimals1)
            price_lower = tick_to_price(tick_lower, decimals0, decimals1)
            price_upper = tick_to_price(tick_upper, decimals0, decimals1)
            
            value0 = amount0 * current_price
            value1 = amount1
            total_value = value0 + value1
            ratio0 = (value0 / total_value * 100) if total_value > 0 else 0
            ratio1 = (value1 / total_value * 100) if total_value > 0 else 0
            
            in_range = tick_lower <= current_tick < tick_upper
            
            positions.append({
                "token_id": token_id,
                "pool": pool_addr,
                "pair": f"{symbol0}/{symbol1}",
                "sym0": symbol0, "dec0": decimals0, "token0_addr": pool_info["token0"],
                "sym1": symbol1, "dec1": decimals1, "token1_addr": pool_info["token1"],
                "fee_pct": pool_info["fee"] / 10_000,
                "staked": True,
                "gauge": gauge_addr,
                "in_range": in_range,
                "current_tick": current_tick,
                "current_price": current_price,
                "tick_lower": tick_lower, "price_lower": price_lower,
                "tick_upper": tick_upper, "price_upper": price_upper,
                "liquidity": liquidity,
                "amount0": amount0, "ratio0": ratio0,
                "amount1": amount1, "ratio1": ratio1,
                "uncollected0": fees0,
                "uncollected1": fees1,
                "pending_aero": int(earned_aero or 0) / 1e18,
            })
        
        return positions
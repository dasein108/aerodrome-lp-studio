"""
Sugar contract client for optimized unstaked position fetching
──────────────────────────────────────────────────────────────

Sugar pre-computes all position data in a single call, eliminating
hundreds of RPC calls for unstaked positions.
"""

import time
from typing import List, Dict
from web3 import Web3
from .multicall import CALL_DELAY

SUGAR_ADDR = Web3.to_checksum_address("0xa7638d351040e2adce3eca81b07132c5df4b99bd")

SUGAR_ABI = [{
    "name": "positions", 
    "type": "function", 
    "stateMutability": "view",
    "inputs": [
        {"name": "_limit",   "type": "uint256"},
        {"name": "_offset",  "type": "uint256"}, 
        {"name": "_account", "type": "address"},
    ],
    "outputs": [{"type": "tuple[]", "components": [
        {"name": "id",               "type": "uint256"},
        {"name": "lp",               "type": "address"},
        {"name": "liquidity",        "type": "uint256"},
        {"name": "staked",           "type": "uint256"},
        {"name": "amount0",          "type": "uint256"},
        {"name": "amount1",          "type": "uint256"},
        {"name": "staked0",          "type": "uint256"},
        {"name": "staked1",          "type": "uint256"},
        {"name": "unstaked_earned0", "type": "uint256"},
        {"name": "unstaked_earned1", "type": "uint256"},
        {"name": "emissions_earned", "type": "uint256"},
        {"name": "tick_lower",       "type": "int24"},
        {"name": "tick_upper",       "type": "int24"},
        {"name": "sqrt_ratio_lower", "type": "uint160"},
        {"name": "sqrt_ratio_upper", "type": "uint160"},
    ]}],
}]


class SugarClient:
    """Optimized client for Sugar contract position fetching."""
    
    def __init__(self, w3: Web3):
        self.w3 = w3
        self.sugar = w3.eth.contract(address=SUGAR_ADDR, abi=SUGAR_ABI)
    
    def get_unstaked_positions(self, owner: str, limit: int = 2000) -> List[Dict]:
        """
        Fetch all unstaked positions for owner via Sugar.
        Sugar pre-computes amounts and fees, eliminating individual RPC calls.
        """
        owner_cs = Web3.to_checksum_address(owner)
        positions = []
        offset = 0
        
        while True:
            batch = self.sugar.functions.positions(limit, offset, owner_cs).call()
            time.sleep(CALL_DELAY)
            
            if not batch:
                break
            
            for p in batch:
                (tid, pool_addr, liq, staked_liq,
                 a0_raw, a1_raw, s0_raw, s1_raw,
                 earned0, earned1, emissions_earned,
                 tick_lo, tick_hi, _, _) = p
                
                # Skip empty or staked positions (staked handled separately)
                if liq == 0 or staked_liq > 0:
                    continue
                
                positions.append({
                    "token_id": tid,
                    "pool_addr": Web3.to_checksum_address(pool_addr),
                    "liquidity": liq,
                    "tick_lower": tick_lo,
                    "tick_upper": tick_hi,
                    "amount0_raw": a0_raw,
                    "amount1_raw": a1_raw,
                    "earned0_raw": earned0,
                    "earned1_raw": earned1,
                    "emissions_earned_raw": emissions_earned,
                    "staked": False,
                })
            
            offset += len(batch)
            if len(batch) < 100:  # Sugar MAX_POSITIONS hard cap
                break
        
        return positions
"""
Intelligent caching system for Aerodrome data
──────────────────────────────────────────────

Two-tier caching:
1. Static cache: token metadata, pool config (never expires)
2. TTL cache: slot0 data with block-number expiration
3. Persistent cache: pool display names in JSON file (survives restarts)
"""

import json
import logging
import os
import time
from pathlib import Path
from typing import Dict, Tuple, List, Optional
from web3 import Web3
from .multicall import multicall, encode_call, make_decoder, McCall

logger = logging.getLogger(__name__)

# Cache TTL
SLOT0_TTL_BLOCKS = 5  # Re-fetch slot0 if older than 5 blocks (~10s on Base)

# Static caches (never expire)
_token_cache: Dict[str, Tuple[str, int]] = {}  # addr → (symbol, decimals)
_pool_cache: Dict[str, Dict] = {}  # pool_addr → {token0, token1, fee, gauge}

# TTL cache
_slot0_cache: Dict[str, Tuple[int, int, int]] = {}  # pool_addr → (sqrt_price, tick, block)


def warm_token_cache(w3: Web3, addresses: List[str]) -> None:
    """Batch-fetch symbol + decimals for multiple tokens."""
    erc20_abi = [
        {"name": "symbol", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "string"}]},
        {"name": "decimals", "type": "function", "stateMutability": "view", 
         "inputs": [], "outputs": [{"type": "uint8"}]},
    ]
    
    sym_abi = erc20_abi[0]
    dec_abi = erc20_abi[1]
    
    calls = []
    targets = []
    
    for addr in addresses:
        addr_cs = Web3.to_checksum_address(addr)
        if addr_cs in _token_cache:
            continue
        
        targets.append(addr_cs)
        calls.append(McCall(addr_cs, encode_call(w3, addr_cs, sym_abi, []), make_decoder(w3, sym_abi)))
        calls.append(McCall(addr_cs, encode_call(w3, addr_cs, dec_abi, []), make_decoder(w3, dec_abi)))
    
    if not calls:
        return
    
    results = multicall(w3, calls)
    
    for i, addr in enumerate(targets):
        symbol = results[i * 2]
        decimals = results[i * 2 + 1]
        if symbol is not None and decimals is not None:
            _token_cache[addr] = (symbol, int(decimals))


def warm_pool_cache(w3: Web3, pool_addresses: List[str]) -> None:
    """Batch-fetch token0/token1/fee/gauge for multiple pools."""
    pool_abi = [
        {"name": "token0", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "address"}]},
        {"name": "token1", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "address"}]},
        {"name": "fee", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint24"}]},
        {"name": "gauge", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "address"}]},
    ]
    
    calls = []
    targets = []
    
    for addr in pool_addresses:
        addr_cs = Web3.to_checksum_address(addr)
        if addr_cs in _pool_cache:
            continue
        
        targets.append(addr_cs)
        for abi_entry in pool_abi:
            calls.append(McCall(addr_cs, encode_call(w3, addr_cs, abi_entry, []), make_decoder(w3, abi_entry)))
    
    if not calls:
        return
    
    results = multicall(w3, calls)
    
    for i, addr in enumerate(targets):
        token0 = results[i * 4]
        token1 = results[i * 4 + 1]
        fee = results[i * 4 + 2]
        gauge = results[i * 4 + 3]
        
        if all(x is not None for x in (token0, token1, fee, gauge)):
            _pool_cache[addr] = {
                "token0": token0,
                "token1": token1,
                "fee": int(fee),
                "gauge": gauge,
            }


def fetch_slot0_batch(w3: Web3, pool_addresses: List[str], current_block: int) -> Dict[str, Tuple[int, int]]:
    """Batch-fetch slot0 for pools with TTL caching."""
    slot0_abi = {
        "name": "slot0", "type": "function", "stateMutability": "view",
        "inputs": [], "outputs": [
            {"name": "sqrtPriceX96", "type": "uint160"},
            {"name": "tick", "type": "int24"},
            {"name": "observationIndex", "type": "uint16"},
            {"name": "observationCardinality", "type": "uint16"},
            {"name": "observationCardinalityNext", "type": "uint16"},
            {"name": "unlocked", "type": "bool"},
        ]
    }
    
    to_fetch = []
    for addr in pool_addresses:
        addr_cs = Web3.to_checksum_address(addr)
        cached = _slot0_cache.get(addr_cs)
        
        # Check if cache is stale
        if cached is None or (current_block - cached[2]) > SLOT0_TTL_BLOCKS:
            to_fetch.append(addr_cs)
    
    if to_fetch:
        calls = [
            McCall(addr, encode_call(w3, addr, slot0_abi, []), make_decoder(w3, slot0_abi))
            for addr in to_fetch
        ]
        results = multicall(w3, calls)
        
        for addr, result in zip(to_fetch, results):
            if result is not None:
                sqrt_price_x96, tick = result[0], result[1]
                _slot0_cache[addr] = (sqrt_price_x96, tick, current_block)
    
    # Return current cache data
    return {
        addr: (_slot0_cache[Web3.to_checksum_address(addr)][0], _slot0_cache[Web3.to_checksum_address(addr)][1])
        for addr in pool_addresses
        if Web3.to_checksum_address(addr) in _slot0_cache
    }


def get_token_info(address: str) -> Optional[Tuple[str, int]]:
    """Get cached token info (symbol, decimals)."""
    return _token_cache.get(Web3.to_checksum_address(address))


def get_pool_info(address: str) -> Optional[Dict]:
    """Get cached pool info {token0, token1, fee, gauge}."""
    return _pool_cache.get(Web3.to_checksum_address(address))


def clear_slot0_cache():
    """Clear slot0 cache (for testing or manual refresh)."""
    global _slot0_cache
    _slot0_cache.clear()


def get_cache_stats() -> Dict[str, int]:
    """Get cache statistics for debugging."""
    return {
        "tokens_cached": len(_token_cache),
        "pools_cached": len(_pool_cache),
        "slot0_cached": len(_slot0_cache),
        "pool_names_cached": len(_pool_name_cache),
    }


# ─── Pool Display Name Cache (persistent) ────────────────────────────────────

_POOL_NAME_CACHE_FILE = Path.home() / ".cache" / "aerodrome" / "pool_names.json"
_pool_name_cache: Dict[str, str] = {}  # pool_addr → "WETH/cbBTC CL100"
_pool_name_cache_loaded = False

_TICK_SPACING_ABI = {
    "name": "tickSpacing", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "int24"}],
}
_TOKEN0_ABI = {
    "name": "token0", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "address"}],
}
_TOKEN1_ABI = {
    "name": "token1", "type": "function", "stateMutability": "view",
    "inputs": [], "outputs": [{"type": "address"}],
}


def _load_pool_name_cache():
    """Load persistent pool name cache from disk."""
    global _pool_name_cache, _pool_name_cache_loaded
    if _pool_name_cache_loaded:
        return
    _pool_name_cache_loaded = True
    if _POOL_NAME_CACHE_FILE.exists():
        try:
            _pool_name_cache = json.loads(_POOL_NAME_CACHE_FILE.read_text())
        except Exception:
            _pool_name_cache = {}


def _save_pool_name_cache():
    """Persist pool name cache to disk."""
    try:
        _POOL_NAME_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _POOL_NAME_CACHE_FILE.write_text(json.dumps(_pool_name_cache, indent=2))
    except Exception as e:
        logger.debug("Could not save pool name cache: %s", e)


def resolve_pool_names(w3: Web3, pool_addresses: List[str]) -> Dict[str, str]:
    """Resolve human-readable display names for pool addresses.

    Returns dict of pool_addr → "TOKEN0/TOKEN1 CL{tickSpacing}".
    Uses persistent JSON cache — only queries on-chain for unknown pools.
    """
    _load_pool_name_cache()

    # Find pools not in cache
    unknown = []
    for addr in pool_addresses:
        addr_cs = Web3.to_checksum_address(addr)
        if addr_cs not in _pool_name_cache:
            unknown.append(addr_cs)

    if unknown:
        # Batch query: token0 + token1 + tickSpacing per pool
        calls = []
        for addr in unknown:
            calls.append(McCall(addr, encode_call(w3, addr, _TOKEN0_ABI, []), make_decoder(w3, _TOKEN0_ABI)))
            calls.append(McCall(addr, encode_call(w3, addr, _TOKEN1_ABI, []), make_decoder(w3, _TOKEN1_ABI)))
            calls.append(McCall(addr, encode_call(w3, addr, _TICK_SPACING_ABI, []), make_decoder(w3, _TICK_SPACING_ABI)))

        results = multicall(w3, calls)

        # Collect token addresses for symbol resolution
        token_addrs = set()
        pool_data = []
        for i, addr in enumerate(unknown):
            t0 = results[i * 3]
            t1 = results[i * 3 + 1]
            ts = results[i * 3 + 2]
            if t0 and t1:
                t0_cs = Web3.to_checksum_address(t0)
                t1_cs = Web3.to_checksum_address(t1)
                token_addrs.add(t0_cs)
                token_addrs.add(t1_cs)
                pool_data.append((addr, t0_cs, t1_cs, int(ts) if ts else 0))
            else:
                pool_data.append((addr, None, None, 0))

        # Warm token cache for symbols
        if token_addrs:
            warm_token_cache(w3, list(token_addrs))

        # Build display names
        dirty = False
        for addr, t0, t1, ts in pool_data:
            if t0 and t1:
                sym0 = (_token_cache.get(t0) or ("???", 18))[0]
                sym1 = (_token_cache.get(t1) or ("???", 18))[0]
                if ts > 0:
                    name = f"{sym0}/{sym1} CL{ts}"
                else:
                    name = f"{sym0}/{sym1}"
            else:
                name = addr[:10] + "..."
            _pool_name_cache[addr] = name
            dirty = True

        if dirty:
            _save_pool_name_cache()
            logger.info("Resolved %d new pool names (total cached: %d)", len(unknown), len(_pool_name_cache))

    # Return requested names
    return {
        Web3.to_checksum_address(addr): _pool_name_cache.get(Web3.to_checksum_address(addr), addr[:10] + "...")
        for addr in pool_addresses
    }


def get_pool_display_name(w3: Web3, pool_address: str) -> str:
    """Get display name for a single pool. Uses cache."""
    names = resolve_pool_names(w3, [pool_address])
    return names.get(Web3.to_checksum_address(pool_address), pool_address[:10] + "...")
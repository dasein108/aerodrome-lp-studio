"""
Multicall3 optimization for Aerodrome position fetching
─────────────────────────────────────────────────────

Batches multiple RPC calls into single eth_call for massive performance gains.
"""

import time
from dataclasses import dataclass
from typing import List, Optional, Callable
from web3 import Web3

MULTICALL3_ADDR = Web3.to_checksum_address("0xcA11bde05977b3631167028862bE2a173976CA11")
CALL_DELAY = 0.1  # Delay between batches

MULTICALL3_ABI = [{
    "name": "aggregate3",
    "type": "function", 
    "stateMutability": "payable",
    "inputs": [{"components": [
        {"name": "target",        "type": "address"},
        {"name": "allowFailure",  "type": "bool"},
        {"name": "callData",      "type": "bytes"},
    ], "name": "calls", "type": "tuple[]"}],
    "outputs": [{"components": [
        {"name": "success",      "type": "bool"},
        {"name": "returnData",   "type": "bytes"},
    ], "name": "returnData", "type": "tuple[]"}],
}]


@dataclass
class McCall:
    """One call in a multicall3 batch."""
    target: str
    calldata: bytes
    decoder: Callable[[bytes], any]


def multicall(w3: Web3, calls: List[McCall]) -> List[Optional[any]]:
    """Execute all calls in a single eth_call via Multicall3. Returns decoded results."""
    if not calls:
        return []
    
    mc = w3.eth.contract(address=MULTICALL3_ADDR, abi=MULTICALL3_ABI)
    raw = mc.functions.aggregate3([
        (c.target, True, c.calldata) for c in calls
    ]).call()
    
    results = []
    for (success, data), call in zip(raw, calls):
        if success and data:
            try:
                results.append(call.decoder(data))
            except Exception:
                results.append(None)
        else:
            results.append(None)
    
    time.sleep(CALL_DELAY)
    return results


def encode_call(w3: Web3, contract_addr: str, abi_entry: dict, args: List = None) -> bytes:
    """ABI-encode a single function call's calldata."""
    fn_name = abi_entry["name"]
    in_types = [i["type"] for i in abi_entry.get("inputs", [])]
    selector = w3.keccak(text=f"{fn_name}({','.join(in_types)})")[:4]
    
    if args:
        encoded = w3.codec.encode(in_types, args)
    else:
        encoded = b""
    
    return selector + encoded


def make_decoder(w3: Web3, abi_entry: dict) -> Callable[[bytes], any]:
    """Create decoder function for ABI entry."""
    out_types = [o["type"] for o in abi_entry.get("outputs", [])]
    
    def decode(data: bytes):
        result = w3.codec.decode(out_types, data)
        return result[0] if len(result) == 1 else result
    
    return decode
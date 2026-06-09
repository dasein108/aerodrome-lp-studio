"""USD price helpers for Base tokens.

On-chain QuoterV2 lookups (WETH/AERO/cbBTC/stables) with a DexScreener fallback
for long-tail tokens. Used by the executor and gauge monitor to value AERO
rewards, IL, and gas in USD. Read-only price oracle — never tx-critical.
"""

import logging

from web3 import Web3

from .contracts import TOKEN_ADDRESSES

logger = logging.getLogger(__name__)

_STABLECOINS = {
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",  # USDC
    "0x50c5725949a6f0c72e6c4a641f24049a917db0cb",  # DAI
    "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca",  # USDbC
    "0x820c137fa70c8691f0e44dc420a5e53c168921ee",  # DOLA
    "0x4200000000000000000000000000000000000007",  # USDT (bridged)
}

# QuoterV2 ABI for on-chain price lookups
_QUOTER_ADDR = "0x254cF9E1E6e233aa1AC962CB9B05b2cfeAaE15b0"
_QUOTER_ABI = [
    {
        "name": "quoteExactInputSingle",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {
                "name": "params",
                "type": "tuple",
                "components": [
                    {"name": "tokenIn", "type": "address"},
                    {"name": "tokenOut", "type": "address"},
                    {"name": "amountIn", "type": "uint256"},
                    {"name": "tickSpacing", "type": "int24"},
                    {"name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
            }
        ],
        "outputs": [
            {"name": "amountOut", "type": "uint256"},
            {"name": "sqrtPriceX96After", "type": "uint160"},
            {"name": "initializedTicksCrossed", "type": "uint32"},
            {"name": "gasEstimate", "type": "uint256"},
        ],
    }
]


def _quote_token_price(
    w3: Web3, token_addr: str, decimals: int, tick_spacings: list[int] | None = None
) -> float:
    """Get USD price for a single token via QuoterV2. Returns 0 on failure."""
    usdc = Web3.to_checksum_address(TOKEN_ADDRESSES["USDC"])
    token_cs = Web3.to_checksum_address(token_addr)
    quoter = w3.eth.contract(
        address=Web3.to_checksum_address(_QUOTER_ADDR), abi=_QUOTER_ABI
    )
    amount_in = 10**decimals

    best_price = 0.0
    for tick_spacing in tick_spacings or [100, 200]:
        try:
            # RPC: BULK — QuoterV2 simulated swap for USD price oracle.
            # Price feeds gas-cost / IL / display calculations only — not
            # tx critical. WETH and cbBTC USD prices are also available
            # from Bybit mark price (offload candidate).
            result = quoter.functions.quoteExactInputSingle(
                (token_cs, usdc, amount_in, tick_spacing, 0)
            ).call()
            price = result[0] / 1e6
            if price > best_price:
                best_price = price
        except Exception:
            continue
    return best_price


def _warm_price_cache(w3: Web3, price_cache: dict) -> None:
    """Fetch prices for WETH and AERO once, cache them.

    Only makes 2 RPC calls total. Unknown tokens default to 0.
    Re-warms if WETH price is 0 (transient RPC failure on prior call).
    """
    weth_key = TOKEN_ADDRESSES["WETH"].lower()
    if price_cache and price_cache.get(weth_key, 0) > 0:
        return  # Already warmed with valid prices

    # Stablecoins
    for addr in _STABLECOINS:
        price_cache[addr] = 1.0

    # WETH price
    weth_addr = TOKEN_ADDRESSES["WETH"].lower()
    weth_price = _quote_token_price(w3, weth_addr, 18)
    price_cache[weth_addr] = weth_price
    logger.info("WETH price: $%.2f", weth_price)

    # AERO price — CL100 is the deep liquid pool, CL200 can be manipulated
    aero_addr = TOKEN_ADDRESSES["AERO"].lower()
    aero_price = _quote_token_price(w3, aero_addr, 18, [100, 2000, 200])
    if aero_price == 0 and weth_price > 0:
        # Try AERO → WETH → USDC
        weth = Web3.to_checksum_address(TOKEN_ADDRESSES["WETH"])
        quoter = w3.eth.contract(
            address=Web3.to_checksum_address(_QUOTER_ADDR), abi=_QUOTER_ABI
        )
        for ts in [200, 100, 2000]:
            try:
                result = quoter.functions.quoteExactInputSingle(
                    (Web3.to_checksum_address(aero_addr), weth, 10**18, ts, 0)
                ).call()
                weth_out = result[0] / 1e18
                aero_price = weth_out * weth_price
                if aero_price > 0:
                    break
            except Exception:
                continue
    price_cache[aero_addr] = aero_price
    logger.info("AERO price: $%.4f", aero_price)

    # cbBTC price
    cbbtc_addr = TOKEN_ADDRESSES["cbBTC"].lower()
    cbbtc_price = _quote_token_price(w3, cbbtc_addr, 8)
    if cbbtc_price > 0:
        price_cache[cbbtc_addr] = cbbtc_price
        logger.info("cbBTC price: $%.2f", cbbtc_price)


def _fetch_dexscreener_price(token_addr: str) -> float:
    """Fetch USD price from DexScreener API for any Base token."""
    import requests

    addr_cs = Web3.to_checksum_address(token_addr)
    try:
        resp = requests.get(
            f"https://api.dexscreener.com/latest/dex/tokens/{addr_cs}",
            timeout=8,
        )
        if resp.status_code != 200:
            return 0.0
        pairs = resp.json().get("pairs", [])
        # Pick highest-liquidity Base pair
        base_pairs = [
            p for p in pairs if p.get("chainId") == "base" and p.get("priceUsd")
        ]
        if not base_pairs:
            return 0.0
        base_pairs.sort(
            key=lambda p: float(p.get("liquidity", {}).get("usd", 0) or 0), reverse=True
        )
        return float(base_pairs[0]["priceUsd"])
    except Exception as e:
        logger.debug("DexScreener price fetch failed for %s: %s", token_addr[:10], e)
        return 0.0


def _get_token_price_usd(w3: Web3, token_addr: str, price_cache: dict) -> float:
    """Get USD price for a token. Uses cache, then on-chain quoter, then DexScreener."""
    _warm_price_cache(w3, price_cache)

    addr_lower = token_addr.lower()
    if addr_lower in price_cache:
        return price_cache[addr_lower]

    # Unknown token — try DexScreener for long-tail token pricing.
    price = _fetch_dexscreener_price(token_addr)
    if price > 0:
        logger.info("DexScreener price for %s: $%.6f", token_addr[:10], price)
        price_cache[addr_lower] = price
        return price

    logger.debug("No price found for %s (on-chain + DexScreener)", token_addr[:10])
    price_cache[addr_lower] = 0.0
    return 0.0

"""
Concentrated Liquidity math utilities for Aerodrome.

Delegates core V3 math to the shared aero_lp.math module.
Keeps Aerodrome-specific helpers (price display, formatting) here.
"""

# Re-export shared math that Aerodrome modules import from here
from ..math.tick_math import Q96, Q128, U256_WRAP, tick_to_price_decimals as tick_to_price, sqrt_price_to_price_decimals as sqrt_price_to_price
from ..math.liquidity_math import amounts_from_liquidity_decimals as get_amounts_from_liquidity
from ..math.fee_math import calculate_fees_from_ticks

# Public surface — these are intentional re-exports consumed by other aerodrome modules.
__all__ = [
    "Q96", "Q128", "U256_WRAP", "tick_to_price", "sqrt_price_to_price",
    "get_amounts_from_liquidity", "calculate_fees_from_ticks",
    "should_invert_price_display", "format_price",
]


def should_invert_price_display(token0_addr: str) -> bool:
    """Determine if price should be inverted for better readability."""
    from web3 import Web3

    stablecoins = {
        Web3.to_checksum_address("0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"),  # USDC
        Web3.to_checksum_address("0xd9aAEc86B65D86f6A7B5B1b0c42FFA531710b6CA"),  # USDbC
        Web3.to_checksum_address("0x50c5725949A6F0c72E6C4a641F24049A917DB0Cb"),  # DAI
        Web3.to_checksum_address("0xfde4C96c8593536E31F229EA8f37b2ADa2699bb2"),  # USDT
    }
    return Web3.to_checksum_address(token0_addr) in stablecoins


def format_price(price: float, invert: bool, symbol0: str, symbol1: str) -> str:
    """Format price with appropriate precision and labels."""
    if invert:
        display_price = 1.0 / price if price > 0 else 0.0
        label = f"{symbol0}/{symbol1}"
    else:
        display_price = price
        label = f"{symbol1}/{symbol0}"

    if display_price >= 1000:
        formatted = f"{display_price:,.2f}"
    elif display_price >= 1:
        formatted = f"{display_price:.4f}"
    else:
        formatted = f"{display_price:.8f}"

    return f"{formatted} {label}"

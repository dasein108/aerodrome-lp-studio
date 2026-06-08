"""Tick/price conversion utilities for Uniswap V3 compatible protocols."""

import math as _math

Q96 = 2 ** 96
Q128 = 2 ** 128
U256_WRAP = 2 ** 256


def tick_to_sqrt_price_x96(tick: int) -> int:
    return int((1.0001 ** (tick / 2)) * Q96)


def tick_to_price(tick: int) -> float:
    """Convert tick to raw price ratio (no decimal adjustment)."""
    return 1.0001 ** tick


def price_to_tick(price: float) -> int:
    """Convert raw price ratio to tick."""
    return int(_math.log(price) / _math.log(1.0001))


def sqrt_price_x96_to_price(sqrt_price_x96: int) -> float:
    """Convert sqrtPriceX96 to raw price ratio (no decimal adjustment)."""
    sqrt_price = sqrt_price_x96 / Q96
    return sqrt_price * sqrt_price


def sqrt_price_x96_to_float(sqrt_price_x96: int) -> float:
    """Convert sqrtPriceX96 to float sqrt price."""
    return sqrt_price_x96 / Q96


# Decimal-aware versions (for display / multi-token precision)

def tick_to_price_decimals(tick: int, decimals0: int, decimals1: int) -> float:
    """Convert tick to human-readable price (token1 per token0) with decimal adjustment."""
    return (1.0001 ** tick) * (10 ** decimals0) / (10 ** decimals1)


def sqrt_price_to_price_decimals(sqrt_price_x96: int, decimals0: int, decimals1: int) -> float:
    """Convert sqrtPriceX96 to human-readable price with decimal adjustment."""
    return (sqrt_price_x96 / Q96) ** 2 * (10 ** decimals0) / (10 ** decimals1)

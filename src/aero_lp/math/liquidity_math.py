"""Liquidity/amount calculations for concentrated liquidity positions."""

import math as _math
from typing import Tuple

from .tick_math import sqrt_price_x96_to_float


def amounts_from_liquidity(
    liquidity: int,
    sqrt_price_x96: int,
    sqrt_lower_x96: int,
    sqrt_upper_x96: int,
) -> Tuple[float, float]:
    """Calculate raw token amounts from liquidity (no decimal adjustment).

    Returns (amount0, amount1) in raw units.
    """
    sqrt_price = sqrt_price_x96_to_float(sqrt_price_x96)
    sqrt_lower = sqrt_price_x96_to_float(sqrt_lower_x96)
    sqrt_upper = sqrt_price_x96_to_float(sqrt_upper_x96)

    if sqrt_price <= sqrt_lower:
        amount0 = liquidity * (sqrt_upper - sqrt_lower) / (sqrt_lower * sqrt_upper)
        amount1 = 0.0
    elif sqrt_price >= sqrt_upper:
        amount0 = 0.0
        amount1 = liquidity * (sqrt_upper - sqrt_lower)
    else:
        amount0 = liquidity * (sqrt_upper - sqrt_price) / (sqrt_price * sqrt_upper)
        amount1 = liquidity * (sqrt_price - sqrt_lower)

    return amount0, amount1


def amounts_from_liquidity_decimals(
    liquidity: int,
    sqrt_price_x96: int,
    tick_lower: int,
    tick_upper: int,
    decimals0: int,
    decimals1: int,
) -> Tuple[float, float]:
    """Calculate human-readable token amounts with decimal adjustment.

    Uses tick values instead of sqrtPriceX96 for range bounds.
    Returns (amount0, amount1) in human-readable units.
    """
    sp = sqrt_price_x96 / (2 ** 96)
    sa = _math.sqrt(1.0001 ** tick_lower)
    sb = _math.sqrt(1.0001 ** tick_upper)
    liq = float(liquidity)

    if sp <= sa:
        raw0 = liq * (sb - sa) / (sa * sb)
        raw1 = 0.0
    elif sp >= sb:
        raw0 = 0.0
        raw1 = liq * (sb - sa)
    else:
        raw0 = liq * (sb - sp) / (sp * sb)
        raw1 = liq * (sp - sa)

    return raw0 / (10 ** decimals0), raw1 / (10 ** decimals1)

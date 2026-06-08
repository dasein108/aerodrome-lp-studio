"""Options-style Greeks for concentrated liquidity positions."""

from .tick_math import sqrt_price_x96_to_float
from typing import Tuple


def compute_greeks(
    liquidity: int,
    sqrt_price_x96: int,
    sqrt_lower_x96: int,
    sqrt_upper_x96: int,
    decimals0: int,
    price_scale: float,
    in_range: bool,
) -> Tuple[float, float]:
    """Compute delta and gamma for a CL position.

    Returns (delta, gamma) scaled by decimals and price.
    """
    sqrt_price = sqrt_price_x96_to_float(sqrt_price_x96)
    sqrt_lower = sqrt_price_x96_to_float(sqrt_lower_x96)
    sqrt_upper = sqrt_price_x96_to_float(sqrt_upper_x96)

    if in_range:
        delta_raw = liquidity * (sqrt_upper - sqrt_price) / (sqrt_price * sqrt_upper)
        gamma_raw = -liquidity / (2 * (sqrt_price ** 3))
    elif sqrt_price <= sqrt_lower:
        delta_raw = liquidity * (sqrt_upper - sqrt_lower) / (sqrt_lower * sqrt_upper)
        gamma_raw = 0.0
    else:
        delta_raw = 0.0
        gamma_raw = 0.0

    scale = 10 ** decimals0
    delta = delta_raw / scale
    gamma = (gamma_raw / scale) / price_scale
    return delta, gamma


def vega_proxy(gamma: float, price: float, sigma: float) -> float:
    """Estimate vega-like sensitivity from gamma, price, and volatility."""
    return gamma * (price ** 2) * sigma

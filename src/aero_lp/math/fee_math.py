"""Fee calculation for Uniswap V3 / Aerodrome concentrated liquidity positions."""

from typing import Tuple
from .tick_math import Q128, U256_WRAP


def calculate_fees_from_ticks(
    liquidity: int,
    fee_growth_global0: int,
    fee_growth_global1: int,
    tick_lower_data: Tuple,
    tick_upper_data: Tuple,
    tick_lower: int,
    tick_upper: int,
    current_tick: int,
    fee_growth_inside0_last: int,
    fee_growth_inside1_last: int,
    decimals0: int,
    decimals1: int,
) -> Tuple[float, float]:
    """Calculate uncollected fees using proper tick accounting.

    Args:
        tick_lower_data/tick_upper_data: Tick info tuples where indices [3],[4]
            are feeGrowthOutside0X128 and feeGrowthOutside1X128.
    """
    fee_outside0_lower = int(tick_lower_data[3])
    fee_outside1_lower = int(tick_lower_data[4])
    fee_outside0_upper = int(tick_upper_data[3])
    fee_outside1_upper = int(tick_upper_data[4])

    if current_tick >= tick_lower:
        fee_below0 = fee_outside0_lower
        fee_below1 = fee_outside1_lower
    else:
        fee_below0 = (fee_growth_global0 - fee_outside0_lower) % U256_WRAP
        fee_below1 = (fee_growth_global1 - fee_outside1_lower) % U256_WRAP

    if current_tick < tick_upper:
        fee_above0 = fee_outside0_upper
        fee_above1 = fee_outside1_upper
    else:
        fee_above0 = (fee_growth_global0 - fee_outside0_upper) % U256_WRAP
        fee_above1 = (fee_growth_global1 - fee_outside1_upper) % U256_WRAP

    fee_inside0 = (fee_growth_global0 - fee_below0 - fee_above0) % U256_WRAP
    fee_inside1 = (fee_growth_global1 - fee_below1 - fee_above1) % U256_WRAP

    fees0_raw = liquidity * ((fee_inside0 - fee_growth_inside0_last) % U256_WRAP) // Q128
    fees1_raw = liquidity * ((fee_inside1 - fee_growth_inside1_last) % U256_WRAP) // Q128

    return fees0_raw / (10 ** decimals0), fees1_raw / (10 ** decimals1)

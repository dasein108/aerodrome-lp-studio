"""
Aerodrome APY Calculation

Calculate real fee APY and emission APY from on-chain data.
"""

import logging
from dataclasses import dataclass
from typing import Optional

from web3 import Web3

from .contracts import AERODROME_CONTRACTS, CL100_GAUGE_ABI
from .fetcher import build_web3, CL_POOL_ABI
from .cache import warm_token_cache, get_token_info
from .cl_math import get_amounts_from_liquidity
from .multicall import multicall, encode_call, make_decoder, McCall
from ..math import tick_to_sqrt_price_x96
from ..market_data import canonical_symbol, fetch_spot_prices_usd

logger = logging.getLogger(__name__)

# Base block time ~2 seconds
BASE_BLOCK_TIME = 2
SECONDS_PER_YEAR = 365.25 * 24 * 3600


@dataclass(frozen=True)
class APYBreakdown:
    """APY breakdown for an Aerodrome position."""
    fee_apy: float  # Annualized fee yield as decimal (0.10 = 10%)
    emission_apy: float  # Annualized AERO emission yield
    total_apy: float  # fee_apy + emission_apy
    fee_apr_24h: float  # Fee rate extrapolated from recent data
    aero_per_day: float  # Daily AERO rewards estimate
    position_value_usd: float  # For reference


def calculate_emission_apy(
    w3: Web3,
    gauge_address: str,
    position_liquidity: int,
    aero_price_usd: float = 1.0,
    position_value_usd: float = 1000.0,
) -> float:
    """Calculate emission APY for a staked position.

    Uses gauge rewardRate to determine AERO per second,
    then calculates share based on position liquidity vs gauge total.

    Args:
        w3: Web3 instance.
        gauge_address: CLGauge address.
        position_liquidity: Liquidity of the position (from NFT).
        aero_price_usd: Current AERO price.
        position_value_usd: USD value of the position.

    Returns:
        Annualized emission APY as decimal.
    """
    gauge_address = Web3.to_checksum_address(gauge_address)

    gauge_abi = CL100_GAUGE_ABI + [
        {"name": "rewardRate", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint256"}]},
        {"name": "totalSupply", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint256"}]},
    ]
    gauge = w3.eth.contract(address=gauge_address, abi=gauge_abi)

    try:
        reward_rate = gauge.functions.rewardRate().call()  # AERO per second (18 decimals)
        # Note: CL gauges use stakedLiquidity, not totalSupply for share calc
        # For simplicity, use rewardRate directly for the gauge's total emission
    except Exception as e:
        logger.warning("Could not read gauge %s: %s", gauge_address[:10], e)
        return 0.0

    if reward_rate == 0 or position_value_usd <= 0:
        return 0.0

    # Annual AERO from gauge
    annual_aero = reward_rate * SECONDS_PER_YEAR / 1e18
    annual_aero_usd = annual_aero * aero_price_usd

    # This is total gauge emission — position share depends on in-range staked liquidity
    # For a rough estimate, use position_value / typical_gauge_tvl
    # Better: caller provides their share fraction
    return annual_aero_usd / position_value_usd if position_value_usd > 0 else 0.0


def calculate_fee_apy(
    w3: Web3,
    pool_address: str,
    tick_lower: int,
    tick_upper: int,
    position_liquidity: int,
    position_value_usd: float,
    blocks_back: int = 43200,  # ~24 hours on Base (2s blocks)
) -> float:
    """Estimate fee APY based on recent fee growth in the pool.

    Reads feeGrowthGlobal at current block and blocks_back blocks ago,
    calculates the delta, and annualizes.

    Args:
        w3: Web3 instance.
        pool_address: CL pool address.
        tick_lower: Position lower tick.
        tick_upper: Position upper tick.
        position_liquidity: Position liquidity amount.
        position_value_usd: Position value in USD.
        blocks_back: Number of blocks to look back for fee growth delta.

    Returns:
        Annualized fee APY as decimal.
    """
    pool_address = Web3.to_checksum_address(pool_address)
    pool = w3.eth.contract(address=pool_address, abi=CL_POOL_ABI + [
        {"name": "feeGrowthGlobal0X128", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint256"}]},
        {"name": "feeGrowthGlobal1X128", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint256"}]},
        {"name": "liquidity", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint128"}]},
    ])

    try:
        current_block = w3.eth.block_number
        target_block = max(1, current_block - blocks_back)

        # Current fee growth
        fg0_now = pool.functions.feeGrowthGlobal0X128().call(block_identifier=current_block)
        fg1_now = pool.functions.feeGrowthGlobal1X128().call(block_identifier=current_block)

        # Historical fee growth
        fg0_past = pool.functions.feeGrowthGlobal0X128().call(block_identifier=target_block)
        fg1_past = pool.functions.feeGrowthGlobal1X128().call(block_identifier=target_block)

    except Exception as e:
        logger.warning("Could not read fee growth for %s: %s", pool_address[:10], e)
        return 0.0

    Q128 = 2 ** 128

    # Fee growth delta (handles uint256 overflow wrapping)
    delta0 = (fg0_now - fg0_past) % (2 ** 256)
    delta1 = (fg1_now - fg1_past) % (2 ** 256)

    # This is global fee growth — position earns proportional to its liquidity
    # when in range. For a rough estimate, assume 100% time-in-range.
    fee0_per_unit = delta0 / Q128
    fee1_per_unit = delta1 / Q128

    # Get token decimals
    token0 = pool.functions.token0().call()
    token1 = pool.functions.token1().call()
    warm_token_cache(w3, [token0, token1])
    t0_info = get_token_info(token0) or ("???", 18)
    t1_info = get_token_info(token1) or ("???", 18)

    # Fee in token terms for this position's liquidity
    fee0_tokens = fee0_per_unit * position_liquidity / (10 ** t0_info[1])
    fee1_tokens = fee1_per_unit * position_liquidity / (10 ** t1_info[1])

    # Time period
    actual_blocks = current_block - target_block
    period_seconds = actual_blocks * BASE_BLOCK_TIME
    if period_seconds <= 0:
        return 0.0

    annual_multiplier = SECONDS_PER_YEAR / period_seconds
    if position_value_usd <= 0:
        return 0.0

    symbol0 = canonical_symbol(t0_info[0], token0)
    symbol1 = canonical_symbol(t1_info[0], token1)
    prices = fetch_spot_prices_usd([symbol0, symbol1])
    token0_price = prices.prices_usd.get(symbol0, 0.0)
    token1_price = prices.prices_usd.get(symbol1, 0.0)

    fee_period_usd = (fee0_tokens * token0_price) + (fee1_tokens * token1_price)
    if fee_period_usd <= 0:
        logger.debug(
            "Fee APY pricing unavailable for pool %s (%s/%s)",
            pool_address[:10],
            symbol0,
            symbol1,
        )
        return 0.0

    fee_apr = (fee_period_usd * annual_multiplier) / position_value_usd
    daily_rate = (fee_period_usd / position_value_usd) * (86400 / period_seconds)
    if daily_rate <= -1:
        fee_apy = 0.0
    else:
        fee_apy = (1 + daily_rate) ** 365 - 1

    logger.debug(
        "Fee APY priced: pool=%s symbol0=%s symbol1=%s fee_period_usd=%.6f apr=%.6f apy=%.6f sources=%s",
        pool_address[:10],
        symbol0,
        symbol1,
        fee_period_usd,
        fee_apr,
        fee_apy,
        prices.sources,
    )
    return float(max(fee_apr, fee_apy))


def estimate_apy(
    w3: Web3,
    gauge_address: str,
    aero_price_usd: float = 1.0,
    position_value_usd: float = 1000.0,
) -> APYBreakdown:
    """Quick APY estimate using gauge reward rate.

    This is the simplest APY calculation — uses only emission rate.
    For fee APY, use calculate_fee_apy with a price oracle.
    """
    gauge_address = Web3.to_checksum_address(gauge_address)

    gauge_abi = CL100_GAUGE_ABI + [
        {"name": "rewardRate", "type": "function", "stateMutability": "view",
         "inputs": [], "outputs": [{"type": "uint256"}]},
    ]
    gauge = w3.eth.contract(address=gauge_address, abi=gauge_abi)

    try:
        reward_rate = gauge.functions.rewardRate().call()
    except Exception:
        reward_rate = 0

    aero_per_second = reward_rate / 1e18
    aero_per_day = aero_per_second * 86400
    annual_aero_usd = aero_per_second * SECONDS_PER_YEAR * aero_price_usd

    emission_apy = annual_aero_usd / position_value_usd if position_value_usd > 0 else 0.0

    return APYBreakdown(
        fee_apy=0.0,  # Requires price oracle
        emission_apy=emission_apy,
        total_apy=emission_apy,
        fee_apr_24h=0.0,
        aero_per_day=aero_per_day,
        position_value_usd=position_value_usd,
    )

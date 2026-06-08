"""
Data types for Aerodrome Finance positions and analysis
"""

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple, Union
from decimal import Decimal
from datetime import datetime
from enum import Enum


class PoolType(Enum):
    """Pool type in Aerodrome"""
    STABLE = "stable"      # Stable pools (like Curve)
    VOLATILE = "volatile"  # Volatile pools (like Uniswap)
    CL100 = "cl100"        # Concentrated Liquidity (like Uniswap V3)


@dataclass(frozen=True)
class TokenInfo:
    """Token information"""
    address: str
    symbol: str
    name: str
    decimals: int
    price_usd: Optional[float] = None


@dataclass(frozen=True)
class PoolInfo:
    """Aerodrome pool information"""
    address: str
    token0: TokenInfo
    token1: TokenInfo
    pool_type: PoolType
    reserve0: Decimal
    reserve1: Decimal
    total_supply: Decimal
    fee_tier: Optional[int] = None  # If applicable


@dataclass(frozen=True)
class StakingInfo:
    """Information about staked LP tokens in gauge"""
    gauge_address: str
    staked_balance: Decimal
    earned_aero: Decimal
    aero_reward_rate: Decimal  # AERO tokens per second
    gauge_total_supply: Decimal
    aero_price_usd: Optional[float] = None
    
    # CL100-specific fields (for concentrated liquidity positions)
    cl100_nft_manager: Optional[str] = None
    cl100_token_ids: Optional[List[int]] = None
    
    # Calculated properties
    @property
    def staking_share(self) -> float:
        """Share of total gauge deposits"""
        if self.gauge_total_supply == 0:
            return 0.0
        return float(self.staked_balance / self.gauge_total_supply)
    
    @property
    def daily_aero_rewards(self) -> Decimal:
        """Expected daily AERO rewards"""
        daily_seconds = Decimal('86400')  # 24 * 60 * 60
        return self.aero_reward_rate * daily_seconds * Decimal(str(self.staking_share))
    
    @property
    def daily_rewards_usd(self) -> Optional[float]:
        """Daily rewards in USD"""
        if self.aero_price_usd is None:
            return None
        return float(self.daily_aero_rewards) * self.aero_price_usd


@dataclass(frozen=True)
class LPPosition:
    """LP position in an Aerodrome pool"""
    pool_info: PoolInfo
    lp_balance: Decimal
    token0_amount: Decimal
    token1_amount: Decimal
    position_value_usd: Optional[float] = None
    
    # Greeks (similar to Uniswap V3)
    delta: Optional[float] = None
    gamma: Optional[float] = None
    
    @property
    def pool_share(self) -> float:
        """Share of the total pool"""
        if self.pool_info.total_supply == 0:
            return 0.0
        return float(self.lp_balance / self.pool_info.total_supply)


@dataclass(frozen=True)
class AerodromePosition:
    """Complete Aerodrome position including LP and staking"""
    lp_position: LPPosition
    staking_info: Optional[StakingInfo] = None
    
    # Analysis metrics
    impermanent_loss: Optional[float] = None
    fee_yield_apy: Optional[float] = None
    aero_rewards_apy: Optional[float] = None
    total_apy: Optional[float] = None
    
    @property
    def is_staked(self) -> bool:
        """Whether the position is staked for AERO rewards"""
        return self.staking_info is not None
    
    @property
    def total_value_usd(self) -> Optional[float]:
        """Total position value including unstaked and staked LP"""
        if self.lp_position.position_value_usd is None:
            return None
        return self.lp_position.position_value_usd
    
    @property 
    def staked_value_usd(self) -> Optional[float]:
        """Value of staked LP tokens"""
        if not self.is_staked or self.lp_position.position_value_usd is None:
            return None
        
        total_lp = self.lp_position.lp_balance
        staked_lp = self.staking_info.staked_balance if self.staking_info else Decimal('0')
        
        if total_lp == 0:
            return 0.0
        
        staked_ratio = float(staked_lp / total_lp)
        return self.lp_position.position_value_usd * staked_ratio


@dataclass
class PositionAnalysis:
    """Comprehensive analysis of all Aerodrome positions"""
    positions: List[AerodromePosition]
    total_value_usd: float
    total_staked_value_usd: float
    total_daily_aero_rewards: Decimal
    total_daily_rewards_usd: float
    average_apy: float
    
    # Summary statistics
    num_positions: int = field(init=False)
    num_staked_positions: int = field(init=False)
    largest_position_usd: float = field(init=False)
    
    def __post_init__(self):
        self.num_positions = len(self.positions)
        self.num_staked_positions = sum(1 for pos in self.positions if pos.is_staked)
        self.largest_position_usd = max(
            (pos.total_value_usd or 0 for pos in self.positions), 
            default=0
        )
    
    @property
    def staking_ratio(self) -> float:
        """Ratio of staked to total value"""
        if self.total_value_usd == 0:
            return 0.0
        return self.total_staked_value_usd / self.total_value_usd
    
    def get_positions_by_value(self) -> List[AerodromePosition]:
        """Get positions sorted by value (descending)"""
        return sorted(
            self.positions, 
            key=lambda p: p.total_value_usd or 0, 
            reverse=True
        )
    
    def get_top_yielding_positions(self, limit: int = 5) -> List[AerodromePosition]:
        """Get top yielding positions"""
        return sorted(
            [pos for pos in self.positions if pos.total_apy is not None],
            key=lambda p: p.total_apy or 0,
            reverse=True
        )[:limit]


@dataclass(frozen=True)
class PriceData:
    """Token price information"""
    address: str
    symbol: str
    price_usd: float
    last_updated: datetime
    source: str = "coingecko"  # Price data source


# CL100 (Concentrated Liquidity) Types

@dataclass(frozen=True)
class CL100PositionData:
    """CL100 NFT position data"""
    token_id: int
    token0: str
    token1: str
    tick_spacing: int
    tick_lower: int
    tick_upper: int
    liquidity: int
    fee_growth_inside_0_last: int
    fee_growth_inside_1_last: int
    tokens_owed_0: int
    tokens_owed_1: int


@dataclass(frozen=True)
class CL100Position:
    """Complete CL100 position with analysis"""
    nft_position: CL100PositionData
    token0_info: TokenInfo
    token1_info: TokenInfo
    
    # Position state
    current_price: float
    price_range: Tuple[float, float]  # (lower, upper)
    amount0: float
    amount1: float
    position_value_usd: float
    in_range: bool
    
    # Greeks
    delta: float
    gamma: float
    vega_proxy: float
    
    # Staking info (if staked in gauge)
    is_staked: bool = False
    gauge_address: Optional[str] = None
    earned_aero: Optional[Decimal] = None
    daily_aero_rewards: Optional[Decimal] = None
    
    # Analytics
    fee_yield_apy: Optional[float] = None
    aero_rewards_apy: Optional[float] = None
    total_apy: Optional[float] = None
    
    @property
    def total_value_usd(self) -> float:
        """Alias for position_value_usd"""
        return self.position_value_usd
    
    @property
    def range_status(self) -> str:
        """Human readable range status"""
        return "IN RANGE" if self.in_range else "OUT OF RANGE"


@dataclass(frozen=True)
class CL100StakingInfo:
    """Staking information for CL100 positions"""
    gauge_address: str
    staked_token_ids: List[int]
    total_earned_aero: Decimal
    total_daily_aero_rewards: Decimal
    aero_price_usd: float
    
    @property
    def daily_rewards_usd(self) -> float:
        """Daily rewards in USD"""
        return float(self.total_daily_aero_rewards) * self.aero_price_usd
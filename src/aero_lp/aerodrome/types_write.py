"""
Data types for Aerodrome write operations.
"""

from dataclasses import dataclass, field
from typing import Optional


MAX_UINT128 = (1 << 128) - 1
MAX_UINT256 = (1 << 256) - 1


@dataclass(frozen=True)
class MintParams:
    """Parameters for creating a new LP position."""
    token0: str
    token1: str
    tick_spacing: int
    tick_lower: int
    tick_upper: int
    amount0_desired: int
    amount1_desired: int
    amount0_min: int = 0
    amount1_min: int = 0
    recipient: str = ""  # Defaults to executor wallet
    deadline: int = 0  # Defaults to block.timestamp + 600
    sqrt_price_x96: int = 0  # If nonzero, creates pool if it doesn't exist


@dataclass(frozen=True)
class MintResult:
    """Result of a mint operation."""
    token_id: int
    liquidity: int
    amount0: int
    amount1: int
    tx_hash: str
    gas_used: int


@dataclass(frozen=True)
class SwapParams:
    """Parameters for a token swap."""
    token_in: str
    token_out: str
    amount_in: int
    tick_spacing: int
    amount_out_min: int = 0
    recipient: str = ""  # Defaults to executor wallet
    deadline: int = 0
    sqrt_price_limit_x96: int = 0


@dataclass(frozen=True)
class TxResult:
    """Result of a blockchain transaction."""
    tx_hash: str
    gas_used: int
    success: bool
    error: Optional[str] = None
    data: Optional[dict] = field(default=None, hash=False)
    # Block number the tx was included in. Used by callers to pin
    # subsequent state reads to at-or-after this block, avoiding
    # stale read-after-write from load-balanced RPC (e.g. Base).
    block_number: Optional[int] = None


@dataclass(frozen=True)
class RebalanceResult:
    """Result of a full rebalance operation."""
    old_token_id: int
    new_token_id: int
    new_liquidity: int
    amount0: int
    amount1: int
    steps_completed: int
    total_gas_used: int
    tx_hashes: tuple[str, ...] = ()
    fees_collected_token0: int = 0
    fees_collected_token1: int = 0


@dataclass(frozen=True)
class MigrateResult:
    """Result of a cross-pool migration."""
    old_token_id: int
    old_pool: str
    new_token_id: int
    new_pool: str
    new_liquidity: int
    amount0: int
    amount1: int
    swaps_performed: int
    steps_completed: int
    total_gas_used: int
    tx_hashes: tuple[str, ...] = ()
    idle_tokens_usd: float = 0.0

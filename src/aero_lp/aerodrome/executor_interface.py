"""
Executor Interface — Protocol for live and paper execution
──────────────────────────────────────────────────────────

Defines the contract that AerodromeExecutor and PaperExecutor both satisfy.
Strategy code should depend on this protocol, never on concrete executor classes.

Usage:
    def my_strategy(executor: ExecutorProtocol):
        result = executor.mint_position(params)
        executor.stake(result.token_id, gauge)
"""

from typing import Optional, Protocol, runtime_checkable

from .types_write import MintParams, MintResult, RebalanceResult, SwapParams, TxResult


@runtime_checkable
class ExecutorProtocol(Protocol):
    """Protocol for on-chain write operations.

    Both AerodromeExecutor (live) and PaperExecutor (simulated) implement this.
    Strategies should type-hint against this protocol for executor independence.
    """

    # ─── Position Management ──────────────────────────────────────────────

    def mint_position(self, params: MintParams) -> MintResult: ...

    def close_position(self, token_id: int) -> TxResult: ...

    def decrease_liquidity(
        self, token_id: int, liquidity: int,
        amount0_min: int = 0, amount1_min: int = 0,
    ) -> TxResult: ...

    def collect_fees(self, token_id: int) -> TxResult: ...

    # ─── Gauge Operations ─────────────────────────────────────────────────

    def stake(self, token_id: int, gauge_address: str) -> TxResult: ...

    def unstake(self, token_id: int, gauge_address: str) -> TxResult: ...

    def claim_rewards(self, token_id: int, gauge_address: str) -> TxResult: ...

    # ─── Swaps & Balances ─────────────────────────────────────────────────

    def prepare_balances(
        self,
        token0: str, token1: str,
        tick_spacing: int,
        tick_lower: int, tick_upper: int,
        current_tick: int,
        min_swap_usd: float = 5.0,
        max_deploy_usd: float = 0.0,
    ) -> tuple[int, int, Optional[TxResult]]: ...

    def swap_exact_input(self, params: SwapParams) -> TxResult: ...

    def get_balances(
        self,
        token0: str,
        token1: str,
        min_block: Optional[int] = None,
        timeout_s: float = 6.0,
    ) -> tuple[int, int]: ...

    # ─── Compound Operations ──────────────────────────────────────────────

    def rebalance(
        self,
        token_id: int,
        new_tick_lower: int, new_tick_upper: int,
        gauge_address: Optional[str] = None,
        min_swap_usd: float = 5.0,
        max_deploy_usd: float = 0.0,
    ) -> RebalanceResult: ...

    # ─── Safety ───────────────────────────────────────────────────────────

    def check_gas_reserve(self, min_eth: int = 5 * 10**15) -> tuple[bool, float]: ...

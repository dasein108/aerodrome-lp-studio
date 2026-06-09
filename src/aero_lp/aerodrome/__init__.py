"""Aerodrome (Base) Slipstream on-chain read/write primitives — no strategy logic.

Read: pool discovery, gauge emissions, position PnL, tick liquidity, token prices.
Write: mint / stake / unstake / remove / swap via AerodromeExecutor.
Strategy bots (which pool to snipe, when to rebalance, how to vote) are NOT here.
"""

from .contracts import (  # noqa: F401
    AERODROME_CONTRACTS,
    SLIPSTREAM_CONTRACTS,
    SLIPSTREAM_V2_CONTRACTS,
    SLIPSTREAM_V3_CONTRACTS,
    TOKEN_ADDRESSES,
)
from .executor import AerodromeExecutor  # noqa: F401
from .executor_interface import ExecutorProtocol  # noqa: F401
from .gauge_monitor import GaugeMonitor  # noqa: F401
from .keystore import (  # noqa: F401
    encrypt_key,
    get_default_keystore_path,
    get_default_wallet_address,
    get_keystore_address,
    load_key,
)
from .pool_discovery import PoolDiscovery  # noqa: F401
from .tx_builder import TransactionBuilder, TransactionRevertedError  # noqa: F401
from .types_write import (  # noqa: F401
    MintParams,
    MintResult,
    RebalanceResult,
    SwapParams,
    TxResult,
)

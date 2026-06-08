"""aerodrome-lp-toolkit — Aerodrome (Base) concentrated-liquidity primitives.

On-chain read/write building blocks for LP tooling: pool discovery, gauge/emission
reads, position PnL & IL, tick liquidity, token prices, and an executor for
mint/stake/remove/swap. Strategy logic (selection, rebalance timing, voting) is
intentionally out of scope.
"""
from .aerodrome import (  # noqa: F401
    AerodromeExecutor,
    ExecutorProtocol,
    GaugeMonitor,
    MintParams,
    PoolDiscovery,
    SLIPSTREAM_CONTRACTS,
    SLIPSTREAM_V3_CONTRACTS,
    TOKEN_ADDRESSES,
    TransactionBuilder,
)

__version__ = "0.1.0"

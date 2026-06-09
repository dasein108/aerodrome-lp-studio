"""Backtest valuation primitives — CL position model + HODL baseline.

No strategy, no signals, no price feed: just the math to value a concentrated
position as price moves. Bring your own price path and rebalance rule.
"""
from .lp_position import LPPosition, create_position, hodl_value  # noqa: F401
from .revenue import (  # noqa: F401
    emission_income_flat_apr,
    emission_income_liquidity_share,
    fee_income,
)
from .live import live_gauge_inputs, live_position_apr  # noqa: F401
from .market_data import fetch_closes, pair_price_path, resolve_symbols  # noqa: F401
from .windows import bootstrap_windows, sliding_windows, summarize  # noqa: F401
from .hedge import (  # noqa: F401
    HedgeSolverInputs,
    HedgeSolverResult,
    annualized_vol_corr,
    compute_h_star,
    constant_product_value,
    liquidation_probability,
    simulate_hedged_lp,
)

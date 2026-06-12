# CLI-First LP Research Workflow

Use this reference for pool selection, range tuning, strategy comparison, hedge sizing, and pre-deployment research.

## 1. Convert The User Request Into A Testable Decision

Examples:

- Pool selection: "Which WETH/cbBTC pool should be considered for an LP?"
- Range design: "What tick range is acceptable for current volatility and emissions?"
- Rebalance: "Does expected recovered emissions/fee income exceed gas and churn?"
- Directional LP: "Does a biased range improve risk-adjusted outcome over centered LP?"
- Hedge: "Does partial hedge reduce drawdown enough to justify funding and basis risk?"

Do not start with a write command. Start with evidence.

## 2. Establish CLI And Market Context

```bash
aero-lp doctor
aero-lp tokens
aero-lp pools WETH cbBTC --tick-spacing 50
aero-lp rank-pools WETH cbBTC --tick-spacing 50
aero-lp pool-state <pool>
```

Minimum evidence before discussing a pool:

- token addresses
- pool address
- tick spacing
- gauge address if emissions matter
- current tick/price
- liquidity/TVL or proxy from ranking output
- emission score/rank when farming is part of the thesis

If any command returns `success=false`, stop and follow `troubleshooting.md`.

## 3. Build Candidate Ranges

Generate at least one centered range:

```bash
aero-lp suggest-range <pool> --width-bps 500
```

For tuning, compare widths:

```bash
aero-lp suggest-range <pool> --width-bps 300
aero-lp suggest-range <pool> --width-bps 800
aero-lp suggest-range <pool> --width-bps 1500
```

Record:

- current tick
- tick lower/upper
- price lower/upper
- width bps
- why the width is being tested

Narrow range thesis: higher capital density, higher churn. Wide range thesis: lower churn, lower density.

## 4. Run Baseline Backtests

Minimum baseline:

```bash
aero-lp backtest neutral --token0 WETH --token1 cbBTC --hours 240 --capital 10000
```

For deployment-sized decisions, add:

```bash
aero-lp compare --token0 WETH --token1 cbBTC --hours 240 --capital 10000
aero-lp walk-forward --token0 WETH --token1 cbBTC --hours 1000 --window 168 --stride 24 --capital 10000
```

For directional hypothesis:

```bash
aero-lp backtest directional --token0 WETH --token1 cbBTC --hours 240 --capital 10000 --offset-pct 0.25
```

For hedge hypothesis:

```bash
aero-lp backtest hedge --symbol-a ETHUSDT --symbol-b BTCUSDT --capital 30000 --funding-apr 0.10 --reward-apr 0.30
```

If `price_source` starts with `synthetic:`, label all results as offline mechanics only and do not recommend live deployment based on them.

## 5. Interpret Metrics

Always report:

- `return_pct`
- `sharpe_estimate`
- `max_drawdown_pct`
- `time_in_range_pct`
- `rebalances`
- `emissions_usd`
- `gas_usd`
- `price_source`

When available, also report:

- `il_usd` from snapshots
- `exits` for directional tests
- `h_star`, `rho`, `sigma_a`, `sigma_b`, and `scenarios[]` for hedge tests
- `return_pct_summary` for walk-forward

Interpretation rules:

- Higher return with much worse drawdown is not automatically better.
- Higher emissions with low time-in-range may be fragile.
- More rebalances improve range capture only if emissions/fees exceed gas and churn.
- Walk-forward distribution matters more than one high-return path.
- Hedge output improves LP risk only if funding assumptions are realistic.

## 6. Decide Candidate Action

A defensible recommendation includes:

```text
pair:
pool:
gauge:
tick_spacing:
range:
capital:
assumptions:
expected benefit:
main risk:
invalidating condition:
next dry-run command:
```

Allowed next actions:

- More research: another backtest/walk-forward/schema command.
- Read-only live check: `position-pnl`, `should-rebalance`, `live-apr`.
- Dry-run write: `mint`, `stake`, `rebalance`, `claim`, `unstake`, `close`, `emergency-exit`, `wrap`, `swap`.

Do not output a live write command with `--execute` until the user explicitly approves it.

## 7. Snapshot And Dashboard Workflow

When the user wants an audit trail or dashboard:

```bash
aero-lp backtest neutral --token0 WETH --token1 cbBTC --hours 240 --capital 10000 --out-dir /tmp/aero-neutral
aero-lp session-summary /tmp/aero-neutral --strategy neutral --pair WETH-cbBTC
```

For live dashboard rows:

```bash
aero-lp dashboard-frame <token_id>:<gauge>
```

Use dashboard metrics for reporting, but keep raw CLI evidence in the answer.

## 8. Rebalance Research Workflow

For a live LP:

```bash
aero-lp position-pnl <token_id> --gauge <gauge>
aero-lp should-rebalance <token_id> --gauge <gauge>
aero-lp live-apr <token_id> --gauge <gauge> --range-width-ticks 10
aero-lp pool-state <pool>
aero-lp suggest-range <pool> --width-bps <candidate>
```

Only dry-run rebalance if:

- current position is out of range, or expected range improvement is material
- `hours_to_breakeven` is acceptable for the holding horizon
- gas/churn is lower than expected recovered emissions/fees
- new ticks are aligned and explainable

Dry-run:

```bash
aero-lp rebalance <token_id> --tick-lower <lo> --tick-upper <hi> --gauge <gauge>
```

Live rebalance creates or may create a new NFT. The next monitor command must use the new token id when returned.

## 9. Hedge Research Workflow

Run:

```bash
aero-lp backtest hedge --symbol-a ETHUSDT --symbol-b BTCUSDT --capital <capital> --funding-apr <funding> --reward-apr <reward>
```

Report:

- `h_star`
- scenario table: unhedged, optimal, full hedge
- max drawdown and return per scenario
- funding assumption
- correlation and vol estimates

Do not imply the CLI places hedge trades. It sizes and evaluates hedge assumptions; venue execution is separate unless explicitly added elsewhere.

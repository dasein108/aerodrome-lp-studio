# LP Decision Rules

Use these rules to turn CLI evidence into recommendations.

## Pool Selection

Required commands:

```bash
aero-lp pools <token0> <token1> [--tick-spacing N]
aero-lp rank-pools <token0> <token1> [--tick-spacing N]
aero-lp pool-state <pool>
```

Recommend a pool only when you can report:

- pool address
- tick spacing
- gauge address if farming is relevant
- current tick/price
- rank/emission evidence
- liquidity/TVL or ranking proxy

Decision rules:

- High emission score is not enough; require executable liquidity.
- Tick spacing must match strategy horizon and expected rebalancing frequency.
- Stable pairs tolerate narrower ranges than volatile pairs.
- If rankings are empty or gauge missing, state that emissions thesis is unsupported.

## Range Selection

Required commands:

```bash
aero-lp pool-state <pool>
aero-lp suggest-range <pool> --width-bps <bps>
aero-lp backtest neutral ...
```

Range is acceptable only if:

- ticks are aligned
- current tick is inside the range for neutral LP
- width matches the volatility/holding-period thesis
- backtest does not show excessive churn
- time-in-range and emissions compensate gas/IL

Use at least two candidate widths when tuning serious capital.

## Neutral Vs Directional LP

Required commands:

```bash
aero-lp backtest neutral ...
aero-lp backtest directional ...
aero-lp compare ...
```

Directional LP is preferable only when:

- return improves after accounting for gas
- drawdown does not worsen beyond user tolerance
- time-in-range remains acceptable
- result does not depend on synthetic data
- walk-forward does not show a fragile single-window result

If directional improves return but doubles drawdown, present it as higher-risk, not "better."

## Rebalance Decision

Required commands:

```bash
aero-lp position-pnl <token_id> --gauge <gauge>
aero-lp should-rebalance <token_id> --gauge <gauge>
aero-lp live-apr <token_id> --gauge <gauge> --range-width-ticks <ticks>
```

Dry-run rebalance only when:

- position is out of range, or current range is materially suboptimal
- `hours_to_breakeven` is shorter than intended holding period
- expected emissions/fees exceed gas and churn
- new range is supported by pool state and range suggestion

Do not force rebalance just because price moved. Explain opportunity cost vs gas.

## Exit Decision

Consider exit when:

- position remains out of range and rebalance breakeven is too long
- emissions collapse or gauge becomes unsupported
- IL/drawdown exceeds user risk tolerance
- pool liquidity/gauge assumptions changed
- user requests risk-off

Command sequence:

```bash
aero-lp position-pnl <token_id> --gauge <gauge>
aero-lp claim <token_id> --gauge <gauge>
aero-lp unstake <token_id> --gauge <gauge>
aero-lp close <token_id>
```

Use `emergency-exit` when speed matters or staked state is uncertain.

## Hedge Decision

Required command:

```bash
aero-lp backtest hedge --symbol-a <A> --symbol-b <B> --capital <usd>
```

Report:

- `h_star`
- funding APR assumption
- reward APR assumption
- scenario return/drawdown
- correlation and volatility

Use hedge when:

- drawdown reduction is material
- funding cost is realistic
- hedge venue liquidity and execution are available
- user accepts basis/liquidation risk

Do not imply hedge backtest executes perps. It only sizes and evaluates.

## Capital Allocation

Never size capital from one metric. Require:

- current pool state
- range candidate
- baseline backtest
- risk metric
- gas/churn estimate
- synthetic-data status
- dry-run command

If data is incomplete, recommend a smaller next research command, not capital deployment.

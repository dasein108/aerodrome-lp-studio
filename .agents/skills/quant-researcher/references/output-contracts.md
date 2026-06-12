# Agent Output Contracts

Use these templates so LP answers are auditable and actionable.

## Research Answer

```text
Objective:
Commands run:
- ...

CLI Evidence:
- price_source:
- pool:
- gauge:
- current_tick:
- range:
- return_pct:
- max_drawdown_pct:
- time_in_range_pct:
- rebalances:
- emissions_usd:
- gas_usd:

Decision:

Risk Controls:
- synthetic data status:
- IL/drawdown risk:
- gas/churn risk:
- live-write status:

Next CLI Action:
```

## Pool Selection Answer

```text
Pair:
Token addresses:
Candidate pools:
Selected pool:
Gauge:
Tick spacing:
Current state:
Why this pool:
What would invalidate:
Next CLI Action:
```

## Range Recommendation Answer

```text
Pool:
Current tick/price:
Candidate ranges:
- width_bps:
  tick_lower:
  tick_upper:
  price_lower:
  price_upper:

Backtest evidence:
Decision:
Risk:
Next dry-run:
```

## Rebalance Answer

```text
Position:
Current state:
- in_range:
- position_value_usd:
- il_pct:
- aero_per_day_usd:

Rebalance check:
- recommendation:
- reason:
- hours_to_breakeven:

New range:
Decision:
Next dry-run:
```

## Dry-Run Review

```text
Dry-run command:
Mode:
Assets:
Pool:
Gauge:
Token id:
Range:
Raw amounts:
Expected result:
Issues found:
Live eligibility:
```

Live eligibility must be `no` unless the user has approved the exact dry-run.

## Live Execution Summary

```text
Executed command:
Tx hash:
Token id before:
Token id after:
State change:
Next monitor command:
```

## Failure Response

```text
Command:
Error type:
Diagnosis category:
Likely causes:
Fix:
Next command:
```

Use the CLI's structured error fields. Do not hide or paraphrase away the actionable fix.

# `aero-lp` CLI Reference

This is the command contract for agents. Prefer `aero-lp ...`; if the entrypoint is not installed, use `python -m aero_lp ...`.

All successful work commands return:

```json
{"success": true, "data": {}, "timestamp": "..."}
```

All runtime failures return:

```json
{
  "success": false,
  "data": {
    "error": {
      "type": "ExceptionClass",
      "message": "...",
      "command": "command name",
      "diagnosis": {
        "category": "network_or_rpc | wallet_or_keystore | balance_or_allowance | contract_revert | input_validation | unknown",
        "likely_causes": ["..."],
        "fix": "..."
      },
      "schema_hint": "aero-lp schema <command>"
    }
  },
  "timestamp": "..."
}
```

Argparse usage errors may still print normal help. For command construction, always run:

```bash
aero-lp schema <command>
aero-lp <command> --help
```

## Global Commands

### `doctor`

Checks whether the CLI, token registry, RPC env, and keystore env look ready.

```bash
aero-lp doctor
aero-lp doctor --rpc-url "$BASE_RPC_URL" --check-rpc
aero-lp doctor --rpc-url "$BASE_RPC_URL" --check-rpc --pool <pool>
```

Use before live operations and after unexplained failures.

Key outputs:

- `ok`: overall readiness for basic operation
- `checks[]`: named checks with `ok` and `value`
- `notes[]`: reminders about keystore and dry-run behavior

### `schema`

Returns machine-readable command contracts.

```bash
aero-lp schema
aero-lp schema mint
aero-lp schema backtest neutral
```

Use this when building commands for another agent, reviewing parameters, or explaining output fields.

## Discovery And Pool Reads

### `tokens`

Lists known symbols and Base addresses.

```bash
aero-lp tokens
```

Use before command construction to avoid symbol/address mistakes.

### `pools`

Finds Slipstream pools for a pair.

```bash
aero-lp pools WETH cbBTC
aero-lp pools WETH cbBTC --tick-spacing 50
aero-lp pools 0xTOKEN0 0xTOKEN1 --tick-spacing 50 --rpc-url "$BASE_RPC_URL"
```

Inputs:

- `token0`, `token1`: known symbol or address
- `--tick-spacing`: integer; can be repeated
- `--rpc-url`: optional Base RPC override

Key outputs:

- `pools[].pool`
- `pools[].tick_spacing`
- `pools[].token0`
- `pools[].token1`

Common problems: missing RPC, wrong token symbol, no deployed pool for spacing.

Next: `rank-pools`, `pool-state`.

### `rank-pools`

Ranks pair pools by live gauge/emission efficiency.

```bash
aero-lp rank-pools WETH cbBTC
aero-lp rank-pools WETH cbBTC --tick-spacing 50
```

Key outputs commonly include pool, gauge, emissions, TVL/liquidity, and score fields. Sort order is already applied by the command.

Interpretation:

- Prefer pools with a valid gauge, real emissions, sufficient TVL, and acceptable tick spacing.
- Do not rank only on AERO emissions; low TVL can make execution/slippage risk unacceptable.

Next: `pool-state`, `suggest-range`.

### `pool-state`

Reads current state for a pool.

```bash
aero-lp pool-state <pool>
```

Required before any range decision.

Key outputs:

- current tick
- sqrt price
- price
- liquidity
- pool address

Next: `suggest-range`, then backtest.

### `suggest-range`

Builds centered tick bounds around the current pool state.

```bash
aero-lp suggest-range <pool> --width-bps 500
```

Inputs:

- `pool`: pool address
- `--width-bps`: width in basis points around current price; default 500

Key outputs:

- `tick_lower`
- `tick_upper`
- `price_lower`
- `price_upper`
- current tick/price fields

Interpretation:

- Narrower ranges raise capital density but increase out-of-range churn.
- Wider ranges improve time-in-range but dilute rewards.
- Treat output as candidate ticks, not a final deployment decision.

Next: `backtest neutral`, `backtest directional`, dry-run `mint` or `rebalance`.

## Live Position Analytics

### `position-pnl`

Reads live LP NFT PnL and reward state.

```bash
aero-lp position-pnl <token_id> --gauge <gauge>
aero-lp position-pnl <token_id> --gauge <gauge> --entry-tick <tick>
```

Key outputs:

- `in_range`
- `position_value_usd`
- `il_pct`
- `aero_per_day`
- `aero_per_day_usd`
- token/range fields from the monitor

Interpretation:

- If out of range, compare lost emissions and gas cost before rebalancing.
- If IL is high but emissions compensate, do not force exit without `should-rebalance`.

Next: `should-rebalance`, `live-apr`, `claim`, `rebalance`, `close`.

### `should-rebalance`

Computes a rebalance recommendation.

```bash
aero-lp should-rebalance <token_id> --gauge <gauge>
```

Key outputs:

- `recommendation`
- `reason`
- `hours_to_breakeven`

Interpretation:

- Use as a gate, not a blind instruction.
- If recommendation says wait, do not propose a live rebalance unless user overrides with a reason.
- If recommendation says rebalance, still choose ticks and dry-run.

### `live-apr`

Reads live APR and optional range-width inputs.

```bash
aero-lp live-apr <token_id> --gauge <gauge>
aero-lp live-apr <token_id> --gauge <gauge> --range-width-ticks 10
```

Key outputs:

- live APR/fee/emission fields
- optional `gauge_inputs`

Use to compare current earning power against gas and IL.

### `greeks`

Computes LP portfolio Greeks for a wallet.

```bash
aero-lp greeks <wallet>
aero-lp greeks <wallet> --gauge <gauge> --price WETH=3000 --price cbBTC=100000
```

Inputs:

- `wallet`: address
- `--gauge`: optional, repeatable
- `--price`: `SYMBOL=USD_PRICE`, repeatable

Use when sizing directional or hedged exposure.

## Dashboard And Session Metrics

### `session-summary`

Scores a snapshot folder with dashboard metrics.

```bash
aero-lp session-summary /tmp/aero-neutral --strategy neutral --pair WETH-cbBTC
```

Use after backtests with `--out-dir` or on saved live snapshots.

### `dashboard-frame`

Builds dashboard-ready rows for live positions.

```bash
aero-lp dashboard-frame <token_id>:<gauge>
aero-lp dashboard-frame <token_id>:<gauge> <token_id2>:<gauge2>
```

Input format is `token_id:gauge`.

## Research Backtests

Backtests fetch Bybit public klines when available and fall back to deterministic synthetic data when offline. If output has `price_source` beginning with `synthetic:`, report that it is only a mechanics check.

Common options:

- `--token0`, `--token1`: defaults WETH/cbBTC
- `--interval`: defaults `1h`
- `--hours`: defaults 240
- `--capital`: USD notional
- `--tick-spacing`: CL tick spacing
- `--range-width-ticks`: width in ticks
- `--gauge-aero-per-day`: assumed AERO/day
- `--aero-price`: assumed AERO USD price
- `--pool-tvl`: assumed pool TVL
- `--synthetic-entry`: fallback starting pair price
- `--out-dir`: writes `snapshots.jsonl`

### `backtest neutral`

Centered LP baseline.

```bash
aero-lp backtest neutral --token0 WETH --token1 cbBTC --hours 240 --capital 10000
```

Key outputs:

- `return_pct`
- `sharpe_estimate`
- `max_drawdown_pct`
- `time_in_range_pct`
- `rebalances`
- `emissions_usd`
- `gas_usd`
- `price_source`

Use as the minimum baseline.

### `backtest directional`

Signal-biased range with simple SMA regime, take-profit, and stop-loss.

```bash
aero-lp backtest directional --token0 WETH --token1 cbBTC --hours 240 --capital 10000 --offset-pct 0.25
```

Additional options:

- `--offset-pct`: range offset when signal is bull/bear
- `--sma-window`: signal window
- `--take-profit-pct`
- `--stop-loss-pct`
- `--gas-per-action`

Only prefer it over neutral if it improves return/drawdown after robustness checks.

### `backtest hedge`

Estimates LP hedge sizing and scenario outcomes.

```bash
aero-lp backtest hedge --symbol-a ETHUSDT --symbol-b BTCUSDT --capital 30000 --funding-apr 0.10 --reward-apr 0.30
```

Key outputs:

- `h_star`
- `rho`
- `sigma_a`, `sigma_b`
- `scenarios[]`
- `solver`
- `price_source`

Interpretation:

- `h_star` is a sizing input, not a trade order.
- Funding, liquidity, exchange risk, and basis risk are external.

### `compare`

Runs neutral and directional backtests under the same assumptions.

```bash
aero-lp compare --token0 WETH --token1 cbBTC --hours 240
```

Use before claiming directional edge.

### `walk-forward`

Slices a long path into repeated windows.

```bash
aero-lp walk-forward --token0 WETH --token1 cbBTC --hours 1000 --window 168 --stride 24
```

Key outputs:

- `windows`
- `return_pct_summary`
- `price_source`

Use distribution of windows for capital allocation decisions.

## Live Operations

All operations below are dry-run unless `--execute` is present.

Common write flags:

- `--execute`: submit live transaction
- `--rpc-url`: Base RPC override
- `--private-key`: emergency override; prefer encrypted keystore
- `--slippage-bps`: default 50
- contract override flags: `--nfpm`, `--cl-factory`, `--swap-router`, `--quoter`

### `mint`

Mints an LP NFT.

```bash
aero-lp mint --token0 WETH --token1 cbBTC --tick-spacing 50 --tick-lower <lo> --tick-upper <hi> --amount0 <raw> --amount1 <raw>
```

Inputs:

- token symbols or addresses
- ticks aligned to tick spacing
- raw token amounts
- optional min amounts

Dry-run review:

- mode is `dry_run`
- token addresses match expected assets
- ticks match range decision
- raw amounts reflect decimals
- result is economically reasonable

Next: `stake`.

### `stake`, `unstake`, `claim`

```bash
aero-lp stake <token_id> --gauge <gauge>
aero-lp unstake <token_id> --gauge <gauge>
aero-lp claim <token_id> --gauge <gauge>
```

Verify the NFT belongs to the wallet and gauge corresponds to the pool.

### `close`

Closes an LP NFT.

```bash
aero-lp close <token_id>
```

If staked, unstake first or use `emergency-exit`.

### `rebalance`

Redeploys into new tick bounds.

```bash
aero-lp rebalance <token_id> --tick-lower <lo> --tick-upper <hi> --gauge <gauge>
```

Options:

- `--min-swap-usd`: dust threshold
- `--max-deploy-usd`: cap deployment; `0` means default executor behavior

Live rebalance can produce a new `token_id`. Update state immediately.

### `emergency-exit`

Unstakes when needed and closes.

```bash
aero-lp emergency-exit <token_id> --gauge <gauge>
```

Use for urgent exit or uncertain staked state. Still dry-run first.

### `wrap`

Wraps ETH to WETH.

```bash
aero-lp wrap --amount-wei <wei>
aero-lp wrap --reserve-wei 5000000000000000
```

If `--amount-wei` is omitted, auto-wraps while reserving `--reserve-wei` ETH for gas.

### `swap`

Swaps exact input.

```bash
aero-lp swap WETH cbBTC <amount_in_raw> --tick-spacing 50 --amount-out-min <raw_min>
```

Never use `--amount-out-min 0` for live execution unless the user explicitly accepts the slippage risk.

## Keystore CLI

Wallet setup remains in the keystore CLI:

```bash
python -m aero_lp.aerodrome.cli_keystore generate
python -m aero_lp.aerodrome.cli_keystore encrypt
python -m aero_lp.aerodrome.cli_keystore info
python -m aero_lp.aerodrome.cli_keystore verify
```

Runtime resolution order:

1. explicit `--private-key`
2. encrypted keystore using `KEYSTORE_PATH` and `KEYSTORE_PASSWORD`
3. plaintext `BASE_PRIVATE_KEY`

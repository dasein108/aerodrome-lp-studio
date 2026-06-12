# CLI Troubleshooting

Use this when any `aero-lp` command fails, returns empty data, or produces surprising output.

## First Response To Failure

1. Do not continue to live or dry-run writes.
2. Read the JSON error:
   - `error.type`
   - `error.message`
   - `error.command`
   - `error.diagnosis.category`
   - `error.diagnosis.fix`
3. Run:
   ```bash
   aero-lp doctor
   aero-lp schema <command>
   ```
4. Rebuild the command with explicit parameters.

## Network Or RPC

Symptoms:

- timeout
- connection error
- empty chain reads
- `network_or_rpc` diagnosis

Actions:

```bash
aero-lp doctor --rpc-url "$BASE_RPC_URL" --check-rpc
aero-lp doctor --rpc-url <known-good-base-rpc> --check-rpc
```

If only market-data backtests fail and output falls back to synthetic data, report that the run is a mechanics check only.

## Token Or Pool Problems

Symptoms:

- no pools found
- pool-state fails
- rank-pools empty
- wrong token order suspected

Actions:

```bash
aero-lp tokens
aero-lp pools <token0> <token1>
aero-lp pools <token1> <token0>
aero-lp pools <token0> <token1> --tick-spacing 1
aero-lp pools <token0> <token1> --tick-spacing 50
aero-lp pools <token0> <token1> --tick-spacing 100
```

Use addresses if symbol lookup is ambiguous.

## Gauge Problems

Symptoms:

- position reads fail
- stake dry-run fails
- rank output has no gauge
- emissions are zero or absent

Actions:

```bash
aero-lp rank-pools <token0> <token1> --tick-spacing <spacing>
aero-lp position-pnl <token_id> --gauge <gauge>
```

Check that the gauge corresponds to the NFT's pool. Do not stake if gauge/pool relation is uncertain.

## Tick Or Range Problems

Symptoms:

- mint/rebalance revert
- invalid tick
- out-of-range unexpectedly

Actions:

```bash
aero-lp pool-state <pool>
aero-lp suggest-range <pool> --width-bps <bps>
```

Verify:

- lower tick < upper tick
- ticks are aligned to tick spacing
- current tick is inside range unless directional
- token order matches pool order

## Wallet Or Keystore

Symptoms:

- keystore error
- bad password
- private key/signing failure
- live write cannot sign

Actions:

```bash
python -m aero_lp.aerodrome.cli_keystore info
python -m aero_lp.aerodrome.cli_keystore verify
aero-lp doctor
```

Live write requires keystore password or private key. Dry-runs should still be used first.

## Balance Or Allowance

Symptoms:

- insufficient funds
- balance/allowance failure
- mint/swap cannot proceed

Actions:

- Check ETH balance for gas.
- Check token balances in raw units.
- Recompute decimal-to-raw conversions.
- Dry-run with smaller amounts.

Do not infer balances from desired capital alone.

## Contract Revert

Symptoms:

- execution reverted
- call exception
- dry-run result indicates failed transaction

Likely causes:

- wrong gauge
- invalid ticks
- bad token order
- slippage/min amount too strict
- NFT not owned by wallet
- staked/unstaked state mismatch

Actions:

```bash
aero-lp pool-state <pool>
aero-lp position-pnl <token_id> --gauge <gauge>
aero-lp schema <failed-command>
```

For exit failures, prefer resolving the existing NFT state over opening a new position.

## Synthetic Backtest Fallback

Symptoms:

- `price_source` is `synthetic:ConnectionError` or similar

Meaning:

- Bybit/public price fetch failed.
- The command generated deterministic synthetic prices.
- Output validates mechanics but not market edge.

Required response:

- Say the run is not proof of profitability.
- Use it to verify command path and metric interpretation.
- Rerun when market data is available before deployment.

## Bad Or Sparse Output

If output lacks fields you need:

```bash
aero-lp schema <command>
aero-lp <command> --help
```

Then either run the next command that provides the missing field or state the missing data explicitly. Do not fabricate metrics.

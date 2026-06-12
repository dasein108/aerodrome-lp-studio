# CLI Live-Operation Safety Checklist

Use before any command that could write on-chain: `mint`, `stake`, `unstake`, `claim`, `close`, `rebalance`, `emergency-exit`, `wrap`, `swap`.

## Absolute Live-Write Gate

You may include `--execute` only when all are true:

1. The user explicitly requested live execution.
2. The command was already run as a dry-run without `--execute`.
3. The user approved that exact dry-run result.
4. The live command changes only by adding `--execute` unless the user approved another change.
5. RPC, wallet, token amounts, ticks, pool, gauge, and NFT id were verified.

If any item is missing, output only the dry-run command.

## Preflight

Run:

```bash
aero-lp doctor
python -m aero_lp.aerodrome.cli_keystore info
python -m aero_lp.aerodrome.cli_keystore verify
```

Check:

- `BASE_RPC_URL` or explicit `--rpc-url`
- wallet address
- ETH for gas
- pair token balances
- keystore password if live write
- pool/gauge/NFT consistency
- token decimals and raw amounts

## Raw Unit Rules

Amounts in write commands are raw base units.

- WETH: 18 decimals; `0.1 WETH = 100000000000000000`
- cbBTC: 8 decimals; `0.0001 cbBTC = 10000`
- USDC on Base: 6 decimals
- `wrap` values are wei
- `swap amount_in` and `amount_out_min` are raw units

If the user gives decimal amounts, convert explicitly and show the conversion before dry-run.

## Tick And Range Rules

Before mint/rebalance:

```bash
aero-lp pool-state <pool>
aero-lp suggest-range <pool> --width-bps <bps>
```

Verify:

- tick lower < tick upper
- ticks align with tick spacing
- range matches thesis
- current tick is inside range unless intentionally directional
- range width is consistent with expected holding period

## Dry-Run Review By Command

### Mint

```bash
aero-lp mint --token0 WETH --token1 cbBTC --tick-spacing 50 --tick-lower <lo> --tick-upper <hi> --amount0 <raw0> --amount1 <raw1>
```

Review:

- `mode=dry_run`
- token addresses
- raw amounts
- tick lower/upper
- min amounts/slippage
- expected pool/NFPM

### Stake

```bash
aero-lp stake <token_id> --gauge <gauge>
```

Review NFT ownership and gauge compatibility.

### Claim

```bash
aero-lp claim <token_id> --gauge <gauge>
```

Claim is lower risk than rebalance/close but still live write. Dry-run first.

### Rebalance

```bash
aero-lp rebalance <token_id> --tick-lower <lo> --tick-upper <hi> --gauge <gauge>
```

Review:

- old token id
- new tick range
- gauge handling
- swaps/deployment caps
- `min_swap_usd`
- `max_deploy_usd`

After live rebalance, record `new_token_id` if present and monitor the new NFT:

```bash
aero-lp position-pnl <new_token_id> --gauge <gauge>
```

### Close / Emergency Exit

```bash
aero-lp unstake <token_id> --gauge <gauge>
aero-lp close <token_id>
aero-lp emergency-exit <token_id> --gauge <gauge>
```

Use `emergency-exit` if staked state is uncertain or a fast exit is required. If a partial close fails, do not mint a new position until the old NFT state is resolved.

### Wrap / Swap

```bash
aero-lp wrap --amount-wei <wei>
aero-lp swap WETH cbBTC <amount_in_raw> --tick-spacing 50 --amount-out-min <raw_min>
```

For live swaps, `--amount-out-min 0` is unsafe unless the user explicitly accepts no slippage protection.

## Audit Template

Record after dry-run and live write:

```text
timestamp:
command:
mode: dry_run | live
wallet:
pair:
pool:
gauge:
token_id_before:
token_id_after:
tick_lower:
tick_upper:
raw_amount0:
raw_amount1:
slippage/min_amounts:
reason:
result_tx_hash:
next_monitor_command:
```

## Stop Conditions

Stop and ask for confirmation or more data when:

- token decimals are uncertain
- pool/gauge relation is uncertain
- dry-run output does not match intended assets/ticks
- command output has `success=false`
- user asks for "execute" but no dry-run exists
- `doctor` reports missing RPC or wallet readiness for a live write

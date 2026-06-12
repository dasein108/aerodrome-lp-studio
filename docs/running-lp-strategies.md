# Running an LP strategy with `aero-lp`

A complete CLI-first walkthrough for running concentrated-liquidity positions on Aerodrome Base with
`aerodrome-lp-studio`. The same command surface covers S1-style emission farming, S17-style directional
LPs, and S2-style hedged LP research.

> Mechanics only: pool discovery, range suggestions, gauge/emission reads, PnL/IL, dry-run writes,
> backtests, and dashboard metrics. Tuned pool selection, signal generation, range sizing, and rebalance
> timing are the alpha you supply.

> Agent note: load `.agents/skills/quant-researcher/SKILL.md` first. Agent-specific `.codex`,
> `.claude`, and `.gemini` files are thin compatibility wrappers around that shared source.

---

## 0. Install and inspect CLI

```bash
cd aerodrome-lp-studio
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
aero-lp --help
aero-lp doctor
aero-lp schema
```

All work commands return:

```json
{"success": true, "data": {}, "timestamp": "..."}
```

## 1. Wallet and RPC

```bash
export BASE_RPC_URL="https://mainnet.base.org"
python -m aero_lp.aerodrome.cli_keystore generate
python -m aero_lp.aerodrome.cli_keystore info
python -m aero_lp.aerodrome.cli_keystore verify
export KEYSTORE_PASSWORD="..."
```

Fund the wallet with ETH for gas and the pair tokens. CLI write commands are dry-run by default.

## 2. Discover pools and emissions

```bash
aero-lp tokens
aero-lp schema pools
aero-lp pools WETH cbBTC
aero-lp pools WETH cbBTC --tick-spacing 50
aero-lp rank-pools WETH cbBTC
aero-lp pool-state <pool>
```

Use `rank-pools` for S1-style emission farming. Use `pool-state` before every range decision.

## 3. Choose a range

```bash
aero-lp suggest-range <pool> --width-bps 300
aero-lp suggest-range <pool> --width-bps 800
```

Interpretation:

- narrow range: higher emission density, more out-of-range churn
- wide range: lower emission density, higher time-in-range
- directional range: use research/backtest first, then choose ticks

## 4. Research before deployment

Baseline neutral LP:

```bash
aero-lp backtest neutral --token0 WETH --token1 cbBTC --hours 240 --capital 10000 --out-dir /tmp/aero-neutral
aero-lp session-summary /tmp/aero-neutral --strategy neutral --pair WETH-cbBTC
```

Directional LP:

```bash
aero-lp backtest directional --token0 WETH --token1 cbBTC --hours 240 --capital 10000 --offset-pct 0.25
aero-lp compare --token0 WETH --token1 cbBTC --hours 240
```

Hedged LP:

```bash
aero-lp backtest hedge --symbol-a ETHUSDT --symbol-b BTCUSDT --capital 30000 --funding-apr 0.10 --reward-apr 0.30
```

Robustness:

```bash
aero-lp walk-forward --token0 WETH --token1 cbBTC --hours 1000 --window 168 --stride 24
```

Do not treat synthetic fallback as proof of edge. It is a mechanics check only.

For command contracts and output fields:

```bash
aero-lp schema backtest neutral
aero-lp schema backtest hedge
```

## 5. Dry-run mint and stake

Amounts are raw token base units: WETH has 18 decimals; cbBTC has 8.

```bash
aero-lp mint \
  --token0 WETH \
  --token1 cbBTC \
  --tick-spacing 50 \
  --tick-lower <lo> \
  --tick-upper <hi> \
  --amount0 <raw_weth> \
  --amount1 <raw_cbbtc>

aero-lp stake <token_id> --gauge <gauge>
```

Review JSON output. To execute live, rerun the exact command with `--execute`.
Do not change ticks, amounts, gauge, or token ids between dry-run and live run unless the changed dry-run is reviewed again.

## 6. Monitor live position

```bash
aero-lp position-pnl <token_id> --gauge <gauge>
aero-lp should-rebalance <token_id> --gauge <gauge>
aero-lp live-apr <token_id> --gauge <gauge> --range-width-ticks 10
aero-lp dashboard-frame <token_id>:<gauge>
```

Key fields:

- `in_range`
- `position_value_usd`
- `il_pct`
- `aero_per_day`
- `aero_per_day_usd`
- `recommendation`
- `hours_to_breakeven`

## 7. Rebalance

First choose new ticks:

```bash
aero-lp suggest-range <pool> --width-bps 800
```

Then dry-run:

```bash
aero-lp rebalance <token_id> --tick-lower <lo> --tick-upper <hi> --gauge <gauge>
```

Live:

```bash
aero-lp rebalance <token_id> --tick-lower <lo> --tick-upper <hi> --gauge <gauge> --execute
```

A rebalance creates a new NFT. Track `new_token_id` in the result.

## 8. Exit

Dry-run:

```bash
aero-lp unstake <token_id> --gauge <gauge>
aero-lp claim <token_id> --gauge <gauge>
aero-lp close <token_id>
```

Fast exit:

```bash
aero-lp emergency-exit <token_id> --gauge <gauge>
```

Add `--execute` only after reviewing the dry-run output.

## 9. Audit template

```text
command:
mode: dry_run | live
pair:
pool:
gauge:
token_id before:
token_id after:
range:
raw amounts:
reason:
result:
next monitor:
```

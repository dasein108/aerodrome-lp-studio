# Running an LP strategy — WETH/cbBTC on Base

A complete, copy-paste walkthrough for running a concentrated-liquidity position on Aerodrome
(Base) with `aerodrome-lp-studio` — using either an **S1-style "sniper"** approach (chase the
highest-emission pool, tight range, harvest AERO) or an **S17-style "directional LP"** approach
(hold a range, rebalance on drift). Worked example: **WETH/cbBTC, tick spacing 50 (CL50)**.

> **What this repo is.** Mechanics only: pool discovery, gauge/emission reads, PnL & IL, an
> on-chain executor (mint/stake/rebalance/remove/swap), and a dashboard. The **tuned decision
> rules** — which pool to snipe, how wide to size the range, exactly when to rebalance — are the
> private alpha and are **not** here. Below, those decision points are filled with plain stand-in
> rules (`rank by emission`, `width_bps=`, `should_rebalance(threshold)`) that you replace with
> your own. Both "S1" and "S17" run on the *same* primitives; they differ only in the rule.

---

## 0. Mental model — every LP strategy is the same 6 steps

```
discover → range → mint → stake → monitor → rebalance / exit
   │         │       │       │        │            │
PoolDisc.  range    Executor Executor GaugeMonitor Executor
find_pools rule     .mint    .stake   .get_position_pnl  .rebalance / .decrease+ .collect
rank_pools (alpha)          (earn AERO) .should_rebalance
```

- **S1 (sniper):** the *discover* step is the strategy — rank pools by emission efficiency, deploy a
  tight range into the best one, harvest AERO, rotate when a better pool appears.
- **S17 (directional LP):** the *range + rebalance* steps are the strategy — place a (possibly
  skewed) range around price, hold it, rebalance when price drifts out.

Studio gives you the primitives for all six; you supply the rule for the ones marked *(alpha)*.

---

## 1. Prerequisites

```bash
cd aerodrome-lp-studio
python -m venv .venv && source .venv/bin/activate
pip install -e .                       # both halves: aero_lp + aero_dashboard
```

**Base RPC** (any provider — Alchemy, QuickNode, public):
```bash
export BASE_RPC_URL="https://mainnet.base.org"   # or your provider URL
```

**Encrypted wallet** (recommended — no plaintext key on disk):
```bash
python -m aero_lp.aerodrome.cli_keystore generate   # new wallet → encrypted keystore, prompts password
python -m aero_lp.aerodrome.cli_keystore info        # prints the address — fund THIS
export KEYSTORE_PASSWORD='...'                        # only the password lives in the env
```
(Or `export BASE_PRIVATE_KEY=0x...` for a plaintext key. The executor resolves
`private_key=` → keystore → `BASE_PRIVATE_KEY` automatically.)

**Fund the wallet** (studio does not bridge): send to the address from `cli_keystore info`
- **ETH** on Base for gas (sub-gwei; a few dollars is plenty), and
- **WETH** + **cbBTC** for the position (you can also send ETH and `wrap_eth`, or send one token and
  `swap_exact_input` into the other — see §6).

---

## 2. Pick the pool (CL50)

`tick_spacing` *is* the "CLxx" number: **CL50 → `tick_spacing=50`**. List the live WETH/cbBTC pools and
their gauges:

```python
import os
from aero_lp import PoolDiscovery, GaugeMonitor, TOKEN_ADDRESSES

rpc   = os.environ["BASE_RPC_URL"]
weth  = TOKEN_ADDRESSES["WETH"]     # 0x4200...0006  (18 decimals)
cbbtc = TOKEN_ADDRESSES["cbBTC"]    # 0xcbB7...33Bf  (8 decimals)

disc = PoolDiscovery(rpc)
for p in disc.find_pools(weth, cbbtc, tick_spacings=[50]):     # only CL50
    print(p.tick_spacing, p.pool_address, "tick", p.current_tick, "price", p.price, "fee_bps", p.fee_bps)
```

> **Reality check:** WETH/cbBTC liquidity on Aerodrome currently concentrates on **CL10**
> (`0x42d4...B76b`), not CL50. `find_pools(..., tick_spacings=[50])` returns a CL50 pool only if one
> exists *and* has a gauge. If the list is empty, drop the filter — `find_pools(weth, cbbtc)` returns
> every tick spacing — and pick a spacing that actually has emissions (see §3). The rest of this guide
> uses `tick_spacing=50`; substitute the real one.

---

## 3. S1 approach — sniper (emission-ranked entry)

**Rule (stand-in for the private alpha):** rank the pair's pools by AERO emission and deploy into the
most efficient live one. Replace `rank_pools_by_emission`'s ordering / add your efficiency filter to
make it *your* sniper.

```python
from aero_lp import AerodromeExecutor, MintParams, SLIPSTREAM_V3_CONTRACTS

gm = GaugeMonitor(rpc)
ranked = gm.rank_pools_by_emission(weth, cbbtc, tick_spacings=[50])   # or omit for all spacings
ranked = [r for r in ranked if r.is_alive]
best = max(ranked, key=lambda r: r.efficiency)          # ← YOUR rule goes here (alpha)
print("snipe", best.pool_address, "gauge", best.gauge_address,
      "aero/day", best.aero_per_day, "eff", best.efficiency)

# Tight range around current price (sniper = narrow, capital-efficient)
rng = disc.suggest_range(best.pool_address, width_bps=300)            # ±1.5%  ← YOUR width (alpha)

ex = AerodromeExecutor(
    nfpm_address=SLIPSTREAM_V3_CONTRACTS["nfpm"],
    cl_factory_address=SLIPSTREAM_V3_CONTRACTS["cl_factory"],
    rpc_url=rpc,
    dry_run=True,                                        # ← keep True until you've eyeballed output
)
print("wallet", ex.address)
ex.check_gas_reserve()

res = ex.mint_position(MintParams(
    token0=weth, token1=cbbtc, tick_spacing=50,
    tick_lower=rng.tick_lower, tick_upper=rng.tick_upper,
    amount0_desired=int(0.05 * 10**18),                  # 0.05 WETH (18 dec) — your sizing
    amount1_desired=int(0.002 * 10**8),                  # 0.002 cbBTC (8 dec)
))
print("minted token_id", res.token_id)

ex.stake(res.token_id, best.gauge_address)               # stake → earn AERO emissions
```

**Go live:** flip `dry_run=False` and re-run. Mint then stake are two transactions.

---

## 4. S17 approach — directional LP (hold a range, rebalance on drift)

**Rule (stand-in for the private alpha):** place a range (optionally skewed to express a directional
bias), hold it, and rebalance when price leaves it. The *signal* that sets the skew/width and the
*trigger* timing are the alpha; here you set them by hand.

```python
pool = disc.find_best_pool(weth, cbbtc)                  # or a specific CL50 pool from §2
rng  = disc.suggest_range(pool.pool_address, width_bps=800)   # ±4% symmetric ← widen/skew = YOUR signal

# (directional skew: bias the range by shifting both ticks up/down by N*tick_spacing
#  to lean long/short the base token — your signal decides N.)

res = ex.mint_position(MintParams(
    token0=weth, token1=cbbtc, tick_spacing=50,
    tick_lower=rng.tick_lower, tick_upper=rng.tick_upper,
    amount0_desired=int(0.05 * 10**18),
    amount1_desired=int(0.002 * 10**8),
))
gauge = gm.get_gauge_for_pool(pool.pool_address)
ex.stake(res.token_id, gauge)
```

---

## 5. Monitor + rebalance loop (both strategies)

Read live PnL/IL and let the studio's plain heuristic tell you whether a rebalance pays for itself:

```python
pnl = gm.get_position_pnl(res.token_id, gauge)
print(f"value ${pnl.position_value_usd:.2f}  IL {pnl.il_pct:.2f}%  "
      f"in_range={pnl.in_range}  AERO/day {pnl.aero_per_day:.3f} (${pnl.aero_per_day_usd:.2f})  "
      f"pending {pnl.aero_earned:.3f} AERO")

rec = gm.should_rebalance(res.token_id, gauge)           # RebalanceRecommendation
print(rec.recommendation, "—", rec.reason,               # "hold" | "rebalance" | "wait" | "skip"
      f"breakeven {rec.hours_to_breakeven:.1f}h, cost ${rec.rebalance_cost_usd:.2f}")

if rec.recommendation == "rebalance":                    # ← S1: also re-check rank_pools first
    new = disc.suggest_range(pool.pool_address, width_bps=800)
    rb = ex.rebalance(                                   # unstake → remove → re-mint → re-stake (atomic)
        res.token_id, new.tick_lower, new.tick_upper, gauge_address=gauge,
    )
    print("rebalanced → new token_id", rb.new_token_id)  # RebalanceResult; state moves to the new NFT
```

Run this on a timer (cron / `while True: sleep`). `should_rebalance` already weighs lost emissions
vs. gas + slippage — but the **decision to act, and how wide to re-place, is yours** (the alpha).

- **S1 nuance:** before rebalancing in place, re-run `rank_pools_by_emission` — if a *different* pool
  now dominates, exit (§7) and re-snipe there instead of rebalancing the current one.
- **Migrated-pair safety:** before re-staking, confirm the gauge expects this deployment's NFPM:
  `assert ex.get_nfpm_for_gauge(gauge).lower() == ex.nfpm_address.lower()`.

---

## 6. Balancing the two legs before minting (optional)

If you hold only ETH/WETH, convert/wrap to get both legs:

```python
ex.auto_wrap_eth()                                       # ETH → WETH, keeps a gas reserve
from aero_lp.aerodrome import SwapParams                 # SwapParams lives in the aerodrome subpackage
ex.swap_exact_input(SwapParams(
    token_in=weth, token_out=cbbtc,
    amount_in=int(0.02 * 10**18), tick_spacing=50,       # swap ~half a leg into cbBTC
))
```
`ex.get_balances(...)` shows current wallet balances; size your `amount*_desired` from those.

---

## 7. Exit / unwind

```python
ex.unstake(res.token_id, gauge)        # stop emissions, NFT back to wallet
ex.claim_rewards(res.token_id, gauge)  # collect pending AERO
ex.close_position(res.token_id)        # decrease ALL liquidity → collect fees → verify → burn (one call)
```
`close_position` reads the NFT's current liquidity, pulls 100% of it, collects owed token0/token1
(retrying if the NFPM holds dust), then burns the empty NFT. If you want the steps separately:
`decrease_liquidity(token_id, liquidity)` (pass the position's `liquidity` from
`nfpm.positions(token_id)`) → `collect_fees(token_id)` → `burn_position(token_id)`.

**One-shot:** `ex.emergency_exit(token_id, gauge_address=gauge)` unstakes (if staked) and closes in a
single call — use it to bail fast.

---

## 8. See it in the dashboard

```python
from aero_dashboard.live import live_positions_frame
df = live_positions_frame(rpc, [{"token_id": res.token_id, "gauge": gauge}])
# columns: token_id, equity_usd, deposited_value_usd, il_pct, in_range, aero_per_day
```
```bash
streamlit run src/aero_dashboard/app.py      # offline sample books; wire df in for your live book
```
Same UI renders offline backtest snapshots and your live position — `live.py` is the bridge.

---

## 9. Safety checklist (read before `dry_run=False`)

1. **Dry-run the whole flow first.** Every write defaults to `dry_run=True`; nothing hits chain until
   you flip it. Eyeball the printed amounts/ticks.
2. **Gas reserve:** `ex.check_gas_reserve()` before any write. Base gas is sub-gwei but non-zero.
3. **Decimals:** WETH = 18, cbBTC = 8. `amount*_desired` are **raw base units** (wei). A wrong
   exponent is the #1 mistake.
4. **One NFT = one position.** A rebalance mints a *new* `token_id`; track the value `rebalance`
   returns and stop referencing the old one.
5. **Gauge/NFPM match** before staking a (possibly migrated) pair:
   `ex.get_nfpm_for_gauge(gauge) == ex.nfpm_address`.
6. **Staked LP earns AERO only**, not pool fees (fees go to veAERO voters). PnL = principal ± IL +
   AERO − gas.
7. **The edge is yours to add.** `rank_pools_by_emission`, `width_bps`, and the `should_rebalance`
   *act/skip* decision are plain stand-ins — the profitable selection/sizing/timing is the private
   alpha this repo deliberately omits.

---

## 10. Backtest before you deploy (offline)

Validate a range/rebalance rule against a price path before risking gas. Studio ships the **valuation
engine** (`aero_lp.backtest`) and the **scorer** (`aero_dashboard.SessionAnalyzer`); you supply the price
feed and the rule.

```python
from aero_lp.backtest import LPPosition, create_position, hodl_value

pos = create_position(price=20.0, capital_usd=10_000,
                      range_width_ticks=10, tick_spacing=50, ts=0)   # CL50, ~±5%
for price in price_path:                       # ← real candles or synthetic
    if not pos.in_range(price):                # ← YOUR rebalance rule (alpha)
        pos = create_position(price=price, capital_usd=pos.value_at(price),
                              range_width_ticks=10, tick_spacing=50, ts=...)
    lp_value = pos.value_at(price)
    il = lp_value - hodl_value(10_000, 20.0, price)   # LP vs HODL
    # write {ts, equity_usd, price, in_range, position_value_usd, il_usd} to snapshots.jsonl

from aero_dashboard import SessionAnalyzer
print(SessionAnalyzer.load("out_dir", strategy="backtest", pair="WETH-cbBTC").summary())
```

Runnable end-to-end, one per approach:
- **`examples/backtest_lp.py`** — S1 sniper: neutral centered range, re-center on OOR.
- **`examples/backtest_s17.py`** — S17 directional: asymmetric placement
  (`create_position(direction=, offset_pct=)`) leaned by a stub momentum signal + TP/SL exits to cash.

Both write `snapshots.jsonl` (→ printed return / Sharpe / drawdown / time-in-range / rebalances) that
renders in the same dashboard as live (§8). Swap the synthetic path for historical candles and the stub
signal/rule for your own. *Not shipped:* the desk's `scenario_builder` (regime-aware scenario
construction), signal-driven sims, and tuned rebalance policies — those are the alpha.

**Use the REAL APR, not a guess.** Emission APR is range- and time-specific (a tight sniper range can
read 150-200%+; a wide range single digits). Fetch it from a live position instead of hardcoding —
`examples/live_apr_backtest.py`:
```python
from aero_lp import GaugeMonitor
from aero_lp.backtest import live_position_apr, live_gauge_inputs, emission_income_flat_apr
gm = GaugeMonitor(rpc_url=BASE_RPC_URL)
apr = live_position_apr(gm, token_id, gauge)["apr_pct"]          # the actual measured APR
# in the loop:  emissions += emission_income_flat_apr(apr/100, position_value)
# or for range-sweeps:  live_gauge_inputs(gm, token_id, gauge, width) → liquidity-share inputs
```
`live_position_apr` = `aero_per_day_usd · 365 / position_value_usd` (what the desk's `predicted_apr_pct`
reports). `GaugeMonitor.rank_pools_by_emission(t0, t1)` gives the same for *prospective* pools you haven't
entered yet.

---

### Method reference (what each step calls)

| Step | Call | Returns |
|------|------|---------|
| discover | `PoolDiscovery.find_pools(t0, t1, tick_spacings=[50])` | `list[PoolState]` |
| rank (S1) | `GaugeMonitor.rank_pools_by_emission(t0, t1, [50])` | `list[PoolEmissionRank]` (`.efficiency`, `.aero_per_day`, `.is_alive`) |
| range | `PoolDiscovery.suggest_range(pool, width_bps=)` | `RangeSuggestion` (`.tick_lower/.tick_upper`) |
| mint | `Executor.mint_position(MintParams(...))` | `MintResult` (`.token_id`) |
| stake | `Executor.stake(token_id, gauge)` | `TxResult` |
| PnL/IL | `GaugeMonitor.get_position_pnl(token_id, gauge)` | `PositionPnL` (`.il_pct`, `.in_range`, `.aero_per_day`) |
| rebalance check | `GaugeMonitor.should_rebalance(token_id, gauge)` | `RebalanceRecommendation` (`.recommendation`, `.reason`) |
| rebalance | `Executor.rebalance(token_id, lo, hi, gauge_address=)` | `RebalanceResult` (`.new_token_id`) |
| exit | `unstake → claim_rewards → close_position` (or `emergency_exit`) | `TxResult`s |

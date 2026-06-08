# aerodrome-lp-studio

**Aerodrome (Base) LP management + sniping primitives, *with* a dashboard — in one repo.** Discover
pools, read gauge emissions, compute position PnL & impermanent loss, mint/stake/remove on-chain, and
**see it all** in a Streamlit UI.

> Extracted from a private trading desk. **Mechanics only** — pool discovery, gauge/PnL/IL reads, an
> on-chain executor, and a dashboard. The *tuned* sniping selection, range-sizing, and rebalance triggers
> (the edge) stay private; sniping is shown here as primitives + a trivial example rule you replace.

## Two halves, one install
```
src/aero_lp/          on-chain primitives  (pool discovery · gauge/emission · PnL & IL · mint/stake/remove executor · deployment registry · math)
src/aero_dashboard/   Streamlit UI         (JSONL loaders · equity/drawdown/metrics/price-range components · live.py glue → aero_lp)
examples/             manage_demo.py (live PnL) · snipe_demo.py (emission rank + dry-run mint) · sample-snapshots/ (offline demo data)
```
`pip install -e .` gives you both: `import aero_lp` to act on-chain, `aero-dashboard` (or `streamlit run`) to visualize.

## Run the dashboard (offline, no keys)
```bash
pip install -e .
streamlit run src/aero_dashboard/app.py        # 3 bundled sample strategies: equity, drawdown, metrics, hedge ratio
```

## Manage / snipe (live — needs an RPC)
```python
from aero_dashboard.live import live_positions_frame          # toolkit → dashboard frame
df = live_positions_frame(rpc_url, [{"token_id": 1073536, "gauge": "0x61E0B104..."}])
# df has equity_usd, il_pct, in_range, aero_per_day — render it in the dashboard

from aero_lp import GaugeMonitor, AerodromeExecutor, SLIPSTREAM_V3_CONTRACTS
gm = GaugeMonitor(rpc_url=rpc)                                 # read emissions / PnL
ex = AerodromeExecutor(dry_run=True, nfpm_address=SLIPSTREAM_V3_CONTRACTS["nfpm"], ...)  # mint/stake (dry-run)
```
See `examples/manage_demo.py` and `examples/snipe_demo.py`. Writes default to **dry-run**; supply RPC +
keystore/private key (`.env.example`) to send. Verify `gauge.nft() == executor.nfpm` before staking a
migrated pair.

## How the halves connect
The dashboard reads the same snapshot schema the toolkit (and the private bots) produce. `live.py` is the
bridge: it calls `aero_lp.GaugeMonitor.get_position_pnl(...)` and shapes the result into the exact
DataFrame the dashboard components render — so the *same UI* shows backtest samples (offline) or your live
book (RPC).

## What's deliberately out
The tuned sniping logic — `snipe_engine` (efficiency scoring / pool selection), `vol_range` (adaptive
range sizing), and the rebalance/dust triggers. Those are the alpha. You get the primitives + a "pick the
highest-emission pool" stub to replace with your own.

## Test
```bash
pip install -e ".[dev]" && pytest      # toolkit primitives + IL math + dashboard headless render + alpha-absence
```

## License
MIT.

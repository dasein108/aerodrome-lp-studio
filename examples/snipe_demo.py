"""Sniping MECHANICS (live) — rank a pair's pools by AERO/day emission, then show the
mint+stake flow in dry-run. The desk's tuned selection/range/dust logic is NOT here;
this is the primitive read + the on-chain action, with a trivial 'pick highest emission'
rule you can replace with your own.
Needs BASE_RPC_URL (read). Writes stay dry_run=True (no wallet needed)."""
import os
from aero_lp import GaugeMonitor, AerodromeExecutor, SLIPSTREAM_V3_CONTRACTS, TOKEN_ADDRESSES


def main():
    rpc = os.environ.get("BASE_RPC_URL")
    if not rpc:
        print("Set BASE_RPC_URL to run. (read-only; writes are dry-run)")
        return
    # 1) READ (primitive): rank WETH/cbBTC pools by AERO/day emission.
    gm = GaugeMonitor(rpc_url=rpc)
    ranked = gm.rank_pools_by_emission(TOKEN_ADDRESSES["WETH"], TOKEN_ADDRESSES["cbBTC"])
    for r in ranked:
        print(f"CL{r.tick_spacing}  {r.pool_address}  aero/day {r.aero_per_day:.2f}  "
              f"eff {r.efficiency:.3e}  alive={r.is_alive}")
    best = max((r for r in ranked if r.is_alive), key=lambda r: r.efficiency, default=None)
    print("STUB selection (replace with your edge):", best.pool_address if best else "no live pool")

    # 2) ACT (dry-run): the executor that would mint+stake on the v3 deployment.
    ex = AerodromeExecutor(
        dry_run=True,
        nfpm_address=SLIPSTREAM_V3_CONTRACTS["nfpm"],
        cl_factory_address=SLIPSTREAM_V3_CONTRACTS["cl_factory"],
        rpc_url=rpc,
    )
    print("executor ready (dry_run) on v3 NFPM:", ex.nfpm_address if hasattr(ex, "nfpm_address") else "set")
    print("Next: suggest_range(best.pool_address) → ex.mint_position(...) → ex.stake(token_id, best.gauge_address).")


if __name__ == "__main__":
    main()

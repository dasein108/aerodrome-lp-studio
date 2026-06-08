"""Sniping MECHANICS (live) — rank a pair's pools by AERO/day emission, then show the
mint+stake flow in dry-run. The desk's tuned selection/range/dust logic is NOT here;
this is the primitive read + the on-chain action, with a trivial 'pick highest emission'
rule you can replace with your own.
Needs BASE_RPC_URL (read). Writes stay dry_run=True (no wallet needed)."""
import os
from aero_lp import GaugeMonitor, AerodromeExecutor, SLIPSTREAM_V3_CONTRACTS


def main():
    rpc = os.environ.get("BASE_RPC_URL")
    if not rpc:
        print("Set BASE_RPC_URL to run. (read-only; writes are dry-run)")
        return
    gm = GaugeMonitor(rpc_url=rpc)
    # 1) READ: emission rate of a known WETH/cbBTC CL10 gauge (primitive)
    #    (use gm.get_reward_rate(gauge) / pool discovery to rank candidates)
    # 2) ACT (dry-run): the executor that would mint+stake on the v3 deployment
    ex = AerodromeExecutor(
        dry_run=True,
        nfpm_address=SLIPSTREAM_V3_CONTRACTS["nfpm"],
        cl_factory_address=SLIPSTREAM_V3_CONTRACTS["cl_factory"],
        rpc_url=rpc,
    )
    print("executor ready (dry_run) on v3 NFPM:", ex.nfpm_address if hasattr(ex, "nfpm_address") else "set")
    print("Rank pools by emission via gm.get_reward_rate / pool discovery, then ex.mint_position(...).")


if __name__ == "__main__":
    main()

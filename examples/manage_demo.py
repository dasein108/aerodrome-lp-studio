"""LP management (live) — read a wallet's positions' PnL/IL via aero_lp and print them.
Needs BASE_RPC_URL + the token_id/gauge of your staked position(s)."""
import os
from aero_dashboard.live import live_positions_frame

POSITIONS = [
    # {"token_id": 1073536, "gauge": "0x61E0B104...", "deposited_usd": 380.0},
]


def main():
    rpc = os.environ.get("BASE_RPC_URL")
    if not rpc or not POSITIONS:
        print("Set BASE_RPC_URL and fill POSITIONS with your {token_id, gauge} to run live.")
        return
    df = live_positions_frame(rpc, POSITIONS)
    print(df[["token_id", "equity_usd", "il_pct", "in_range", "aero_per_day"]].to_string(index=False))


if __name__ == "__main__":
    main()

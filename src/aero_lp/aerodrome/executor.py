"""
Aerodrome Executor — Write Operations for Slipstream LP Management

Provides mint, remove, swap, stake/unstake, collect, and rebalance operations
on Aerodrome Slipstream (concentrated liquidity) on Base network.

Usage:
    executor = AerodromeExecutor(dry_run=True)  # Simulation mode
    result = executor.mint_position(MintParams(...))
    executor.stake(result.token_id, gauge_address)

────────────────────────────────────────────────────────────────────────
RPC tier policy: this entire module uses build_web3_hot() (premium-first
failover). Every read here either feeds a tx in the same call, or
verifies tx outcome (post-mint positions check, post-collect owed=0).
Stale reads here = mint reverts / wrong-tick capital loss. Do NOT
downgrade to bulk tier without re-evaluating each call site.

Inline call-site comments use "# RPC: HOT" / "# RPC: WRITE" tags so
"grep '# RPC:' executor.py" shows the full critical-path map for
incident triage.
"""

import logging
import math
import time
from typing import Optional

from web3 import Web3

from .contracts import (
    SLIPSTREAM_CONTRACTS,
    TOKEN_ADDRESSES,
    CL100_POSITION_MANAGER_ABI,
    CL100_GAUGE_ABI,
    ERC20_ABI,
)
from .write_abis import (
    NFPM_WRITE_ABI,
    SWAP_ROUTER_ABI,
    QUOTER_V2_ABI,
    CL_GAUGE_WRITE_ABI,
    ERC20_WRITE_ABI,
    WETH_ABI,
)
from .types_write import (
    MintParams,
    MintResult,
    SwapParams,
    TxResult,
    RebalanceResult,
    MigrateResult,
    MAX_UINT128,
    MAX_UINT256,
)
from .tx_builder import TransactionBuilder
from .fetcher import build_web3_hot

logger = logging.getLogger(__name__)

# Combine read + write ABIs for contracts that need both
NFPM_FULL_ABI = CL100_POSITION_MANAGER_ABI + NFPM_WRITE_ABI
CL_GAUGE_FULL_ABI = CL100_GAUGE_ABI + CL_GAUGE_WRITE_ABI
ERC20_FULL_ABI = ERC20_ABI + ERC20_WRITE_ABI

# NFPM gauge resolution cache
_gauge_nfpm_cache: dict[str, str] = {}


class AerodromeExecutor:
    """Execute write operations on Aerodrome Slipstream.

    Args:
        rpc_url: Base RPC endpoint.
        private_key: Hex private key. Falls back to BASE_PRIVATE_KEY env var.
        dry_run: If True, simulate all transactions via eth_call without submitting.
        slippage_bps: Default slippage tolerance in basis points (50 = 0.5%).
        nfpm_address: NonfungiblePositionManager address. Defaults to initial deployment.
        cl_factory_address: CLFactory address. Defaults to initial deployment.
        swap_router_address: SwapRouter address. Defaults to initial deployment.
        quoter_address: QuoterV2 address. Defaults to initial deployment.

    All four deployment addresses default to the initial Slipstream deployment, so
    existing strategies are unaffected. Pass a matched set (e.g. SLIPSTREAM_V3_CONTRACTS)
    to operate on a different deployment — they MUST share the same CLFactory, or the
    swap router will route through a pool the mint path didn't price.
    """

    def __init__(
        self,
        rpc_url: str | None = None,
        private_key: Optional[str] = None,
        dry_run: bool = False,
        slippage_bps: int = 50,
        nfpm_address: str = SLIPSTREAM_CONTRACTS["nfpm"],
        cl_factory_address: str = SLIPSTREAM_CONTRACTS["cl_factory"],
        swap_router_address: str = SLIPSTREAM_CONTRACTS["swap_router"],
        quoter_address: str = SLIPSTREAM_CONTRACTS["quoter_v2"],
    ):
        # RPC: HOT — executor reads (slot0, positions, balances) feed directly
        # into mint/swap/collect tx submission. Stale reads cause mint reverts
        # (failure mode #7). Premium-first failover. Same w3 used by tx_builder
        # for nonce, gas estimate, sendRawTransaction.
        self.w3 = build_web3_hot(rpc_url)
        self.tx = TransactionBuilder(self.w3, private_key, dry_run=dry_run)
        self.dry_run = dry_run
        self.slippage_bps = slippage_bps
        self.nfpm_address = Web3.to_checksum_address(nfpm_address)
        self.cl_factory_address = Web3.to_checksum_address(cl_factory_address)
        self.swap_router_address = Web3.to_checksum_address(swap_router_address)
        self.quoter_address = Web3.to_checksum_address(quoter_address)

        # Contract instances
        self.nfpm = self.w3.eth.contract(address=self.nfpm_address, abi=NFPM_FULL_ABI)
        self.swap_router = self.w3.eth.contract(
            address=self.swap_router_address, abi=SWAP_ROUTER_ABI
        )
        self.quoter = self.w3.eth.contract(
            address=self.quoter_address, abi=QUOTER_V2_ABI
        )

        logger.info(
            "AerodromeExecutor initialized: wallet=%s, nfpm=%s, dry_run=%s",
            self.tx.address,
            self.nfpm_address,
            self.dry_run,
        )

    @property
    def address(self) -> str:
        return self.tx.address

    # ─── Token Operations ────────────────────────────────────────────────────

    def get_allowance(self, token: str, spender: str) -> int:
        """Check current ERC-20 allowance."""
        token = Web3.to_checksum_address(token)
        spender = Web3.to_checksum_address(spender)
        c = self.w3.eth.contract(address=token, abi=ERC20_FULL_ABI)
        # RPC: HOT — gates approve tx; stale value can over/under-approve.
        return c.functions.allowance(self.address, spender).call()

    def approve_token(
        self, token: str, spender: str, amount: int = MAX_UINT256
    ) -> TxResult:
        """Approve ERC-20 token spending."""
        token = Web3.to_checksum_address(token)
        spender = Web3.to_checksum_address(spender)
        c = self.w3.eth.contract(address=token, abi=ERC20_FULL_ABI)
        data = c.encode_abi("approve", args=[spender, amount])
        receipt = self.tx.send_tx(token, bytes.fromhex(data[2:]))
        return _receipt_to_result(receipt)

    def ensure_approval(
        self, token: str, spender: str, amount: int
    ) -> Optional[TxResult]:
        """Approve only if current allowance is insufficient."""
        current = self.get_allowance(token, spender)
        if current >= amount:
            return None
        logger.info(
            "Approving %s for %s (current=%d, needed=%d)",
            token[:10],
            spender[:10],
            current,
            amount,
        )
        return self.approve_token(token, spender)

    def approve_nft(self, token_id: int, spender: str) -> TxResult:
        """Approve an NFT for transfer (e.g., to gauge for staking)."""
        spender = Web3.to_checksum_address(spender)
        data = self.nfpm.encode_abi("approve", args=[spender, token_id])
        receipt = self.tx.send_tx(self.nfpm_address, bytes.fromhex(data[2:]))
        return _receipt_to_result(receipt)

    # ─── ETH Wrapping ──────────────────────────────────────────────────────

    def wrap_eth(self, amount_wei: int) -> TxResult:
        """Wrap native ETH → WETH. Sends ETH value to the WETH contract deposit()."""
        weth_addr = Web3.to_checksum_address(TOKEN_ADDRESSES["WETH"])
        weth = self.w3.eth.contract(address=weth_addr, abi=WETH_ABI)
        data = weth.encode_abi("deposit")
        receipt = self.tx.send_tx(weth_addr, bytes.fromhex(data[2:]), value=amount_wei)
        logger.info("Wrapped %d wei ETH → WETH", amount_wei)
        return _receipt_to_result(receipt)

    def unwrap_weth(self, amount_wei: int) -> TxResult:
        """Unwrap WETH → native ETH."""
        weth_addr = Web3.to_checksum_address(TOKEN_ADDRESSES["WETH"])
        weth = self.w3.eth.contract(address=weth_addr, abi=WETH_ABI)
        data = weth.encode_abi("withdraw", args=[amount_wei])
        receipt = self.tx.send_tx(weth_addr, bytes.fromhex(data[2:]))
        logger.info("Unwrapped %d wei WETH → ETH", amount_wei)
        return _receipt_to_result(receipt)

    def auto_wrap_eth(self, min_eth_reserve: int = 5 * 10**15) -> Optional[TxResult]:
        """Wrap all native ETH to WETH, keeping a reserve for gas.

        Args:
            min_eth_reserve: Keep this much native ETH for gas (default 0.005 ETH).

        Returns:
            TxResult if wrapped, None if nothing to wrap.
        """
        # RPC: HOT — drives wrap_eth tx amount; stale = wrong wrap size.
        eth_balance = self.w3.eth.get_balance(self.address)
        available = eth_balance - min_eth_reserve
        if available <= 0:
            logger.info(
                "No ETH to wrap (balance=%d, reserve=%d)", eth_balance, min_eth_reserve
            )
            return None
        logger.info(
            "Auto-wrapping %d wei ETH (keeping %d for gas)", available, min_eth_reserve
        )
        return self.wrap_eth(available)

    def check_gas_reserve(self, min_eth: int = 5 * 10**15) -> tuple[bool, float]:
        """Check if wallet has enough native ETH for gas.

        Args:
            min_eth: Minimum ETH in wei (default 0.005 ETH).

        Returns:
            (has_enough, balance_eth) tuple.
        """
        # RPC: HOT — gates "skip multi-tx op" decision; stale value can
        # let an op start that runs out of gas mid-flow.
        balance = self.w3.eth.get_balance(self.address)
        balance_eth = balance / 1e18
        return balance >= min_eth, balance_eth

    # ─── LP Position Operations ──────────────────────────────────────────────

    def mint_position(self, params: MintParams) -> MintResult:
        """Create a new LP position.

        Automatically ensures token approvals before minting.
        """
        token0 = Web3.to_checksum_address(params.token0)
        token1 = Web3.to_checksum_address(params.token1)

        # Ensure correct token ordering
        if int(token0, 16) > int(token1, 16):
            raise ValueError(
                f"token0 ({token0}) must be < token1 ({token1}) by address. Swap them."
            )

        # Ensure approvals
        if params.amount0_desired > 0:
            self.ensure_approval(token0, self.nfpm_address, params.amount0_desired)
        if params.amount1_desired > 0:
            self.ensure_approval(token1, self.nfpm_address, params.amount1_desired)

        # Min amounts: use explicit values if provided, otherwise 0.
        # For CL positions the pool determines exact amounts from the tick range,
        # so slippage-based mins on desired amounts cause PSC reverts when
        # desired >> what the range can absorb.
        amount0_min = params.amount0_min if params.amount0_min else 0
        amount1_min = params.amount1_min if params.amount1_min else 0

        recipient = (
            Web3.to_checksum_address(params.recipient)
            if params.recipient
            else self.address
        )
        deadline = params.deadline if params.deadline else self.tx.get_deadline()

        mint_params = (
            token0,
            token1,
            params.tick_spacing,
            params.tick_lower,
            params.tick_upper,
            params.amount0_desired,
            params.amount1_desired,
            amount0_min,
            amount1_min,
            recipient,
            deadline,
            params.sqrt_price_x96,
        )

        data = self.nfpm.encode_abi("mint", args=[mint_params])
        receipt = self.tx.send_tx(self.nfpm_address, bytes.fromhex(data[2:]))

        # Decode return values from logs or simulation
        if receipt.get("dry_run"):
            return MintResult(
                token_id=0,
                liquidity=0,
                amount0=0,
                amount1=0,
                tx_hash="0x" + "00" * 32,
                gas_used=0,
            )

        # Parse Transfer event to get tokenId
        token_id = _parse_mint_token_id(self.w3, receipt)
        tx_hash = (
            receipt["transactionHash"].hex()
            if isinstance(receipt["transactionHash"], bytes)
            else receipt["transactionHash"]
        )

        # Decode IncreaseLiquidity to get actual liquidity + amounts used.
        # Required for zero-liquidity detection and dust accounting.
        liquidity, amount0_used, amount1_used = _parse_increase_liquidity(
            self.w3, receipt, token_id
        )

        logger.info(
            "Minted position #%d (liquidity=%d, amount0=%d, amount1=%d, gas=%d)",
            token_id,
            liquidity,
            amount0_used,
            amount1_used,
            receipt["gasUsed"],
        )
        return MintResult(
            token_id=token_id,
            liquidity=liquidity,
            amount0=amount0_used,
            amount1=amount1_used,
            tx_hash=tx_hash,
            gas_used=receipt["gasUsed"],
        )

    def increase_liquidity(
        self,
        token_id: int,
        amount0: int,
        amount1: int,
        slippage_bps: Optional[int] = None,
    ) -> TxResult:
        """Add liquidity to an existing position."""
        slippage = slippage_bps or self.slippage_bps
        deadline = self.tx.get_deadline()

        # Get position to find tokens for approval
        # RPC: HOT — feeds approve() then increaseLiquidity() in same call.
        # Wrong tokens read = approval to wrong contract = funds at risk.
        pos = self.nfpm.functions.positions(token_id).call()
        token0 = pos[2]  # token0 address
        token1 = pos[3]  # token1 address

        if amount0 > 0:
            self.ensure_approval(token0, self.nfpm_address, amount0)
        if amount1 > 0:
            self.ensure_approval(token1, self.nfpm_address, amount1)

        params = (
            token_id,
            amount0,
            amount1,
            _apply_slippage(amount0, slippage),
            _apply_slippage(amount1, slippage),
            deadline,
        )
        data = self.nfpm.encode_abi("increaseLiquidity", args=[params])
        receipt = self.tx.send_tx(self.nfpm_address, bytes.fromhex(data[2:]))
        return _receipt_to_result(receipt)

    def decrease_liquidity(
        self,
        token_id: int,
        liquidity: int,
        slippage_bps: Optional[int] = None,
    ) -> TxResult:
        """Remove liquidity from a position. Tokens stay in NFPM until collect().

        Returns TxResult with data={"amount0": int, "amount1": int} (raw wei,
        principal only) parsed from the DecreaseLiquidity event.
        """
        deadline = self.tx.get_deadline()

        params = (token_id, liquidity, 0, 0, deadline)  # No min amounts for decrease
        data = self.nfpm.encode_abi("decreaseLiquidity", args=[params])
        receipt = self.tx.send_tx(self.nfpm_address, bytes.fromhex(data[2:]))
        result = _receipt_to_result(receipt)
        try:
            event_topic = Web3.keccak(
                text="DecreaseLiquidity(uint256,uint128,uint256,uint256)"
            ).hex()
            for log in receipt.get("logs", []):
                topics = [t.hex() if isinstance(t, bytes) else t for t in log.get("topics", [])]
                if topics and topics[0] == event_topic:
                    log_data = log.get("data", b"")
                    if isinstance(log_data, bytes):
                        log_data = log_data.hex()
                    elif log_data.startswith("0x"):
                        log_data = log_data[2:]
                    # Data layout: [liquidity 32B][amount0 32B][amount1 32B]
                    if len(log_data) >= 192:
                        amount0 = int(log_data[64:128], 16)
                        amount1 = int(log_data[128:192], 16)
                        return TxResult(
                            tx_hash=result.tx_hash,
                            gas_used=result.gas_used,
                            success=result.success,
                            block_number=result.block_number,
                            data={"amount0": amount0, "amount1": amount1},
                        )
        except Exception as e:
            logger.debug("Could not decode DecreaseLiquidity event: %s", e)
        return result

    def collect_fees(self, token_id: int) -> TxResult:
        """Collect all accumulated fees and withdrawn tokens from a position.

        Returns TxResult with data={"amount0": int, "amount1": int} (raw wei)
        parsed from the Collect event log.
        """
        params = (token_id, self.address, MAX_UINT128, MAX_UINT128)
        data = self.nfpm.encode_abi("collect", args=[params])
        receipt = self.tx.send_tx(self.nfpm_address, bytes.fromhex(data[2:]))
        result = _receipt_to_result(receipt)
        # Decode Collect event: Collect(uint256 tokenId, address recipient, uint256 amount0, uint256 amount1)
        try:
            collect_topic = Web3.keccak(text="Collect(uint256,address,uint256,uint256)").hex()
            for log in receipt.get("logs", []):
                topics = [t.hex() if isinstance(t, bytes) else t for t in log.get("topics", [])]
                if topics and topics[0] == collect_topic:
                    # amount0 and amount1 are in the data field (non-indexed)
                    log_data = log.get("data", b"")
                    if isinstance(log_data, bytes):
                        log_data = log_data.hex()
                    elif log_data.startswith("0x"):
                        log_data = log_data[2:]
                    # Data layout: [recipient 32B][amount0 32B][amount1 32B]
                    # Skip first 64 hex chars (recipient address)
                    if len(log_data) >= 192:
                        amount0 = int(log_data[64:128], 16)
                        amount1 = int(log_data[128:192], 16)
                        return TxResult(
                            tx_hash=result.tx_hash,
                            gas_used=result.gas_used,
                            success=result.success,
                            block_number=result.block_number,
                            data={"amount0": amount0, "amount1": amount1},
                        )
        except Exception as e:
            logger.debug("Could not decode Collect event: %s", e)
        return result

    def burn_position(self, token_id: int) -> TxResult:
        """Burn an empty NFT position (liquidity and fees must be 0)."""
        data = self.nfpm.encode_abi("burn", args=[token_id])
        receipt = self.tx.send_tx(self.nfpm_address, bytes.fromhex(data[2:]))
        return _receipt_to_result(receipt)

    def close_position(self, token_id: int) -> TxResult:
        """Full close: decrease all liquidity → collect → verify → burn.

        After collect, verifies owed0/owed1 are zero. If tokens remain stuck
        in the NFPM, retries collect up to 2 times before proceeding.
        """
        # RPC: HOT — drives decreaseLiquidity tx amount.
        pos = self.nfpm.functions.positions(token_id).call()
        liquidity = pos[7]

        if liquidity > 0:
            self.decrease_liquidity(token_id, liquidity)

        result = self.collect_fees(token_id)

        # Verify tokens were actually collected — owed slots should be 0
        for attempt in range(2):
            # RPC: HOT — post-tx verification. Stale read = false-positive
            # "stuck capital" alert OR missed real stuck capital. Failure
            # mode #1 in CLAUDE.md: must reflect block AFTER collect tx.
            pos_after = self.nfpm.functions.positions(token_id).call()
            if pos_after[10] == 0 and pos_after[11] == 0:
                break
            logger.warning(
                "Owed tokens stuck after collect (attempt %d): "
                "owed0=%d owed1=%d — retrying collect",
                attempt + 1,
                pos_after[10],
                pos_after[11],
            )
            result = self.collect_fees(token_id)

        # Final check — log warning if still stuck (will be collected on next close)
        # RPC: HOT — final post-tx verification before declaring success.
        pos_final = self.nfpm.functions.positions(token_id).call()
        if pos_final[10] > 0 or pos_final[11] > 0:
            logger.error(
                "CAPITAL STUCK in position #%d: owed0=%d owed1=%d. "
                "Run 'remove %d --execute' to collect manually.",
                token_id,
                pos_final[10],
                pos_final[11],
                token_id,
            )

        # Retry burn up to 3 times. Silent burn failures historically left
        # zero-liq stubs in the wallet that wallet-wide orphan_guards then
        # used to brick sibling strategies (see directional_lp_bugs.md
        # 2026-05-10). Now we retry, then surface the outcome via
        # result.data so the calling bot can emit a `burn_failed` strategy
        # event instead of relying on best-effort adoption to clean up.
        import time as _t

        burn_status = "skipped"
        burn_error: str | None = None
        for attempt in range(3):
            try:
                self.burn_position(token_id)
                burn_status = "succeeded"
                burn_error = None
                break
            except Exception as e:
                burn_error = f"{type(e).__name__}: {e}"
                burn_status = "failed"
                logger.warning(
                    "Burn attempt %d/3 failed for #%d: %s", attempt + 1, token_id, e
                )
                if attempt < 2:
                    _t.sleep(0.5 * (attempt + 1))
        if burn_status == "failed":
            logger.error(
                "BURN_FAILED for position #%d after 3 attempts: %s — "
                "NFT remains in wallet at zero liquidity (orphan stub). "
                "Use 'remove %d --execute' to investigate.",
                token_id, burn_error, token_id,
            )
        # Surface burn outcome to caller (TxResult.data dict). Frozen
        # dataclass cannot be mutated; rebuild with augmented data.
        from dataclasses import replace as _replace
        merged_data = dict(result.data or {})
        merged_data["burn_status"] = burn_status
        if burn_error is not None:
            merged_data["burn_error"] = burn_error
        return _replace(result, data=merged_data)

    # ─── Staking ─────────────────────────────────────────────────────────────

    def get_nfpm_for_gauge(self, gauge_address: str) -> str:
        """Resolve which NFPM a gauge uses (cached)."""
        gauge_address = Web3.to_checksum_address(gauge_address)
        if gauge_address not in _gauge_nfpm_cache:
            gauge = self.w3.eth.contract(address=gauge_address, abi=CL_GAUGE_FULL_ABI)
            # RPC: HOT — first-call only (cached). Resolves which NFPM to
            # send approve/deposit txs to. Wrong addr = tx reverts.
            _gauge_nfpm_cache[gauge_address] = gauge.functions.nft().call()
        return _gauge_nfpm_cache[gauge_address]

    def stake(self, token_id: int, gauge_address: str) -> TxResult:
        """Stake an NFT position in a gauge. Approves NFT transfer first."""
        gauge_address = Web3.to_checksum_address(gauge_address)

        # Resolve correct NFPM for this gauge
        gauge_nfpm = self.get_nfpm_for_gauge(gauge_address)
        nfpm = self.w3.eth.contract(address=gauge_nfpm, abi=NFPM_FULL_ABI)

        # Approve gauge to transfer NFT.
        # Use fixed gas limit (60k) — gas estimation often fails here because
        # the RPC node hasn't indexed the just-minted token yet.
        data = nfpm.encode_abi("approve", args=[gauge_address, token_id])
        self.tx.send_tx(gauge_nfpm, bytes.fromhex(data[2:]), gas_limit=60_000)

        # Deposit — fixed gas limit to avoid estimation failures from
        # race condition with the approve tx in the same/previous block.
        # Needs 600k+ as rebalanced positions can use ~490k.
        gauge = self.w3.eth.contract(address=gauge_address, abi=CL_GAUGE_FULL_ABI)
        data = gauge.encode_abi("deposit", args=[token_id])
        receipt = self.tx.send_tx(
            gauge_address, bytes.fromhex(data[2:]), gas_limit=700_000
        )
        logger.info("Staked position #%d in gauge %s", token_id, gauge_address[:10])
        return _receipt_to_result(receipt)

    def unstake(self, token_id: int, gauge_address: str) -> TxResult:
        """Unstake NFT from gauge. Auto-claims all pending AERO rewards.

        Idempotent. ``gauge.withdraw()`` reverts ``"NA"`` when ``msg.sender`` is
        not the staker — which is what a partially-completed prior close
        produces: unstake succeeded (NFT → wallet) but the following
        decrease/collect/burn reverted, so a naive close retries the *whole*
        sequence from unstake and loops forever on "NA". Guard: if the NFT
        already sits in the wallet it is not staked — return a no-op success so
        a resumable close (skip-decrease-when-liq-0 → collect → burn) proceeds.
        """
        gauge_address = Web3.to_checksum_address(gauge_address)
        # On-chain stake check — ownerOf on the gauge's own NFPM.
        nfpm_addr = Web3.to_checksum_address(self.get_nfpm_for_gauge(gauge_address))
        nfpm = self.w3.eth.contract(address=nfpm_addr, abi=NFPM_FULL_ABI)
        try:
            owner = nfpm.functions.ownerOf(token_id).call()
        except Exception:
            owner = None  # token missing/burned — let withdraw surface the real error
        if owner is not None and owner == self.tx.address:
            logger.info(
                "NFT #%d already unstaked (owner=wallet) — skipping gauge.withdraw, "
                "close can proceed to decrease/collect/burn",
                token_id,
            )
            return TxResult(
                tx_hash="", gas_used=0, success=True,
                data={"skipped": "already_unstaked"},
            )
        gauge = self.w3.eth.contract(address=gauge_address, abi=CL_GAUGE_FULL_ABI)
        data = gauge.encode_abi("withdraw", args=[token_id])
        receipt = self.tx.send_tx(gauge_address, bytes.fromhex(data[2:]))
        logger.info("Unstaked position #%d from gauge %s", token_id, gauge_address[:10])
        return _receipt_to_result(receipt)

    def claim_rewards(self, token_id: int, gauge_address: str) -> TxResult:
        """Claim AERO rewards without unstaking."""
        gauge_address = Web3.to_checksum_address(gauge_address)
        gauge = self.w3.eth.contract(address=gauge_address, abi=CL_GAUGE_FULL_ABI)
        data = gauge.encode_abi("getReward", args=[token_id])
        receipt = self.tx.send_tx(gauge_address, bytes.fromhex(data[2:]))
        return _receipt_to_result(receipt)

    # ─── Swaps ───────────────────────────────────────────────────────────────

    def quote_swap(
        self,
        token_in: str,
        token_out: str,
        amount_in: int,
        tick_spacing: int,
    ) -> int:
        """Get expected output amount for a swap (read-only via QuoterV2)."""
        token_in = Web3.to_checksum_address(token_in)
        token_out = Web3.to_checksum_address(token_out)
        params = (token_in, token_out, amount_in, tick_spacing, 0)
        try:
            # RPC: HOT — quote feeds amount_out_min (slippage guard) for swap tx.
            # Stale quote = swap reverts on slippage check.
            result = self.quoter.functions.quoteExactInputSingle(params).call()
            return result[0]  # amountOut
        except Exception:
            # QuoterV2 reverts with the result, decode from error
            data = self.quoter.encode_abi("quoteExactInputSingle", args=[params])
            # RPC: HOT — eth_call simulation fallback when contract uses
            # revert-as-return-value pattern. Same freshness need.
            raw = self.tx.simulate(self.quoter_address, bytes.fromhex(data[2:]))
            decoded = self.w3.codec.decode(
                ["uint256", "uint160", "uint32", "uint256"], raw
            )
            return decoded[0]

    def swap_exact_input(self, params: SwapParams) -> TxResult:
        """Swap tokens via SwapRouter."""
        token_in = Web3.to_checksum_address(params.token_in)
        token_out = Web3.to_checksum_address(params.token_out)
        recipient = (
            Web3.to_checksum_address(params.recipient)
            if params.recipient
            else self.address
        )
        deadline = params.deadline if params.deadline else self.tx.get_deadline()

        # Ensure approval
        self.ensure_approval(token_in, self.swap_router_address, params.amount_in)

        # Calculate min output with slippage
        amount_out_min = params.amount_out_min
        if not amount_out_min:
            quoted = self.quote_swap(
                token_in, token_out, params.amount_in, params.tick_spacing
            )
            amount_out_min = _apply_slippage(quoted, self.slippage_bps)

        swap_params = (
            token_in,
            token_out,
            params.tick_spacing,
            recipient,
            deadline,
            params.amount_in,
            amount_out_min,
            params.sqrt_price_limit_x96,
        )

        data = self.swap_router.encode_abi("exactInputSingle", args=[swap_params])
        receipt = self.tx.send_tx(self.swap_router_address, bytes.fromhex(data[2:]))
        return _receipt_to_result(receipt)

    # ─── Balance Management ─────────────────────────────────────────────────

    def get_balances(
        self,
        token0: str,
        token1: str,
        min_block: Optional[int] = None,
        timeout_s: float = 6.0,
    ) -> tuple[int, int]:
        """Read wallet balances for both tokens.

        When `min_block` is provided, waits until the node's latest block
        is at or above `min_block` before querying, and pins the eth_call
        to that block. This avoids stale read-after-write: on Base, even
        after `eth_getTransactionReceipt` confirms, a subsequent `eth_call`
        at "latest" via a load-balanced RPC can return pre-tx state for a
        short window. Passing `min_block=swap_tx.block_number` guarantees
        the balance reflects the swap. See sniper_bot_bugs.md: rebalance
        stub incident 2026-04-11.
        """
        token0 = Web3.to_checksum_address(token0)
        token1 = Web3.to_checksum_address(token1)

        if min_block is not None:
            deadline = time.time() + timeout_s
            while True:
                try:
                    # RPC: HOT — block_number polling for read-after-write
                    # synchronization. Each call must hit a node that's caught
                    # up; load-balanced RPCs can return pre-tx block during
                    # this poll window (incident 2026-04-11).
                    latest = self.w3.eth.block_number
                except Exception:
                    latest = 0
                if latest >= min_block:
                    break
                if time.time() >= deadline:
                    logger.warning(
                        "get_balances: timeout waiting for block %d (latest=%d) — "
                        "proceeding with stale read risk",
                        min_block,
                        latest,
                    )
                    break
                time.sleep(0.25)

        c0 = self.w3.eth.contract(address=token0, abi=ERC20_FULL_ABI)
        c1 = self.w3.eth.contract(address=token1, abi=ERC20_FULL_ABI)
        block_id = min_block if min_block is not None else "latest"
        # RPC: HOT — block-pinned balance reads feed mint amount0/amount1.
        # Stale reads silently cap mint to dust (sniper_bot_bugs.md #3).
        return (
            c0.functions.balanceOf(self.address).call(block_identifier=block_id),
            c1.functions.balanceOf(self.address).call(block_identifier=block_id),
        )

    def prepare_balances(
        self,
        token0: str,
        token1: str,
        tick_spacing: int,
        tick_lower: int,
        tick_upper: int,
        current_tick: int,
        min_swap_usd: float = 5.0,
        max_deploy_usd: float = 0.0,
    ) -> tuple[int, int, Optional[TxResult]]:
        """Swap tokens to match the ratio required by the LP range.

        Reads wallet balances, computes how much of each token the range needs,
        and swaps the excess side into the deficit side. Skips if the swap
        amount is below min_swap_usd.

        Args:
            token0: Token0 address.
            token1: Token1 address.
            tick_spacing: Pool tick spacing (needed for swap routing).
            tick_lower: Target range lower tick.
            tick_upper: Target range upper tick.
            current_tick: Current pool tick.
            min_swap_usd: Skip swap if value below this threshold.
            max_deploy_usd: Cap total USD to deploy (0 = no cap, use full wallet).
                When set, only uses up to this much of the wallet balance,
                leaving the rest for other strategies sharing the wallet.

        Returns:
            (amount0, amount1, swap_result) — actual amounts to use for minting,
            and the swap TxResult (or None if no swap needed).
        """
        token0 = Web3.to_checksum_address(token0)
        token1 = Web3.to_checksum_address(token1)
        bal0, bal1 = self.get_balances(token0, token1)

        # Get decimals
        from .cache import get_token_info, warm_token_cache

        warm_token_cache(self.w3, [token0, token1])
        t0_info = get_token_info(token0) or ("???", 18)
        t1_info = get_token_info(token1) or ("???", 18)
        d0, d1 = t0_info[1], t1_info[1]

        # Compute required ratio from V3 math
        decimal_adj = 10 ** (d0 - d1)
        price = (1.0001**current_tick) * decimal_adj
        pa = (1.0001**tick_lower) * decimal_adj
        pb = (1.0001**tick_upper) * decimal_adj
        sp, sa, sb = math.sqrt(price), math.sqrt(pa), math.sqrt(pb)

        if sp <= sa:
            target_frac0 = 1.0
        elif sp >= sb:
            target_frac0 = 0.0
        else:
            val0_per_l = (1.0 / sp - 1.0 / sb) * price
            val1_per_l = sp - sa
            total = val0_per_l + val1_per_l
            target_frac0 = val0_per_l / total if total > 0 else 0.5

        # Get USD prices for threshold check
        from .prices import _get_token_price_usd

        cache: dict = {}
        t0_price_usd = _get_token_price_usd(self.w3, token0, cache)
        t1_price_usd = _get_token_price_usd(self.w3, token1, cache)

        # Current value of each side
        val0_usd = (bal0 / 10**d0) * t0_price_usd
        val1_usd = (bal1 / 10**d1) * t1_price_usd
        total_usd = val0_usd + val1_usd

        if total_usd == 0:
            logger.warning("Wallet has zero balance for both tokens")
            return bal0, bal1, None

        # Cap to strategy budget if set (multi-strategy wallet sharing)
        if max_deploy_usd > 0 and total_usd > max_deploy_usd:
            scale = max_deploy_usd / total_usd
            bal0 = int(bal0 * scale)
            bal1 = int(bal1 * scale)
            val0_usd *= scale
            val1_usd *= scale
            logger.info(
                "Capital cap: wallet $%.2f → using $%.2f (%.0f%%)",
                total_usd, max_deploy_usd, scale * 100,
            )
            total_usd = max_deploy_usd

        current_frac0 = val0_usd / total_usd
        target_val0_usd = total_usd * target_frac0
        diff_usd = val0_usd - target_val0_usd  # positive = too much token0

        logger.info(
            "Balance check: $%.2f token0 (%.1f%%), $%.2f token1 (%.1f%%), target %.1f%%/%.1f%%, diff $%.2f",
            val0_usd,
            current_frac0 * 100,
            val1_usd,
            (1 - current_frac0) * 100,
            target_frac0 * 100,
            (1 - target_frac0) * 100,
            diff_usd,
        )

        # Skip if below threshold
        if abs(diff_usd) < min_swap_usd:
            logger.info(
                "Swap skipped: imbalance $%.2f < min $%.2f", abs(diff_usd), min_swap_usd
            )
            return bal0, bal1, None

        # Execute swap
        if diff_usd > 0:
            # Too much token0, swap excess to token1
            swap_amount = int((diff_usd / t0_price_usd) * 10**d0)
            swap_amount = min(swap_amount, bal0 - 1)  # keep at least 1 wei
            if swap_amount <= 0:
                return bal0, bal1, None
            logger.info("Swapping %d token0 ($%.2f) → token1", swap_amount, diff_usd)
            swap_result = self.swap_exact_input(
                SwapParams(
                    token_in=token0,
                    token_out=token1,
                    amount_in=swap_amount,
                    tick_spacing=tick_spacing,
                )
            )
        else:
            # Too much token1, swap excess to token0
            swap_usd = abs(diff_usd)
            swap_amount = int((swap_usd / t1_price_usd) * 10**d1)
            swap_amount = min(swap_amount, bal1 - 1)
            if swap_amount <= 0:
                return bal0, bal1, None
            logger.info("Swapping %d token1 ($%.2f) → token0", swap_amount, swap_usd)
            swap_result = self.swap_exact_input(
                SwapParams(
                    token_in=token1,
                    token_out=token0,
                    amount_in=swap_amount,
                    tick_spacing=tick_spacing,
                )
            )

        # Re-read balances AFTER swap — pin to swap's block to beat the
        # Base load-balanced-RPC read-after-write lag. Reading at "latest"
        # here can return pre-swap state for 1–2 blocks and leak stale
        # values into the mint caps. See sniper_bot_bugs.md 2026-04-11.
        swap_block = swap_result.block_number if swap_result else None
        bal0, bal1 = self.get_balances(token0, token1, min_block=swap_block)
        new_val0 = (bal0 / 10**d0) * t0_price_usd
        new_val1 = (bal1 / 10**d1) * t1_price_usd
        post_swap_usd = new_val0 + new_val1
        logger.info(
            "After swap: $%.2f token0 + $%.2f token1 (block=%s)",
            new_val0,
            new_val1,
            swap_block,
        )

        # Re-apply cap after swap — the swap moved real tokens in the wallet,
        # so post-swap balances may exceed the strategy's budget.
        if max_deploy_usd > 0 and post_swap_usd > max_deploy_usd:
            scale = max_deploy_usd / post_swap_usd
            bal0 = int(bal0 * scale)
            bal1 = int(bal1 * scale)
            logger.info(
                "Post-swap cap: $%.2f → $%.2f (%.0f%%)",
                post_swap_usd, max_deploy_usd, scale * 100,
            )

        # Log tick drift — the swap may have moved the pool tick,
        # which changes the ratio the NFPM mint expects.
        try:
            _slot0_abi = [
                {
                    "name": "slot0",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [],
                    "outputs": [
                        {"type": "uint160"},
                        {"type": "int24"},
                        {"type": "uint16"},
                        {"type": "uint16"},
                        {"type": "uint16"},
                        {"type": "bool"},
                    ],
                }
            ]
            _factory_abi = [
                {
                    "name": "getPool",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [
                        {"type": "address"},
                        {"type": "address"},
                        {"type": "int24"},
                    ],
                    "outputs": [{"type": "address"}],
                }
            ]
            _factory = self.w3.eth.contract(
                address=self.cl_factory_address,
                abi=_factory_abi,
            )
            # RPC: HOT — post-swap tick observation for drift logging.
            # Used informationally; not directly fed into next tx but
            # surfaced in incident logs.
            _pool_addr = _factory.functions.getPool(token0, token1, tick_spacing).call()
            _pool_c = self.w3.eth.contract(address=_pool_addr, abi=_slot0_abi)
            post_tick = _pool_c.functions.slot0().call()[1]
            if post_tick != current_tick:
                logger.info(
                    "Tick drifted %d → %d during swap (%d ticks)",
                    current_tick,
                    post_tick,
                    abs(post_tick - current_tick),
                )
        except Exception:
            pass

        return bal0, bal1, swap_result

    # ─── Compound Operations ─────────────────────────────────────────────────

    def rebalance(
        self,
        token_id: int,
        new_tick_lower: int,
        new_tick_upper: int,
        gauge_address: Optional[str] = None,
        min_swap_usd: float = 5.0,
        max_deploy_usd: float = 0.0,
    ) -> RebalanceResult:
        """Full rebalance: unstake → remove → collect → auto-swap → mint new → stake.

        If gauge_address is provided, unstakes before removal and re-stakes after.
        Auto-swaps tokens to match the new range ratio if imbalance > min_swap_usd.
        """
        steps = 0
        total_gas = 0
        tx_hashes: list[str] = []
        was_staked = gauge_address is not None

        # Step 1: Unstake if staked
        if was_staked:
            result = self.unstake(token_id, gauge_address)
            total_gas += result.gas_used
            tx_hashes.append(result.tx_hash)
            steps += 1

        # Step 2: Get position data
        # RPC: HOT — drives every subsequent step in rebalance flow
        # (decrease/collect/mint). Wrong values = whole rebalance corrupt.
        pos = self.nfpm.functions.positions(token_id).call()
        token0 = pos[2]
        token1 = pos[3]
        tick_spacing = pos[4]
        liquidity = pos[7]

        # Step 3: Remove liquidity (returns principal amount0/amount1)
        decrease_amount0 = 0
        decrease_amount1 = 0
        if liquidity > 0:
            result = self.decrease_liquidity(token_id, liquidity)
            total_gas += result.gas_used
            tx_hashes.append(result.tx_hash)
            steps += 1
            if result.data:
                decrease_amount0 = result.data.get("amount0", 0)
                decrease_amount1 = result.data.get("amount1", 0)

        # Step 4: Collect tokens (= principal + accrued fees) + verify
        result = self.collect_fees(token_id)
        total_gas += result.gas_used
        tx_hashes.append(result.tx_hash)
        steps += 1
        collect_amount0 = (result.data or {}).get("amount0", 0)
        collect_amount1 = (result.data or {}).get("amount1", 0)
        # Fees = collected total minus decrease principal (clamp at 0 — tokensOwed
        # could include prior collect retries, leaving negative on edge cases)
        fees_token0 = max(0, collect_amount0 - decrease_amount0)
        fees_token1 = max(0, collect_amount1 - decrease_amount1)

        # Verify owed tokens were collected — retry once if stuck
        # RPC: HOT — post-tx verification (failure mode #1: silent owed-slot loss).
        pos_check = self.nfpm.functions.positions(token_id).call()
        if pos_check[10] > 0 or pos_check[11] > 0:
            logger.warning(
                "Rebalance: owed tokens stuck after collect (owed0=%d, owed1=%d) — retrying",
                pos_check[10],
                pos_check[11],
            )
            retry = self.collect_fees(token_id)
            total_gas += retry.gas_used
            tx_hashes.append(retry.tx_hash)
            retry_data = retry.data or {}
            fees_token0 += retry_data.get("amount0", 0)
            fees_token1 += retry_data.get("amount1", 0)

        # Step 5: Read CURRENT tick (post-collect, post-unstake — the pool
        # tick may have moved during the multi-step rebalance), then swap
        # to match the new range ratio, then mint with full wallet balance.
        slot0_abi = [
            {
                "name": "slot0",
                "type": "function",
                "stateMutability": "view",
                "inputs": [],
                "outputs": [
                    {"type": "uint160"},
                    {"type": "int24"},
                    {"type": "uint16"},
                    {"type": "uint16"},
                    {"type": "uint16"},
                    {"type": "bool"},
                ],
            }
        ]
        factory = self.w3.eth.contract(
            address=self.cl_factory_address,
            abi=[
                {
                    "name": "getPool",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [
                        {"type": "address"},
                        {"type": "address"},
                        {"type": "int24"},
                    ],
                    "outputs": [{"type": "address"}],
                }
            ],
        )
        # RPC: HOT — pool lookup + slot0 immediately before mint. THIS is
        # the failure-mode-#7 site (boundary tick reverts from read→submit
        # gap). Premium tier critical: any 1-block lag risks revert.
        pool_addr = factory.functions.getPool(
            Web3.to_checksum_address(token0),
            Web3.to_checksum_address(token1),
            tick_spacing,
        ).call()
        pool_c = self.w3.eth.contract(address=pool_addr, abi=slot0_abi)
        cur_tick = pool_c.functions.slot0().call()[1]

        # Swap to match range ratio using current (post-collect) tick
        _bal0, _bal1, swap_tx = self.prepare_balances(
            token0=token0,
            token1=token1,
            tick_spacing=tick_spacing,
            tick_lower=new_tick_lower,
            tick_upper=new_tick_upper,
            current_tick=cur_tick,
            min_swap_usd=min_swap_usd,
            max_deploy_usd=max_deploy_usd,
        )
        if swap_tx:
            total_gas += swap_tx.gas_used
            tx_hashes.append(swap_tx.tx_hash)
            steps += 1

        # Re-read tick AFTER swap — the swap moves the pool tick.
        # Use the post-swap tick for in-range check, not the pre-swap tick.
        # RPC: HOT — feeds in-range guard + mint amount0/amount1 sizing.
        cur_tick = pool_c.functions.slot0().call()[1]

        # Pass wallet balance to NFPM (capped to strategy budget if set).
        # Pin the read to the swap's block (if any) — see prepare_balances
        # for the rationale. Stale reads here silently cap the mint to
        # dust and produce a stub position (root cause of 2026-04-11 #3).
        mint_min_block = swap_tx.block_number if swap_tx else None
        bal0, bal1 = self.get_balances(token0, token1, min_block=mint_min_block)

        # Cap mint amounts to strategy budget (multi-wallet sharing)
        if max_deploy_usd > 0:
            from .prices import _get_token_price_usd
            from .cache import get_token_info, warm_token_cache

            warm_token_cache(self.w3, [token0, token1])
            t0_info = get_token_info(token0) or ("???", 18)
            t1_info = get_token_info(token1) or ("???", 18)
            d0, d1 = t0_info[1], t1_info[1]
            cache: dict = {}
            t0_p = _get_token_price_usd(self.w3, token0, cache)
            t1_p = _get_token_price_usd(self.w3, token1, cache)
            wallet_usd = (bal0 / 10**d0) * t0_p + (bal1 / 10**d1) * t1_p
            if wallet_usd > max_deploy_usd:
                scale = max_deploy_usd / wallet_usd
                bal0 = int(bal0 * scale)
                bal1 = int(bal1 * scale)
                logger.info(
                    "Rebalance mint cap: wallet $%.2f → using $%.2f",
                    wallet_usd, max_deploy_usd,
                )
        logger.info(
            "Rebalance mint: tick=%d range=[%d,%d] bal0=%d bal1=%d block>=%s",
            cur_tick,
            new_tick_lower,
            new_tick_upper,
            bal0,
            bal1,
            mint_min_block,
        )
        mint_params = MintParams(
            token0=token0,
            token1=token1,
            tick_spacing=tick_spacing,
            tick_lower=new_tick_lower,
            tick_upper=new_tick_upper,
            amount0_desired=bal0 - 1 if bal0 > 0 else 0,
            amount1_desired=bal1 - 1 if bal1 > 0 else 0,
        )
        # Uniswap V3 math: at cur_tick == new_tick_lower, position needs only
        # token0 (amount1=0 is correct). Block one-sided only when cur_tick is
        # strictly above the lower boundary but still in range — there both
        # tokens are required.
        in_range = new_tick_lower <= cur_tick < new_tick_upper
        needs_both = in_range and cur_tick > new_tick_lower
        if needs_both and (
            mint_params.amount0_desired <= 0 or mint_params.amount1_desired <= 0
        ):
            raise ValueError(
                "One-sided rebalance mint blocked: "
                f"tick={cur_tick}, range=[{new_tick_lower},{new_tick_upper}], "
                f"amount0={mint_params.amount0_desired}, amount1={mint_params.amount1_desired}"
            )
        mint_result = self.mint_position(mint_params)
        total_gas += mint_result.gas_used
        tx_hashes.append(mint_result.tx_hash)
        steps += 1

        # Step 5b: Verify new position has usable liquidity. A mint that
        # returns liquidity=0 OR a tiny stub (e.g. liquidity=1, typically
        # caused by stale balance reads capping amount_desired to dust)
        # must be treated as a hard failure — do NOT stake, do NOT burn
        # the old token. Raise so the caller records a failure + backoff
        # and the operator can inspect. The stub NFT will exist on-chain
        # and can be cleaned up manually via `unstake` + `remove`.
        MIN_USABLE_LIQUIDITY = 1_000  # stubs observed at liquidity=1
        if not self.dry_run and mint_result.liquidity < MIN_USABLE_LIQUIDITY:
            logger.error(
                "Rebalance mint produced stub position #%d "
                "(liquidity=%d, amount0=%d, amount1=%d). Aborting rebalance — "
                "capital remains in wallet; stub NFT needs manual cleanup.",
                mint_result.token_id,
                mint_result.liquidity,
                mint_result.amount0,
                mint_result.amount1,
            )
            raise RuntimeError(
                f"Rebalance mint produced stub position #{mint_result.token_id} "
                f"with liquidity={mint_result.liquidity} "
                f"(amount0={mint_result.amount0}, amount1={mint_result.amount1}). "
                f"Not staking. Manual cleanup: "
                f"`cli_write unstake {mint_result.token_id} --execute` "
                f"(if staked) then `cli_write remove {mint_result.token_id} --execute`."
            )

        # Step 6: Stake new position
        if was_staked:
            result = self.stake(mint_result.token_id, gauge_address)
            total_gas += result.gas_used
            tx_hashes.append(result.tx_hash)
            steps += 1

        # Step 7: Burn old position
        try:
            result = self.burn_position(token_id)
            total_gas += result.gas_used
            tx_hashes.append(result.tx_hash)
            steps += 1
        except Exception as e:
            logger.warning("Could not burn old position #%d: %s", token_id, e)

        logger.info(
            "Rebalanced #%d → #%d (%d steps, gas=%d)",
            token_id,
            mint_result.token_id,
            steps,
            total_gas,
        )
        return RebalanceResult(
            old_token_id=token_id,
            new_token_id=mint_result.token_id,
            new_liquidity=mint_result.liquidity,
            amount0=mint_result.amount0,
            amount1=mint_result.amount1,
            steps_completed=steps,
            total_gas_used=total_gas,
            tx_hashes=tuple(tx_hashes),
            fees_collected_token0=fees_token0,
            fees_collected_token1=fees_token1,
        )

    def migrate(
        self,
        token_id: int,
        new_token0: str,
        new_token1: str,
        new_tick_spacing: int,
        new_tick_lower: int,
        new_tick_upper: int,
        gauge_address_old: Optional[str] = None,
        gauge_address_new: Optional[str] = None,
        min_swap_usd: float = 1.0,
        aero_action: str = "sell",
        aero_compound_token_id: Optional[int] = None,
        aero_compound_lock_weeks: int = 208,
    ) -> MigrateResult:
        """Cross-pool migration: close old position → swap tokens → mint new → stake.

        Handles arbitrary token pair changes (e.g., WETH/cbBTC → WETH/USDC).
        Swaps leftover tokens from the old pool into tokens needed for the new pool.

        Args:
            token_id: Old position NFT token ID.
            new_token0: Token0 address for the new pool.
            new_token1: Token1 address for the new pool.
            new_tick_spacing: Tick spacing of the new pool.
            new_tick_lower: Lower tick for new position.
            new_tick_upper: Upper tick for new position.
            gauge_address_old: Gauge of old position (if staked).
            gauge_address_new: Gauge for new position (if staking).
            min_swap_usd: Minimum USD value to trigger a swap.
            aero_action: What to do with harvested AERO:
                "sell" → swap to WETH (default, preserves capital in pool)
                "hold" → leave in wallet for manual handling
                "compound" → lock into veAERO (uses aero_compound_token_id if set,
                             else creates a new lock for aero_compound_lock_weeks)
            aero_compound_token_id: Existing veAERO token ID to add to (compound only).
            aero_compound_lock_weeks: Lock duration if creating new veAERO (compound only).
        """
        if aero_action not in ("sell", "hold", "compound"):
            raise ValueError(
                f"aero_action must be 'sell', 'hold', or 'compound', got: {aero_action}"
            )
        steps = 0
        total_gas = 0
        tx_hashes: list[str] = []
        swaps = 0
        new_token0 = Web3.to_checksum_address(new_token0)
        new_token1 = Web3.to_checksum_address(new_token1)

        # Step 1: Read old position to get old tokens
        # RPC: HOT — drives close + swap + new mint chain. Wrong tokens
        # = swaps wrong asset = fund loss.
        pos = self.nfpm.functions.positions(token_id).call()
        old_token0 = Web3.to_checksum_address(pos[2])
        old_token1 = Web3.to_checksum_address(pos[3])
        old_tick_spacing = pos[4]

        old_pool = self._get_pool_address_from_tokens(
            old_token0, old_token1, old_tick_spacing
        )

        # Step 2: Unstake if staked
        if gauge_address_old:
            result = self.unstake(token_id, gauge_address_old)
            total_gas += result.gas_used
            tx_hashes.append(result.tx_hash)
            steps += 1

        # Step 3: Close old position (decrease → collect → burn)
        result = self.close_position(token_id)
        total_gas += result.gas_used
        tx_hashes.append(result.tx_hash)
        steps += 1

        # Step 4: Identify tokens that need swapping
        # Tokens we have (from old position): old_token0, old_token1
        # Tokens we need (for new position): new_token0, new_token1
        old_set = {old_token0.lower(), old_token1.lower()}
        new_set = {new_token0.lower(), new_token1.lower()}
        tokens_to_sell = old_set - new_set  # Tokens we have but don't need

        if tokens_to_sell:
            # Determine what to buy — pick the new token that isn't already held
            tokens_to_buy = new_set - old_set
            buy_token = (
                Web3.to_checksum_address(list(tokens_to_buy)[0])
                if tokens_to_buy
                else new_token0
            )

            for sell_addr_lower in tokens_to_sell:
                sell_token = Web3.to_checksum_address(sell_addr_lower)
                bal = self._get_token_balance(sell_token)
                if bal <= 1:
                    continue

                # Check USD value
                from .cache import get_token_info, warm_token_cache
                from .prices import _get_token_price_usd

                warm_token_cache(self.w3, [sell_token])
                info = get_token_info(sell_token)
                decimals = info[1] if info else 18
                price = _get_token_price_usd(self.w3, sell_token, {})
                val_usd = (bal / 10**decimals) * price

                if val_usd < min_swap_usd:
                    logger.info(
                        "Skip swap %s ($%.2f < $%.2f min)",
                        sell_token[:10],
                        val_usd,
                        min_swap_usd,
                    )
                    continue

                # Find best tick_spacing for this swap pair
                swap_ts = self._find_swap_tick_spacing(sell_token, buy_token)
                if swap_ts is None:
                    logger.warning(
                        "No pool found for %s → %s swap",
                        sell_token[:10],
                        buy_token[:10],
                    )
                    continue

                logger.info(
                    "Migrating: swap %s ($%.2f) → %s via CL%d",
                    sell_token[:10],
                    val_usd,
                    buy_token[:10],
                    swap_ts,
                )
                swap_result = self.swap_exact_input(
                    SwapParams(
                        token_in=sell_token,
                        token_out=buy_token,
                        amount_in=bal - 1,
                        tick_spacing=swap_ts,
                    )
                )
                total_gas += swap_result.gas_used
                tx_hashes.append(swap_result.tx_hash)
                steps += 1
                swaps += 1

        # Step 5: Handle harvested AERO per configured action
        if aero_action == "sell":
            aero_gas, aero_hashes = self._sell_aero_if_needed(
                new_token0, new_token1, min_swap_usd
            )
        elif aero_action == "compound":
            aero_gas, aero_hashes = self._compound_aero_if_needed(
                min_swap_usd=min_swap_usd,
                existing_token_id=aero_compound_token_id,
                lock_weeks=aero_compound_lock_weeks,
            )
        else:  # hold
            aero_gas, aero_hashes = 0, []

        total_gas += aero_gas
        tx_hashes.extend(aero_hashes)
        if aero_hashes:
            swaps += len(aero_hashes)
            steps += len(aero_hashes)

        # Step 6: Get current tick and prepare balances for new pool
        new_pool = self._get_pool_address_from_tokens(
            new_token0, new_token1, new_tick_spacing
        )
        slot0_abi = [
            {
                "name": "slot0",
                "type": "function",
                "stateMutability": "view",
                "inputs": [],
                "outputs": [
                    {"type": "uint160"},
                    {"type": "int24"},
                    {"type": "uint16"},
                    {"type": "uint16"},
                    {"type": "uint16"},
                    {"type": "bool"},
                ],
            }
        ]
        pool_c = self.w3.eth.contract(
            address=Web3.to_checksum_address(new_pool),
            abi=slot0_abi,
        )
        # RPC: HOT — pre-mint slot0 in migration path. Same boundary-revert
        # risk as rebalance() slot0 read (failure mode #7).
        cur_tick = pool_c.functions.slot0().call()[1]

        bal0, bal1, swap_tx = self.prepare_balances(
            token0=new_token0,
            token1=new_token1,
            tick_spacing=new_tick_spacing,
            tick_lower=new_tick_lower,
            tick_upper=new_tick_upper,
            current_tick=cur_tick,
            min_swap_usd=min_swap_usd,
        )
        if swap_tx:
            total_gas += swap_tx.gas_used
            tx_hashes.append(swap_tx.tx_hash)
            steps += 1

        # Step 7: Mint new position
        mint_params = MintParams(
            token0=new_token0,
            token1=new_token1,
            tick_spacing=new_tick_spacing,
            tick_lower=new_tick_lower,
            tick_upper=new_tick_upper,
            amount0_desired=bal0 - 1 if bal0 > 0 else 0,
            amount1_desired=bal1 - 1 if bal1 > 0 else 0,
        )
        mint_result = self.mint_position(mint_params)
        total_gas += mint_result.gas_used
        tx_hashes.append(mint_result.tx_hash)
        steps += 1

        # Step 8: Stake new position
        if gauge_address_new:
            result = self.stake(mint_result.token_id, gauge_address_new)
            total_gas += result.gas_used
            tx_hashes.append(result.tx_hash)
            steps += 1

        # Step 9: Check for idle capital — include both old and new tokens
        # so cross-pool leftovers (e.g., cbBTC after WETH/cbBTC → WETH/USDC)
        # get flagged if the swap was skipped or incomplete.
        idle_usd = self.check_idle_balances(
            [new_token0, new_token1, old_token0, old_token1]
        )

        logger.info(
            "Migrated #%d → #%d (%d steps, %d swaps, gas=%d, idle=$%.2f)",
            token_id,
            mint_result.token_id,
            steps,
            swaps,
            total_gas,
            idle_usd,
        )
        return MigrateResult(
            old_token_id=token_id,
            old_pool=old_pool,
            new_token_id=mint_result.token_id,
            new_pool=new_pool,
            new_liquidity=mint_result.liquidity,
            amount0=mint_result.amount0,
            amount1=mint_result.amount1,
            swaps_performed=swaps,
            steps_completed=steps,
            total_gas_used=total_gas,
            tx_hashes=tuple(tx_hashes),
            idle_tokens_usd=idle_usd,
        )

    def check_idle_balances(
        self, expected_tokens: list[str], threshold_usd: float = 10.0
    ) -> float:
        """Check wallet for idle tokens after a rebalance/migration.

        Logs a warning for each token with balance > threshold_usd.
        Returns total idle USD.
        """
        from .cache import get_token_info, warm_token_cache
        from .prices import _get_token_price_usd
        from .contracts import TOKEN_ADDRESSES

        check_tokens = set(Web3.to_checksum_address(t) for t in expected_tokens)
        # Also check AERO and common tokens
        check_tokens.add(Web3.to_checksum_address(TOKEN_ADDRESSES["AERO"]))
        check_tokens.add(Web3.to_checksum_address(TOKEN_ADDRESSES["WETH"]))

        total_idle = 0.0
        cache: dict = {}
        for addr in check_tokens:
            bal = self._get_token_balance(addr)
            if bal <= 1:
                continue
            warm_token_cache(self.w3, [addr])
            info = get_token_info(addr)
            decimals = info[1] if info else 18
            symbol = info[0] if info else addr[:10]
            price = _get_token_price_usd(self.w3, addr, cache)
            usd = (bal / 10**decimals) * price
            if usd >= threshold_usd:
                logger.warning(
                    "Idle capital: %s %.6f ($%.2f)", symbol, bal / 10**decimals, usd
                )
                total_idle += usd

        return round(total_idle, 2)

    def _sell_aero_if_needed(
        self,
        target_token0: str,
        target_token1: str,
        min_swap_usd: float = 1.0,
        min_aero_whole: float = 1.0,
    ) -> tuple[int, list[str]]:
        """Sell AERO to whichever target token (token0/token1) has lower USD balance.

        Triggers when wallet AERO ≥ `min_aero_whole` AERO AND value ≥ `min_swap_usd`.
        Direction picks the lighter side so swap pushes the wallet back toward 50/50,
        which is what the next mint wants. Falls back to WETH (most liquid AERO pair)
        when no AERO pool exists for the chosen target.
        """
        from .contracts import TOKEN_ADDRESSES
        from .prices import _get_token_price_usd

        aero_addr = Web3.to_checksum_address(TOKEN_ADDRESSES["AERO"])
        aero_bal = self._get_token_balance(aero_addr)
        if aero_bal < int(min_aero_whole * 1e18):
            return 0, []

        aero_price = _get_token_price_usd(self.w3, aero_addr, {})
        aero_usd = (aero_bal / 1e18) * aero_price
        if aero_usd < min_swap_usd:
            return 0, []

        weth_addr = Web3.to_checksum_address(TOKEN_ADDRESSES["WETH"])
        t0 = Web3.to_checksum_address(target_token0)
        t1 = Web3.to_checksum_address(target_token1)

        # Pick lighter side by current USD wallet balance
        try:
            bal0_usd = (self._get_token_balance(t0) / 1e18) * _get_token_price_usd(
                self.w3, t0, {}
            )
            bal1_usd = (self._get_token_balance(t1) / 1e18) * _get_token_price_usd(
                self.w3, t1, {}
            )
            target = t0 if bal0_usd <= bal1_usd else t1
            target_label = "token0" if target == t0 else "token1"
        except Exception as e:
            logger.warning(
                "Wallet balance read for adaptive AERO sell failed: %s — fallback WETH",
                e,
            )
            target = weth_addr
            target_label = "WETH (fallback)"

        # Find AERO/target pool — fall back to WETH if no direct pool
        swap_ts = self._find_swap_tick_spacing(aero_addr, target)
        if swap_ts is None:
            logger.info(
                "No AERO/%s pool — falling back to AERO/WETH",
                target_label,
            )
            target = weth_addr
            target_label = "WETH (no direct pool)"
            swap_ts = self._find_swap_tick_spacing(aero_addr, weth_addr)
        if swap_ts is None:
            logger.warning("No AERO/WETH pool found for sell")
            return 0, []

        logger.info(
            "Selling AERO: %.2f ($%.2f) → %s via CL%d",
            aero_bal / 1e18,
            aero_usd,
            target_label,
            swap_ts,
        )
        result = self.swap_exact_input(
            SwapParams(
                token_in=aero_addr,
                token_out=target,
                amount_in=aero_bal - 1,
                tick_spacing=swap_ts,
            )
        )
        return result.gas_used, [result.tx_hash]

    def _compound_aero_if_needed(
        self,
        min_swap_usd: float = 1.0,
        existing_token_id: Optional[int] = None,
        lock_weeks: int = 208,
    ) -> tuple[int, list[str]]:
        """Lock harvested AERO into veAERO.

        If `existing_token_id` is provided, adds to that lock via `increase_amount`.
        Otherwise creates a new lock for `lock_weeks` weeks.

        Returns (total_gas, tx_hashes). Returns (0, []) if balance below threshold
        or if the balance is dust.
        """
        from .contracts import TOKEN_ADDRESSES
        from .prices import _get_token_price_usd

        aero_addr = Web3.to_checksum_address(TOKEN_ADDRESSES["AERO"])
        aero_bal = self._get_token_balance(aero_addr)
        if aero_bal <= 1:
            return 0, []

        aero_price = _get_token_price_usd(self.w3, aero_addr, {})
        aero_amount = aero_bal / 1e18
        aero_usd = aero_amount * aero_price
        if aero_usd < min_swap_usd:
            return 0, []

        # Lazy import to avoid circular dep + heavy voting module pull in test paths
        try:
            from .vote_executor import VoteExecutor
        except ImportError as e:
            logger.warning("Cannot compound AERO: VoteExecutor unavailable (%s)", e)
            return 0, []

        if self.dry_run:
            logger.info(
                "[dry-run] Would compound %.2f AERO ($%.2f) → veAERO (%s)",
                aero_amount,
                aero_usd,
                f"increase #{existing_token_id}"
                if existing_token_id
                else f"new lock {lock_weeks}w",
            )
            return 0, []

        try:
            vote_exec = VoteExecutor(
                w3=self.w3, tx_builder=self.tx, dry_run=self.dry_run
            )
        except Exception as e:
            logger.warning("Cannot compound AERO: VoteExecutor init failed (%s)", e)
            return 0, []

        try:
            if existing_token_id:
                logger.info(
                    "Compounding %.2f AERO ($%.2f) into veAERO #%d",
                    aero_amount,
                    aero_usd,
                    existing_token_id,
                )
                result = vote_exec.increase_amount(existing_token_id, aero_amount)
            else:
                logger.info(
                    "Compounding %.2f AERO ($%.2f) → new veAERO lock (%d weeks)",
                    aero_amount,
                    aero_usd,
                    lock_weeks,
                )
                result = vote_exec.create_lock(aero_amount, duration_weeks=lock_weeks)
            return result.gas_used, [result.tx_hash]
        except Exception as e:
            logger.warning("AERO compound failed: %s — leaving in wallet", e)
            return 0, []

    def _get_token_balance(self, token: str) -> int:
        """Read ERC-20 balance for this executor's wallet."""
        token = Web3.to_checksum_address(token)
        c = self.w3.eth.contract(address=token, abi=ERC20_FULL_ABI)
        # RPC: HOT — used for swap-amount sizing and idle-balance checks
        # mid-rebalance flow. Stale balance = wrong swap size.
        return c.functions.balanceOf(self.address).call()

    def _get_pool_address_from_tokens(
        self, token0: str, token1: str, tick_spacing: int
    ) -> str:
        """Resolve pool address from factory."""
        factory = self.w3.eth.contract(
            address=self.cl_factory_address,
            abi=[
                {
                    "name": "getPool",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [
                        {"type": "address"},
                        {"type": "address"},
                        {"type": "int24"},
                    ],
                    "outputs": [{"type": "address"}],
                }
            ],
        )
        # RPC: HOT — pool resolution mid-flow; result feeds tx target.
        # getPool is deterministic and cacheable forever — optimization candidate.
        return factory.functions.getPool(
            Web3.to_checksum_address(token0),
            Web3.to_checksum_address(token1),
            tick_spacing,
        ).call()

    def _find_swap_tick_spacing(self, token_in: str, token_out: str) -> Optional[int]:
        """Find the best (most liquid) tick spacing for a swap between two tokens.

        Tries standard tick spacings and returns the one with the deepest liquidity.
        Returns None if no pool exists.
        """
        token_in = Web3.to_checksum_address(token_in)
        token_out = Web3.to_checksum_address(token_out)
        factory = self.w3.eth.contract(
            address=self.cl_factory_address,
            abi=[
                {
                    "name": "getPool",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [
                        {"type": "address"},
                        {"type": "address"},
                        {"type": "int24"},
                    ],
                    "outputs": [{"type": "address"}],
                }
            ],
        )

        best_ts = None
        best_liq = 0
        for ts in [200, 100, 50, 10, 2000, 1]:
            try:
                # RPC: HOT — pool discovery + liquidity read drives swap
                # routing decision. Stale liquidity = picks shallow pool
                # = high slippage / failed swap.
                pool = factory.functions.getPool(token_in, token_out, ts).call()
                if pool == "0x0000000000000000000000000000000000000000":
                    continue
                # Read liquidity to find deepest pool
                liq_abi = [
                    {
                        "name": "liquidity",
                        "type": "function",
                        "stateMutability": "view",
                        "inputs": [],
                        "outputs": [{"type": "uint128"}],
                    }
                ]
                pool_c = self.w3.eth.contract(address=pool, abi=liq_abi)
                liq = pool_c.functions.liquidity().call()
                if liq > best_liq:
                    best_liq = liq
                    best_ts = ts
            except Exception:
                continue

        return best_ts

    def emergency_exit(
        self, token_id: int, gauge_address: Optional[str] = None
    ) -> TxResult:
        """Emergency: unstake + close position in one call."""
        if gauge_address:
            self.unstake(token_id, gauge_address)
        return self.close_position(token_id)


# ─── Helpers ─────────────────────────────────────────────────────────────────


def _apply_slippage(amount: int, slippage_bps: int) -> int:
    """Calculate minimum amount after slippage."""
    return amount * (10_000 - slippage_bps) // 10_000


def _receipt_to_result(receipt: dict) -> TxResult:
    """Convert Web3 receipt to TxResult."""
    if receipt.get("dry_run"):
        return TxResult(
            tx_hash="0x" + "00" * 32, gas_used=0, success=True, block_number=None
        )
    tx_hash = receipt["transactionHash"]
    if isinstance(tx_hash, bytes):
        tx_hash = tx_hash.hex()
    return TxResult(
        tx_hash=tx_hash,
        gas_used=receipt["gasUsed"],
        success=receipt["status"] == 1,
        block_number=receipt.get("blockNumber"),
    )


def _parse_mint_token_id(w3: Web3, receipt: dict) -> int:
    """Extract tokenId from NFPM mint receipt via Transfer event."""
    # ERC-721 Transfer event: Transfer(address from, address to, uint256 tokenId)
    transfer_topic = w3.keccak(text="Transfer(address,address,uint256)")
    for log in receipt.get("logs", []):
        if len(log.get("topics", [])) >= 4 and log["topics"][0] == transfer_topic:
            # tokenId is in topics[3] for ERC-721
            return int(log["topics"][3].hex(), 16)
    # Fallback: check logs for IncreaseLiquidity event
    raise ValueError("Could not find tokenId in mint receipt logs")


def _parse_increase_liquidity(
    w3: Web3, receipt: dict, token_id: int
) -> tuple[int, int, int]:
    """Extract (liquidity, amount0, amount1) from NFPM IncreaseLiquidity event.

    NFPM emits IncreaseLiquidity(uint256 indexed tokenId, uint128 liquidity,
    uint256 amount0, uint256 amount1) on mint and on increaseLiquidity. Returns
    (0, 0, 0) if no matching event is found (should not happen on a successful mint).
    """
    event_topic = w3.keccak(text="IncreaseLiquidity(uint256,uint128,uint256,uint256)")
    token_id_topic = "0x" + token_id.to_bytes(32, "big").hex()
    for log in receipt.get("logs", []):
        topics = log.get("topics", [])
        if len(topics) < 2 or topics[0] != event_topic:
            continue
        t1 = topics[1]
        if isinstance(t1, bytes):
            t1 = "0x" + t1.hex()
        if t1.lower() != token_id_topic.lower():
            continue
        data = log.get("data", "0x")
        if isinstance(data, bytes):
            data_hex = data.hex()
        else:
            data_hex = data[2:] if data.startswith("0x") else data
        # Three 32-byte words: liquidity (uint128, right-padded in 32B), amount0, amount1
        if len(data_hex) < 192:
            return (0, 0, 0)
        liquidity = int(data_hex[0:64], 16)
        amount0 = int(data_hex[64:128], 16)
        amount1 = int(data_hex[128:192], 16)
        return (liquidity, amount0, amount1)
    return (0, 0, 0)

"""
Transaction Builder for Base Network

Handles transaction construction, signing, submission, and receipt waiting.
Supports dry-run mode (simulation only) and EIP-1559 gas pricing.
"""

import logging
import os
import re
import time
from typing import Optional

from web3 import Web3
from eth_account import Account
from eth_account.signers.local import LocalAccount

logger = logging.getLogger(__name__)

# Base chain ID
BASE_CHAIN_ID = 8453

# Gas buffer: add 20% to estimated gas
GAS_BUFFER_PERCENT = 20

# Default deadline offset: 10 minutes
DEFAULT_DEADLINE_SECONDS = 600

# Receipt wait timeout
RECEIPT_TIMEOUT_SECONDS = 120
RECEIPT_POLL_INTERVAL = 2

_NONCE_TOO_LOW_RE = re.compile(r"nonce too low", re.IGNORECASE)
_NEXT_NONCE_RE = re.compile(r"next nonce[^0-9]*(\d+)", re.IGNORECASE)


class TransactionBuilder:
    """Build, sign, simulate, and submit transactions on Base.

    Key resolution order:
        1. Explicit private_key argument
        2. Encrypted keystore file (KEYSTORE_PATH env var or default location)
           decrypted with KEYSTORE_PASSWORD env var
        3. BASE_PRIVATE_KEY env var (plaintext fallback)

    Args:
        w3: Web3 instance connected to Base RPC.
        private_key: Hex-encoded private key. If not provided, tries keystore then env var.
        dry_run: If True, simulate via eth_call but never submit.
    """

    def __init__(
        self,
        w3: Web3,
        private_key: Optional[str] = None,
        *,
        dry_run: bool = False,
    ):
        self.w3 = w3
        self.dry_run = dry_run

        key = private_key or self._resolve_key()
        if not key and not dry_run:
            raise ValueError(
                "Private key required for live transactions. "
                "Pass private_key=, configure a keystore (KEYSTORE_PATH + KEYSTORE_PASSWORD), "
                "or set BASE_PRIVATE_KEY env var."
            )

        if key:
            self.account: Optional[LocalAccount] = Account.from_key(key)
            self.address = self.account.address
        else:
            # Dry-run without key: use a dummy address for eth_call simulation
            self.account = None
            self.address = "0x0000000000000000000000000000000000000001"
        self._nonce: Optional[int] = None
        # Lower bound learned from "nonce too low: next nonce X" errors.
        # Prevents stale RPC nonce reads from reusing old nonces indefinitely.
        self._nonce_floor: Optional[int] = None

        logger.info("TransactionBuilder initialized for %s (dry_run=%s)", self.address, self.dry_run)

    @staticmethod
    def _resolve_key() -> Optional[str]:
        """Try keystore first, then fall back to BASE_PRIVATE_KEY env var."""
        # Try encrypted keystore
        try:
            from .keystore import load_key, get_default_keystore_path

            keystore_path = get_default_keystore_path()
            if keystore_path.exists() and os.environ.get("KEYSTORE_PASSWORD"):
                key = load_key()
                logger.info("Private key loaded from keystore: %s", keystore_path)
                return key
        except Exception as e:
            logger.debug("Keystore load failed: %s", e)

        # Fall back to plaintext env var
        return os.environ.get("BASE_PRIVATE_KEY")

    @property
    def nonce(self) -> int:
        """Get next nonce, auto-incrementing after each successful tx."""
        if self._nonce is None:
            # RPC: HOT — wrong nonce = tx rejected (nonce too low/high).
            # Pending vs latest divergence indicates mempool lag; we take max
            # to skip already-mined txs the node hasn't yet propagated.
            # Failure here = tx_builder._sync_nonce_floor_from_error fires.
            pending_nonce = self.w3.eth.get_transaction_count(self.address, "pending")
            latest_nonce = self.w3.eth.get_transaction_count(self.address, "latest")
            chain_nonce = max(pending_nonce, latest_nonce)
            if self._nonce_floor is not None and chain_nonce < self._nonce_floor:
                logger.warning(
                    "RPC nonce behind floor (chain=%d < floor=%d). Using floor.",
                    chain_nonce,
                    self._nonce_floor,
                )
                chain_nonce = self._nonce_floor
            self._nonce = chain_nonce
        return self._nonce

    def _advance_nonce(self):
        """Increment nonce after successful submission."""
        if self._nonce is not None:
            self._nonce += 1

    def reset_nonce(self):
        """Force re-fetch nonce from chain (use after error)."""
        self._nonce = None

    def _sync_nonce_floor_from_error(self, error: Exception) -> bool:
        """Update nonce floor from a nonce-too-low RPC error string.

        Returns True when a floor update was applied.
        """
        message = str(error)
        if not _NONCE_TOO_LOW_RE.search(message):
            return False

        match = _NEXT_NONCE_RE.search(message)
        if not match:
            return False

        suggested = int(match.group(1))
        if self._nonce_floor is None or suggested > self._nonce_floor:
            self._nonce_floor = suggested
            logger.warning("Nonce floor updated from RPC error: %d", suggested)
        return True

    def get_deadline(self, offset_seconds: int = DEFAULT_DEADLINE_SECONDS) -> int:
        """Current block timestamp + offset."""
        # RPC: HOT — block timestamp drives mint/swap deadline param.
        # Stale timestamp = deadline already passed = tx reverts.
        block = self.w3.eth.get_block("latest")
        return block["timestamp"] + offset_seconds

    def build_tx(
        self,
        to: str,
        data: bytes,
        value: int = 0,
        gas_limit: Optional[int] = None,
    ) -> dict:
        """Build an EIP-1559 transaction dict.

        Gas is estimated if gas_limit is not provided, with a 20% buffer.
        """
        tx = {
            "from": self.address,
            "to": Web3.to_checksum_address(to),
            "data": data,
            "value": value,
            "chainId": BASE_CHAIN_ID,
            "nonce": self.nonce,
            "type": 2,  # EIP-1559
        }

        # Gas pricing
        # RPC: HOT — baseFee from latest block. Underestimate = tx stuck in
        # mempool; overestimate = wasted gas. Base L2 baseFee is stable so
        # 1-block lag rarely matters, but if RPC returns very stale block
        # the 2x multiplier may not cover a real spike.
        base_fee = self.w3.eth.get_block("latest")["baseFeePerGas"]
        tx["maxPriorityFeePerGas"] = self.w3.to_wei(0.001, "gwei")  # Base L2: minimal tip
        tx["maxFeePerGas"] = base_fee * 2 + tx["maxPriorityFeePerGas"]

        # Gas estimation
        if gas_limit:
            tx["gas"] = gas_limit
        else:
            try:
                # RPC: HOT — estimateGas runs eth_call against latest state.
                # Stale state = wrong gas = OOG revert (consumes the gas anyway).
                # Free public RPCs sometimes return optimistically low estimates.
                estimated = self.w3.eth.estimate_gas(tx)
                tx["gas"] = estimated + estimated * GAS_BUFFER_PERCENT // 100
            except Exception as e:
                logger.warning("Gas estimation failed: %s. Using 500_000.", e)
                tx["gas"] = 500_000

        return tx

    def simulate(self, to: str, data: bytes, value: int = 0) -> bytes:
        """Simulate transaction via eth_call. Returns raw output bytes.

        Raises on revert with the revert reason.
        """
        call = {
            "from": self.address,
            "to": Web3.to_checksum_address(to),
            "data": data,
            "value": value,
        }
        # RPC: HOT — eth_call simulation. Used both for dry-run path AND
        # for revert-as-return-value contracts (QuoterV2). Stale state =
        # wrong simulation = wrong slippage param = real tx reverts.
        return self.w3.eth.call(call)

    def send_tx(
        self,
        to: str,
        data: bytes,
        value: int = 0,
        gas_limit: Optional[int] = None,
    ) -> dict:
        """Build, sign, and submit a transaction. Returns receipt dict.

        In dry_run mode, simulates via eth_call and returns a mock receipt.
        """
        if self.dry_run:
            result = self.simulate(to, data, value)
            logger.info("[DRY RUN] Simulation successful, output=%d bytes", len(result))
            return {
                "transactionHash": b"\x00" * 32,
                "gasUsed": 0,
                "status": 1,
                "dry_run": True,
                "simulation_output": result,
            }

        tx = self.build_tx(to, data, value, gas_limit)

        # Sign
        signed = self.account.sign_transaction(tx)
        try:
            # RPC: WRITE — broadcast to mempool. Base RPCs (premium AND
            # free public) all hit the same gossip network — no private
            # mempool advantage. Failure here is rare; usually nonce or
            # underpricing. FailoverProvider retries on next endpoint.
            tx_hash = self.w3.eth.send_raw_transaction(signed.raw_transaction)
            logger.info("Transaction submitted: %s", tx_hash.hex())

            # Wait for receipt
            # RPC: HOT — receipt polling. Slow polling = bot can't act on
            # next opportunity until receipt confirmed. Premium tier helps
            # latency here even though submission itself is fungible.
            receipt = self.w3.eth.wait_for_transaction_receipt(
                tx_hash, timeout=RECEIPT_TIMEOUT_SECONDS, poll_latency=RECEIPT_POLL_INTERVAL
            )
        except Exception as exc:
            # Once submission or receipt tracking fails, the local nonce cache is unreliable.
            self._sync_nonce_floor_from_error(exc)
            self.reset_nonce()
            raise

        if receipt["status"] != 1:
            logger.error("Transaction REVERTED: %s", tx_hash.hex())
            # Reverted tx still consumes nonce on-chain.
            self._nonce_floor = max(self._nonce_floor or 0, tx["nonce"] + 1)
            self.reset_nonce()
            raise TransactionRevertedError(tx_hash.hex(), receipt)

        self._advance_nonce()
        logger.info(
            "Transaction confirmed: %s (gas=%d, block=%d)",
            tx_hash.hex(), receipt["gasUsed"], receipt["blockNumber"]
        )
        return receipt


class TransactionRevertedError(Exception):
    """Raised when a submitted transaction reverts on-chain."""

    def __init__(self, tx_hash: str, receipt: dict):
        self.tx_hash = tx_hash
        self.receipt = receipt
        super().__init__(f"Transaction reverted: {tx_hash}")

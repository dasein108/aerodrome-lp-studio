"""unstake() idempotency guard.

A partially-completed close (unstake ok, close_position reverted) leaves the NFT
unstaked in the wallet. Retrying re-runs unstake → gauge.withdraw() reverts "NA"
→ infinite loop. unstake() must detect the already-unstaked NFT (owner ==
wallet) and return a no-op success so a resumable close can proceed.
"""
from unittest.mock import MagicMock

import aero_lp.aerodrome.executor as ex_mod
from aero_lp.aerodrome.executor import AerodromeExecutor

WALLET = "0xa84360Bb64E2310dE832f9307c162f23B8b857Fd"
GAUGE = "0xA0B61fdB9f1FB9b917Fe38b49427Fd4D87472D28"
NFPM = "0xe1f8cd9AC4e4A65F54f38a5CdAfCA44f6dD68b53"
TID = 1128384


def _self(owner: str):
    s = MagicMock()
    s.tx.address = WALLET
    s.get_nfpm_for_gauge.return_value = NFPM
    nfpm = MagicMock()
    nfpm.functions.ownerOf.return_value.call.return_value = owner
    gauge = MagicMock()
    gauge.encode_abi.return_value = "0xabcd"
    s.w3.eth.contract.side_effect = [nfpm, gauge]
    return s


def test_unstake_skips_when_already_in_wallet():
    s = _self(owner=WALLET)
    r = AerodromeExecutor.unstake(s, TID, GAUGE)
    assert r.success is True
    assert r.data.get("skipped") == "already_unstaked"
    s.tx.send_tx.assert_not_called()


def test_unstake_sends_withdraw_when_staked(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(ex_mod, "_receipt_to_result", lambda r: sentinel)
    s = _self(owner=GAUGE)
    r = AerodromeExecutor.unstake(s, TID, GAUGE)
    assert r is sentinel
    s.tx.send_tx.assert_called_once()

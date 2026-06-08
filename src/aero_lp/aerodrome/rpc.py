"""
Base Chain RPC Provider with Tiered Failover
─────────────────────────────────────────────

Two w3 builders, distinct endpoint priorities:

  build_web3_hot()  — premium first (alchemy → quicknode → zan → free pool)
                      Use for: pre-tx reads (slot0 right before mint),
                      post-tx verification, nonce, gas_price pre-tx,
                      estimateGas, eth.call simulation, sendRawTransaction
                      polling. Reads here MUST be current block — staleness
                      causes mint reverts / wrong-tick capital loss.

  build_web3_bulk() — free public first (publicnode → tenderly → sentio →
                      base-official → lava → degraded pool → premium fallback).
                      Use for: monitoring loops (every-cycle PnL/earned/
                      rewardRate polling), pool discovery, voter data,
                      price cache warm, paper-mode reads. Tolerant to
                      1–30 block staleness, dominates Alchemy CU spend.

  build_web3()      — alias to build_web3_bulk(). Safe default for new
                      callers; switch to _hot explicitly when read fed
                      directly into a tx (no intermediate sleep).

Each variant rotates independently — credit exhaustion on one tier does
not penalize the other. On any transport error (429 / 5xx / DNS / timeout
/ payment-required), advances to the next endpoint in its tier list.

Telegram alert fires the first time a premium endpoint reports payment-
required or free-tier expiry, so credits are visible in real time.

────────────────────────────────────────────────────────────────────────
RPC classification comment convention (used by callers)
────────────────────────────────────────────────────────────────────────
Every `w3.eth.*` call site carries one of:

  # RPC: HOT   — pre/post-tx, freshness critical, must succeed fast
  # RPC: BULK  — monitoring poll, stale-tolerant, OK to retry
  # RPC: WRITE — broadcast tx (sendRawTransaction)

Grep for "# RPC: HOT" to find every site that drives a write decision.
When investigating an RPC-related incident (stale tick, missed
rebalance, gas-price spike), filter logs by these tags first.
"""

import logging
import os
import threading
from typing import Any

import requests
from web3 import Web3
from web3.providers.rpc import HTTPProvider

logger = logging.getLogger(__name__)

# ── Endpoint tiers ───────────────────────────────────────────────────────────

# Premium (keyed) — fast, low latency, metered credits.
# QuikNode endpoint removed 2026-05-10 — sustained TLSV1_ALERT_INTERNAL_ERROR on
# the `magical-serene-layer` host left it unusable. Even with rotation working,
# the unhealthy provider was causing every call to wait for the SSL timeout
# before falling through. Re-add only after replacing the host (or upgrading
# to a fresh QuikNode endpoint).
_PREMIUM_ENDPOINTS = [
    ("alchemy", "https://base-mainnet.g.alchemy.com/v2/54ZyzoOn4XcRwfG7_uUhv"),
    (
        "zan",
        "https://api.zan.top/node/v1/base/mainnet/599bfb8a11104132af5de1ab71be05b7",
    ),
]

# Free public — no auth, aggressive rate limits. Order = empirical reliability,
# re-measured 2026-05-31 (eth_call + eth_getLogs(500-block) probe). Working tier
# leads; degraded providers demoted to last-resort (kept only because the
# failover markers below rotate cleanly past them if they ever recover).
_FREE_ENDPOINTS = [
    # ── Working: chainId 8453, eth_call + eth_getLogs OK, sub-second ──
    ("publicnode", "https://base-rpc.publicnode.com"),
    ("tenderly", "https://base.gateway.tenderly.co"),
    ("sentio", "https://base.rpc.sentio.xyz"),
    ("base-official", "https://mainnet.base.org"),
    ("lava", "https://base.lava.build"),  # eth_call OK; rejects >20k-result getLogs
    # ── Degraded (rotate past via markers): eth_call unsupported / quota / dead ──
    ("1rpc", "https://1rpc.io/base"),  # "usage limit" + 50-block getLogs cap
    ("meowrpc", "https://base.meowrpc.com"),  # "eth_call is not supported"
    ("zan-public", "https://api.zan.top/base-mainnet"),  # "cu limit exceeded"
    ("llamarpc", "https://base.llamarpc.com"),  # frequently times out / empty
]

# Names considered "free tier" / "premium" for premium-fallback detection.
_FREE_NAMES = {n for n, _ in _FREE_ENDPOINTS}
_PREMIUM_NAMES = {n for n, _ in _PREMIUM_ENDPOINTS}

# Phrases indicating a premium endpoint's free tier is exhausted or payment is needed
_PAYMENT_REQUIRED_MARKERS = (
    "payment required",
    "free tier",
    "credits exhausted",
    "out of credits",
    "billing",
    "capacity",
    "upgrade your plan",
    "allowance",
    "compute units",
    "monthly credit",
    "daily credit",
    "quota exceeded",
    "limit exceeded",
    "plan limit",
    "usage limit",  # 1rpc.io free tier: "You've reached the usage limit for your current plan"
    "current plan",
)

_TRANSPORT_FAILURE_MARKERS = (
    "max retries exceeded",
    "failed to resolve",
    "nameresolutionerror",
    "connectionpool",
    "httpsconnectionpool",
    "connection aborted",
    "connection refused",
    "temporarily unavailable",
    "timed out",
    "timeout",
    "dns",
    "network is unreachable",
    # SSL / TLS handshake failures bubble up as requests.exceptions.SSLError.
    # `type(e).__name__ == "SSLError"` doesn't match the legacy
    # "Connection/Timeout/HTTP/OS/Provider" substring check on err_name,
    # so the rotation never engaged on TLSV1_ALERT_INTERNAL_ERROR. Match
    # the err_str instead so SSL handshake breakage rotates like 429s.
    "ssl",
    "tls",
    "certificate",
    "handshake",
    "bad gateway",
    "service unavailable",
    "gateway timeout",
    # Provider mis-config: some free RPCs block specific methods (e.g. ZAN's
    # public pool returns -32000 "method eth_call is not supported"). Permanent
    # for that endpoint but trivially recoverable by rotating to a compliant
    # provider. Treat as transport failure.
    "method not supported",
    "is not supported",
    "method not found",
)

# JSON-RPC error *codes* that mean "this provider can't serve the request right
# now" (quota / rate / method-unsupported) — rotate past them. Contract reverts
# (-32000 execution reverted) and bad-params (-32602) are NOT here: they are
# real and must propagate to the caller unchanged. -32001 is 1rpc.io's free-tier
# usage-limit code (was silently failing s2 reads every cycle — never rotated).
_ROTATABLE_RPC_ERROR_CODES = frozenset({-32001, -32005, -32016, -32029, -32098, 429})


def _hot_endpoints() -> list[tuple[str, str]]:
    """Premium first, free as last-resort fallback. Env override prepended."""
    env_url = os.environ.get("BASE_RPC_URL")
    endpoints = []
    if env_url:
        endpoints.append(("env-override", env_url))
    endpoints.extend(_PREMIUM_ENDPOINTS)
    endpoints.extend(_FREE_ENDPOINTS)
    return endpoints


def _bulk_endpoints() -> list[tuple[str, str]]:
    """Free first to spare premium credits. Premium as fallback for reliability.
    Env override still wins (lets ops pin to a private node when needed).
    """
    env_url = os.environ.get("BASE_RPC_URL")
    endpoints = []
    if env_url:
        endpoints.append(("env-override", env_url))
    endpoints.extend(_FREE_ENDPOINTS)
    endpoints.extend(_PREMIUM_ENDPOINTS)
    return endpoints


# ── Per-tier rotation state ──────────────────────────────────────────────────

_lock = threading.Lock()
_error_counts: dict[str, int] = {}  # per-endpoint consecutive errors
_CREDIT_WARN_THRESHOLD = 5  # warn after N consecutive 429s from same endpoint

# One-shot guard so the "free pool exhausted, falling back to premium" alert
# fires once per tier per process, not once per request.
_premium_fallback_notified: dict[str, bool] = {"hot": False, "bulk": False}

# Two independent rotation cursors — hot tier and bulk tier each advance
# without affecting the other.
_hot_state = {"index": 0, "endpoints": []}
_bulk_state = {"index": 0, "endpoints": []}


def _get_state(tier: str) -> dict:
    """Return rotation state dict for tier, lazy-init endpoint list."""
    state = _hot_state if tier == "hot" else _bulk_state
    if not state["endpoints"]:
        state["endpoints"] = _hot_endpoints() if tier == "hot" else _bulk_endpoints()
    return state


def _next_endpoint(tier: str) -> tuple[str, str]:
    """Advance rotation cursor for tier, return (name, url).

    Fires a one-shot Telegram alert the first time rotation crosses from
    a free endpoint into a premium one — operators want to know as soon
    as the free pool is exhausted (premium credits start burning).
    """
    state = _get_state(tier)
    with _lock:
        prev_name = state["endpoints"][state["index"] % len(state["endpoints"])][0]
        state["index"] = (state["index"] + 1) % len(state["endpoints"])
        new_name, new_url = state["endpoints"][state["index"]]
        crossed_to_premium = (
            new_name in _PREMIUM_NAMES
            and prev_name not in _PREMIUM_NAMES
            and not _premium_fallback_notified[tier]
        )
        if crossed_to_premium:
            _premium_fallback_notified[tier] = True
    if crossed_to_premium:
        msg = (
            f"⚠️ <b>RPC[{tier}]</b>: free pool exhausted, "
            f"falling back to premium <code>{new_name}</code>. "
            f"Premium credits will burn until free endpoints recover."
        )
        logger.warning(
            "RPC[%s] free pool exhausted — falling back to premium %s", tier, new_name
        )
        _send_telegram_sync(msg)
    return new_name, new_url


def _current_endpoint(tier: str) -> tuple[str, str]:
    """Read rotation cursor for tier without advancing."""
    state = _get_state(tier)
    with _lock:
        return state["endpoints"][state["index"] % len(state["endpoints"])]


def _is_payment_error(error: str) -> bool:
    """Check if an error indicates free tier expiry or payment requirement."""
    lower = error.lower()
    if any(marker in lower for marker in _TRANSPORT_FAILURE_MARKERS):
        return False
    return (
        any(marker in lower for marker in _PAYMENT_REQUIRED_MARKERS) or "402" in error
    )


def _send_telegram_sync(message: str):
    """Fire-and-forget Telegram notification (sync, best-effort)."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHANNEL_ID")
    if not token or not chat_id:
        return
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
            timeout=5,
        )
    except Exception:
        pass  # best-effort — don't let notification failure break RPC rotation


def _record_error(name: str, error: str):
    """Track errors per endpoint and warn on potential credit exhaustion."""
    _error_counts[name] = _error_counts.get(name, 0) + 1
    count = _error_counts[name]
    is_premium = any(n == name for n, _ in _PREMIUM_ENDPOINTS)

    # Payment / free-tier exhaustion — notify immediately on first hit
    if is_premium and _is_payment_error(error):
        logger.error(
            "RPC %s: payment required or free tier expired — switching provider. Error: %s",
            name,
            error[:120],
        )
        _send_telegram_sync(
            f"\U0001f6a8 <b>RPC {name}</b>: free tier expired / payment required\n"
            f"<code>{error[:200]}</code>\n"
            f"Switching to next provider."
        )
        return

    if count == _CREDIT_WARN_THRESHOLD:
        if is_premium and ("429" in error or "Too Many" in error):
            msg = (
                f"RPC {name}: {count} consecutive 429s — free tier credits may be exhausted. "
                "Check provider dashboard."
            )
            logger.error(msg)
            _send_telegram_sync(f"\U0001f6a8 <b>RPC {name}</b>: {msg}")
        elif is_premium:
            msg = f"RPC {name}: {count} consecutive errors ({error[:100]}) — check provider status."
            logger.error(msg)
            _send_telegram_sync(f"\U0001f6a8 <b>RPC {name}</b>: {msg}")


def _record_success(name: str):
    """Reset error count on success."""
    _error_counts[name] = 0


# ── Provider ─────────────────────────────────────────────────────────────────


class FailoverProvider(HTTPProvider):
    """HTTPProvider that rotates through a tier's endpoint list on failure.

    `tier` selects the rotation cursor (hot vs bulk). Tiers rotate
    independently — exhausting bulk credits doesn't penalize hot, and
    vice versa.
    """

    def __init__(self, tier: str, name: str, url: str, **kwargs):
        self._tier = tier
        self._ep_name = name
        super().__init__(url, **kwargs)

    def make_request(self, method, params) -> Any:
        endpoints = _get_state(self._tier)["endpoints"]
        max_attempts = len(endpoints)

        for attempt in range(max_attempts):
            try:
                result = super().make_request(method, params)
                # HTTPProvider does NOT raise on a JSON-RPC error response — it
                # returns {"error": {...}}. A quota/rate error (e.g. 1rpc.io
                # -32001 "usage limit") therefore looked like success and the
                # tier never rotated; the read failed upstream every cycle.
                # Treat rotatable RPC errors like a transport failure.
                err = result.get("error") if isinstance(result, dict) else None
                if err and self._rpc_error_is_rotatable(err):
                    err_str = f"rpc_error {err.get('code')}: {err.get('message', '')}"
                    _record_error(self._ep_name, err_str)
                    if attempt == max_attempts - 1:
                        return result  # pool exhausted — surface the error to the caller
                    new_name, new_url = _next_endpoint(self._tier)
                    logger.warning(
                        "RPC[%s] %s returned rotatable error (%s), rotating to %s (attempt %d/%d)",
                        self._tier, self._ep_name, err_str[:80], new_name, attempt + 1, max_attempts,
                    )
                    self._ep_name = new_name
                    self.endpoint_uri = new_url
                    continue
                _record_success(self._ep_name)
                return result
            except Exception as e:
                err_str = str(e)
                err_name = type(e).__name__

                # Only rotate on transport errors, not contract reverts.
                # Match by exception class name (covers urllib3 / requests /
                # web3 connection errors) AND by err_str substrings (covers
                # SSL handshake failures, 5xx, 429s, payment errors that
                # don't surface a "transport" class name).
                err_lower = err_str.lower()
                is_transport = (
                    any(
                        k in err_name
                        for k in (
                            "Connection",
                            "Timeout",
                            "HTTP",
                            "OS",
                            "Provider",
                            "SSL",
                        )
                    )
                    or any(m in err_lower for m in _TRANSPORT_FAILURE_MARKERS)
                    or "Server Error" in err_str
                    or "Too Many Requests" in err_str
                    or _is_payment_error(err_str)
                    or ("limit" in err_lower and "rate" in err_lower)
                    # Generic Web3RPCError with rpc-tier markers above (method-
                    # not-supported, usage-limit, etc.) — class name doesn't
                    # match Connection/Timeout/etc., so catch via err_str match.
                    or ("Web3RPCError" in err_name and (
                        "not supported" in err_lower
                        or "limit" in err_lower
                        or "usage" in err_lower
                    ))
                )
                if not is_transport:
                    raise

                _record_error(self._ep_name, err_str)

                # Rotate to next endpoint within this tier
                new_name, new_url = _next_endpoint(self._tier)
                logger.warning(
                    "RPC[%s] %s failed (%s: %s), rotating to %s (attempt %d/%d)",
                    self._tier,
                    self._ep_name,
                    err_name,
                    err_str[:80],
                    new_name,
                    attempt + 1,
                    max_attempts,
                )
                self._ep_name = new_name
                self.endpoint_uri = new_url

                if attempt == max_attempts - 1:
                    raise

        # Should not reach here, but just in case
        raise RuntimeError(f"All RPC endpoints exhausted (tier={self._tier})")

    @staticmethod
    def _rpc_error_is_rotatable(err: Any) -> bool:
        """True if a JSON-RPC error response means rotate (quota/rate/method-unsupported).

        Contract reverts and bad-params must propagate, so match only quota/rate
        codes and provider-capability/payment message markers — never generic
        execution errors.
        """
        if not isinstance(err, dict):
            return False
        if err.get("code") in _ROTATABLE_RPC_ERROR_CODES:
            return True
        msg = str(err.get("message", "")).lower()
        return (
            any(m in msg for m in _PAYMENT_REQUIRED_MARKERS)
            or "not supported" in msg
            or "method not found" in msg
            or ("rate" in msg and "limit" in msg)
        )


# ── Public API ───────────────────────────────────────────────────────────────


def _build(tier: str, rpc_url: str | None) -> Web3:
    """Internal: build w3 with tier-aware failover.

    Explicit `rpc_url` is now the *primary* endpoint of the rotation list,
    not an exclusive pin — a dead pinned URL must still failover to the
    rest of the tier. Previous "no-failover-when-pinned" behavior caused
    bots running with BASE_RPC_URL set to a single provider (e.g.
    QuikNode) to spin in cycle_error loops when that provider's TLS
    handshake started failing. Failover now wraps everything.
    """
    if rpc_url:
        # Mutate this tier's rotation list so the pinned URL leads, but
        # the rest of the pool is still reachable on transport errors.
        state = _get_state(tier)
        with _lock:
            existing = [(n, u) for n, u in state["endpoints"] if u != rpc_url]
            state["endpoints"] = [("env-override", rpc_url)] + existing
            state["index"] = 0
        name, url = ("env-override", rpc_url)
    else:
        name, url = _current_endpoint(tier)

    provider = FailoverProvider(tier, name, url, request_kwargs={"timeout": 30})
    w3 = Web3(provider)
    logger.debug("Web3[%s] connected to %s (%s) with failover", tier, name, url[:40])
    return w3


def build_web3_hot(rpc_url: str | None = None) -> Web3:
    """Premium-first w3. Use for pre/post-tx reads + tx submission.

    Rationale: tick math, nonce, gas estimate must reflect current block.
    Stale read → mint reverts or out-of-range capital. Premium nodes lag
    chain head by 0–1 block; free public can lag 1–3 blocks under load.
    """
    return _build("hot", rpc_url)


def build_web3_bulk(rpc_url: str | None = None) -> Web3:
    """Free-first w3. Use for monitoring polls + cacheable reads.

    Rationale: every-cycle PnL/earned/voter polling is the bulk of RPC
    volume. 1–3 block staleness here is irrelevant (60s poll cycle).
    Routing this to free public eliminates ~85–95% of premium credit
    spend with zero correctness impact.
    """
    return _build("bulk", rpc_url)


def build_web3(rpc_url: str | None = None) -> Web3:
    """Default w3 — bulk tier. Safe cheap default for new callers.

    Switch to build_web3_hot() explicitly when the read feeds a tx in
    the same call (no sleep / no intervening block). Existing callers
    keep working but route to bulk; classify each at migration time.
    """
    return build_web3_bulk(rpc_url)


def next_rpc_url() -> str:
    """Backwards-compat shim — returns next bulk URL."""
    _, url = _next_endpoint("bulk")
    return url

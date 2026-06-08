"""
Aerodrome Voting Data Fetcher
─────────────────────────────

Reads on-chain voting state, epoch rewards, per-vote yields from Sugar + Voter contracts.
Uses multicall for efficient batching where possible.
"""

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone

from web3 import Web3

from .cache import get_token_info, warm_token_cache, resolve_pool_names
from .contracts import TOKEN_ADDRESSES
from .multicall import McCall, encode_call, make_decoder, multicall
from .voting_abis import (
    LP_SUGAR_ABI,
    REWARDS_DISTRIBUTOR_READ_ABI,
    REWARDS_SUGAR_ABI,
    VE_SUGAR_ABI,
    VOTER_READ_ABI,
    VOTING_CONTRACTS,
)

logger = logging.getLogger(__name__)

EPOCH_DURATION = 7 * 24 * 3600  # 1 week in seconds
ZERO_ADDR = "0x0000000000000000000000000000000000000000"


# ─── Data Models ───────────────────────────────────────────────────────────────


@dataclass
class TokenReward:
    token: str
    token_symbol: str
    amount_raw: int
    amount: float
    decimals: int


@dataclass
class PoolEpochReward:
    pool: str
    pool_symbol: str
    epoch_ts: int
    votes: int
    emissions_raw: int
    bribes: list[TokenReward] = field(default_factory=list)
    fees: list[TokenReward] = field(default_factory=list)
    bribes_usd: float = 0.0
    fees_usd: float = 0.0
    total_reward_usd: float = 0.0


@dataclass
class PoolVoteYield:
    pool: str
    pool_symbol: str
    votes: int
    fees_usd: float
    bribes_usd: float
    total_reward_usd: float
    per_vote_yield: float
    projected_apr: float


@dataclass
class VeNFTState:
    token_id: int
    account: str
    locked_amount: float
    voting_power: float
    rebase_claimable: float
    lock_end: int  # timestamp, 0 if permanent
    is_permanent: bool
    voted_at: int
    votes: list[dict] = field(default_factory=list)  # [{pool, weight, weight_pct}]
    delegate_id: int = 0
    managed_id: int = 0


@dataclass
class EpochInfo:
    epoch_ts: int
    epoch_start: str  # ISO format
    epoch_end: str
    seconds_until_flip: int
    voting_open: bool
    current_hour_in_epoch: int
    epoch_number_approx: int


@dataclass
class ClaimableRewards:
    token_id: int
    rebase_aero: float
    rebase_aero_raw: int
    pools_with_rewards: list[dict] = field(default_factory=list)


@dataclass
class PoolMetadata:
    pool: str
    symbol: str
    pool_type: str  # "CL-200", "CL-100", "V2-stable", "V2-volatile"
    token0: str
    token0_symbol: str
    token1: str
    token1_symbol: str
    reserve0_usd: float
    reserve1_usd: float
    tvl_usd: float
    pool_fee_bps: float
    gauge: str
    gauge_alive: bool
    emissions_per_second: float  # AERO/s raw
    emissions_per_week_aero: float
    accrued_fees_token0: float  # pending fees for voters
    accrued_fees_token1: float
    accrued_fees_usd: float
    volume_estimate_usd: float  # estimated from accrued_fees / fee_rate


# ─── Price Helper ──────────────────────────────────────────────────────────────

# Known stablecoin addresses on Base (lowercase for comparison)
_STABLECOINS = {
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913",  # USDC
    "0x50c5725949a6f0c72e6c4a641f24049a917db0cb",  # DAI
    "0xd9aaec86b65d86f6a7b5b1b0c42ffa531710b6ca",  # USDbC
    "0x820c137fa70c8691f0e44dc420a5e53c168921ee",  # DOLA
    "0x4200000000000000000000000000000000000007",  # USDT (bridged)
}

# QuoterV2 ABI for on-chain price lookups
_QUOTER_ADDR = "0x254cF9E1E6e233aa1AC962CB9B05b2cfeAaE15b0"
_QUOTER_ABI = [
    {
        "name": "quoteExactInputSingle",
        "type": "function",
        "stateMutability": "nonpayable",
        "inputs": [
            {
                "name": "params",
                "type": "tuple",
                "components": [
                    {"name": "tokenIn", "type": "address"},
                    {"name": "tokenOut", "type": "address"},
                    {"name": "amountIn", "type": "uint256"},
                    {"name": "tickSpacing", "type": "int24"},
                    {"name": "sqrtPriceLimitX96", "type": "uint160"},
                ],
            }
        ],
        "outputs": [
            {"name": "amountOut", "type": "uint256"},
            {"name": "sqrtPriceX96After", "type": "uint160"},
            {"name": "initializedTicksCrossed", "type": "uint32"},
            {"name": "gasEstimate", "type": "uint256"},
        ],
    }
]


def _quote_token_price(
    w3: Web3, token_addr: str, decimals: int, tick_spacings: list[int] | None = None
) -> float:
    """Get USD price for a single token via QuoterV2. Returns 0 on failure."""
    usdc = Web3.to_checksum_address(TOKEN_ADDRESSES["USDC"])
    token_cs = Web3.to_checksum_address(token_addr)
    quoter = w3.eth.contract(
        address=Web3.to_checksum_address(_QUOTER_ADDR), abi=_QUOTER_ABI
    )
    amount_in = 10**decimals

    best_price = 0.0
    for tick_spacing in tick_spacings or [100, 200]:
        try:
            # RPC: BULK — QuoterV2 simulated swap for USD price oracle.
            # Price feeds gas-cost / IL / display calculations only — not
            # tx critical. WETH and cbBTC USD prices are also available
            # from Bybit mark price (offload candidate).
            result = quoter.functions.quoteExactInputSingle(
                (token_cs, usdc, amount_in, tick_spacing, 0)
            ).call()
            price = result[0] / 1e6
            if price > best_price:
                best_price = price
        except Exception:
            continue
    return best_price


def _warm_price_cache(w3: Web3, price_cache: dict) -> None:
    """Fetch prices for WETH and AERO once, cache them.

    Only makes 2 RPC calls total. Unknown tokens default to 0.
    Re-warms if WETH price is 0 (transient RPC failure on prior call).
    """
    weth_key = TOKEN_ADDRESSES["WETH"].lower()
    if price_cache and price_cache.get(weth_key, 0) > 0:
        return  # Already warmed with valid prices

    # Stablecoins
    for addr in _STABLECOINS:
        price_cache[addr] = 1.0

    # WETH price
    weth_addr = TOKEN_ADDRESSES["WETH"].lower()
    weth_price = _quote_token_price(w3, weth_addr, 18)
    price_cache[weth_addr] = weth_price
    logger.info("WETH price: $%.2f", weth_price)

    # AERO price — CL100 is the deep liquid pool, CL200 can be manipulated
    aero_addr = TOKEN_ADDRESSES["AERO"].lower()
    aero_price = _quote_token_price(w3, aero_addr, 18, [100, 2000, 200])
    if aero_price == 0 and weth_price > 0:
        # Try AERO → WETH → USDC
        weth = Web3.to_checksum_address(TOKEN_ADDRESSES["WETH"])
        quoter = w3.eth.contract(
            address=Web3.to_checksum_address(_QUOTER_ADDR), abi=_QUOTER_ABI
        )
        for ts in [200, 100, 2000]:
            try:
                result = quoter.functions.quoteExactInputSingle(
                    (Web3.to_checksum_address(aero_addr), weth, 10**18, ts, 0)
                ).call()
                weth_out = result[0] / 1e18
                aero_price = weth_out * weth_price
                if aero_price > 0:
                    break
            except Exception:
                continue
    price_cache[aero_addr] = aero_price
    logger.info("AERO price: $%.4f", aero_price)

    # cbBTC price
    cbbtc_addr = TOKEN_ADDRESSES["cbBTC"].lower()
    cbbtc_price = _quote_token_price(w3, cbbtc_addr, 8)
    if cbbtc_price > 0:
        price_cache[cbbtc_addr] = cbbtc_price
        logger.info("cbBTC price: $%.2f", cbbtc_price)


def _fetch_dexscreener_price(token_addr: str) -> float:
    """Fetch USD price from DexScreener API for any Base token."""
    import httpx

    addr_cs = Web3.to_checksum_address(token_addr)
    try:
        resp = httpx.get(
            f"https://api.dexscreener.com/latest/dex/tokens/{addr_cs}",
            timeout=8,
        )
        if resp.status_code != 200:
            return 0.0
        pairs = resp.json().get("pairs", [])
        # Pick highest-liquidity Base pair
        base_pairs = [
            p for p in pairs if p.get("chainId") == "base" and p.get("priceUsd")
        ]
        if not base_pairs:
            return 0.0
        base_pairs.sort(
            key=lambda p: float(p.get("liquidity", {}).get("usd", 0) or 0), reverse=True
        )
        return float(base_pairs[0]["priceUsd"])
    except Exception as e:
        logger.debug("DexScreener price fetch failed for %s: %s", token_addr[:10], e)
        return 0.0


def _get_token_price_usd(w3: Web3, token_addr: str, price_cache: dict) -> float:
    """Get USD price for a token. Uses cache, then on-chain quoter, then DexScreener."""
    _warm_price_cache(w3, price_cache)

    addr_lower = token_addr.lower()
    if addr_lower in price_cache:
        return price_cache[addr_lower]

    # Unknown token — try DexScreener for long-tail token pricing.
    # This catches fee/bribe tokens (UP, REPPO, MOLT, etc.) that the on-chain
    # quoter doesn't cover but are actively traded on Base DEXs.
    price = _fetch_dexscreener_price(token_addr)
    if price > 0:
        logger.info("DexScreener price for %s: $%.6f", token_addr[:10], price)
        price_cache[addr_lower] = price
        return price

    logger.debug("No price found for %s (on-chain + DexScreener)", token_addr[:10])
    price_cache[addr_lower] = 0.0
    return 0.0


# ─── VoterDataFetcher ─────────────────────────────────────────────────────────


class VoterDataFetcher:
    """Reads on-chain voting state and epoch rewards from Aerodrome contracts."""

    def __init__(self, rpc_url: str | None = None):
        from .rpc import build_web3_bulk

        # RPC: BULK — voter state polling (vote distribution, epoch rewards,
        # price oracle warming). Heavy stale-tolerance — vote weights only
        # update on flip-tx + epoch boundary.
        self.w3 = build_web3_bulk(rpc_url)
        self._price_cache: dict[str, float] = {}

        # Contract instances
        self.voter = self.w3.eth.contract(
            address=Web3.to_checksum_address(VOTING_CONTRACTS["voter"]),
            abi=VOTER_READ_ABI,
        )
        self.rewards_sugar = self.w3.eth.contract(
            address=Web3.to_checksum_address(VOTING_CONTRACTS["rewards_sugar"]),
            abi=REWARDS_SUGAR_ABI,
        )
        self.ve_sugar = self.w3.eth.contract(
            address=Web3.to_checksum_address(VOTING_CONTRACTS["ve_sugar"]),
            abi=VE_SUGAR_ABI,
        )
        self.rewards_distributor = self.w3.eth.contract(
            address=Web3.to_checksum_address(VOTING_CONTRACTS["rewards_distributor"]),
            abi=REWARDS_DISTRIBUTOR_READ_ABI,
        )
        self.lp_sugar = self.w3.eth.contract(
            address=Web3.to_checksum_address(VOTING_CONTRACTS["lp_sugar"]),
            abi=LP_SUGAR_ABI,
        )

    def _resolve_token_reward(self, token_addr: str, amount_raw: int) -> TokenReward:
        """Convert raw token reward to human-readable form."""
        addr_cs = Web3.to_checksum_address(token_addr)
        info = get_token_info(addr_cs)
        if not info:
            warm_token_cache(self.w3, [addr_cs])
            info = get_token_info(addr_cs)

        symbol = info[0] if info else "???"
        decimals = info[1] if info else 18
        amount = amount_raw / (10**decimals)

        return TokenReward(
            token=token_addr,
            token_symbol=symbol,
            amount_raw=amount_raw,
            amount=amount,
            decimals=decimals,
        )

    def get_token_price(self, token_addr: str) -> float:
        """Get USD price for a token (cached)."""
        return _get_token_price_usd(self.w3, token_addr, self._price_cache)

    # ─── Epoch Rewards ─────────────────────────────────────────────────────

    def fetch_epoch_rewards(
        self, limit: int = 200, offset: int = 0, scan_all: bool = True
    ) -> list[PoolEpochReward]:
        """Fetch latest epoch rewards for all active pools via RewardsSugar.

        Args:
            limit: Pools to scan per call (RewardsSugar iterates Voter pool array).
            offset: Starting index in Voter pool array.
            scan_all: If True, paginate through all pools (default). If False, single call.

        Returns list of PoolEpochReward with fees, bribes, and USD values.
        """
        if scan_all and offset == 0:
            # Get total pool count and paginate to cover all pools
            try:
                voter_addr = Web3.to_checksum_address(VOTING_CONTRACTS["voter"])
                voter_c = self.w3.eth.contract(
                    address=voter_addr,
                    abi=[
                        {
                            "name": "length",
                            "type": "function",
                            "stateMutability": "view",
                            "inputs": [],
                            "outputs": [{"type": "uint256"}],
                        }
                    ],
                )
                total_pools = voter_c.functions.length().call()
            except Exception:
                total_pools = 200  # fallback

            import time as _time

            raw = []
            batch_size = min(limit, 500)
            for batch_offset in range(0, total_pools, batch_size):
                logger.info(
                    "Fetching epoch rewards (offset=%d/%d)...",
                    batch_offset,
                    total_pools,
                )
                try:
                    batch = self.rewards_sugar.functions.epochsLatest(
                        batch_size, batch_offset
                    ).call()
                    raw.extend(batch)
                except Exception as e:
                    logger.warning(
                        "epochsLatest offset=%d failed: %s — retrying in 3s",
                        batch_offset,
                        e,
                    )
                    _time.sleep(3.0)
                    try:
                        batch = self.rewards_sugar.functions.epochsLatest(
                            batch_size, batch_offset
                        ).call()
                        raw.extend(batch)
                    except Exception:
                        logger.warning(
                            "epochsLatest offset=%d retry failed, skipping",
                            batch_offset,
                        )
                if batch_offset + batch_size < total_pools:
                    _time.sleep(1.5)  # Rate limit protection
            logger.info(
                "Got %d pool epoch records (scanned %d pools)", len(raw), total_pools
            )
        else:
            logger.info(
                "Fetching epoch rewards (limit=%d, offset=%d)...", limit, offset
            )
            raw = self.rewards_sugar.functions.epochsLatest(limit, offset).call()
            logger.info("Got %d pool epoch records", len(raw))

        # Collect all token addresses for batch cache warming
        token_addrs = set()
        for entry in raw:
            for bribe in entry[4]:  # bribes
                token_addrs.add(
                    entry[4][0] if isinstance(entry[4], tuple) else bribe[0]
                )
            for fee in entry[5]:  # fees
                token_addrs.add(fee[0])
            # Also collect bribe tokens
            for bribe in entry[4]:
                token_addrs.add(bribe[0])

        if token_addrs:
            warm_token_cache(
                self.w3,
                [Web3.to_checksum_address(a) for a in token_addrs if a != ZERO_ADDR],
            )

        # Batch resolve pool display names (e.g., "WETH/cbBTC CL100")
        pool_addrs = [
            Web3.to_checksum_address(entry[1]) for entry in raw if entry[2] > 0
        ]
        pool_names = resolve_pool_names(self.w3, pool_addrs) if pool_addrs else {}

        results = []
        for entry in raw:
            ts, pool, votes, emissions = entry[0], entry[1], entry[2], entry[3]
            raw_bribes, raw_fees = entry[4], entry[5]

            if votes == 0:
                continue

            # Parse bribes
            bribes = []
            bribes_usd = 0.0
            for b in raw_bribes:
                token_addr, amount_raw = b[0], b[1]
                if amount_raw == 0:
                    continue
                reward = self._resolve_token_reward(token_addr, amount_raw)
                price = self.get_token_price(token_addr)
                bribes_usd += reward.amount * price
                bribes.append(reward)

            # Parse fees
            fees = []
            fees_usd = 0.0
            for f in raw_fees:
                token_addr, amount_raw = f[0], f[1]
                if amount_raw == 0:
                    continue
                reward = self._resolve_token_reward(token_addr, amount_raw)
                price = self.get_token_price(token_addr)
                fees_usd += reward.amount * price
                fees.append(reward)

            # Pool display name from cache
            pool_cs = Web3.to_checksum_address(pool)
            pool_symbol = pool_names.get(pool_cs, pool_cs[:10] + "...")

            results.append(
                PoolEpochReward(
                    pool=pool,
                    pool_symbol=pool_symbol,
                    epoch_ts=ts,
                    votes=votes,
                    emissions_raw=emissions,
                    bribes=bribes,
                    fees=fees,
                    bribes_usd=bribes_usd,
                    fees_usd=fees_usd,
                    total_reward_usd=fees_usd + bribes_usd,
                )
            )

        return results

    def enrich_with_cl_pools(
        self,
        rewards: list[PoolEpochReward],
        pairs: list[tuple[str, str]] | None = None,
        max_cl_pools: int = 20,
    ) -> list[PoolEpochReward]:
        """Find CL pools missing from RewardsSugar and fetch their data individually.

        RewardsSugar.epochsLatest() only returns V2 pools. CL/Slipstream pools
        must be discovered via the CL factory and queried individually.

        Uses PoolDiscovery.find_pools() for major pairs, then epochsByAddress
        for each discovered CL pool not already in rewards.
        """
        import time as _time
        from .pool_discovery import PoolDiscovery

        if pairs is None:
            pairs = [
                ("WETH", "USDC"),
                ("WETH", "cbBTC"),
                ("WETH", "AERO"),
                ("USDC", "AERO"),
                ("USDC", "cbBTC"),
                # Stablecoin pairs often have large bribes
                ("0x526728DBc96689597F85ae4cd716d4f7fCcBAE9d", "USDC"),  # msUSD/USDC
                ("USDC", "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"),  # USDbC/USDC
                ("WETH", "0xc1CBa3fCea344f92D9239c08C0568f6F2F0ee452"),  # wstETH
                ("WETH", "0x2Ae3F1Ec7F1F5012CFEab0185bfc7aa3cf0DEc22"),  # cbETH
            ]

        known_pools = {Web3.to_checksum_address(r.pool).lower() for r in rewards}
        pd = PoolDiscovery(
            self.w3.provider.endpoint_uri
            if hasattr(self.w3.provider, "endpoint_uri")
            else None
        )

        # Discover CL pools for major pairs
        cl_pool_addrs = []
        for t0, t1 in pairs:
            try:
                pools = pd.find_pools(t0, t1)
                for p in pools:
                    if p.pool_address.lower() not in known_pools and p.liquidity > 0:
                        cl_pool_addrs.append(p.pool_address)
            except Exception as e:
                logger.debug("Failed to discover %s/%s pools: %s", t0, t1, e)

        cl_pool_addrs = cl_pool_addrs[:max_cl_pools]
        if not cl_pool_addrs:
            return rewards

        logger.info(
            "Enriching with %d CL pools from %d pairs", len(cl_pool_addrs), len(pairs)
        )
        for i, addr in enumerate(cl_pool_addrs):
            if i > 0:
                _time.sleep(1.5)
            try:
                history = self.fetch_pool_history(
                    Web3.to_checksum_address(addr), epochs=1
                )
                if history and history[0].votes > 0:
                    rewards.append(history[0])
                    h = history[0]
                    logger.info(
                        "  Added %s: fees=$%.0f, votes=%.0f",
                        h.pool_symbol,
                        h.fees_usd,
                        h.votes / 1e18,
                    )
            except Exception as e:
                logger.debug("Failed to fetch CL pool %s: %s", addr[:10], e)

        return rewards

    def enrich_with_all_gauged_pools(
        self,
        rewards: list[PoolEpochReward],
        min_votes_aero: float = 100,
        max_new_pools: int = 100,
    ) -> list[PoolEpochReward]:
        """Scan ALL gauged pools via multicall. Catch pools Sugar misses.

        Uses Multicall3 to batch reads — ~7 RPC calls instead of ~7000.
        Prices long-tail tokens via DexScreener fallback.
        """

        known = {Web3.to_checksum_address(r.pool).lower() for r in rewards}
        voter_addr = Web3.to_checksum_address(VOTING_CONTRACTS["voter"])

        # ABI entries for encoding
        pools_abi = {
            "name": "pools",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "uint256"}],
            "outputs": [{"type": "address"}],
        }
        gauges_abi = {
            "name": "gauges",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "address"}],
        }
        weights_abi = {
            "name": "weights",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "uint256"}],
        }
        is_alive_abi = {
            "name": "isAlive",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "bool"}],
        }
        gauge_fees_abi = {
            "name": "gaugeToFees",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "address"}],
        }
        gauge_bribe_abi = {
            "name": "gaugeToBribe",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "address"}],
        }
        token0_abi = {
            "name": "token0",
            "type": "function",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"type": "address"}],
        }
        token1_abi = {
            "name": "token1",
            "type": "function",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"type": "address"}],
        }
        erc20_symbol_abi = {
            "name": "symbol",
            "type": "function",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"type": "string"}],
        }

        # Step 1: Get total pool count (1 call)
        v = self.w3.eth.contract(
            address=voter_addr,
            abi=[
                {
                    "name": "length",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [],
                    "outputs": [{"type": "uint256"}],
                }
            ],
        )
        n_total = v.functions.length().call()

        # Step 2: Batch fetch ALL pool addresses via multicall (1 call per ~500 items)
        addr_decoder = make_decoder(self.w3, pools_abi)
        batch_size = 500
        all_pools: list[str] = []
        for start in range(0, n_total, batch_size):
            end = min(start + batch_size, n_total)
            calls = [
                McCall(
                    voter_addr,
                    encode_call(self.w3, voter_addr, pools_abi, [i]),
                    addr_decoder,
                )
                for i in range(start, end)
            ]
            results = multicall(self.w3, calls)
            all_pools.extend(r for r in results if r is not None)
            logger.info("Fetched pool addresses %d-%d/%d", start, end, n_total)

        # Filter out already-known pools
        unknown_pools = [p for p in all_pools if p.lower() not in known]
        logger.info(
            "Voter has %d pools, %d unknown to Sugar", n_total, len(unknown_pools)
        )

        # Step 3: Batch fetch gauge + weights for unknown pools (~4 multicalls)
        ZERO = "0x" + "0" * 40
        gauge_decoder = make_decoder(self.w3, gauges_abi)
        weight_decoder = make_decoder(self.w3, weights_abi)

        candidates = []  # (pool, gauge, votes)
        for start in range(0, len(unknown_pools), batch_size):
            batch = unknown_pools[start : start + batch_size]
            calls = []
            for p in batch:
                pc = Web3.to_checksum_address(p)
                calls.append(
                    McCall(
                        voter_addr,
                        encode_call(self.w3, voter_addr, gauges_abi, [pc]),
                        gauge_decoder,
                    )
                )
                calls.append(
                    McCall(
                        voter_addr,
                        encode_call(self.w3, voter_addr, weights_abi, [pc]),
                        weight_decoder,
                    )
                )
            results = multicall(self.w3, calls)

            for j in range(0, len(results), 2):
                pool = Web3.to_checksum_address(batch[j // 2])
                gauge = results[j]
                votes = results[j + 1]
                if gauge and gauge != ZERO and votes and votes / 1e18 >= min_votes_aero:
                    candidates.append((pool, Web3.to_checksum_address(gauge), votes))

        logger.info(
            "Found %d candidates with gauge + votes >= %d AERO",
            len(candidates),
            min_votes_aero,
        )

        # Step 4: For each candidate, batch fetch fees/bribe contract addresses
        if not candidates:
            return rewards

        fees_decoder = make_decoder(self.w3, gauge_fees_abi)
        bribe_decoder = make_decoder(self.w3, gauge_bribe_abi)
        alive_decoder = make_decoder(self.w3, is_alive_abi)

        calls = []
        for pool, gauge, votes in candidates:
            calls.append(
                McCall(
                    voter_addr,
                    encode_call(self.w3, voter_addr, gauge_fees_abi, [gauge]),
                    fees_decoder,
                )
            )
            calls.append(
                McCall(
                    voter_addr,
                    encode_call(self.w3, voter_addr, gauge_bribe_abi, [gauge]),
                    bribe_decoder,
                )
            )
            calls.append(
                McCall(
                    voter_addr,
                    encode_call(self.w3, voter_addr, is_alive_abi, [gauge]),
                    alive_decoder,
                )
            )
        # Split into batches to avoid too-large multicall
        meta_results = []
        for mc_start in range(0, len(calls), batch_size):
            mc_batch = calls[mc_start : mc_start + batch_size]
            meta_results.extend(multicall(self.w3, mc_batch))

        # Step 5: For alive gauges, read fee/bribe reward tokens (sequential — smaller set)
        epoch_info = self.fetch_epoch_info()
        epoch_ts = epoch_info.epoch_ts
        prev_epoch_ts = epoch_ts - 604800

        added = 0
        for idx, (pool, gauge, votes) in enumerate(candidates):
            if added >= max_new_pools:
                break

            fees_addr = meta_results[idx * 3]
            bribe_addr = meta_results[idx * 3 + 1]
            alive = meta_results[idx * 3 + 2]
            if not alive or not fees_addr or not bribe_addr:
                continue
            fees_addr = Web3.to_checksum_address(fees_addr)
            bribe_addr = Web3.to_checksum_address(bribe_addr)
            if fees_addr == ZERO or bribe_addr == ZERO:
                continue

            # Resolve pool name via multicall
            pc = Web3.to_checksum_address(pool)
            t0_decoder = make_decoder(self.w3, token0_abi)
            t1_decoder = make_decoder(self.w3, token1_abi)
            name_calls = [
                McCall(pc, encode_call(self.w3, pc, token0_abi, []), t0_decoder),
                McCall(pc, encode_call(self.w3, pc, token1_abi, []), t1_decoder),
            ]
            name_results = multicall(self.w3, name_calls)
            t0, t1 = name_results[0], name_results[1]

            try:
                s0 = (
                    self.w3.eth.contract(address=t0, abi=[erc20_symbol_abi])
                    .functions.symbol()
                    .call()
                    if t0
                    else "?"
                )
                s1 = (
                    self.w3.eth.contract(address=t1, abi=[erc20_symbol_abi])
                    .functions.symbol()
                    .call()
                    if t1
                    else "?"
                )
                pool_symbol = f"{s0}/{s1}"
            except Exception:
                pool_symbol = pool[:10] + "..."

            # Read fee + bribe rewards
            fees_list: list[TokenReward] = []
            fees_usd = 0.0
            bribes_list: list[TokenReward] = []
            bribes_usd = 0.0

            reward_tok_abi_list = [
                {
                    "name": "rewardsListLength",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [],
                    "outputs": [{"type": "uint256"}],
                },
                {
                    "name": "rewards",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [{"type": "uint256"}],
                    "outputs": [{"type": "address"}],
                },
                {
                    "name": "tokenRewardsPerEpoch",
                    "type": "function",
                    "stateMutability": "view",
                    "inputs": [{"type": "address"}, {"type": "uint256"}],
                    "outputs": [{"type": "uint256"}],
                },
            ]

            for label, raddr, out_list in [
                ("fees", fees_addr, fees_list),
                ("bribes", bribe_addr, bribes_list),
            ]:
                rc = self.w3.eth.contract(address=raddr, abi=reward_tok_abi_list)
                try:
                    n_tok = rc.functions.rewardsListLength().call()
                except Exception:
                    continue
                for j in range(min(n_tok, 15)):
                    try:
                        tok = rc.functions.rewards(j).call()
                        amt_raw = 0
                        for ets in [epoch_ts, prev_epoch_ts]:
                            a = rc.functions.tokenRewardsPerEpoch(
                                Web3.to_checksum_address(tok), ets
                            ).call()
                            if a > amt_raw:
                                amt_raw = a
                        if amt_raw == 0:
                            continue
                        reward = self._resolve_token_reward(tok, amt_raw)
                        price = self.get_token_price(tok)
                        usd_val = reward.amount * price
                        out_list.append(reward)
                        if label == "fees":
                            fees_usd += usd_val
                        else:
                            bribes_usd += usd_val
                    except Exception:
                        continue

            total_usd = fees_usd + bribes_usd
            if total_usd < 1.0:
                continue

            rewards.append(
                PoolEpochReward(
                    pool=pool,
                    pool_symbol=pool_symbol,
                    epoch_ts=epoch_ts,
                    votes=votes,
                    emissions_raw=0,
                    bribes=bribes_list,
                    fees=fees_list,
                    bribes_usd=bribes_usd,
                    fees_usd=fees_usd,
                    total_reward_usd=total_usd,
                )
            )
            known.add(pool.lower())
            added += 1
            per_vote = total_usd / (votes / 1e18)
            logger.info(
                "  Found %s: fees=$%.0f bribes=$%.0f votes=%.0f $/vote=%.4f",
                pool_symbol,
                fees_usd,
                bribes_usd,
                votes / 1e18,
                per_vote,
            )

        logger.info(
            "Direct scan: added %d new pools (total now %d)", added, len(rewards)
        )
        return rewards

    # ─── Pool Metadata (LpSugar) ──────────────────────────────────────────

    def fetch_pool_metadata(self, limit: int = 200) -> dict[str, PoolMetadata]:
        """Fetch pool metadata (TVL, fee rate, gauge, emissions) via LpSugar.all().

        Returns dict keyed by pool address (lowercase).
        """
        logger.info("Fetching pool metadata via LpSugar (limit=%d)...", limit)
        raw = self.lp_sugar.functions.all(limit, 0, 0).call()
        logger.info("Got %d pools from LpSugar", len(raw))

        # Collect token addresses for price lookups
        token_addrs = set()
        for entry in raw:
            token_addrs.add(entry[7])  # token0
            token_addrs.add(entry[10])  # token1
        if token_addrs:
            warm_token_cache(
                self.w3,
                [Web3.to_checksum_address(a) for a in token_addrs if a != ZERO_ADDR],
            )

        result = {}
        for entry in raw:
            pool = entry[0]
            symbol = entry[1]
            pool_type_raw = entry[4]  # int24: CL tick spacing or V2 type
            token0 = entry[7]
            reserve0_raw = entry[8]
            token1 = entry[10]
            reserve1_raw = entry[11]
            gauge = entry[13]
            gauge_alive = entry[15]
            emissions_raw = entry[19]
            pool_fee_raw = entry[22]
            token0_fees_raw = entry[24]
            token1_fees_raw = entry[25]

            # Resolve pool type
            if pool_type_raw > 0:
                pool_type = f"CL-{pool_type_raw}"
            elif pool_type_raw == 0:
                pool_type = "V2-stable"
            else:
                pool_type = "V2-volatile"

            # Token info
            t0_info = get_token_info(Web3.to_checksum_address(token0))
            t1_info = get_token_info(Web3.to_checksum_address(token1))
            t0_symbol = t0_info[0] if t0_info else "???"
            t0_dec = t0_info[1] if t0_info else 18
            t1_symbol = t1_info[0] if t1_info else "???"
            t1_dec = t1_info[1] if t1_info else 18

            # Prices
            t0_price = self.get_token_price(token0)
            t1_price = self.get_token_price(token1)

            reserve0_usd = (reserve0_raw / 10**t0_dec) * t0_price
            reserve1_usd = (reserve1_raw / 10**t1_dec) * t1_price
            tvl_usd = reserve0_usd + reserve1_usd

            # Fee rate in bps
            # CL: pool_fee is in ppm (parts per million), convert to bps
            # V2: pool_fee is already in bps
            if pool_type_raw > 0:
                pool_fee_bps = pool_fee_raw / 100  # ppm → bps
            else:
                pool_fee_bps = pool_fee_raw

            # Accrued fees (pending for voters)
            fees0 = (token0_fees_raw / 10**t0_dec) * t0_price
            fees1 = (token1_fees_raw / 10**t1_dec) * t1_price
            accrued_fees_usd = fees0 + fees1

            # Volume estimate: fees = volume * fee_rate
            fee_rate = pool_fee_bps / 10000 if pool_fee_bps > 0 else 0.003
            volume_est = accrued_fees_usd / fee_rate if fee_rate > 0 else 0

            # Emissions
            emissions_per_second = emissions_raw / 1e18
            emissions_per_week = emissions_per_second * 7 * 24 * 3600

            result[pool.lower()] = PoolMetadata(
                pool=pool,
                symbol=symbol,
                pool_type=pool_type,
                token0=token0,
                token0_symbol=t0_symbol,
                token1=token1,
                token1_symbol=t1_symbol,
                reserve0_usd=reserve0_usd,
                reserve1_usd=reserve1_usd,
                tvl_usd=tvl_usd,
                pool_fee_bps=pool_fee_bps,
                gauge=gauge,
                gauge_alive=gauge_alive,
                emissions_per_second=emissions_per_second,
                emissions_per_week_aero=emissions_per_week,
                accrued_fees_token0=token0_fees_raw / 10**t0_dec,
                accrued_fees_token1=token1_fees_raw / 10**t1_dec,
                accrued_fees_usd=accrued_fees_usd,
                volume_estimate_usd=volume_est,
            )

        return result

    # ─── Per-Vote Yields ───────────────────────────────────────────────────

    def compute_per_vote_yields(
        self, limit: int = 200, offset: int = 0
    ) -> list[PoolVoteYield]:
        """Fetch epoch rewards and compute per-vote yield for each pool.

        Enriches with CL pools that RewardsSugar misses, then sorts by per-vote yield.
        """
        epoch_rewards = self.fetch_epoch_rewards(limit, offset)

        # RewardsSugar misses many CL pools. Enrich with discovery.
        epoch_rewards = self.enrich_with_cl_pools(epoch_rewards)

        # Scan ALL gauged pools directly — catches long-tail token pools
        # (UP/USDC, REPPO/WETH, etc.) that Sugar can't index or price.
        epoch_rewards = self.enrich_with_all_gauged_pools(epoch_rewards)

        # Get AERO price for APR calculation
        aero_price = self.get_token_price(TOKEN_ADDRESSES["AERO"])

        yields = []
        for er in epoch_rewards:
            if er.votes == 0:
                continue

            # Votes are in 18-decimal (wei) units. Normalize to AERO.
            votes_aero = er.votes / 1e18

            # Per-vote yield: USD per AERO-voted per week
            per_vote = er.total_reward_usd / votes_aero if votes_aero > 0 else 0

            # APR: weekly yield per AERO voted × 52 / AERO price
            # For permanent locks: 1 AERO locked = 1 voting power
            projected_apr = (per_vote * 52 / aero_price * 100) if aero_price > 0 else 0

            yields.append(
                PoolVoteYield(
                    pool=er.pool,
                    pool_symbol=er.pool_symbol,
                    votes=er.votes,
                    fees_usd=er.fees_usd,
                    bribes_usd=er.bribes_usd,
                    total_reward_usd=er.total_reward_usd,
                    per_vote_yield=per_vote,
                    projected_apr=projected_apr,
                )
            )

        yields.sort(key=lambda x: x.per_vote_yield, reverse=True)
        return yields

    # ─── Pool Votability + Liquidity Filter ────────────────────────────────

    _ERC20_POOL_ABI = [
        {
            "name": "balanceOf",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "uint256"}],
        },
        {
            "name": "token0",
            "type": "function",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"type": "address"}],
        },
        {
            "name": "token1",
            "type": "function",
            "stateMutability": "view",
            "inputs": [],
            "outputs": [{"type": "address"}],
        },
    ]

    _VOTER_GAUGE_ABI = [
        {
            "name": "gauges",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "address"}],
        },
        {
            "name": "isAlive",
            "type": "function",
            "stateMutability": "view",
            "inputs": [{"type": "address"}],
            "outputs": [{"type": "bool"}],
        },
    ]

    def _pool_legs(self, pool_addr: str):
        """(token0, token1, leg0_usd, leg1_usd) — per-leg held value of a pool.

        Uses ERC20 balanceOf(pool) — works for V2 and CL alike. Sugar's
        `byAddress` reverts ('no data') on the live deployment, so we read the
        pool's reserves directly. Per-leg (not just total) so callers can
        require at least one *deep* side (rewards claimable+sellable there).
        """
        pool = Web3.to_checksum_address(pool_addr)
        pc = self.w3.eth.contract(address=pool, abi=self._ERC20_POOL_ABI)
        t0 = Web3.to_checksum_address(pc.functions.token0().call())
        t1 = Web3.to_checksum_address(pc.functions.token1().call())
        warm_token_cache(self.w3, [t0, t1])
        d0 = (get_token_info(t0) or (None, 18))[1]
        d1 = (get_token_info(t1) or (None, 18))[1]
        b0 = (
            self.w3.eth.contract(address=t0, abi=self._ERC20_POOL_ABI)
            .functions.balanceOf(pool)
            .call()
        )
        b1 = (
            self.w3.eth.contract(address=t1, abi=self._ERC20_POOL_ABI)
            .functions.balanceOf(pool)
            .call()
        )
        leg0 = (b0 / 10**d0) * self.get_token_price(t0)
        leg1 = (b1 / 10**d1) * self.get_token_price(t1)
        return t0.lower(), t1.lower(), leg0, leg1

    def gauge_alive(self, pool_addr: str) -> bool:
        """True if the pool has a live gauge — i.e. `Voter.vote` will accept it.

        This is the real votability test for on-chain voting (independent of the
        Aerodrome frontend's allowlist). Killed gauges revert on vote.
        """
        try:
            v = self.w3.eth.contract(
                address=Web3.to_checksum_address(VOTING_CONTRACTS["voter"]),
                abi=self._VOTER_GAUGE_ABI,
            )
            g = v.functions.gauges(Web3.to_checksum_address(pool_addr)).call()
            if not g or g == ZERO_ADDR:
                return False
            return bool(v.functions.isAlive(Web3.to_checksum_address(g)).call())
        except Exception as e:  # noqa: BLE001
            logger.debug("gauge_alive failed for %s: %s", str(pool_addr)[:12], e)
            return False

    def votable_pool_set(self, pool_addrs, min_leg_usd: float = 100000.0) -> set[str]:
        """Pools that are contract-votable AND have ≥1 deep leg.

        Keeps a pool iff its gauge is alive (vote won't revert) AND at least one
        token side holds ≥ ``min_leg_usd`` (rewards realizable+sellable there).
        Deliberately does NOT require the Aerodrome UI allowlist — out-of-UI
        pools are votable via contract and are often under-voted (higher yield).
        Sequential reads — caller should cap input size.
        """
        keep = set()
        for p in pool_addrs:
            try:
                _t0, _t1, leg0, leg1 = self._pool_legs(p)
            except Exception as e:  # noqa: BLE001
                logger.debug("legs failed for %s: %s", str(p)[:12], e)
                continue
            if max(leg0, leg1) < min_leg_usd:
                continue
            if not self.gauge_alive(p):
                continue
            keep.add(p.lower())
        return keep

    # ─── veNFT State ───────────────────────────────────────────────────────

    def fetch_venft_state(self, wallet: str) -> list[VeNFTState]:
        """Fetch all veNFTs for a wallet via VeSugar.byAccount().

        Returns detailed state including locked amount, voting power, current votes.
        """
        wallet_cs = Web3.to_checksum_address(wallet)
        logger.info("Fetching veNFT state for %s...", wallet_cs)

        raw = self.ve_sugar.functions.byAccount(wallet_cs).call()
        logger.info("Found %d veNFTs", len(raw))

        results = []
        for nft in raw:
            token_id = nft[0]
            account = nft[1]
            decimals = nft[2]
            amount = nft[3]
            voting_amount = nft[4]
            rebase_amount = nft[6]
            expires_at = nft[7]
            voted_at = nft[8]
            raw_votes = nft[9]
            permanent = nft[11]
            delegate_id = nft[12]
            managed_id = nft[13]

            # Parse votes
            total_weight = sum(v[1] for v in raw_votes) if raw_votes else 0
            votes = []
            for v in raw_votes:
                pool_addr = v[0]
                weight = v[1]
                weight_pct = (weight / total_weight * 100) if total_weight > 0 else 0
                votes.append(
                    {
                        "pool": pool_addr,
                        "weight": weight,
                        "weight_pct": round(weight_pct, 2),
                    }
                )

            results.append(
                VeNFTState(
                    token_id=token_id,
                    account=account,
                    locked_amount=amount / (10**decimals),
                    voting_power=voting_amount / (10**decimals),
                    rebase_claimable=rebase_amount / (10**decimals),
                    lock_end=expires_at,
                    is_permanent=permanent,
                    voted_at=voted_at,
                    votes=votes,
                    delegate_id=delegate_id,
                    managed_id=managed_id,
                )
            )

        return results

    # ─── Claimable Rewards ─────────────────────────────────────────────────

    def fetch_claimable(self, token_id: int) -> ClaimableRewards:
        """Check claimable rebases for a veNFT.

        Note: fee/bribe claimable checking requires knowing which pools were voted on,
        which is included in the veNFT state from VeSugar. Use fetch_venft_state() first.
        """
        rebase_raw = self.rewards_distributor.functions.claimable(token_id).call()
        rebase_aero = rebase_raw / 1e18

        return ClaimableRewards(
            token_id=token_id,
            rebase_aero=rebase_aero,
            rebase_aero_raw=rebase_raw,
        )

    # ─── Historical Epoch Data ─────────────────────────────────────────────

    def fetch_pool_history(self, pool: str, epochs: int = 8) -> list[PoolEpochReward]:
        """Fetch historical epoch rewards for a specific pool via epochsByAddress.

        Returns list of PoolEpochReward for the last N epochs, oldest first.
        """
        pool_cs = Web3.to_checksum_address(pool)
        logger.info("Fetching %d epochs of history for %s...", epochs, pool_cs[:10])

        raw = self.rewards_sugar.functions.epochsByAddress(epochs, 0, pool_cs).call()

        # Resolve pool display name
        pool_name = resolve_pool_names(self.w3, [pool_cs]).get(
            pool_cs, pool_cs[:10] + "..."
        )

        results = []
        for entry in raw:
            ts, lp, votes, emissions = entry[0], entry[1], entry[2], entry[3]
            raw_bribes, raw_fees = entry[4], entry[5]

            if votes == 0:
                continue

            # Warm token cache for all reward tokens
            token_addrs = set()
            for b in raw_bribes:
                token_addrs.add(b[0])
            for f in raw_fees:
                token_addrs.add(f[0])
            if token_addrs:
                warm_token_cache(
                    self.w3,
                    [
                        Web3.to_checksum_address(a)
                        for a in token_addrs
                        if a != ZERO_ADDR
                    ],
                )

            bribes = []
            bribes_usd = 0.0
            for b in raw_bribes:
                if b[1] == 0:
                    continue
                reward = self._resolve_token_reward(b[0], b[1])
                price = self.get_token_price(b[0])
                bribes_usd += reward.amount * price
                bribes.append(reward)

            fees = []
            fees_usd = 0.0
            for f in raw_fees:
                if f[1] == 0:
                    continue
                reward = self._resolve_token_reward(f[0], f[1])
                price = self.get_token_price(f[0])
                fees_usd += reward.amount * price
                fees.append(reward)

            results.append(
                PoolEpochReward(
                    pool=lp,
                    pool_symbol=pool_name,
                    epoch_ts=ts,
                    votes=votes,
                    emissions_raw=emissions,
                    bribes=bribes,
                    fees=fees,
                    bribes_usd=bribes_usd,
                    fees_usd=fees_usd,
                    total_reward_usd=fees_usd + bribes_usd,
                )
            )

        # Sort oldest first
        results.sort(key=lambda x: x.epoch_ts)
        return results

    def fetch_multi_pool_history(
        self, pools: list[str], epochs: int = 8, delay: float = 1.0
    ) -> dict[str, list[PoolEpochReward]]:
        """Fetch historical data for multiple pools. Returns {pool: [epochs]}."""
        history = {}
        for i, pool in enumerate(pools):
            try:
                h = self.fetch_pool_history(pool, epochs)
                if h:
                    history[pool] = h
            except Exception as e:
                logger.warning("Failed to fetch history for %s: %s", pool[:10], e)
                continue
            if i < len(pools) - 1:
                time.sleep(delay)  # Rate limit protection
        return history

    # ─── Epoch Info ────────────────────────────────────────────────────────

    def fetch_epoch_info(self) -> EpochInfo:
        """Get current epoch timing information.

        Epochs flip every Thursday 00:00 UTC. Voting window: hours 1-167.
        """
        now = int(time.time())

        # Epoch start = most recent Thursday 00:00 UTC
        # Aerodrome epochs are week-aligned to Unix epoch (which started on Thursday)
        epoch_ts = (now // EPOCH_DURATION) * EPOCH_DURATION
        epoch_end_ts = epoch_ts + EPOCH_DURATION

        seconds_in = now - epoch_ts
        hours_in = seconds_in / 3600
        seconds_until_flip = epoch_end_ts - now

        # Voting open: hours 1-167 (not first or last hour)
        voting_open = 1 <= hours_in <= 167

        # Approximate epoch number (from Aerodrome launch ~Aug 28 2023)
        # Launch epoch 0 started around ts 1693180800
        aerodrome_genesis = 1693180800
        epoch_number = (epoch_ts - aerodrome_genesis) // EPOCH_DURATION

        dt_start = datetime.fromtimestamp(epoch_ts, tz=timezone.utc)
        dt_end = datetime.fromtimestamp(epoch_end_ts, tz=timezone.utc)

        return EpochInfo(
            epoch_ts=epoch_ts,
            epoch_start=dt_start.isoformat(),
            epoch_end=dt_end.isoformat(),
            seconds_until_flip=seconds_until_flip,
            voting_open=voting_open,
            current_hour_in_epoch=int(hours_in),
            epoch_number_approx=epoch_number,
        )

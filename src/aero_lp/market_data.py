"""Market data helpers with live-feed fallbacks for analytics modules."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import logging
import math
from typing import Iterable, Mapping, Optional

import numpy as np
import requests

logger = logging.getLogger(__name__)

DEFAULT_SPOT_FALLBACKS_USD: dict[str, float] = {
    "ETH": 3500.0,
    "BTC": 65000.0,
    "AERO": 1.2,
    "USDC": 1.0,
    "USDT": 1.0,
    "DAI": 1.0,
    "FRAX": 1.0,
    "DOLA": 1.0,
}

DEFAULT_IV_30D: dict[str, float] = {
    "ETH": 0.85,
    "BTC": 0.65,
}

_STABLE_SYMBOLS = {
    "USDC",
    "USDT",
    "DAI",
    "USDBC",
    "USDE",
    "TUSD",
    "BUSD",
    "LUSD",
    "FRAX",
    "DOLA",
}

_SYMBOL_ALIASES = {
    "WETH": "ETH",
    "STETH": "ETH",
    "WBTC": "BTC",
    "CBBTC": "BTC",
    "XBT": "BTC",
}

# Include both major CEX symbols and Base-native symbols.
_COINGECKO_IDS = {
    "ETH": "ethereum",
    "BTC": "bitcoin",
    "AERO": "aerodrome-finance",
    "USDC": "usd-coin",
    "USDT": "tether",
    "DAI": "dai",
    "FRAX": "frax",
    "DOLA": "dola-usd",
}

_ADDRESS_ALIASES = {
    "0x4200000000000000000000000000000000000006": "ETH",  # Base WETH
    "0xc02aaa39b223fe8c0a0e5c4f27ead9083c756cc2": "ETH",  # Mainnet WETH
    "0xcbb7c0000ab88b473b1f5afd9ef808440eed33bf": "BTC",  # Base cbBTC
    "0x2260fac5e5542a773aa44fbcfedf7c193bc2c599": "BTC",  # Mainnet WBTC
    "0x833589fcd6edb6e08f4c7c32d4f71b54bda02913": "USDC",  # Base USDC
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48": "USDC",  # Mainnet USDC
    "0xdac17f958d2ee523a2206206994597c13d831ec7": "USDT",  # Mainnet USDT
    "0x4200000000000000000000000000000000000007": "USDT",  # Base bridged USDT
    "0x50c5725949a6f0c72e6c4a641f24049a917db0cb": "DAI",   # Base DAI
    "0x940181a94a35a4569e4529a3cdfb74e38fd98631": "AERO",  # Base AERO
}

_BYBIT_SYMBOLS = {
    "ETH": "ETHUSDT",
    "BTC": "BTCUSDT",
}


@dataclass(frozen=True)
class SpotPriceSnapshot:
    prices_usd: dict[str, float]
    sources: dict[str, str]
    as_of: datetime


@dataclass(frozen=True)
class ETHBTCIVSnapshot:
    eth_iv_30d: float
    btc_iv_30d: float
    source_eth: str
    source_btc: str


def normalize_symbol(symbol: str | None) -> str:
    if not symbol:
        return ""
    raw = symbol.strip().upper()
    return _SYMBOL_ALIASES.get(raw, raw)


def canonical_symbol(symbol: str | None = None, token_address: str | None = None) -> str:
    if symbol:
        normalized = normalize_symbol(symbol)
        if normalized:
            return normalized
    if token_address:
        return _ADDRESS_ALIASES.get(token_address.lower(), "")
    return ""


def fetch_spot_prices_usd(
    symbols: Iterable[str],
    *,
    fallback_prices: Optional[Mapping[str, float]] = None,
    timeout: float = 4.0,
    session: Optional[requests.Session] = None,
) -> SpotPriceSnapshot:
    """Fetch spot prices in USD with Bybit -> CoinGecko -> fallback hierarchy."""
    requested = sorted({normalize_symbol(s) for s in symbols if normalize_symbol(s)})
    prices: dict[str, float] = {}
    sources: dict[str, str] = {}

    for symbol in requested:
        if symbol in _STABLE_SYMBOLS:
            prices[symbol] = 1.0
            sources[symbol] = "stable_peg"

    http = session or requests

    bybit_symbols = [s for s in requested if s in _BYBIT_SYMBOLS and s not in prices]
    for symbol, price in _fetch_bybit_prices(bybit_symbols, http=http, timeout=timeout).items():
        prices[symbol] = price
        sources[symbol] = "bybit"

    coingecko_symbols = [s for s in requested if s in _COINGECKO_IDS and s not in prices]
    for symbol, price in _fetch_coingecko_prices(coingecko_symbols, http=http, timeout=timeout).items():
        prices[symbol] = price
        sources[symbol] = "coingecko"

    normalized_fallbacks = {
        normalize_symbol(symbol): value
        for symbol, value in (fallback_prices or {}).items()
        if value and value > 0
    }

    for symbol in requested:
        if symbol in prices:
            continue
        if symbol in normalized_fallbacks:
            prices[symbol] = float(normalized_fallbacks[symbol])
            sources[symbol] = "caller_fallback"
        elif symbol in DEFAULT_SPOT_FALLBACKS_USD:
            prices[symbol] = DEFAULT_SPOT_FALLBACKS_USD[symbol]
            sources[symbol] = "static_fallback"

    return SpotPriceSnapshot(
        prices_usd=prices,
        sources=sources,
        as_of=datetime.now(timezone.utc),
    )


def fetch_eth_btc_implied_vols(
    *,
    timeout: float = 4.0,
    session: Optional[requests.Session] = None,
) -> ETHBTCIVSnapshot:
    """Get ETH/BTC 30d implied vols with Deribit + realized-vol fallback."""
    http = session or requests

    eth_iv = _fetch_deribit_iv("ETH", http=http, timeout=timeout)
    btc_iv = _fetch_deribit_iv("BTC", http=http, timeout=timeout)

    eth_source = "deribit"
    btc_source = "deribit"

    if eth_iv is None:
        eth_iv = _fetch_realized_vol("ethereum", http=http, timeout=timeout)
        eth_source = "realized_vol"

    if btc_iv is None:
        btc_iv = _fetch_realized_vol("bitcoin", http=http, timeout=timeout)
        btc_source = "realized_vol"

    if eth_iv is None:
        eth_iv = DEFAULT_IV_30D["ETH"]
        eth_source = "static_fallback"

    if btc_iv is None:
        btc_iv = DEFAULT_IV_30D["BTC"]
        btc_source = "static_fallback"

    return ETHBTCIVSnapshot(
        eth_iv_30d=float(eth_iv),
        btc_iv_30d=float(btc_iv),
        source_eth=eth_source,
        source_btc=btc_source,
    )


def _fetch_bybit_prices(
    symbols: list[str],
    *,
    http: requests.Session | requests,
    timeout: float,
) -> dict[str, float]:
    prices: dict[str, float] = {}
    for symbol in symbols:
        market_symbol = _BYBIT_SYMBOLS[symbol]
        try:
            response = http.get(
                "https://api.bybit.com/v5/market/tickers",
                params={"category": "linear", "symbol": market_symbol},
                timeout=timeout,
            )
            response.raise_for_status()
            payload = response.json()
            rows = payload.get("result", {}).get("list", [])
            if not rows:
                continue
            last_price = float(rows[0].get("lastPrice") or 0.0)
            if last_price > 0:
                prices[symbol] = last_price
        except Exception as exc:  # noqa: BLE001 - best-effort market data fetch
            logger.debug("Bybit price fetch failed for %s: %s", symbol, exc)
    return prices


def _fetch_coingecko_prices(
    symbols: list[str],
    *,
    http: requests.Session | requests,
    timeout: float,
) -> dict[str, float]:
    ids = sorted({_COINGECKO_IDS[s] for s in symbols if s in _COINGECKO_IDS})
    if not ids:
        return {}

    try:
        response = http.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": ",".join(ids), "vs_currencies": "usd"},
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - best-effort market data fetch
        logger.debug("CoinGecko spot fetch failed for %s: %s", ids, exc)
        return {}

    prices: dict[str, float] = {}
    for symbol in symbols:
        cg_id = _COINGECKO_IDS.get(symbol)
        if not cg_id:
            continue
        price = float(payload.get(cg_id, {}).get("usd") or 0.0)
        if price > 0:
            prices[symbol] = price
    return prices


def _fetch_deribit_iv(
    currency: str,
    *,
    http: requests.Session | requests,
    timeout: float,
    target_days: int = 30,
) -> Optional[float]:
    try:
        response = http.get(
            "https://www.deribit.com/api/v2/public/get_book_summary_by_currency",
            params={"currency": currency.upper(), "kind": "option"},
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json().get("result", [])
    except Exception as exc:  # noqa: BLE001 - best-effort market data fetch
        logger.debug("Deribit IV fetch failed for %s: %s", currency, exc)
        return None

    today = datetime.now(timezone.utc).date()
    samples: list[tuple[int, float, float]] = []

    for row in payload:
        mark_iv = row.get("mark_iv")
        if mark_iv is None:
            continue
        instrument_name = row.get("instrument_name", "")
        expiry = _parse_deribit_expiry(instrument_name)
        if not expiry:
            continue
        days_to_expiry = (expiry - today).days
        if days_to_expiry < 3 or days_to_expiry > 120:
            continue

        iv = float(mark_iv) / 100.0
        if iv <= 0 or iv > 5:
            continue

        open_interest = float(row.get("open_interest") or 0.0)
        weight = open_interest if open_interest > 0 else 1.0
        score = abs(days_to_expiry - target_days)
        samples.append((score, weight, iv))

    if not samples:
        return None

    best_score = min(score for score, _, _ in samples)
    band = [sample for sample in samples if sample[0] <= best_score + 7]
    denom = sum(weight for _, weight, _ in band)
    if denom <= 0:
        return None

    weighted_iv = sum(iv * weight for _, weight, iv in band) / denom
    if not math.isfinite(weighted_iv):
        return None

    return float(min(max(weighted_iv, 0.10), 3.00))


def _parse_deribit_expiry(instrument_name: str):
    parts = instrument_name.split("-")
    if len(parts) < 4:
        return None
    try:
        return datetime.strptime(parts[1], "%d%b%y").date()
    except ValueError:
        return None


def _fetch_realized_vol(
    coingecko_id: str,
    *,
    http: requests.Session | requests,
    timeout: float,
    lookback_days: int = 45,
) -> Optional[float]:
    try:
        response = http.get(
            f"https://api.coingecko.com/api/v3/coins/{coingecko_id}/market_chart",
            params={"vs_currency": "usd", "days": str(lookback_days), "interval": "daily"},
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:  # noqa: BLE001 - best-effort market data fetch
        logger.debug("Realized vol fetch failed for %s: %s", coingecko_id, exc)
        return None

    prices = [float(item[1]) for item in payload.get("prices", []) if item and item[1]]
    if len(prices) < 10:
        return None

    arr = np.asarray(prices, dtype=float)
    log_returns = np.diff(np.log(arr))
    if log_returns.size < 5:
        return None

    vol = float(np.std(log_returns, ddof=1) * math.sqrt(365))
    if not math.isfinite(vol) or vol <= 0:
        return None

    return float(min(max(vol, 0.10), 3.00))

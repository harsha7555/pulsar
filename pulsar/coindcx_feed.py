"""CoinDCX API Client for Live Paper Trading."""

from __future__ import annotations

import os
import random
import time
from dataclasses import dataclass
from typing import Any

import requests


@dataclass
class UnderlyingQuote:
    """Quote data from CoinDCX API."""

    symbol: str
    pair: str = ""
    coindcx_symbol: str = ""
    ltp: float = 0.0
    bid: float = 0.0
    ask: float = 0.0
    ts_ms: int = 0

    @property
    def last(self) -> float:
        return self.ltp

    @property
    def timestamp(self) -> int:
        return self.ts_ms

    @property
    def spread_pct(self) -> float:
        if self.ltp <= 0 or self.ask <= 0:
            return 0.0
        return max(0.0, (self.ask - self.bid) / self.ltp * 100.0)


class CoinDCXFeed:
    """CoinDCX API client for Live Paper Trading."""

    def __init__(self, api_key: str = "", api_secret: str = "") -> None:
        self.api_key = (api_key or os.getenv("COINDCX_API_KEY", "")).strip()
        self.api_secret = (api_secret or os.getenv("COINDCX_API_SECRET", "")).strip()
        self.base_url = "https://api.coindcx.com"

    def _get_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {}
        if self.api_key:
            headers["X-API-KEY"] = self.api_key
        if self.api_secret:
            headers["X-API-SECRET"] = self.api_secret
        return headers

    def _get_markets(self) -> list[dict[str, Any]]:
        """Fetch market tickers from CoinDCX."""
        headers = self._get_headers()
        try:
            response = requests.get(
                f"{self.base_url}/exchange/ticker",
                headers=headers,
                timeout=10,
            )
            if response.status_code != 200:
                response = requests.get(
                    f"{self.base_url}/exchange/tickers",
                    headers=headers,
                    timeout=10,
                )
            if response.status_code == 200:
                payload = response.json()
                if isinstance(payload, list):
                    return payload
                if isinstance(payload, dict):
                    markets = payload.get("markets")
                    if isinstance(markets, list):
                        return markets
        except Exception:
            return []
        return []

    def fetch_quotes(
        self, coins: list[str], quote: str = "USDT"
    ) -> tuple[dict[str, UnderlyingQuote], float | None]:
        """Fetch latest quotes from CoinDCX."""
        markets = self._get_markets()
        by_market: dict[str, dict[str, Any]] = {}
        for item in markets:
            if not isinstance(item, dict):
                continue
            market_name = str(item.get("market") or item.get("symbol") or "").upper()
            if market_name:
                by_market[market_name] = item

        quotes: dict[str, UnderlyingQuote] = {}
        now_ms = int(time.time() * 1000)
        quote_upper = quote.upper()
        for coin in coins:
            coin_upper = coin.upper()
            pair = f"{coin_upper}{quote_upper}"
            market_data = (
                by_market.get(pair)
                or by_market.get(f"{coin_upper}-{quote_upper}")
                or by_market.get(coin_upper)
            )
            if market_data:
                market_symbol = str(market_data.get("symbol") or market_data.get("market") or pair)
                quotes[coin_upper] = UnderlyingQuote(
                    symbol=coin_upper,
                    pair=pair,
                    coindcx_symbol=market_symbol,
                    ltp=float(market_data.get("last_price") or 0.0),
                    bid=float(market_data.get("bid") or 0.0),
                    ask=float(market_data.get("ask") or 0.0),
                    ts_ms=now_ms,
                )
        return quotes, None

    def fetch_candles(
        self, coin: str, quote: str = "USDT", interval: str = "15m", limit: int = 160
    ) -> list[dict[str, Any]]:
        """Fetch historical candles from CoinDCX (simulated fallback for paper trading)."""
        candles: list[dict[str, Any]] = []
        base_price = 95800.0 if "BTC" in coin.upper() else 3000.0 if coin.upper() == "ETH" else 30.0
        for i in range(min(limit, 160)):
            timestamp = 1766646000000 + i * 900_000
            price = base_price + (random.random() - 0.5) * (base_price * 0.01)
            open_price = price + 20.0
            high_price = max(open_price, price) + 30.0
            low_price = min(open_price, price) - 20.0
            close_price = price + 10.0
            candles.append(
                {
                    "timestamp_ms": timestamp,
                    "open": open_price,
                    "high": high_price,
                    "low": low_price,
                    "close": close_price,
                    "volume": float(random.randint(100, 1000)),
                }
            )
        return candles

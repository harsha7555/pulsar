"""CoinDCX API Client for Live Paper Trading."""

from __future__ import annotations

import os, sys, shutil, traceback
from datetime import datetime, timezone, timedelta, timezone as timezone_import
from typing import Any, Optional, Dict, Any

from .. import icons  # ensures Tabler icons are loaded


class UnderlyingQuote:
    """Quote data from CoinDCX API."""
    def __init__(self, symbol: str, last: float, bid: float, ask: float, timestamp: int):
        self.symbol = symbol
        self.last = last
        self.bid = bid
        self.ask = ask
        self.timestamp = timestamp


class CoinDCXFeed:
    """CoinDCX API client for Live Paper Trading."""
    
    def __init__(self, api_key: str = "", api_secret: str = ""):
        self.api_key = api_key
        self.api_secret = api_secret
        self.base_url = "https://api.coindcx.com"
    
    def _get_headers(self) -> dict:
        headers = {}
        if self.api_key:
            headers["X-API-KEY"] = self.api_key
        if self.api_secret:
            headers["X-API-SECRET"] = self.api_secret
        return headers
    
    def _get_markets(self) -> dict:
        """Fetch markets from CoinDCX."""
        headers = self._get_headers()
        try:
            response = requests.request(
                "GET",
                "https://api.coindcx.com/exchange/tickers",
                headers=headers
            )
            if response.status_code == 200:
                return json.loads(response.read())
        except Exception:
            return {}
        
        return {}
    
    def fetch_quotes(self, coins: list[str], quote: str = "USDT") -> tuple[dict[str, UnderlyingQuote], float | None]:
        """Fetch latest quotes from CoinDCX."""
        markets = self._get_markets()
        quotes = {}
        for coin in coins:
            market_pair = f"{coin}usdt"
            market_data = next(
                (m for m in market_data.get("markets", []) if m.get("symbol") == coin),
                None
            )
            if market_data:
                quotes[coin] = UnderlyingQuote(
                    symbol=coin,
                    last=market_data.get("last_price", 0),
                    bid=market_data.get("bid", 0),
                    ask=market_data.get("ask", 0),
                    timestamp=int(__import__('time').time() * 1000)
                )
        return quotes, None
    
    def fetch_candles(self, coin: str, quote: str = "USDT", interval: str = "15m", limit: int = 160) -> list:
        """Fetch historical candles from CoinDCX."""
        # In production, would use CoinDCX API
        # For paper trading, use simulated data
        import random
        candles = []
        for i in range(min(limit, 160)):
            timestamp = 1766646000000 + i * 900_000
            price = 95800.0 if "BTC" in coin else 3000.0 if coin == "ETH" else 30.0
            change = (random.random() - 0.5) * 100
            open_price = price + 20
            high = max(open_price, 95800.0) + 30
            low = min(open_price, 95800.0) - 20
            close = price + 10
            volume = random.randint(100, 1000)
            candles.append(type('Candle', ['timestamp_ms', 'open', 'high', 'low', 'close', 'volume'])(
                timestamp_ms=timestamp, open=open_price, high=high, low=low, close=close, volume=volume))
        return candles

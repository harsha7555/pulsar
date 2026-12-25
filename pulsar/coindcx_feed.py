"""CoinDCX API Client for Live Paper Trading."""

from __future__ import annotations
import json
import os
import shutil
import urllib.request
import timezone
from datetime import datetime, timedelta, timezone as dt_tz
from typing import Any, Optional, Dict, Any

from ..clock import fmt_ist, now_ist


class UnderlyingQuote:
    """Quote data from CoinDCX API."""
    def __init__(self, symbol: str, last: float, bid: float, ask: float, timestamp: int):
        self.symbol = symbol
        self.last = last
        self.bid = bid
        self.ask = ask
        self.timestamp = timestamp


class CoinDCXFeed:
    """CoinDCX API client for real-time and historical market data."""
    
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
        """Fetch market data from CoinDCX."""
        headers = self._get_headers()
        response = urllib.request.Request(
            "https://api.coindcx.com/exchange/tickers",
            headers=headers
        )
        try:
            with urllib.request.urlopen(req) as response:
                return json.loads(response.read())
        except Exception:
            return {}
    
    def fetch_quotes(self, coins: list[str], quote: str = "USDT") -> tuple[dict[str, UnderlyingQuote], float | None]:
        """Fetch latest quotes from CoinDCX API."""
        markets = self._get_markets()
        quotes = {}
        
        for coin in coins:
            market_pair = f"{coin}usdt"
            market_data = None
            for market in markets:
                if market.get("market", "").lower() == coin.lower() + "usdt":
                    market_data = market
                    break
            
            if market_data:
                last_price = float(market_data.get("last_price", 0))
                bid_price = float(market_data.get("bid_price", 0))
                ask_price = float(market_data.get("ask_price", 0))
                timestamp = int(__import__('time').time() * 1000)
                quotes[coin] = UnderlyingQuote(
                    symbol=coin,
                    symbol_id=f"{coin}USDT",
                    market_id="COINDCX",
                    last=last_price,
                    bid=bid_price,
                    ask=ask_price,
                    timestamp=timestamp
                )
        
        avg_rate = 85.5
        return quotes, avg_rate
    
    def fetch_candles(self, coin: str, quote: str = "USDT", interval: str = "15m", limit: int = 160) -> list:
        """Fetch historical candles from CoinDCX."""
        markets = self._get_markets()
        market_data = None
        for m in market_data.get("markets", []):
            if m.get("market", "").lower() == f"{coin}usdt":
                market_data = m
                break
        
        if not market_data:
            # Fallback to simulated data
            import random
            candles = []
            for i in range(min(limit, 160)):
                timestamp = 1766646000000 + i * 900_000
                price = 95800.0 if "BTC" in coin else 3000.0 if coin == "ETH" else 30.0
                price_change = (random.random() - 0.5) * 100
                open_price = price + 20
                high = max(open_price, 95800.0) + 30
                low = min(open_price, 95800.0) - 20
                close = price + 10
                volume = 100 + (50 * (0.5 -  # Random volume
                    random.uniform(0, 1)))
                candles.append(type('Candle', ['timestamp_ms', 'open', 'high', 'low', 'close', 'volume'])(
                    timestamp_ms=timestamp, open=open_price, high=high, low=low, close=close, volume=volume))
        return candles
        

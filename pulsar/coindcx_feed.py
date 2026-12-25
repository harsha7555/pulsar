"""CoinDCX public market feed client for BTC, ETH, SOL underlying candles & quotes."""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

from .indicators import Candle

API_BASE = "https://api.coindcx.com"
PUBLIC_BASE = "https://public.coindcx.com"


@dataclass(frozen=True)
class UnderlyingQuote:
    coin: str       # e.g. BTC
    symbol: str     # e.g. BTCUSDT
    pair: str       # e.g. B-BTC_USDT
    bid: float
    ask: float
    ltp: float
    timestamp_ms: int

    @property
    def spread_pct(self) -> float:
        if self.bid <= 0:
            return 0.0
        return ((self.ask - self.bid) / self.bid) * 100.0


class CoinDCXFeed:
    """Fetches live underlying Spot/Futures prices and candles from CoinDCX public endpoints."""

    def __init__(self, timeout_sec: float = 10.0) -> None:
        self.timeout_sec = timeout_sec

    def _get_json(self, url: str) -> Any:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "pulsar-bot/1.0", "Accept": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout_sec) as resp:
            return json.loads(resp.read().decode("utf-8"))

    @staticmethod
    def symbol_for(coin: str, quote: str = "USDT") -> tuple[str, str]:
        c = coin.upper()
        q = quote.upper()
        return f"{c}{q}", f"B-{c}_{q}"

    def fetch_quotes(self, coins: list[str], quote: str = "USDT") -> tuple[dict[str, UnderlyingQuote], float | None]:
        """Return (quotes_by_coin, usdt_inr_rate_if_found) from /exchange/ticker."""
        raw = self._get_json(f"{API_BASE}/exchange/ticker")
        target_syms = {self.symbol_for(c, quote)[0]: c.upper() for c in coins}
        now_ms = int(time.time() * 1000)
        quotes: dict[str, UnderlyingQuote] = {}
        usdt_inr: float | None = None

        for row in raw:
            mkt = str(row.get("market") or "").upper()
            if mkt == "USDTINR":
                try:
                    usdt_inr = float(row.get("last_price") or 0.0) or None
                except (TypeError, ValueError):
                    pass
                continue
            if mkt not in target_syms:
                continue
            coin = target_syms[mkt]
            try:
                bid = float(row.get("bid") or 0.0)
                ask = float(row.get("ask") or 0.0)
                ltp = float(row.get("last_price") or 0.0)
            except (TypeError, ValueError):
                continue
            if ltp <= 0 and bid <= 0 and ask <= 0:
                continue
            bid = bid or ltp
            ask = ask or ltp
            ts = int(row.get("timestamp") or now_ms)
            if ts < 10_000_000_000:
                ts *= 1000
            _, pair = self.symbol_for(coin, quote)
            quotes[coin] = UnderlyingQuote(
                coin=coin,
                symbol=mkt,
                pair=pair,
                bid=bid,
                ask=ask,
                ltp=ltp or (bid + ask) / 2.0,
                timestamp_ms=ts,
            )
        return quotes, usdt_inr

    def fetch_candles(self, coin: str, quote: str = "USDT", interval: str = "15m", limit: int = 160) -> list[Candle]:
        _, pair = self.symbol_for(coin, quote)
        qs = urllib.parse.urlencode({"pair": pair, "interval": interval, "limit": limit})
        raw = self._get_json(f"{PUBLIC_BASE}/market_data/candles/?{qs}")
        candles = [
            Candle(
                timestamp_ms=int(c["time"]),
                open=float(c["open"]),
                high=float(c["high"]),
                low=float(c["low"]),
                close=float(c["close"]),
                volume=float(c.get("volume") or 0.0),
            )
            for c in raw
        ]
        candles.sort(key=lambda c: c.timestamp_ms)
        return candles

"""Bot 1: ScoutBot — Scans BTC, ETH, SOL on CoinDCX and ranks trade opportunities."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence

from ..coindcx_feed import UnderlyingQuote
from ..indicators import Candle, adx, atr, ema, sma


@dataclass(frozen=True)
class ScoutReport:
    """Market quality & opportunity score produced by ScoutBot for one coin."""

    coin: str
    quote: UnderlyingQuote
    candles: Sequence[Candle]
    adx_val: float
    atr_pct: float
    volume_ratio: float
    spread_pct: float
    trend_bias: str        # "BULL", "BEAR", "FLAT"
    score: float           # 0-100 composite rank
    tradeable: bool
    skip_reason: str = ""


class ScoutBot:
    """Filters choppy/illiquid coins and ranks BTC, ETH, SOL for Pulsar Core."""

    def __init__(self, min_adx: float = 15.0, max_spread_pct: float = 0.25) -> None:
        self.min_adx = min_adx
        self.max_spread_pct = max_spread_pct

    def scan_coin(
        self,
        coin: str,
        quote: UnderlyingQuote,
        candles: Sequence[Candle],
    ) -> ScoutReport:
        if len(candles) < 35:
            return ScoutReport(
                coin=coin,
                quote=quote,
                candles=candles,
                adx_val=0.0,
                atr_pct=0.0,
                volume_ratio=0.0,
                spread_pct=quote.spread_pct,
                trend_bias="FLAT",
                score=0.0,
                tradeable=False,
                skip_reason="Insufficient candle history",
            )

        closed = candles[:-1]
        closes = [c.close for c in closed]
        vols = [c.volume for c in closed]

        adx_vals = adx(closed, 14)
        atr_vals = atr(closed, 14)
        ema_fast = ema(closes, 9)
        ema_slow = ema(closes, 21)
        vol_sma = sma(vols, 20)

        last_c = closed[-1]
        cur_adx = adx_vals[-1] or 0.0
        cur_atr = atr_vals[-1] or 0.0
        atr_pct = (cur_atr / last_c.close * 100.0) if last_c.close > 0 else 0.0
        avg_vol = vol_sma[-1] or 1.0
        vol_ratio = (last_c.volume / avg_vol) if avg_vol > 0 else 1.0

        bias = "FLAT"
        if ema_fast[-1] is not None and ema_slow[-1] is not None:
            if ema_fast[-1] > ema_slow[-1]:
                bias = "BULL"
            elif ema_fast[-1] < ema_slow[-1]:
                bias = "BEAR"

        spread = quote.spread_pct
        tradeable = True
        skip_reason = ""
        if spread > self.max_spread_pct:
            tradeable = False
            skip_reason = f"Wide spread ({spread:.2f}% > {self.max_spread_pct:.2f}%)"
        elif cur_adx < self.min_adx and vol_ratio < 1.3:
            tradeable = False
            skip_reason = f"Low trend/choppy (ADX {cur_adx:.1f} < {self.min_adx})"

        # Score 0-100: trend strength + volume expansion + healthy volatility - spread penalty
        score = min(100.0, max(0.0, cur_adx * 1.4 + min(vol_ratio, 3.0) * 15.0 + min(atr_pct, 2.0) * 12.0 - spread * 25.0))
        return ScoutReport(
            coin=coin,
            quote=quote,
            candles=candles,
            adx_val=round(cur_adx, 2),
            atr_pct=round(atr_pct, 3),
            volume_ratio=round(vol_ratio, 2),
            spread_pct=round(spread, 3),
            trend_bias=bias,
            score=round(score, 1),
            tradeable=tradeable,
            skip_reason=skip_reason,
        )

    def rank(self, reports: Sequence[ScoutReport]) -> list[ScoutReport]:
        return sorted(reports, key=lambda r: (r.tradeable, r.score), reverse=True)

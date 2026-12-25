"""Bot 3: AlphaBots — Four independent strategy bots voting CE / PE / WAIT."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from ..clock import IST, ms_to_ist, parse_hhmm
from ..config import AlphaConfig
from ..indicators import (
    Candle,
    bollinger_bands,
    ema,
    rsi,
    session_vwap,
    sma,
    supertrend,
)

STRIKE_WALL_STEPS = {"BTC": 1000.0, "ETH": 50.0, "SOL": 5.0}


@dataclass(frozen=True)
class AlphaVote:
    """Single strategy bot vote submitted to Pulsar Master Decision Bot."""

    bot_name: str
    coin: str
    direction: str      # "CE", "PE", or "WAIT"
    confidence: int     # 0-100
    reason: str


class AlphaBotSuite:
    """Runs enabled specialist strategy bots on closed candles."""

    def __init__(self, cfg: AlphaConfig) -> None:
        self.cfg = cfg

    def evaluate_all(self, coin: str, candles: Sequence[Candle]) -> list[AlphaVote]:
        if len(candles) < 35:
            return []
        closed = candles[:-1]
        votes: list[AlphaVote] = []
        dispatch = {
            "momentum_ema_supertrend_vwap": self._momentum_bot,
            "us_overlap_breakout": self._us_overlap_bot,
            "liquidity_sweep_rsi": self._liquidity_sweep_bot,
            "oi_wall_breakout": self._oi_wall_bot,
        }
        for name in self.cfg.enabled:
            fn = dispatch.get(name)
            if fn:
                votes.append(fn(coin, closed))
        return votes

    def _momentum_bot(self, coin: str, closed: Sequence[Candle]) -> AlphaVote:
        closes = [c.close for c in closed]
        ef = ema(closes, 9)
        es = ema(closes, 21)
        vwap = session_vwap(closed)
        st_line, st_dir = supertrend(closed, 10, 3.0)

        i = len(closed) - 1
        p = i - 1
        if None in (ef[i], es[i], ef[p], es[p], vwap[i], st_line[i]):
            return AlphaVote("MomentumAlpha", coin, "WAIT", 0, "Warming up")

        assert ef[i] is not None and es[i] is not None and vwap[i] is not None
        assert ef[p] is not None and es[p] is not None
        price = closed[i].close

        bull_fresh = (ef[p] <= es[p] and ef[i] > es[i]) or (st_dir[p] == -1 and st_dir[i] == 1)
        bear_fresh = (ef[p] >= es[p] and ef[i] < es[i]) or (st_dir[p] == 1 and st_dir[i] == -1)

        if st_dir[i] == 1 and ef[i] > es[i] and price > vwap[i]:
            conf = 84 if bull_fresh else 70
            return AlphaVote("MomentumAlpha", coin, "CE", conf, "EMA9>EMA21 + Supertrend UP + Above VWAP")
        if st_dir[i] == -1 and ef[i] < es[i] and price < vwap[i]:
            conf = 84 if bear_fresh else 70
            return AlphaVote("MomentumAlpha", coin, "PE", conf, "EMA9<EMA21 + Supertrend DOWN + Below VWAP")
        return AlphaVote("MomentumAlpha", coin, "WAIT", 20, "No aligned momentum")

    def _us_overlap_bot(self, coin: str, closed: Sequence[Candle]) -> AlphaVote:
        last_dt = ms_to_ist(closed[-1].timestamp_ms)
        bh0, bm0 = parse_hhmm(self.cfg.us_box_start_ist)
        bh1, bm1 = parse_hhmm(self.cfg.us_box_end_ist)
        th1, tm1 = parse_hhmm(self.cfg.us_trade_end_ist)

        box_start = last_dt.replace(hour=bh0, minute=bm0, second=0, microsecond=0)
        box_end = last_dt.replace(hour=bh1, minute=bm1, second=0, microsecond=0)
        trade_end = last_dt.replace(hour=th1, minute=tm1, second=0, microsecond=0)

        if not (box_end <= last_dt <= trade_end):
            return AlphaVote("USOverlapAlpha", coin, "WAIT", 0, f"Outside {self.cfg.us_box_end_ist}-{self.cfg.us_trade_end_ist} IST")

        box_candles = [
            c for c in closed[:-1]
            if box_start <= ms_to_ist(c.timestamp_ms) < box_end
        ]
        if len(box_candles) < 3:
            return AlphaVote("USOverlapAlpha", coin, "WAIT", 0, "Consolidation box not formed")

        box_hi = max(c.high for c in box_candles)
        box_lo = min(c.low for c in box_candles)
        vols = [c.volume for c in closed]
        avg_vol = (sma(vols, 20)[-1]) or 1.0
        vol_ok = closed[-1].volume >= avg_vol * 1.35

        c = closed[-1]
        if c.close > box_hi and vol_ok:
            return AlphaVote("USOverlapAlpha", coin, "CE", 82, f"US Breakout above {box_hi:,.2f} w/ vol")
        if c.close < box_lo and vol_ok:
            return AlphaVote("USOverlapAlpha", coin, "PE", 82, f"US Breakdown below {box_lo:,.2f} w/ vol")
        return AlphaVote("USOverlapAlpha", coin, "WAIT", 25, "Inside IST consolidation box")

    def _liquidity_sweep_bot(self, coin: str, closed: Sequence[Candle]) -> AlphaVote:
        closes = [c.close for c in closed]
        rsi_vals = rsi(closes, 14)
        bb_low, _, bb_up = bollinger_bands(closes, 20, 2.0)

        i = len(closed) - 1
        if None in (rsi_vals[i], bb_low[i], bb_up[i]) or i < 21:
            return AlphaVote("LiquiditySweepAlpha", coin, "WAIT", 0, "Warming up")

        assert rsi_vals[i] is not None and bb_low[i] is not None and bb_up[i] is not None
        prior_win = closed[i - 20 : i]
        prior_hi = max(c.high for c in prior_win)
        prior_lo = min(c.low for c in prior_win)
        bar = closed[i]

        # Bullish stop-hunt sweep below prior low + closes back inside lower BB
        if bar.low < prior_lo and bar.close > prior_lo and bar.close >= bar.open and rsi_vals[i] <= 42.0:
            return AlphaVote("LiquiditySweepAlpha", coin, "CE", 78, f"Liquidity sweep low {prior_lo:,.2f} + RSI {rsi_vals[i]:.1f}")

        # Bearish stop-hunt sweep above prior high + closes back below prior high
        if bar.high > prior_hi and bar.close < prior_hi and bar.close <= bar.open and rsi_vals[i] >= 58.0:
            return AlphaVote("LiquiditySweepAlpha", coin, "PE", 78, f"Liquidity sweep high {prior_hi:,.2f} + RSI {rsi_vals[i]:.1f}")

        return AlphaVote("LiquiditySweepAlpha", coin, "WAIT", 15, "No sweep detected")

    def _oi_wall_bot(self, coin: str, closed: Sequence[Candle]) -> AlphaVote:
        """Detects breakouts through nearest round-strike Call/Put OI concentration walls."""
        step = STRIKE_WALL_STEPS.get(coin.upper(), 100.0)
        vols = [c.volume for c in closed]
        avg_vol = (sma(vols, 20)[-1]) or 1.0
        prev_c = closed[-2]
        last_c = closed[-1]
        vol_ratio = last_c.volume / avg_vol if avg_vol > 0 else 1.0

        # Nearest strike walls around previous close
        lower_wall = (prev_c.close // step) * step
        upper_wall = lower_wall + step

        if prev_c.close <= upper_wall < last_c.close and vol_ratio >= 1.25:
            return AlphaVote("OIWallAlpha", coin, "CE", 76, f"Cleared Call OI wall {upper_wall:,.0f} ({vol_ratio:.1f}x vol)")
        if prev_c.close >= lower_wall > last_c.close and vol_ratio >= 1.25:
            return AlphaVote("OIWallAlpha", coin, "PE", 76, f"Broke Put OI wall {lower_wall:,.0f} ({vol_ratio:.1f}x vol)")
        return AlphaVote("OIWallAlpha", coin, "WAIT", 20, f"Between strike walls {lower_wall:,.0f}-{upper_wall:,.0f}")

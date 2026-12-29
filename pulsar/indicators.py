"""Technical indicators and candle models for Pulsar."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence


@dataclass(frozen=True)
class Candle:
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


def sma(values: Sequence[float], period: int) -> list[float]:
    if not values or period <= 0:
        return []
    out: list[float] = []
    running = 0.0
    for i, raw in enumerate(values):
        val = float(raw)
        running += val
        if i >= period:
            running -= float(values[i - period])
            out.append(running / period)
        else:
            out.append(running / (i + 1))
    return out


def ema(values: Sequence[float], period: int) -> list[float]:
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1.0)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * k + out[-1] * (1.0 - k))
    return out


def rsi(closes: Sequence[float], period: int = 14) -> list[float]:
    if len(closes) < 2 or period <= 0:
        return [50.0 for _ in closes]
    gains = [0.0]
    losses = [0.0]
    for i in range(1, len(closes)):
        diff = float(closes[i]) - float(closes[i - 1])
        gains.append(max(diff, 0.0))
        losses.append(max(-diff, 0.0))

    avg_gain = (
        sum(gains[1 : period + 1]) / period
        if len(gains) > period
        else sum(gains[1:]) / max(1, len(gains) - 1)
    )
    avg_loss = (
        sum(losses[1 : period + 1]) / period
        if len(losses) > period
        else sum(losses[1:]) / max(1, len(losses) - 1)
    )

    out = [50.0] * len(closes)
    for i in range(period, len(closes)):
        if i > period:
            avg_gain = (avg_gain * (period - 1) + gains[i]) / period
            avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        if avg_loss == 0.0:
            out[i] = 100.0 if avg_gain > 0 else 50.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - (100.0 / (1.0 + rs))
    return out


def atr(candles: Sequence[Candle], period: int = 14) -> list[float]:
    if not candles or period <= 0:
        return []
    trs: list[float] = []
    prev_close: float | None = None
    for c in candles:
        high = float(c.high)
        low = float(c.low)
        if prev_close is None:
            tr = high - low
        else:
            tr = max(high - low, abs(high - prev_close), abs(low - prev_close))
        trs.append(tr)
        prev_close = float(c.close)
    return ema(trs, period)


def adx(candles: Sequence[Candle], period: int = 14) -> list[float]:
    """Return Average Directional Index (ADX) series matching len(candles)."""
    n = len(candles)
    if n == 0 or period <= 0:
        return []
    if n == 1:
        return [0.0]

    plus_dm: list[float] = [0.0]
    minus_dm: list[float] = [0.0]
    tr_list: list[float] = [float(candles[0].high) - float(candles[0].low)]

    for i in range(1, n):
        curr = candles[i]
        prev = candles[i - 1]
        up_move = float(curr.high) - float(prev.high)
        down_move = float(prev.low) - float(curr.low)

        pdm = up_move if (up_move > down_move and up_move > 0.0) else 0.0
        mdm = down_move if (down_move > up_move and down_move > 0.0) else 0.0
        tr = max(
            float(curr.high) - float(curr.low),
            abs(float(curr.high) - float(prev.close)),
            abs(float(curr.low) - float(prev.close)),
        )
        plus_dm.append(pdm)
        minus_dm.append(mdm)
        tr_list.append(tr)

    atr_vals = ema(tr_list, period)
    plus_di: list[float] = []
    minus_di: list[float] = []
    dx: list[float] = []

    smooth_pdm = ema(plus_dm, period)
    smooth_mdm = ema(minus_dm, period)

    for i in range(n):
        denom = atr_vals[i] if i < len(atr_vals) else 0.0
        if denom <= 0.0:
            pdi = 0.0
            mdi = 0.0
        else:
            pdi = 100.0 * (smooth_pdm[i] / denom)
            mdi = 100.0 * (smooth_mdm[i] / denom)
        plus_di.append(pdi)
        minus_di.append(mdi)
        di_sum = pdi + mdi
        dx.append(100.0 * abs(pdi - mdi) / di_sum if di_sum > 0.0 else 0.0)

    return ema(dx, period)


def vwap(candles: Sequence[Candle]) -> list[float]:
    out: list[float] = []
    cum_pv = 0.0
    cum_v = 0.0
    for c in candles:
        tp = (float(c.high) + float(c.low) + float(c.close)) / 3.0
        vol = float(getattr(c, "volume", 0.0) or 0.0)
        cum_pv += tp * vol
        cum_v += vol
        out.append(cum_pv / cum_v if cum_v > 0 else float(c.close))
    return out


def session_vwap(candles: Sequence[Candle]) -> list[float]:
    """Compute session VWAP series over the provided candles."""
    return vwap(candles)


def bollinger_bands(
    values: Sequence[float],
    period: int = 20,
    num_std: float = 2.0,
) -> tuple[list[float], list[float], list[float]]:
    """Return (upper, middle, lower) Bollinger Bands for a sequence of prices."""
    n = len(values)
    if n == 0 or period <= 0:
        return [], [], []

    upper: list[float] = []
    middle: list[float] = []
    lower: list[float] = []

    for i in range(n):
        start = max(0, i - period + 1)
        window = [float(v) for v in values[start : i + 1]]
        mid = sum(window) / len(window)
        variance = sum((x - mid) ** 2 for x in window) / len(window)
        std = math.sqrt(variance)
        middle.append(mid)
        upper.append(mid + num_std * std)
        lower.append(mid - num_std * std)

    return upper, middle, lower


def supertrend(
    candles: Sequence[Candle],
    period: int = 10,
    multiplier: float = 3.0,
) -> tuple[list[float], list[int]]:
    """Return (supertrend_line, direction) where direction is 1 (bullish) or -1 (bearish)."""
    n = len(candles)
    if n == 0:
        return [], []

    atr_vals = atr(candles, period=period)
    line: list[float] = []
    direction: list[int] = []
    final_upper = 0.0
    final_lower = 0.0
    prev_dir = 1

    for i, c in enumerate(candles):
        hl2 = (float(c.high) + float(c.low)) / 2.0
        a = atr_vals[i] if i < len(atr_vals) else 0.0
        basic_upper = hl2 + multiplier * a
        basic_lower = hl2 - multiplier * a

        if i == 0:
            final_upper = basic_upper
            final_lower = basic_lower
            curr_dir = 1 if float(c.close) >= hl2 else -1
        else:
            prev_close = float(candles[i - 1].close)
            final_upper = (
                basic_upper
                if (basic_upper < final_upper or prev_close > final_upper)
                else final_upper
            )
            final_lower = (
                basic_lower
                if (basic_lower > final_lower or prev_close < final_lower)
                else final_lower
            )
            if prev_dir == 1:
                curr_dir = -1 if float(c.close) < final_lower else 1
            else:
                curr_dir = 1 if float(c.close) > final_upper else -1

        line.append(final_lower if curr_dir == 1 else final_upper)
        direction.append(curr_dir)
        prev_dir = curr_dir

    return line, direction

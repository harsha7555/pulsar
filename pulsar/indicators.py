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

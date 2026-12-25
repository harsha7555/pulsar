"""OHLCV Candle model and technical indicators for ScoutBot and AlphaBots."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Sequence

from .clock import ms_to_ist


@dataclass(frozen=True)
class Candle:
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float = 0.0


def sma(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    acc = sum(values[:period])
    out[period - 1] = acc / period
    for i in range(period, len(values)):
        acc += values[i] - values[i - period]
        out[i] = acc / period
    return out


def ema(values: Sequence[float], period: int) -> list[float | None]:
    out: list[float | None] = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    seed = sum(values[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1)
    prev = seed
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1.0 - k)
        out[i] = prev
    return out


def atr(candles: Sequence[Candle], period: int = 14) -> list[float | None]:
    n = len(candles)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    trs = [candles[0].high - candles[0].low]
    for i in range(1, n):
        c = candles[i]
        pc = candles[i - 1].close
        trs.append(max(c.high - c.low, abs(c.high - pc), abs(c.low - pc)))
    first = sum(trs[:period]) / period
    out[period - 1] = first
    prev = first
    for i in range(period, n):
        prev = (prev * (period - 1) + trs[i]) / period
        out[i] = prev
    return out


def adx(candles: Sequence[Candle], period: int = 14) -> list[float | None]:
    """Wilder Average Directional Index (trend strength 0-100)."""
    n = len(candles)
    out: list[float | None] = [None] * n
    if n < period * 2 + 1:
        return out

    trs: list[float] = [0.0]
    plus_dm: list[float] = [0.0]
    minus_dm: list[float] = [0.0]
    for i in range(1, n):
        up = candles[i].high - candles[i - 1].high
        dn = candles[i - 1].low - candles[i].low
        plus_dm.append(up if up > dn and up > 0 else 0.0)
        minus_dm.append(dn if dn > up and dn > 0 else 0.0)
        pc = candles[i - 1].close
        trs.append(max(candles[i].high - candles[i].low, abs(candles[i].high - pc), abs(candles[i].low - pc)))

    tr_s = sum(trs[1 : period + 1])
    pdm_s = sum(plus_dm[1 : period + 1])
    mdm_s = sum(minus_dm[1 : period + 1])
    dx_vals: list[float] = []

    for i in range(period, n):
        if i > period:
            tr_s = tr_s - (tr_s / period) + trs[i]
            pdm_s = pdm_s - (pdm_s / period) + plus_dm[i]
            mdm_s = mdm_s - (mdm_s / period) + minus_dm[i]
        if tr_s <= 0:
            dx_vals.append(0.0)
            continue
        pdi = 100.0 * (pdm_s / tr_s)
        mdi = 100.0 * (mdm_s / tr_s)
        denom = pdi + mdi
        dx_vals.append(100.0 * abs(pdi - mdi) / denom if denom > 0 else 0.0)
        if len(dx_vals) == period:
            out[i] = sum(dx_vals) / period
        elif len(dx_vals) > period and out[i - 1] is not None:
            out[i] = (out[i - 1] * (period - 1) + dx_vals[-1]) / period
    return out


def rsi(values: Sequence[float], period: int = 14) -> list[float | None]:
    n = len(values)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, period + 1)]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, period + 1)]
    ag = sum(gains) / period
    al = sum(losses) / period
    out[period] = 100.0 if al == 0 else 100.0 - (100.0 / (1.0 + ag / al))
    for i in range(period + 1, n):
        d = values[i] - values[i - 1]
        ag = (ag * (period - 1) + max(d, 0.0)) / period
        al = (al * (period - 1) + max(-d, 0.0)) / period
        out[i] = 100.0 if al == 0 else 100.0 - (100.0 / (1.0 + ag / al))
    return out


def bollinger_bands(
    values: Sequence[float],
    period: int = 20,
    std_mult: float = 2.0,
) -> tuple[list[float | None], list[float | None], list[float | None]]:
    mid = sma(values, period)
    n = len(values)
    low: list[float | None] = [None] * n
    up: list[float | None] = [None] * n
    for i in range(period - 1, n):
        m = mid[i]
        if m is None:
            continue
        win = values[i - period + 1 : i + 1]
        sd = math.sqrt(sum((x - m) ** 2 for x in win) / period)
        low[i] = m - std_mult * sd
        up[i] = m + std_mult * sd
    return low, mid, up


def supertrend(
    candles: Sequence[Candle],
    period: int = 10,
    multiplier: float = 3.0,
) -> tuple[list[float | None], list[int]]:
    n = len(candles)
    line: list[float | None] = [None] * n
    direction: list[int] = [0] * n
    atr_vals = atr(candles, period)
    ub: list[float | None] = [None] * n
    lb: list[float | None] = [None] * n

    for i in range(n):
        a = atr_vals[i]
        if a is None:
            continue
        hl2 = (candles[i].high + candles[i].low) / 2.0
        bu = hl2 + multiplier * a
        bl = hl2 - multiplier * a
        if i == 0 or ub[i - 1] is None or lb[i - 1] is None:
            ub[i], lb[i] = bu, bl
            direction[i] = 1 if candles[i].close >= bu else -1
            line[i] = lb[i] if direction[i] == 1 else ub[i]
            continue

        pub, plb = ub[i - 1], lb[i - 1]
        pc = candles[i - 1].close
        assert pub is not None and plb is not None
        ub[i] = bu if (bu < pub or pc > pub) else pub
        lb[i] = bl if (bl > plb or pc < plb) else plb

        pdir = direction[i - 1]
        if pdir == -1 and candles[i].close > ub[i]:
            direction[i] = 1
        elif pdir == 1 and candles[i].close < lb[i]:
            direction[i] = -1
        else:
            direction[i] = pdir if pdir != 0 else 1
        line[i] = lb[i] if direction[i] == 1 else ub[i]
    return line, direction


def session_vwap(candles: Sequence[Candle]) -> list[float | None]:
    """IST-day anchored VWAP (resets at 00:00 IST)."""
    out: list[float | None] = [None] * len(candles)
    cur_day = None
    pv_sum = 0.0
    v_sum = 0.0
    for i, c in enumerate(candles):
        day = ms_to_ist(c.timestamp_ms).date()
        if day != cur_day:
            cur_day = day
            pv_sum = 0.0
            v_sum = 0.0
        tp = (c.high + c.low + c.close) / 3.0
        vol = max(c.volume, 1e-9)
        pv_sum += tp * vol
        v_sum += vol
        out[i] = pv_sum / v_sum
    return out


def donchian_channel(
    candles: Sequence[Candle],
    period: int = 20,
) -> tuple[list[float | None], list[float | None]]:
    n = len(candles)
    highs: list[float | None] = [None] * n
    lows: list[float | None] = [None] * n
    for i in range(period, n):
        win = candles[i - period : i]
        highs[i] = max(c.high for c in win)
        lows[i] = min(c.low for c in win)
    return highs, lows

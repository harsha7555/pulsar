"""Realistic TradingView / CoinDCX Options PNG notification card renderer."""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from .clock import ms_to_ist
from .indicators import Candle

BG_TOP = (10, 14, 23)
BG_BOTTOM = (15, 21, 34)
CARD_BG = (19, 26, 40)
CARD_INNER = (13, 18, 29)
TILE_BG = (25, 34, 52)
BORDER = (43, 56, 80)
GRID_LINE = (29, 39, 58)
TEXT_MAIN = (241, 245, 249)
TEXT_MUTED = (148, 163, 184)
TEXT_DIM = (100, 116, 139)

GREEN = (22, 199, 132)
GREEN_SOFT = (18, 72, 56)
RED = (234, 57, 67)
RED_SOFT = (78, 26, 36)
AMBER = (245, 158, 11)
BLUE = (56, 139, 253)
CYAN = (34, 211, 238)

ACCENTS = {
    "INFO": BLUE,
    "MORNING": AMBER,
    "BUY": GREEN,
    "PROFIT": GREEN,
    "SELL": AMBER,
    "LOSS": RED,
    "ALERT": AMBER,
    "LIMIT": RED,
    "END": CYAN,
}

COIN_COLORS = {
    "BTC": (247, 147, 26),
    "ETH": (98, 126, 234),
    "SOL": (20, 195, 142),
}


@dataclass
class TradeChartOverlay:
    entry_price: float | None = None
    exit_price: float | None = None
    sl_price: float | None = None
    tp_price: float | None = None
    entry_label: str = ""
    exit_label: str = ""


@dataclass
class CardData:
    badge: str
    title: str
    subtitle: str
    timestamp_ist: str
    rows: list[tuple[str, str]]
    accent: str = "INFO"
    coin: str = ""
    hero_value: str = ""
    hero_sub: str = ""
    footer: str = "Pulsar Multi-Bot Options Terminal  |  CoinDCX CE/PE  |  IST (UTC+05:30)"
    series: Sequence[float] = ()
    candles: Sequence[Any] = ()
    overlay: TradeChartOverlay | None = None


def _candle_field(candle: Any, name: str, default: float = 0.0) -> float:
    if isinstance(candle, dict):
        val = candle.get(name, default)
    else:
        val = getattr(candle, name, default)
    if val is None:
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _candle_ts_ms(candle: Any) -> int:
    if isinstance(candle, dict):
        for key in ("timestamp_ms", "ts_ms", "time", "t", "timestamp"):
            if key in candle and candle[key] is not None:
                return int(candle[key])
        return 0
    val = getattr(candle, "timestamp_ms", None)
    return 0 if val is None else int(val)


def render_card_png(card: CardData, out_path: str | Path) -> Path:
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _render_pillow(card, path)
    except ImportError:
        return _render_fallback(card, path)


def _find_fonts(image_font_mod):
    sans = [
        "/system/fonts/Roboto-Regular.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
    ]
    bold = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "/system/fonts/Roboto-Regular.ttf",
    ]
    mono = [
        "/system/fonts/DroidSansMono.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "/system/fonts/CutiveMono.ttf",
    ]

    def pick(paths: list[str], size: int):
        for p in paths:
            if Path(p).exists():
                return image_font_mod.truetype(p, size=size)
        return image_font_mod.load_default()

    return {
        "title": pick(bold, 31),
        "hero": pick(bold, 33),
        "sub": pick(sans, 18),
        "val": pick(bold, 20),
        "lbl": pick(sans, 14),
        "badge": pick(bold, 16),
        "mono": pick(mono, 14),
        "axis": pick(mono, 13),
    }


def _draw_dashed_hline(draw, x0: int, x1: int, y: int, color: tuple[int, int, int]) -> None:
    x = x0
    while x < x1:
        draw.line([(x, y), (min(x1, x + 9), y)], fill=color, width=2)
        x += 15


def _draw_candlestick_chart(
    draw,
    box: tuple[int, int, int, int],
    candles: Sequence[Any],
    overlay: TradeChartOverlay | None,
    fonts: dict,
) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(box, radius=12, fill=CARD_INNER, outline=BORDER, width=1)
    chart_candles = list(candles[-48:])
    if len(chart_candles) < 2:
        return

    pad_l, pad_r, pad_t, pad_b = 18, 144, 22, 34
    cx0, cy0, cx1, cy1 = x0 + pad_l, y0 + pad_t, x1 - pad_r, y1 - pad_b
    vol_h = int((cy1 - cy0) * 0.18)
    price_y1 = cy1 - vol_h - 10

    highs = [_candle_field(c, "high") for c in chart_candles]
    lows = [_candle_field(c, "low") for c in chart_candles]
    prices = highs + lows
    if overlay:
        for lv in (overlay.entry_price, overlay.exit_price, overlay.sl_price, overlay.tp_price):
            if lv is not None and lv > 0:
                prices.append(float(lv))
    p_min, p_max = min(prices), max(prices)
    pad_p = (p_max - p_min) * 0.08 or (p_max * 0.005) or 1.0
    p_min -= pad_p
    p_max += pad_p
    p_span = (p_max - p_min) or 1.0

    def py(val: float) -> int:
        return price_y1 - int(((val - p_min) / p_span) * max(1, price_y1 - cy0))

    for step in range(5):
        frac = step / 4.0
        gy = cy0 + int(frac * (price_y1 - cy0))
        pv = p_max - frac * p_span
        draw.line([(cx0, gy), (cx1, gy)], fill=GRID_LINE, width=1)
        draw.text((cx1 + 10, gy - 7), f"{pv:,.0f}" if pv >= 100 else f"{pv:,.2f}", fill=TEXT_DIM, font=fonts["axis"])

    n = len(chart_candles)
    step_w = (cx1 - cx0) / max(1, n)
    for idx in range(0, n, max(1, n // 5)):
        vx = int(cx0 + (idx + 0.5) * step_w)
        draw.line([(vx, cy0), (vx, cy1)], fill=GRID_LINE, width=1)
        ts_ms = _candle_ts_ms(chart_candles[idx])
        if ts_ms > 0:
            draw.text((vx - 18, cy1 + 8), ms_to_ist(ts_ms).strftime("%H:%M"), fill=TEXT_DIM, font=fonts["axis"])

    if overlay and overlay.entry_price and overlay.exit_price:
        ey, xy = py(float(overlay.entry_price)), py(float(overlay.exit_price))
        draw.rectangle(
            [cx0, min(ey, xy), cx1, max(ey, xy)],
            fill=GREEN_SOFT if overlay.exit_price >= overlay.entry_price else RED_SOFT,
        )

    vols = [_candle_field(c, "volume") for c in chart_candles]
    max_vol = max(vols, default=1.0) or 1.0
    bw = max(4, int(step_w * 0.62))
    for i, c in enumerate(chart_candles):
        mx = int(cx0 + (i + 0.5) * step_w)
        c_open = _candle_field(c, "open")
        c_high = _candle_field(c, "high")
        c_low = _candle_field(c, "low")
        c_close = _candle_field(c, "close")
        c_vol = vols[i]
        bull = c_close >= c_open
        col = GREEN if bull else RED
        vh = int((c_vol / max_vol) * vol_h)
        if vh > 0:
            draw.rectangle([mx - bw // 2, cy1 - vh, mx + bw // 2, cy1], fill=(20, 92, 68) if bull else (105, 34, 42))
        draw.line([(mx, py(c_high)), (mx, py(c_low))], fill=col, width=2)
        oy, cy_p = py(c_open), py(c_close)
        tb, bb = min(oy, cy_p), max(oy, cy_p)
        if bb - tb < 2:
            bb = tb + 2
        draw.rectangle([mx - bw // 2, tb, mx + bw // 2, bb], fill=col)

    if overlay:
        for pval, lcol, tag in (
            (overlay.tp_price, GREEN, "TP"),
            (overlay.sl_price, RED, "SL"),
            (overlay.entry_price, CYAN, overlay.entry_label or "ENTRY"),
            (overlay.exit_price, AMBER, overlay.exit_label or "EXIT"),
        ):
            if pval is None or pval <= 0:
                continue
            ly = py(float(pval))
            _draw_dashed_hline(draw, cx0, cx1, ly, lcol)
            txt = f"{tag} {pval:,.0f}" if pval >= 100 else f"{tag} {pval:,.2f}"
            draw.rounded_rectangle([cx1 + 4, ly - 11, x1 - 6, ly + 11], radius=4, fill=lcol)
            draw.text((cx1 + 9, ly - 8), txt[:17], fill=(10, 14, 20), font=fonts["axis"])


def _draw_equity_chart(draw, box: tuple[int, int, int, int], series: Sequence[float], fonts: dict) -> None:
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(box, radius=12, fill=CARD_INNER, outline=BORDER, width=1)
    if len(series) < 2:
        return
    cx0, cy0, cx1, cy1 = x0 + 22, y0 + 22, x1 - 144, y1 - 24
    lo, hi = min(series), max(series)
    span = (hi - lo) or 1.0
    lo -= span * 0.08
    hi += span * 0.08
    span = (hi - lo) or 1.0
    for step in range(4):
        frac = step / 3.0
        gy = cy0 + int(frac * (cy1 - cy0))
        draw.line([(cx0, gy), (cx1, gy)], fill=GRID_LINE, width=1)
        draw.text((cx1 + 10, gy - 7), f"INR {hi - frac * span:,.0f}", fill=TEXT_DIM, font=fonts["axis"])
    pts = [
        (cx0 + int((i / max(1, len(series) - 1)) * (cx1 - cx0)), cy1 - int(((v - lo) / span) * (cy1 - cy0)))
        for i, v in enumerate(series)
    ]
    up = series[-1] >= series[0]
    lc = GREEN if up else RED
    draw.polygon(pts + [(pts[-1][0], cy1), (pts[0][0], cy1)], fill=GREEN_SOFT if up else RED_SOFT)
    draw.line(pts, fill=lc, width=4)
    lx, ly = pts[-1]
    draw.ellipse([lx - 6, ly - 6, lx + 6, ly + 6], fill=lc, outline=TEXT_MAIN, width=2)


def _render_pillow(card: CardData, path: Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore

    has_chart = len(card.candles) >= 2 or len(card.series) >= 2
    width, height = 1200, (820 if has_chart else 540)
    img = Image.new("RGB", (width, height), BG_TOP)
    draw = ImageDraw.Draw(img)
    fonts = _find_fonts(ImageFont)
    accent_key = str(card.accent or "INFO").upper()
    accent = ACCENTS.get(accent_key, BLUE)

    for y in range(height):
        t = y / max(1, height - 1)
        draw.line(
            [(0, y), (width, y)],
            fill=(
                int(BG_TOP[0] * (1 - t) + BG_BOTTOM[0] * t),
                int(BG_TOP[1] * (1 - t) + BG_BOTTOM[1] * t),
                int(BG_TOP[2] * (1 - t) + BG_BOTTOM[2] * t),
            ),
        )

    draw.rounded_rectangle([24, 24, width - 24, height - 24], radius=18, fill=CARD_BG, outline=BORDER, width=2)
    draw.rounded_rectangle([24, 24, width - 24, 34], radius=6, fill=accent)

    draw.rounded_rectangle([48, 52, 248, 88], radius=8, fill=accent)
    draw.text((62, 60), card.badge[:18], fill=(10, 14, 20), font=fonts["badge"])

    if card.coin:
        draw.ellipse([264, 51, 302, 89], fill=COIN_COLORS.get(card.coin.upper(), BLUE), outline=TEXT_MAIN, width=1)
        draw.text((271, 61), card.coin[:3].upper(), fill=TEXT_MAIN, font=fonts["badge"])

    draw.rounded_rectangle([width - 338, 52, width - 48, 88], radius=8, fill=TILE_BG, outline=BORDER, width=1)
    draw.text((width - 320, 61), card.timestamp_ist[:25], fill=TEXT_MAIN, font=fonts["mono"])

    draw.text((48, 108), card.title[:44], fill=TEXT_MAIN, font=fonts["title"])
    draw.text((48, 150), card.subtitle[:76], fill=TEXT_MUTED, font=fonts["sub"])

    if card.hero_value:
        hero_col = GREEN if accent_key in ("BUY", "PROFIT") else (RED if accent_key in ("LOSS", "LIMIT") else TEXT_MAIN)
        draw.text((width - 420, 106), card.hero_value[:22], fill=hero_col, font=fonts["hero"])
        if card.hero_sub:
            draw.text((width - 420, 150), card.hero_sub[:34], fill=TEXT_MUTED, font=fonts["sub"])

    draw.line([(48, 188), (width - 48, 188)], fill=BORDER, width=1)

    rows = card.rows[:9]
    cols = 3 if len(rows) > 4 else 2
    gap_x = 16
    tile_w = (width - 96 - gap_x * (cols - 1)) // cols
    tile_h = 68
    grid_y = 204
    for idx, (label, val) in enumerate(rows):
        tx0 = 48 + (idx % cols) * (tile_w + gap_x)
        ty0 = grid_y + (idx // cols) * (tile_h + 12)
        draw.rounded_rectangle([tx0, ty0, tx0 + tile_w, ty0 + tile_h], radius=10, fill=TILE_BG, outline=BORDER, width=1)
        draw.text((tx0 + 14, ty0 + 10), label[:28], fill=TEXT_MUTED, font=fonts["lbl"])
        val_col = GREEN if val.startswith("+") else (RED if val.startswith("-") else TEXT_MAIN)
        draw.text((tx0 + 14, ty0 + 32), val[:30], fill=val_col, font=fonts["val"])

    chart_top = grid_y + ((len(rows) + cols - 1) // cols) * (tile_h + 12) + 8
    if len(card.candles) >= 2:
        _draw_candlestick_chart(draw, (48, chart_top, width - 48, height - 66), card.candles, card.overlay, fonts)
    elif len(card.series) >= 2:
        _draw_equity_chart(draw, (48, chart_top, width - 48, height - 66), card.series, fonts)

    draw.text((48, height - 48), card.footer, fill=TEXT_DIM, font=fonts["lbl"])
    img.save(path, format="PNG")
    return path


def _render_fallback(card: CardData, path: Path) -> Path:
    """Minimal pure-Python valid PNG fallback if Pillow is not installed."""
    w, h = 880, 500
    stride = w * 3
    buf = bytearray([BG_TOP[0], BG_TOP[1], BG_TOP[2]] * (w * h))
    raw = bytearray()
    for y in range(h):
        raw.append(0)
        raw.extend(buf[y * stride : (y + 1) * stride])

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack("!I", len(payload)) + tag + payload + struct.pack("!I", crc)

    ihdr = struct.pack("!IIBBBBB", w, h, 8, 2, 0, 0, 0)
    idat = zlib.compress(bytes(raw), level=6)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", idat) + chunk(b"IEND", b""))
    return path

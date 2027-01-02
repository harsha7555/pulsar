from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Sequence

from PIL import Image, ImageDraw, ImageFont


@dataclass
class CardData:
    contract: str = "BTC-01JAN27-49500-CE"
    side: str = "CE"
    badge: str = ""
    coin: str = ""
    title: str = ""
    subtitle: str = ""
    trade_idx: str = "1/10"
    timestamp_ist: str = ""
    premium_inr: float = 0.0
    price_inr: float | None = None
    quantity: float = 0.0
    sl_tp_text: str = "-- / --"
    cost_text: str = "--"
    cash_left_inr: float = 0.0
    pnl_inr: float | None = None
    consensus_summary: str = ""
    gate_summary: str = ""
    contract_label: str = ""
    expiry_text: str = ""
    bid_ask_text: str = ""
    series: list[float] = field(default_factory=list)
    candles: list[dict[str, Any]] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def __init__(self, **kwargs: Any) -> None:
        known = {
            "contract": "BTC-01JAN27-49500-CE",
            "side": "CE",
            "badge": "",
            "coin": "",
            "title": "",
            "subtitle": "",
            "trade_idx": "1/10",
            "timestamp_ist": "",
            "premium_inr": 0.0,
            "price_inr": None,
            "quantity": 0.0,
            "sl_tp_text": "-- / --",
            "cost_text": "--",
            "cash_left_inr": 0.0,
            "pnl_inr": None,
            "consensus_summary": "",
            "gate_summary": "",
            "contract_label": "",
            "expiry_text": "",
            "bid_ask_text": "",
            "series": [],
            "candles": [],
        }
        extra: dict[str, Any] = {}
        for k, v in kwargs.items():
            if k in known:
                known[k] = v
            else:
                extra[k] = v

        self.contract = str(known["contract"])
        self.side = str(known["side"])
        self.badge = str(known["badge"])
        self.coin = str(known["coin"])
        self.title = str(known["title"])
        self.subtitle = str(known["subtitle"])
        self.trade_idx = str(known["trade_idx"])
        self.timestamp_ist = str(known["timestamp_ist"])
        raw_prem = known["price_inr"] if known["price_inr"] is not None else known["premium_inr"]
        self.premium_inr = float(raw_prem or 0.0)
        self.price_inr = float(known["price_inr"]) if known["price_inr"] is not None else None
        self.quantity = float(known["quantity"] or 0.0)
        self.sl_tp_text = str(known["sl_tp_text"])
        self.cost_text = str(known["cost_text"])
        self.cash_left_inr = float(known["cash_left_inr"] or 0.0)
        self.pnl_inr = float(known["pnl_inr"]) if known["pnl_inr"] is not None else None
        self.consensus_summary = str(known["consensus_summary"])
        self.gate_summary = str(known["gate_summary"])
        self.contract_label = str(known["contract_label"])
        self.expiry_text = str(known["expiry_text"])
        self.bid_ask_text = str(known["bid_ask_text"])
        self.series = [float(x) for x in (known["series"] or [])]
        self.candles = [dict(c) for c in (known["candles"] or []) if isinstance(c, dict)]
        self.extra = extra

    def to_dict(self) -> dict[str, Any]:
        data = {
            "contract": self.contract,
            "side": self.side,
            "badge": self.badge,
            "coin": self.coin,
            "title": self.title,
            "subtitle": self.subtitle,
            "trade_idx": self.trade_idx,
            "timestamp_ist": self.timestamp_ist,
            "premium_inr": self.premium_inr,
            "price_inr": self.price_inr,
            "quantity": self.quantity,
            "sl_tp_text": self.sl_tp_text,
            "cost_text": self.cost_text,
            "cash_left_inr": self.cash_left_inr,
            "pnl_inr": self.pnl_inr,
            "consensus_summary": self.consensus_summary,
            "gate_summary": self.gate_summary,
            "contract_label": self.contract_label or self.contract,
            "expiry_text": self.expiry_text,
            "bid_ask_text": self.bid_ask_text,
            "series": list(self.series),
            "candles": [dict(c) for c in self.candles],
        }
        data.update(self.extra)
        return data


class TradeChartOverlay:
    def __init__(
        self,
        series: Sequence[float] | None = None,
        side: str = "CE",
        entry_price: float | None = None,
        exit_price: float | None = None,
        sl_price: float | None = None,
        tp_price: float | None = None,
        candles: Sequence[dict[str, Any]] | None = None,
        is_close: bool = False,
        **kwargs: Any,
    ) -> None:
        normalized_candles: list[dict[str, float]] = []
        for row in candles or ():
            if not isinstance(row, dict):
                continue
            o = float(row.get("open", row.get("o", 0.0)) or 0.0)
            h = float(row.get("high", row.get("h", 0.0)) or 0.0)
            l = float(row.get("low", row.get("l", 0.0)) or 0.0)
            c = float(row.get("close", row.get("c", 0.0)) or 0.0)
            v = float(row.get("volume", row.get("v", 0.0)) or 0.0)
            if c > 0 or o > 0:
                hi = max(h, o, c, l)
                lo = min(l if l > 0 else c, o, c)
                normalized_candles.append({"o": o or c, "h": hi, "l": lo, "c": c or o, "v": v})

        extracted: list[float] = [float(x) for x in (series or []) if x is not None]
        if not extracted and normalized_candles:
            extracted = [bar["c"] for bar in normalized_candles]

        self.candles = normalized_candles[-48:]
        self.series = extracted[-48:]
        self.side = str(side or "CE").upper()
        self.entry_price = float(entry_price) if entry_price is not None else None
        self.exit_price = float(exit_price) if exit_price is not None else None
        self.sl_price = float(sl_price) if sl_price is not None else None
        self.tp_price = float(tp_price) if tp_price is not None else None
        self.is_close = bool(is_close)
        self.extra = kwargs

    @staticmethod
    def _dashed_line(
        draw: ImageDraw.ImageDraw,
        x0: float,
        x1: float,
        y: float,
        color: tuple[int, int, int],
        dash: int = 8,
        gap: int = 6,
    ) -> None:
        cur = x0
        while cur < x1:
            end = min(x1, cur + dash)
            draw.line([(cur, y), (end, y)], fill=color, width=1)
            cur += dash + gap

    def draw(
        self,
        draw: ImageDraw.ImageDraw,
        box: tuple[int, int, int, int],
        accent: tuple[int, int, int],
        axis_font: ImageFont.ImageFont,
    ) -> None:
        chart_x0, chart_y0, chart_x1, chart_y1 = box
        axis_gutter = 168
        plot_x0, plot_x1 = chart_x0 + 16, chart_x1 - axis_gutter
        plot_y0, plot_y1 = chart_y0 + 18, chart_y1 - 58
        vol_y0, vol_y1 = chart_y1 - 44, chart_y1 - 12

        draw.rounded_rectangle(
            [chart_x0, chart_y0, chart_x1, chart_y1],
            radius=10,
            fill=(16, 24, 36),
            outline=(42, 60, 84),
            width=1,
        )

        vals: list[float] = list(self.series)
        for bar in self.candles:
            vals.extend((bar["l"], bar["h"]))
        for p in (self.entry_price, self.exit_price, self.sl_price, self.tp_price):
            if p is not None and p > 0:
                vals.append(p)

        if not vals:
            draw.text((plot_x0 + 12, (plot_y0 + plot_y1) // 2), "Awaiting live candle feed", fill=(120, 142, 170), font=axis_font)
            return

        lo, hi = min(vals), max(vals)
        if abs(hi - lo) < 1e-9:
            pad = max(0.5, abs(hi) * 0.01)
            lo, hi = hi - pad, hi + pad
        else:
            pad = (hi - lo) * 0.08
            lo, hi = lo - pad, hi + pad
        span = hi - lo

        def _y(val: float) -> float:
            return plot_y1 - ((val - lo) / span) * (plot_y1 - plot_y0)

        for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
            ty = plot_y1 - frac * (plot_y1 - plot_y0)
            draw.line([(plot_x0, ty), (plot_x1, ty)], fill=(28, 40, 58), width=1)
            if frac in (0.0, 0.5, 1.0):
                tick_val = lo + frac * span
                draw.text((plot_x1 + 12, ty - 7), f"{tick_val:,.2f}", fill=(138, 160, 188), font=axis_font)

        draw.line([(plot_x0, vol_y0 - 4), (chart_x1 - 12, vol_y0 - 4)], fill=(34, 48, 68), width=1)

        if self.candles:
            n = len(self.candles)
            step = (plot_x1 - plot_x0) / max(1, n)
            body_w = max(2.0, min(11.0, step * 0.62))
            max_vol = max((b["v"] for b in self.candles), default=0.0)
            for i, bar in enumerate(self.candles):
                cx = plot_x0 + (i + 0.5) * step
                bull = bar["c"] >= bar["o"]
                col = (34, 197, 134) if bull else (239, 83, 102)
                draw.line([(cx, _y(bar["l"])), (cx, _y(bar["h"]))], fill=col, width=1)
                y_open, y_close = _y(bar["o"]), _y(bar["c"])
                top, bot = min(y_open, y_close), max(y_open, y_close)
                if bot - top < 2:
                    bot = top + 2
                draw.rectangle([cx - body_w / 2, top, cx + body_w / 2, bot], fill=col)
                if max_vol > 0 and bar["v"] > 0:
                    vh = (bar["v"] / max_vol) * (vol_y1 - vol_y0)
                    draw.rectangle([cx - body_w / 2, vol_y1 - vh, cx + body_w / 2, vol_y1], fill=(56, 78, 108) if bull else (96, 54, 68))
        elif len(self.series) >= 2:
            pts = []
            for i, val in enumerate(self.series):
                px = plot_x0 + (i / (len(self.series) - 1)) * (plot_x1 - plot_x0)
                pts.append((px, _y(val)))
            draw.line(pts, fill=accent, width=3)

        for level, col in ((self.tp_price, (46, 204, 140)), (self.sl_price, (235, 92, 108))):
            if level is not None and level > 0:
                self._dashed_line(draw, plot_x0, plot_x1, _y(level), col)

        focus_val = self.exit_price if (self.is_close and self.exit_price is not None) else self.entry_price
        if focus_val is not None and focus_val > 0:
            fy = _y(focus_val)
            self._dashed_line(draw, plot_x0, plot_x1, fy, (74, 168, 224), dash=6, gap=5)
            tag = f"{'CLOSE' if self.is_close else 'BUY'} {self.side} {focus_val:,.2f}"
            badge_box = [
                plot_x1 + 8,
                max(plot_y0, fy - 15),
                chart_x1 - 8,
                min(plot_y1, fy + 15),
            ]
            draw.rounded_rectangle(badge_box, radius=5, fill=(32, 134, 176))
            fitted = _fit_text(draw, tag, axis_font, badge_box[2] - badge_box[0] - 12)
            draw.text((badge_box[0] + 6, badge_box[1] + 7), fitted, fill=(246, 250, 255), font=axis_font)


def _load_font(size: int, bold: bool = False) -> ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
        if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    )
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def _text_width(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont) -> int:
    bbox = draw.textbbox((0, 0), text, font=font)
    return int(bbox[2] - bbox[0])


def _fit_text(
    draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_width: int
) -> str:
    clean = " ".join(str(text or "").split())
    if max_width <= 16:
        return ""
    if _text_width(draw, clean, font) <= max_width:
        return clean
    ellipsis = "..."
    ell_w = _text_width(draw, ellipsis, font)
    lo, hi = 0, len(clean)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if _text_width(draw, clean[:mid], font) + ell_w <= max_width:
            lo = mid
        else:
            hi = mid - 1
    return clean[:lo].rstrip(",; ") + ellipsis


def render_card_png(card: CardData | dict[str, Any], out_path: str) -> str:
    data = card.to_dict() if isinstance(card, CardData) else dict(card)
    width, height = 1200, 760
    img = Image.new("RGB", (width, height), color=(14, 21, 31))
    draw = ImageDraw.Draw(img)

    badge_font = _load_font(15, bold=True)
    title_font = _load_font(28, bold=True)
    price_font = _load_font(28, bold=True)
    sub_font = _load_font(16, bold=False)
    label_font = _load_font(14, bold=True)
    val_font = _load_font(21, bold=True)
    axis_font = _load_font(13, bold=False)

    side = str(data.get("side", "CE")).upper()
    is_pe = "PE" in side
    pnl_val = data.get("pnl_inr")
    is_close = pnl_val is not None or "CLOSE" in str(data.get("badge", "")).upper()

    if is_close and pnl_val is not None:
        accent = (24, 198, 128) if float(pnl_val) >= 0 else (238, 86, 108)
    else:
        accent = (24, 198, 128) if not is_pe else (238, 86, 108)

    contract = str(data.get("contract", "BTC-01JAN27-49500-CE"))
    coin = str(data.get("coin") or (contract.split("-")[0] if "-" in contract else "BTC")).upper()
    trade_idx = str(data.get("trade_idx", "1/10"))
    ts_ist = str(data.get("timestamp_ist", ""))
    premium_inr = float(data.get("premium_inr", 0.0) or 0.0)

    draw.rectangle([0, 0, width, 6], fill=accent)

    badge_label = str(data.get("badge") or (f"{side} CLOSED" if is_close else f"BUY {side} {trade_idx}"))
    badge_fitted = _fit_text(draw, badge_label, badge_font, 260)
    badge_w = max(118, _text_width(draw, badge_fitted, badge_font) + 28)
    draw.rounded_rectangle([32, 22, 32 + badge_w, 60], radius=8, fill=accent)
    draw.text((46, 32), badge_fitted, fill=(10, 16, 24), font=badge_font)

    pill_x0 = 32 + badge_w + 14
    pill_w = max(56, _text_width(draw, coin, badge_font) + 24)
    draw.rounded_rectangle([pill_x0, 22, pill_x0 + pill_w, 60], radius=19, fill=(38, 72, 118))
    coin_w = _text_width(draw, coin, badge_font)
    draw.text((pill_x0 + (pill_w - coin_w) // 2, 32), coin, fill=(235, 245, 255), font=badge_font)

    right_meta = " | ".join(part for part in (data.get("bid_ask_text"), ts_ist) if part)
    meta_fitted = _fit_text(draw, right_meta, sub_font, width - (pill_x0 + pill_w + 48))
    meta_w = _text_width(draw, meta_fitted, sub_font)
    draw.text((width - 32 - meta_w, 32), meta_fitted, fill=(168, 186, 210), font=sub_font)

    if is_close and pnl_val is not None:
        pnl_f = float(pnl_val)
        sign = "+" if pnl_f >= 0 else ""
        headline_price = f"{sign}INR {pnl_f:,.2f}"
    else:
        headline_price = f"INR {premium_inr:,.2f}"
    price_w = _text_width(draw, headline_price, price_font)
    title_raw = str(data.get("title") or (f"CLOSED {contract}" if is_close else f"TAKEN: {contract}"))
    title_text = _fit_text(draw, title_raw, title_font, width - 64 - price_w - 24)
    draw.text((32, 78), title_text, fill=(242, 247, 255), font=title_font)
    draw.text((width - 32 - price_w, 78), headline_price, fill=accent, font=price_font)

    time_verb = "Closed" if is_close else "Taken"
    time_suffix = f"{time_verb} @ {ts_ist}" if ts_ist else ""
    suffix_w = _text_width(draw, time_suffix, sub_font)
    prefix_raw = str(data.get("subtitle") or data.get("consensus_summary") or f"OPTIONS {'CLOSE' if is_close else 'BUY'} {side}")
    prefix_fitted = _fit_text(draw, prefix_raw, sub_font, max(120, width - 64 - suffix_w - 32))
    draw.text((32, 118), prefix_fitted, fill=(144, 166, 194), font=sub_font)
    if time_suffix:
        draw.text((width - 32 - suffix_w, 118), time_suffix, fill=(214, 224, 238), font=sub_font)

    contract_label = str(data.get("contract_label") or contract)
    if data.get("expiry_text"):
        contract_label = f"{contract_label} · {data['expiry_text']}"

    if is_close:
        tiles = [
            ("COIN / CONTRACT", contract_label),
            ("TRADE TYPE", f"OPTIONS CLOSE {side}"),
            ("EXIT TIME (IST)", ts_ist or "--"),
            ("EXIT PREM", f"INR {premium_inr:,.2f}"),
            ("QUANTITY", f"{float(data.get('quantity', 0.0) or 0.0):,.4f} lots"),
            ("FEES + GST", str(data.get("cost_text", "--"))),
            ("NET PNL", headline_price),
            ("TRADES USED", trade_idx),
            ("SESSION CASH", f"INR {float(data.get('cash_left_inr', 0.0) or 0.0):,.2f}"),
        ]
    else:
        tiles = [
            ("COIN / CONTRACT", contract_label),
            ("TRADE TYPE", f"OPTIONS BUY {side}"),
            ("ENTRY TIME (IST)", ts_ist or "--"),
            ("PREMIUM PRICE", f"INR {premium_inr:,.2f}"),
            ("QUANTITY", f"{float(data.get('quantity', 0.0) or 0.0):,.4f} lots"),
            ("SL / TP PREM", str(data.get("sl_tp_text", "-- / --"))),
            ("COST + FEE+GST", str(data.get("cost_text", "--"))),
            ("TRADES USED", trade_idx),
            ("CASH LEFT", f"INR {float(data.get('cash_left_inr', 0.0) or 0.0):,.2f}"),
        ]

    grid_x0, grid_y0 = 32, 154
    gap_x, gap_y = 16, 12
    tile_w = (width - 64 - gap_x * 2) // 3
    tile_h = 72
    for idx, (label, val) in enumerate(tiles):
        r, c = divmod(idx, 3)
        x0 = grid_x0 + c * (tile_w + gap_x)
        y0 = grid_y0 + r * (tile_h + gap_y)
        draw.rounded_rectangle(
            [x0, y0, x0 + tile_w, y0 + tile_h],
            radius=8,
            fill=(22, 32, 47),
            outline=(48, 66, 92),
            width=1,
        )
        draw.text((x0 + 16, y0 + 10), label, fill=(138, 162, 192), font=label_font)
        val_color = accent if label in ("CASH LEFT", "SESSION CASH", "NET PNL") else (240, 246, 255)
        draw.text(
            (x0 + 16, y0 + 36),
            _fit_text(draw, val, val_font, tile_w - 32),
            fill=val_color,
            font=val_font,
        )

    overlay = TradeChartOverlay(
        series=list(data.get("series") or []),
        candles=list(data.get("candles") or []),
        side=side,
        entry_price=data.get("entry_price"),
        exit_price=data.get("exit_price"),
        sl_price=data.get("sl_price"),
        tp_price=data.get("tp_price"),
        is_close=is_close,
    )
    overlay.draw(draw, (32, 418, width - 32, 694), accent, axis_font)

    footer = "Pulsar Multi-Bot Options Terminal | CoinDCX CE/PE | IST (UTC+05:30)"
    draw.text((32, 718), _fit_text(draw, footer, axis_font, width - 64), fill=(122, 144, 172), font=axis_font)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


render_trade_card_png = render_card_png
build_trade_card_png = render_card_png

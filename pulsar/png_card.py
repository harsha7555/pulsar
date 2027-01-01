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
    series: list[float] = field(default_factory=list)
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
            "series": [],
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
        self.series = [float(x) for x in (known["series"] or [])]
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
            "series": list(self.series),
        }
        data.update(self.extra)
        return data


class TradeChartOverlay:
    def __init__(
        self,
        series: Sequence[float] | None = None,
        side: str = "CE",
        entry_price: float | None = None,
        sl_price: float | None = None,
        tp_price: float | None = None,
        candles: Sequence[dict[str, Any]] | None = None,
        **kwargs: Any,
    ) -> None:
        extracted: list[float] = [float(x) for x in (series or [])]
        if not extracted and candles:
            for row in candles:
                if isinstance(row, dict):
                    val = row.get("close", row.get("c"))
                    if val is not None:
                        extracted.append(float(val))
        self.series: list[float] = extracted
        self.side: str = str(side or "CE").upper()
        self.entry_price: float | None = float(entry_price) if entry_price is not None else None
        self.sl_price: float | None = float(sl_price) if sl_price is not None else None
        self.tp_price: float | None = float(tp_price) if tp_price is not None else None
        self.extra: dict[str, Any] = kwargs

    def draw(
        self,
        draw: ImageDraw.ImageDraw,
        box: tuple[int, int, int, int],
        accent: tuple[int, int, int],
        axis_font: ImageFont.ImageFont,
    ) -> None:
        chart_x0, chart_y0, chart_x1, chart_y1 = box
        axis_gutter = 156
        plot_x0, plot_x1 = chart_x0 + 18, chart_x1 - axis_gutter
        plot_y0, plot_y1 = chart_y0 + 22, chart_y1 - 32

        draw.rounded_rectangle(
            [chart_x0, chart_y0, chart_x1, chart_y1],
            radius=10,
            fill=(18, 26, 38),
            outline=(44, 62, 86),
            width=1,
        )

        vals = list(self.series)
        if self.entry_price is not None:
            vals.append(self.entry_price)
        if len(vals) < 2:
            return

        lo, hi = min(vals), max(vals)
        span = (hi - lo) or 1.0
        pts = []
        line_series = self.series if len(self.series) >= 2 else vals
        for i, val in enumerate(line_series):
            px = plot_x0 + (i / (len(line_series) - 1)) * (plot_x1 - plot_x0)
            py = plot_y1 - ((float(val) - lo) / span) * (plot_y1 - plot_y0)
            pts.append((px, py))
        draw.line(pts, fill=accent, width=3)

        last_val = self.entry_price if self.entry_price is not None else float(line_series[-1])
        last_y = plot_y1 - ((last_val - lo) / span) * (plot_y1 - plot_y0)
        badge_box = [
            plot_x1 + 10,
            max(plot_y0, last_y - 16),
            chart_x1 - 10,
            min(plot_y1, last_y + 16),
        ]
        draw.rounded_rectangle(badge_box, radius=5, fill=(32, 134, 176))
        badge_text = _fit_text(
            draw,
            f"BUY {self.side} {last_val:.2f}",
            axis_font,
            badge_box[2] - badge_box[0] - 14,
        )
        draw.text(
            (badge_box[0] + 8, badge_box[1] + 7),
            badge_text,
            fill=(245, 250, 255),
            font=axis_font,
        )

        for frac in (0.0, 0.5, 1.0):
            tick_val = lo + frac * span
            ty = plot_y1 - frac * (plot_y1 - plot_y0)
            draw.line([(plot_x0, ty), (plot_x1, ty)], fill=(34, 48, 68), width=1)
            if abs(ty - last_y) > 28:
                draw.text(
                    (plot_x1 + 14, ty - 8),
                    f"{tick_val:.2f}",
                    fill=(148, 170, 198),
                    font=axis_font,
                )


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
    if max_width <= 20:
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
    width, height = 1200, 740
    img = Image.new("RGB", (width, height), color=(14, 21, 31))
    draw = ImageDraw.Draw(img)

    badge_font = _load_font(16, bold=True)
    title_font = _load_font(30, bold=True)
    price_font = _load_font(30, bold=True)
    sub_font = _load_font(16, bold=False)
    label_font = _load_font(15, bold=True)
    val_font = _load_font(22, bold=True)
    axis_font = _load_font(14, bold=False)

    side = str(data.get("side", "CE")).upper()
    is_pe = "PE" in side
    accent = (24, 198, 128) if not is_pe else (238, 86, 108)
    contract = str(data.get("contract", "BTC-01JAN27-49500-CE"))
    coin = str(data.get("coin") or (contract.split("-")[0] if "-" in contract else "BTC")).upper()
    trade_idx = str(data.get("trade_idx", "1/10"))
    ts_ist = str(data.get("timestamp_ist", ""))
    premium_inr = float(data.get("premium_inr", 0.0) or 0.0)

    draw.rectangle([0, 0, width, 6], fill=accent)

    badge_label = str(data.get("badge") or f"BUY {side} {trade_idx}")
    draw.rounded_rectangle([32, 24, 178, 62], radius=8, fill=accent)
    draw.text(
        (42, 33),
        _fit_text(draw, badge_label, badge_font, 128),
        fill=(10, 16, 24),
        font=badge_font,
    )

    draw.rounded_rectangle([194, 24, 254, 62], radius=19, fill=(38, 72, 118))
    coin_w = _text_width(draw, coin, badge_font)
    draw.text((194 + (60 - coin_w) // 2, 33), coin, fill=(235, 245, 255), font=badge_font)

    ts_w = _text_width(draw, ts_ist, sub_font)
    draw.text((width - 32 - ts_w, 34), ts_ist, fill=(168, 186, 210), font=sub_font)

    headline_price = f"INR {premium_inr:,.2f}"
    price_w = _text_width(draw, headline_price, price_font)
    title_raw = str(data.get("title") or f"TAKEN: {contract}")
    title_text = _fit_text(draw, title_raw, title_font, width - 64 - price_w - 24)
    draw.text((32, 82), title_text, fill=(242, 247, 255), font=title_font)
    draw.text((width - 32 - price_w, 82), headline_price, fill=accent, font=price_font)

    taken_suffix = f"Taken @ {ts_ist}" if ts_ist else ""
    suffix_w = _text_width(draw, taken_suffix, sub_font)
    prefix_raw = str(data.get("subtitle") or data.get("consensus_summary") or f"OPTIONS BUY {side}")
    prefix_fitted = _fit_text(
        draw, prefix_raw, sub_font, max(120, width - 64 - suffix_w - 32)
    )
    draw.text((32, 124), prefix_fitted, fill=(144, 166, 194), font=sub_font)
    if taken_suffix:
        draw.text((width - 32 - suffix_w, 124), taken_suffix, fill=(214, 224, 238), font=sub_font)

    tiles = [
        ("COIN / CONTRACT", str(data.get("contract_label", contract))),
        ("TRADE TYPE", f"OPTIONS BUY {side}"),
        ("ENTRY TIME (IST)", ts_ist or "--"),
        ("PREMIUM PRICE", f"INR {premium_inr:,.2f}"),
        ("QUANTITY", f"{float(data.get('quantity', 0.0) or 0.0):,.4f} lots"),
        ("SL / TP PREM", str(data.get("sl_tp_text", "-- / --"))),
        ("COST + FEE+GST", str(data.get("cost_text", "--"))),
        ("TRADES USED", trade_idx),
        ("CASH LEFT", f"INR {float(data.get('cash_left_inr', 0.0) or 0.0):,.2f}"),
    ]
    grid_x0, grid_y0 = 32, 162
    gap_x, gap_y = 18, 14
    tile_w = (width - 64 - gap_x * 2) // 3
    tile_h = 74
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
        val_color = (240, 246, 255) if label != "CASH LEFT" else accent
        draw.text(
            (x0 + 16, y0 + 36),
            _fit_text(draw, val, val_font, tile_w - 32),
            fill=val_color,
            font=val_font,
        )

    overlay = TradeChartOverlay(
        series=list(data.get("series") or []),
        side=side,
        entry_price=data.get("entry_price"),
    )
    overlay.draw(draw, (32, 434, width - 32, 672), accent, axis_font)

    footer = "Pulsar Multi-Bot Options Terminal | CoinDCX CE/PE | IST (UTC+05:30)"
    draw.text((32, 696), footer, fill=(122, 144, 172), font=axis_font)

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


render_trade_card_png = render_card_png
build_trade_card_png = render_card_png

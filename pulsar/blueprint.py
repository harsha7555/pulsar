"""Generates the Pulsar Bot full system architecture blueprint PNG."""

from __future__ import annotations

from pathlib import Path


def render_blueprint_png(out_path: str | Path) -> Path:
    from PIL import Image, ImageDraw, ImageFont  # type: ignore

    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    w, h = 1780, 1080
    bg_top = (9, 13, 22)
    bg_bot = (15, 22, 36)
    card = (20, 28, 44)
    inner = (14, 20, 32)
    border = (48, 64, 92)
    txt_main = (241, 245, 249)
    txt_muted = (148, 163, 184)
    blue = (56, 139, 253)
    green = (22, 199, 132)
    amber = (245, 158, 11)
    cyan = (34, 211, 238)
    red = (234, 57, 67)
    purple = (168, 85, 247)

    img = Image.new("RGB", (w, h), bg_top)
    draw = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        draw.line([(0, y), (w, y)], fill=(
            int(bg_top[0] * (1 - t) + bg_bot[0] * t),
            int(bg_top[1] * (1 - t) + bg_bot[1] * t),
            int(bg_top[2] * (1 - t) + bg_bot[2] * t),
        ))

    def font(size: int, mono: bool = False):
        candidates = (
            ["/system/fonts/DroidSansMono.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]
            if mono
            else ["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/system/fonts/Roboto-Regular.ttf"]
        )
        for p in candidates:
            if Path(p).exists():
                return ImageFont.truetype(p, size=size)
        return ImageFont.load_default()

    f_h1 = font(34)
    f_box = font(19)
    f_sub = font(16)
    f_mono = font(14, mono=True)

    for gx in range(40, w, 40):
        draw.line([(gx, 0), (gx, h)], fill=(18, 25, 39), width=1)
    for gy in range(40, h, 40):
        draw.line([(0, gy), (w, gy)], fill=(18, 25, 39), width=1)

    draw.rounded_rectangle([32, 24, w - 32, 118], radius=14, fill=card, outline=border, width=2)
    draw.rounded_rectangle([32, 24, w - 32, 34], radius=6, fill=cyan)
    draw.text((56, 46), "PULSAR BOT — MULTI-BOT CRYPTO OPTIONS (CE / PE) ARCHITECTURE BLUEPRINT", fill=txt_main, font=f_h1)
    draw.text(
        (56, 86),
        "Language: Python 3.10+   |   Exchange: CoinDCX (BTC, ETH, SOL)   |   Clock: IST (UTC+05:30)   |   Alerts: Telegram Group/Channel PNG",
        fill=txt_muted,
        font=f_sub,
    )

    def draw_box(x0: int, y0: int, x1: int, y1: int, accent: tuple[int, int, int], badge: str, title: str, lines: list[str]) -> None:
        draw.rounded_rectangle([x0, y0, x1, y1], radius=14, fill=card, outline=accent, width=2)
        draw.rounded_rectangle([x0, y0, x1, y0 + 42], radius=10, fill=inner)
        draw.rounded_rectangle([x0 + 14, y0 + 9, x0 + 152, y0 + 33], radius=6, fill=accent)
        draw.text((x0 + 22, y0 + 12), badge[:14], fill=(10, 14, 20), font=f_mono)
        draw.text((x0 + 164, y0 + 10), title, fill=txt_main, font=f_box)
        yy = y0 + 56
        for ln in lines:
            col = txt_main if ln.startswith(">") else txt_muted
            draw.text((x0 + 18, yy), ln, fill=col, font=f_sub)
            yy += 26

    def arrow(pts: list[tuple[int, int]], col: tuple[int, int, int], label: str = "", lpos: tuple[int, int] | None = None) -> None:
        for i in range(1, len(pts)):
            draw.line([pts[i - 1], pts[i]], fill=col, width=3)
        x0, y0 = pts[-2]
        x1, y1 = pts[-1]
        if abs(x1 - x0) >= abs(y1 - y0):
            dx = -12 if x1 > x0 else 12
            draw.polygon([(x1, y1), (x1 + dx, y1 - 7), (x1 + dx, y1 + 7)], fill=col)
        else:
            dy = -12 if y1 > y0 else 12
            draw.polygon([(x1, y1), (x1 - 7, y1 + dy), (x1 + 7, y1 + dy)], fill=col)
        if label:
            if lpos is None:
                lx = (pts[0][0] + pts[-1][0]) // 2 - len(label) * 4
                ly = (pts[0][1] + pts[-1][1]) // 2 - 22
            else:
                lx, ly = lpos
            draw.rounded_rectangle([lx - 6, ly - 3, lx + len(label) * 8 + 10, ly + 20], radius=5, fill=inner, outline=col, width=1)
            draw.text((lx, ly), label, fill=col, font=f_mono)

    # Column 1: Data, IST Clock, Persistence (x=36..396)
    draw_box(
        36, 156, 396, 412, blue, "DATA LAYER", "CoinDCX Feed",
        [
            "> pulsar/coindcx_feed.py",
            "- Live /exchange/ticker (Bid/Ask/LTP)",
            "- Public 15m OHLCV Candles",
            "- Coins: BTC, ETH, SOL (USDT + INR FX)",
            "- No API keys needed for scanning",
        ],
    )
    draw_box(
        36, 456, 396, 706, amber, "IST CLOCK", "IST Scheduler",
        [
            "> pulsar/clock.py + config.py",
            "- Timezone: Asia/Kolkata (UTC+05:30)",
            "- WAITING -> ACTIVE -> ENDED states",
            "- Exact HH:MM:SS IST Entry & Exit",
            "- Hold or Square-Off at End Time",
        ],
    )
    draw_box(
        36, 760, 396, 980, purple, "PERSISTENCE", "SQLite + CLI",
        [
            "> pulsar/storage.py + cli.py",
            "- Tables: sessions, option_positions,",
            "  option_trades (exact duration & PnL)",
            "- Commands: live, scan, status, test-png",
        ],
    )

    # Column 2: ScoutBot, AlphaBots, ChainBot (x=500..930)
    draw_box(
        500, 156, 930, 396, cyan, "BOT 1", "ScoutBot (Coin Search)",
        [
            "> pulsar/bots/scout_bot.py",
            "- Scans BTC, ETH, SOL every closed candle",
            "- Computes ADX(14), ATR%, Volume Ratio",
            "- Checks Order-Book Bid/Ask Spread %",
            "- Filters chop & ranks top coins (0-100)",
        ],
    )
    draw_box(
        500, 440, 930, 710, green, "BOT 3", "AlphaBots (4 Voters)",
        [
            "> pulsar/bots/alpha_bots.py",
            "1. MomentumAlpha: EMA 9/21 + Supertrend + VWAP",
            "2. USOverlapAlpha: 14-18 IST Box -> 18-23:30 Brk",
            "3. LiquiditySweepAlpha: Wick Sweep + BB + RSI",
            "4. OIWallAlpha: Key Strike Wall Breakout",
            "> Outputs: CE / PE / WAIT + Confidence (0-100%)",
        ],
    )
    draw_box(
        500, 760, 930, 980, cyan, "BOT 2", "ChainBot (CE/PE Strike)",
        [
            "> pulsar/bots/chain_bot.py",
            "- Maps Bull -> CE (Call), Bear -> PE (Put)",
            "- Picks ATM / OTM1 strike & 17:30 IST expiry",
            "- Black-Scholes live premium repricing (INR)",
        ],
    )

    # Column 3: Pulsar Core Master Decision Maker (x=1030..1360)
    draw_box(
        1030, 270, 1360, 700, amber, "BOT 4 MASTER", "Pulsar Core",
        [
            "> pulsar/bots/pulsar_core.py",
            "FINAL DECISION MAKER:",
            "- Needs 2+ AlphaBots consensus",
            "  (or >= 88% high-conviction override)",
            "- Rejects split CE vs PE conflicts",
            "- No duplicate open coin position",
            "- STRICT CAP: MAX 10 TRADES",
            "  (Blocks Trade #11+ automatically)",
            "> Outputs: TAKE_CE / TAKE_PE / REJECT",
        ],
    )

    # Column 4: ExecReporterBot + Telegram Group/Channel (x=1440..1752)
    draw_box(
        1440, 156, 1752, 540, green, "BOT 5", "Exec & PNG Bot",
        [
            "> exec_reporter_bot.py",
            "- Modes: manual_confirm /",
            "  auto / manual_only",
            "- Watches -25% SL / +50% TP",
            "- Exact HH:MM:SS IST Entry,",
            "  Close Time & Duration",
            "- Renders 1200x820 PNGs",
        ],
    )
    draw_box(
        1440, 600, 1752, 980, red, "TELEGRAM", "Group / Channel",
        [
            "> telegram_notifier.py",
            "ALL ALERTS IN PNG:",
            "1. Good Morning Start",
            "2. CE/PE Signal + Buttons",
            "3. Trade Taken (HH:MM:SS)",
            "4. Trade Closed (PnL)",
            "5. 10/10 Cap & End Report",
            "Cmds: /take /buy /sell",
            "      /status /close /stop",
        ],
    )

    # Clean non-overlapping arrows through dedicated routing channels
    arrow([(396, 270), (500, 270)], blue, "Live Data", (408, 240))
    arrow([(715, 396), (715, 440)], cyan, "Ranked", (726, 408))
    arrow([(396, 580), (446, 580), (446, 735), (1120, 735), (1120, 700)], amber, "IST Schedule", (660, 718))
    arrow([(930, 280), (975, 280), (975, 360), (1030, 360)], cyan, "Scout", (944, 250))
    arrow([(930, 560), (985, 560), (985, 490), (1030, 490)], green, "4 Votes", (942, 534))
    arrow([(930, 860), (985, 860), (985, 630), (1030, 630)], cyan, "CE/PE", (946, 832))
    arrow([(1360, 410), (1400, 410), (1400, 340), (1440, 340)], amber, "Decision", (1364, 382))
    arrow([(1592, 540), (1592, 600)], green, "PNGs", (1606, 560))
    arrow([(1440, 780), (1398, 780), (1398, 620), (1360, 620)], red, "/take /buy", (1364, 756))

    draw.text((36, h - 36), "Pulsar Bot Multi-Bot Architecture  |  GitHub Ready Python Package (No .env required — config.json / CLI flags)", fill=txt_muted, font=f_sub)
    img.save(path, format="PNG")
    return path

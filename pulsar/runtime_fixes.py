from __future__ import annotations

import os
import re
import time
from datetime import datetime, timezone
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

CANDLES_URL = "https://public.coindcx.com/market_data/candles/"
DEFAULT_PAIRS = {
    "BTC": "B-BTC_USDT",
    "ETH": "B-ETH_USDT",
    "SOL": "B-SOL_USDT",
}
EXPIRY_RE = re.compile(r"-(\d{2}[A-Z]{3}\d{2})-")
STALE_TS_MS = 1766788200000


def sanitize_timestamp_ms(ts: Any, fallback_ms: int | None = None) -> int:
    now_ms = int(fallback_ms if fallback_ms is not None else time.time() * 1000)
    try:
        val = int(ts)
    except (TypeError, ValueError):
        return now_ms
    if val <= 0 or val == STALE_TS_MS or val == STALE_TS_MS // 1000:
        return now_ms
    return val * 1000 if val < 10_000_000_000 else val


def parse_contract_expiry(contract: str, now_utc: datetime | None = None) -> dict[str, Any]:
    now = now_utc or datetime.now(timezone.utc)
    match = EXPIRY_RE.search((contract or "").upper())
    if not match:
        return {"expiry_code": "N/A", "expiry_iso": "N/A", "hours_left": None, "dte": None}

    code = match.group(1)
    try:
        exp_dt = datetime.strptime(code, "%d%b%y").replace(hour=12, minute=0, second=0, tzinfo=timezone.utc)
        delta_hours = round((exp_dt - now).total_seconds() / 3600.0, 1)
        dte = max(0, (exp_dt.date() - now.date()).days)
        return {
            "expiry_code": code,
            "expiry_iso": exp_dt.strftime("%Y-%m-%d"),
            "hours_left": delta_hours,
            "dte": dte,
        }
    except ValueError:
        return {"expiry_code": code, "expiry_iso": code, "hours_left": None, "dte": None}


def format_expiry_tag(contract: str) -> str:
    info = parse_contract_expiry(contract)
    if info["hours_left"] is None:
        return f"{contract} (exp: {info['expiry_iso']})"
    return f"{contract} (exp: {info['expiry_iso']}, {info['hours_left']:.1f}h)"


def fetch_live_candles_with_retry(
    symbol: str,
    interval: str = "1m",
    limit: int = 50,
    timeout: float = 10.0,
    retries: int = 2,
) -> list[dict[str, Any]]:
    pair = DEFAULT_PAIRS.get(symbol.upper(), f"B-{symbol.upper()}_USDT")
    params = {
        "pair": pair,
        "interval": interval,
        "limit": min(max(int(limit), 1), 1000),
    }
    for attempt in range(retries + 1):
        try:
            resp = requests.get(CANDLES_URL, params=params, timeout=timeout)
            status = resp.status_code
            resp.raise_for_status()
            payload = resp.json()
            rows = payload if isinstance(payload, list) else payload.get("data", [])
            if not isinstance(rows, list) or not rows:
                raise ValueError(f"empty candle payload (HTTP {status})")

            normalized: list[dict[str, Any]] = []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                ts = row.get("time") or row.get("timestamp_ms") or row.get("t")
                if ts is None:
                    continue
                normalized.append(
                    {
                        "timestamp_ms": sanitize_timestamp_ms(ts),
                        "open": float(row.get("open", 0.0)),
                        "high": float(row.get("high", 0.0)),
                        "low": float(row.get("low", 0.0)),
                        "close": float(row.get("close", 0.0)),
                        "volume": float(row.get("volume", 0.0)),
                    }
                )
            normalized.sort(key=lambda item: item["timestamp_ms"])
            if normalized:
                print(
                    f"[LIVE-FEED] {symbol} ({pair}) HTTP {status} rows={len(normalized)} "
                    f"latest_ts={normalized[-1]['timestamp_ms']} close={normalized[-1]['close']}",
                    flush=True,
                )
                return normalized
        except Exception as exc:
            if attempt < retries:
                time.sleep(0.5 * (attempt + 1))
                continue
            print(f"[LIVE-FEED] {symbol} ({pair}) failed after {retries + 1} attempts: {exc}", flush=True)
    return []


def reconcile_fill_cost(premium: float, quantity: float, fee_and_gst: float = 0.0) -> dict[str, float]:
    notional = round(float(premium) * float(quantity), 2)
    fees = round(float(fee_and_gst), 2)
    return {"notional": notional, "fees": fees, "total_cost": round(notional + fees, 2)}


def normalize_positions_by_contract(exec_bot: Any) -> dict[str, Any]:
    positions = getattr(exec_bot, "positions", None)
    if not isinstance(positions, dict):
        return {}

    rebuilt: dict[str, Any] = {}
    for key, pos in positions.items():
        if isinstance(pos, dict):
            contract = pos.get("contract") or pos.get("symbol")
        else:
            contract = getattr(pos, "contract", None) or getattr(pos, "symbol", None)
        final_key = str(contract or key)
        if isinstance(pos, dict):
            pos.setdefault("contract", final_key)
            pos.setdefault("expiry", parse_contract_expiry(final_key))
        rebuilt[final_key] = pos

    exec_bot.positions = rebuilt
    return rebuilt


def format_positions_with_expiry(positions: dict[str, Any]) -> list[str]:
    return [format_expiry_tag(contract) for contract in positions.keys()]


def _extract_spot_ltp(latest_quotes: dict[str, Any], coin: str) -> float | None:
    raw = latest_quotes.get(coin)
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    ltp = getattr(raw, "ltp", None)
    if isinstance(ltp, (int, float)):
        return float(ltp)
    if isinstance(raw, dict):
        for k in ("ltp", "close", "price"):
            if raw.get(k) is not None:
                return float(raw[k])
    return None


def auto_close_open_positions(
    orch: Any,
    latest_quotes: dict[str, Any],
    reason: str = "SESSION_CUTOFF",
) -> list[dict[str, Any]]:
    exec_bot = getattr(orch, "exec_bot", None)
    if exec_bot is None:
        return []

    positions = normalize_positions_by_contract(exec_bot)
    if not positions:
        return []

    closed_records: list[dict[str, Any]] = []
    closed_log = getattr(exec_bot, "closed_trades", None)
    if not isinstance(closed_log, list):
        closed_log = []
        setattr(exec_bot, "closed_trades", closed_log)

    usd_inr_rate = float(getattr(orch, "usd_inr_rate", 85.0) or 85.0)
    latest_candles = getattr(orch, "latest_candles", {}) or {}
    has_premium_fn = callable(getattr(exec_bot, "current_premium_inr", None))
    has_close_fn = callable(getattr(exec_bot, "close_position", None))

    cash = float(getattr(exec_bot, "cash_balance", getattr(exec_bot, "cash", 0.0)) or 0.0)
    realized_pnl = 0.0

    for contract, pos in list(positions.items()):
        coin = contract.split("-")[0].upper() if "-" in contract else contract.upper()
        spot_ltp = _extract_spot_ltp(latest_quotes, coin)

        entry_prem = float(
            (pos.get("entry_premium_inr") or pos.get("premium") or 0.0)
            if isinstance(pos, dict)
            else (getattr(pos, "entry_premium_inr", 0.0) or getattr(pos, "premium", 0.0) or 0.0)
        )
        entry_cost = float(
            (pos.get("total_cost") or pos.get("cost") or entry_prem)
            if isinstance(pos, dict)
            else (getattr(pos, "total_cost", 0.0) or getattr(pos, "cost", 0.0) or entry_prem)
        )
        qty = float(
            (pos.get("quantity") or pos.get("lots") or 1.0)
            if isinstance(pos, dict)
            else (getattr(pos, "quantity", 1.0) or getattr(pos, "lots", 1.0) or 1.0)
        )

        if has_premium_fn and spot_ltp is not None:
            try:
                mark_prem = float(exec_bot.current_premium_inr(pos, spot_ltp, usd_inr_rate))
            except Exception:
                mark_prem = entry_prem
        else:
            mark_prem = entry_prem

        if has_close_fn:
            try:
                exec_bot.close_position(contract, mark_prem, reason, latest_candles.get(coin, ()))
                closed_records.append(
                    {
                        "contract": contract,
                        "expiry": parse_contract_expiry(contract),
                        "reason": reason,
                        "pnl": round((mark_prem * qty) - entry_cost, 2) if mark_prem else 0.0,
                        "closed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
                    }
                )
                continue
            except Exception as exc:
                print(f"[EOD close fallback {contract}] {exc}", flush=True)

        exit_val = round(mark_prem * qty, 2) if mark_prem > 0 else entry_cost
        pnl = round(exit_val - entry_cost, 2)
        cash += max(0.0, exit_val)
        realized_pnl += pnl
        record = {
            "contract": contract,
            "expiry": parse_contract_expiry(contract),
            "reason": reason,
            "pnl": pnl,
            "closed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        }
        closed_log.append(record)
        closed_records.append(record)
        positions.pop(contract, None)

    if not has_close_fn:
        if hasattr(exec_bot, "cash_balance"):
            exec_bot.cash_balance = round(cash, 2)
        if hasattr(exec_bot, "daily_profit_track"):
            exec_bot.daily_profit_track = round(
                float(getattr(exec_bot, "daily_profit_track", 0.0) or 0.0) + realized_pnl, 2
            )
    return closed_records


def summarize_session(orch: Any, session_id: str, extra_notes: list[str] | None = None) -> dict[str, Any]:
    exec_bot = getattr(orch, "exec_bot", None)
    positions = normalize_positions_by_contract(exec_bot) if exec_bot is not None else {}
    closed_trades = list(getattr(exec_bot, "closed_trades", []) or []) if exec_bot is not None else []
    wins = sum(1 for t in closed_trades if float(t.get("pnl", 0.0)) > 0)
    losses = sum(1 for t in closed_trades if float(t.get("pnl", 0.0)) < 0)
    net_pnl = round(sum(float(t.get("pnl", 0.0)) for t in closed_trades), 2)
    cash_left = float(getattr(exec_bot, "cash_balance", getattr(exec_bot, "cash", 0.0)) or 0.0) if exec_bot else 0.0
    trades_taken = int(getattr(exec_bot, "trades_taken", len(closed_trades) + len(positions)) or 0) if exec_bot else 0

    notes = list(extra_notes or [])
    if not notes:
        notes.append("Session completed with live CoinDCX candle polling and EOD square-off check.")

    return {
        "session_id": session_id,
        "generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "trades_taken": trades_taken,
        "wins": wins,
        "losses": losses,
        "net_pnl": net_pnl,
        "cash_left": round(cash_left, 2),
        "open_positions": positions,
        "closed_trades": closed_trades,
        "notes": notes,
    }


def render_eod_png(summary: dict[str, Any], out_path: str) -> str:
    width, height = 1080, 720
    img = Image.new("RGB", (width, height), color=(15, 20, 30))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default()

    draw.rectangle([24, 24, width - 24, 96], fill=(24, 34, 52), outline=(64, 156, 255), width=2)
    draw.text((44, 48), f"PULSAR EOD REPORT — {summary['session_id']}", fill=(240, 246, 255), font=font)
    draw.text((780, 52), summary["generated_utc"], fill=(150, 175, 205), font=font)

    metrics = [
        ("TRADES TAKEN", str(summary["trades_taken"])),
        ("W / L", f"{summary['wins']} / {summary['losses']}"),
        ("NET PNL", f"INR {summary['net_pnl']:+,.2f}"),
        ("CASH LEFT", f"INR {summary['cash_left']:,.2f}"),
    ]
    box_w = 236
    for idx, (label, val) in enumerate(metrics):
        x0 = 24 + idx * (box_w + 28)
        draw.rectangle([x0, 120, x0 + box_w, 225], fill=(22, 30, 45), outline=(52, 70, 98), width=1)
        draw.text((x0 + 16, 138), label, fill=(140, 165, 195), font=font)
        color = (72, 220, 145) if "NET PNL" in label and summary["net_pnl"] >= 0 else (245, 248, 252)
        if "NET PNL" in label and summary["net_pnl"] < 0:
            color = (255, 105, 105)
        draw.text((x0 + 16, 176), val, fill=color, font=font)

    draw.rectangle([24, 252, width - 24, 505], fill=(20, 27, 40), outline=(52, 70, 98), width=1)
    draw.text((44, 270), "CLOSED & AUTO-SQUARED-OFF CONTRACTS (WITH EXPIRY)", fill=(130, 195, 255), font=font)
    y = 304
    for trade in summary["closed_trades"][-8:]:
        tag = format_expiry_tag(str(trade.get("contract", "UNKNOWN")))
        line = f"- {tag} | {trade.get('reason', 'CLOSED')} | PnL: INR {float(trade.get('pnl', 0.0)):+,.2f}"
        draw.text((44, y), line[:115], fill=(225, 232, 242), font=font)
        y += 23
    if not summary["closed_trades"]:
        draw.text((44, 304), "- No trades closed during this session.", fill=(165, 178, 196), font=font)

    draw.rectangle([24, 530, width - 24, height - 24], fill=(20, 27, 40), outline=(52, 70, 98), width=1)
    draw.text((44, 548), "WHAT HAPPENED", fill=(255, 200, 90), font=font)
    y = 582
    for note in summary["notes"][-4:]:
        draw.text((44, y), f"- {note}"[:115], fill=(215, 224, 236), font=font)
        y += 24

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def send_telegram_text(token: str, chat_id: str, text: str) -> bool:
    if not token or not chat_id:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=15,
        )
        print(f"[TELEGRAM] TEXT HTTP {resp.status_code}", flush=True)
        return resp.ok
    except Exception as exc:
        print(f"[TELEGRAM] TEXT ERROR -> {exc}", flush=True)
        return False


def send_telegram_photo(token: str, chat_id: str, photo_path: str, caption: str = "") -> bool:
    if not token or not chat_id or not os.path.isfile(photo_path):
        return False
    try:
        with open(photo_path, "rb") as fh:
            resp = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data={"chat_id": chat_id, "caption": caption[:1024]},
                files={"photo": (os.path.basename(photo_path), fh, "image/png")},
                timeout=30,
            )
        print(f"[TELEGRAM] PHOTO HTTP {resp.status_code}", flush=True)
        return resp.ok
    except Exception as exc:
        print(f"[TELEGRAM] PHOTO ERROR -> {exc}", flush=True)
        return False

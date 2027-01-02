from __future__ import annotations

import os
import re
import textwrap
import time
from datetime import datetime, timezone
from typing import Any

import requests
from PIL import Image, ImageDraw, ImageFont

CANDLES_URL = "https://public.coindcx.com/market_data/candles/"
OPTIONS_TICKERS_URL = "https://public.coindcx.com/market_data/v3/options/tickers"
OPTIONS_BOOK_URL_TMPL = "https://public.coindcx.com/market_data/v3/orderbook/{symbol}/20"
DEFAULT_PAIRS = {
    "BTC": "B-BTC_USDT",
    "ETH": "B-ETH_USDT",
    "SOL": "B-SOL_USDT",
}
EXPIRY_RE = re.compile(r"-(\d{2}[A-Z]{3}\d{2})-")
SYMBOL_RE = re.compile(r"contract_symbol='([^']+)'")
STALE_TS_MS = 1766788200000
_OPTIONS_CACHE: dict[str, Any] = {"ts": 0.0, "fetched_epoch": 0.0, "rows": [], "logged_sample": False}
_DEPTH_CACHE: dict[str, tuple[float, float, float]] = {}
_CONTRACT_QUOTE_CACHE: dict[str, dict[str, float]] = {}


def _trade_field(trade: Any, *names: str, default: Any = None) -> Any:
    if isinstance(trade, dict):
        for name in names:
            if name in trade and trade[name] is not None:
                return trade[name]
        return default
    for name in names:
        val = getattr(trade, name, None)
        if val is not None:
            return val
    return default


def _trade_pnl(trade: Any) -> float:
    raw = _trade_field(trade, "net_pnl_inr", "realized_pnl_inr", "pnl_inr", "pnl", default=0.0)
    try:
        return float(raw or 0.0)
    except (TypeError, ValueError):
        return 0.0


def extract_contract_symbol(contract_or_pos: Any) -> str:
    if isinstance(contract_or_pos, dict):
        raw = (
            contract_or_pos.get("contract_symbol")
            or contract_or_pos.get("contract")
            or contract_or_pos.get("symbol")
            or ""
        )
        return extract_contract_symbol(raw)
    if contract_or_pos is not None and not isinstance(contract_or_pos, str):
        sym = getattr(contract_or_pos, "contract_symbol", None) or getattr(contract_or_pos, "symbol", None)
        if sym:
            return str(sym).upper()
    text = str(contract_or_pos or "").strip()
    match = SYMBOL_RE.search(text)
    if match:
        return match.group(1).upper()
    return text.upper()


def _extract_contract_quotes(contract_or_sym: Any) -> tuple[float, float, float, float]:
    if contract_or_sym is None or isinstance(contract_or_sym, str):
        return 0.0, 0.0, 0.0, 0.0

    def _num(obj: Any, keys: tuple[str, ...]) -> float:
        for k in keys:
            raw = obj.get(k) if isinstance(obj, dict) else getattr(obj, k, None)
            if raw is None or raw == "":
                continue
            try:
                val = float(raw)
                if val > 0:
                    return val
            except (TypeError, ValueError):
                continue
        return 0.0

    bid = _num(contract_or_sym, ("bid_usd", "best_bid_usd", "best_bid", "last_bid_usd"))
    ask = _num(contract_or_sym, ("ask_usd", "best_ask_usd", "best_ask", "last_ask_usd", "premium_usd"))
    mark = _num(contract_or_sym, ("mark_usd", "mark_price", "last_mark_usd", "premium_usd"))
    lot = _num(contract_or_sym, ("lot_size", "contract_size"))
    return bid, ask, mark, lot


def cache_contract_quote(
    contract_or_sym: Any,
    bid_usd: float | None = None,
    ask_usd: float | None = None,
    mark_usd: float | None = None,
    lot_size: float | None = None,
) -> dict[str, float]:
    """Save the latest non-zero bid/ask/mark/lot_size per contract symbol for exit mark lookups."""
    symbol = extract_contract_symbol(contract_or_sym)
    if not symbol:
        return {}
    c_bid, c_ask, c_mark, c_lot = _extract_contract_quotes(contract_or_sym)
    prev = _CONTRACT_QUOTE_CACHE.get(symbol, {})
    bid = float(bid_usd or 0.0) or c_bid or float(prev.get("best_bid_usd") or 0.0)
    ask = float(ask_usd or 0.0) or c_ask or float(prev.get("best_ask_usd") or 0.0)
    mark = float(mark_usd or 0.0) or c_mark or float(prev.get("mark_usd") or 0.0)
    lot = float(lot_size or 0.0) or c_lot or float(prev.get("lot_size") or 0.0) or 1.0
    if bid > 0.0 or ask > 0.0 or mark > 0.0:
        entry = {
            "best_bid_usd": bid,
            "best_ask_usd": ask,
            "mark_usd": mark,
            "lot_size": lot,
            "timestamp_ms": float(int(time.time() * 1000)),
        }
        _CONTRACT_QUOTE_CACHE[symbol] = entry
        return entry
    return prev


def get_cached_contract_quote(contract_or_sym: Any) -> dict[str, float]:
    symbol = extract_contract_symbol(contract_or_sym)
    return dict(_CONTRACT_QUOTE_CACHE.get(symbol, {})) if symbol else {}


def _load_font(size: int) -> ImageFont.ImageFont:
    candidates = (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    )
    for path in candidates:
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def sanitize_timestamp_ms(ts: Any, fallback_ms: int | None = None) -> int:
    now_ms = int(fallback_ms if fallback_ms is not None else time.time() * 1000)
    try:
        val = int(ts)
    except (TypeError, ValueError):
        return now_ms
    if val <= 0 or val == STALE_TS_MS or val == STALE_TS_MS // 1000:
        return now_ms
    return val * 1000 if val < 10_000_000_000 else val


def parse_contract_expiry(contract: Any, now_utc: datetime | None = None) -> dict[str, Any]:
    symbol = extract_contract_symbol(contract)
    now = now_utc or datetime.now(timezone.utc)
    match = EXPIRY_RE.search(symbol)
    if not match:
        return {"expiry_code": "N/A", "expiry_iso": "N/A", "hours_left": None, "dte": None}
    code = match.group(1)
    try:
        exp_dt = datetime.strptime(code, "%d%b%y").replace(hour=17, minute=30, second=0, tzinfo=timezone.utc)
        delta_hours = round((exp_dt - now).total_seconds() / 3600.0, 1)
        dte = max(0, (exp_dt.date() - now.date()).days)
        return {"expiry_code": code, "expiry_iso": exp_dt.strftime("%Y-%m-%d"), "hours_left": delta_hours, "dte": dte}
    except ValueError:
        return {"expiry_code": code, "expiry_iso": code, "hours_left": None, "dte": None}


def format_expiry_tag(contract: Any) -> str:
    symbol = extract_contract_symbol(contract)
    info = parse_contract_expiry(symbol)
    if info["hours_left"] is None:
        return f"{symbol} (exp: {info['expiry_iso']})"
    return f"{symbol} (exp: {info['expiry_iso']}, {info['hours_left']:.1f}h)"


def _norm_sym(sym: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(sym or "").upper())


def _extract_row_ts_ms(row: dict[str, Any], fallback_ms: int) -> int:
    for key in ("timestamp_ms", "ts_ms", "updated_at_ms", "timestamp", "ts", "time"):
        raw = row.get(key)
        if raw is None or raw == "":
            continue
        try:
            val = float(raw)
            if val <= 0:
                continue
            if val < 10_000_000_000:
                val *= 1000.0
            ts_int = int(val)
            if ts_int != STALE_TS_MS:
                return ts_int
        except (TypeError, ValueError):
            continue
    return fallback_ms


def _parse_side_levels(side_obj: Any, is_ask: bool) -> float:
    prices: list[float] = []
    if isinstance(side_obj, dict):
        for k in side_obj.keys():
            try:
                p = float(k)
                if p > 0:
                    prices.append(p)
            except (TypeError, ValueError):
                continue
    elif isinstance(side_obj, list):
        for item in side_obj:
            if isinstance(item, (list, tuple)) and item:
                try:
                    p = float(item[0])
                    if p > 0:
                        prices.append(p)
                except (TypeError, ValueError):
                    continue
            elif isinstance(item, dict):
                for k in ("price", "p", "rate"):
                    if item.get(k) is not None:
                        try:
                            p = float(item[k])
                            if p > 0:
                                prices.append(p)
                                break
                        except (TypeError, ValueError):
                            pass
    if not prices:
        return 0.0
    return min(prices) if is_ask else max(prices)


def _fetch_depth_bid_ask(symbol: str, ttl_seconds: float = 15.0) -> tuple[float, float]:
    if not symbol:
        return 0.0, 0.0
    now_mono = time.monotonic()
    cached = _DEPTH_CACHE.get(symbol)
    if cached and (now_mono - cached[0]) <= ttl_seconds:
        return cached[1], cached[2]
    bid = 0.0
    ask = 0.0
    for candidate_sym in (symbol, symbol.replace("-", "_")):
        try:
            url = OPTIONS_BOOK_URL_TMPL.format(symbol=candidate_sym)
            resp = requests.get(url, timeout=4.0)
            if not resp.ok:
                continue
            payload = resp.json()
            if not isinstance(payload, dict):
                continue
            book = payload.get("data") if isinstance(payload.get("data"), dict) else payload
            bid = _parse_side_levels(book.get("bids") or book.get("buy"), is_ask=False)
            ask = _parse_side_levels(book.get("asks") or book.get("sell"), is_ask=True)
            if bid > 0.0 or ask > 0.0:
                break
        except Exception:
            continue
    _DEPTH_CACHE[symbol] = (now_mono, bid, ask)
    return bid, ask


def fetch_option_book_quote(contract_or_sym: Any, ttl_seconds: float = 15.0) -> dict[str, Any]:
    """CoinDCX options ticker + depth lookup with OptionContract and cached quote fallback."""
    symbol = extract_contract_symbol(contract_or_sym)
    target = _norm_sym(symbol)
    c_bid, c_ask, c_mark, c_lot = _extract_contract_quotes(contract_or_sym)
    if c_bid > 0.0 or c_ask > 0.0 or c_mark > 0.0:
        cache_contract_quote(symbol, bid_usd=c_bid, ask_usd=c_ask, mark_usd=c_mark, lot_size=c_lot)
    cached_q = _CONTRACT_QUOTE_CACHE.get(symbol, {})
    fb_bid = c_bid or float(cached_q.get("best_bid_usd") or 0.0)
    fb_ask = c_ask or float(cached_q.get("best_ask_usd") or 0.0)
    fb_mark = c_mark or float(cached_q.get("mark_usd") or 0.0)
    fb_lot = c_lot or float(cached_q.get("lot_size") or 0.0)

    now_mono = time.monotonic()
    now_epoch = time.time()
    now_ms = int(now_epoch * 1000)

    rows = _OPTIONS_CACHE.get("rows") or []
    fetched_epoch = float(_OPTIONS_CACHE.get("fetched_epoch") or now_epoch)
    if (now_mono - float(_OPTIONS_CACHE.get("ts") or 0.0)) > ttl_seconds or not rows:
        try:
            resp = requests.get(OPTIONS_TICKERS_URL, timeout=6.0)
            if resp.ok:
                payload = resp.json()
                fetched = (
                    payload
                    if isinstance(payload, list)
                    else (payload.get("data") or payload.get("tickers") or [] if isinstance(payload, dict) else [])
                )
                if isinstance(fetched, list) and fetched:
                    rows = fetched
                    fetched_epoch = time.time()
                    _OPTIONS_CACHE["rows"] = rows
                    _OPTIONS_CACHE["fetched_epoch"] = fetched_epoch
                    _OPTIONS_CACHE["ts"] = time.monotonic()
                    if not _OPTIONS_CACHE.get("logged_sample"):
                        sample = rows[0] if isinstance(rows[0], dict) else {}
                        print(
                            f"[BOOK-SAMPLE] count={len(rows)} keys={sorted(sample.keys())} "
                            f"sample_sym={sample.get('instrument_name') or sample.get('symbol') or sample.get('pair')}",
                            flush=True,
                        )
                        _OPTIONS_CACHE["logged_sample"] = True
        except Exception:
            pass

    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_sym = (
            row.get("instrument_name")
            or row.get("contract_symbol")
            or row.get("symbol")
            or row.get("pair")
            or ""
        )
        if _norm_sym(raw_sym) != target:
            continue

        def _f(*keys: str) -> float:
            for k in keys:
                v = row.get(k)
                if v is None or v == "":
                    continue
                if isinstance(v, dict):
                    for sub_k in ("price", "rate", "value", "usd"):
                        if v.get(sub_k) is not None:
                            try:
                                val = float(v[sub_k])
                                if val > 0:
                                    return val
                            except (TypeError, ValueError):
                                pass
                    continue
                try:
                    val = float(v)
                    if val > 0:
                        return val
                except (TypeError, ValueError):
                    pass
            return 0.0

        bid = _f("best_bid", "best_bid_price", "bid_price", "bid", "buy_price")
        ask = _f("best_ask", "best_ask_price", "ask_price", "ask", "sell_price")
        mark = _f("mark_price", "mark", "last_price", "ltp", "index_price")
        lot = _f("lot_size", "contract_size", "min_qty", "qty_step") or fb_lot or 1.0
        ts_ms = _extract_row_ts_ms(row, int(fetched_epoch * 1000))
        age_sec = max(0.0, round(now_epoch - (ts_ms / 1000.0), 2))

        source = "coindcx_book"
        if bid <= 0.0 and ask <= 0.0:
            depth_bid, depth_ask = _fetch_depth_bid_ask(symbol, ttl_seconds=ttl_seconds)
            if depth_bid > 0.0 or depth_ask > 0.0:
                bid = depth_bid
                ask = depth_ask
                source = "coindcx_orderbook"
            elif fb_bid > 0.0 or fb_ask > 0.0:
                bid = fb_bid
                ask = fb_ask if fb_ask > 0.0 else fb_mark
                mark = mark or fb_mark
                source = "contract_book"
            elif mark > 0.0:
                source = "coindcx_mark_only"
            elif fb_mark > 0.0:
                mark = fb_mark
                source = "contract_mark_only"
            else:
                source = "empty_book"

        if bid > 0.0 or ask > 0.0 or mark > 0.0:
            cache_contract_quote(symbol, bid_usd=bid, ask_usd=ask, mark_usd=mark, lot_size=lot)

        return {
            "symbol": symbol,
            "best_bid_usd": bid,
            "best_ask_usd": ask,
            "mark_usd": mark,
            "lot_size": lot,
            "timestamp_ms": ts_ms,
            "age_sec": age_sec,
            "source": source,
        }

    if fb_bid > 0.0 or fb_ask > 0.0 or fb_mark > 0.0:
        return {
            "symbol": symbol,
            "best_bid_usd": fb_bid,
            "best_ask_usd": fb_ask if fb_ask > 0.0 else fb_mark,
            "mark_usd": fb_mark or fb_ask,
            "lot_size": fb_lot or 1.0,
            "timestamp_ms": now_ms,
            "age_sec": 0.0,
            "source": "contract_book",
        }

    return {
        "symbol": symbol,
        "best_bid_usd": 0.0,
        "best_ask_usd": 0.0,
        "mark_usd": 0.0,
        "lot_size": 0.0,
        "timestamp_ms": now_ms,
        "age_sec": 0.0,
        "source": "fallback",
    }


def fetch_live_candles_with_retry(
    symbol: str,
    interval: str = "1m",
    limit: int = 50,
    timeout: float = 10.0,
    retries: int = 2,
) -> list[dict[str, Any]]:
    pair = DEFAULT_PAIRS.get(symbol.upper(), f"B-{symbol.upper()}_USDT")
    params = {"pair": pair, "interval": interval, "limit": min(max(int(limit), 1), 1000)}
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
        symbol = extract_contract_symbol(pos) or extract_contract_symbol(key)
        if isinstance(pos, dict):
            pos.setdefault("contract", symbol)
            pos.setdefault("expiry", parse_contract_expiry(symbol))
        rebuilt[symbol] = pos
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


def _read_cash(exec_bot: Any, fallback_initial: float = 100000.0) -> float:
    for attr in ("cash_balance", "cash_inr", "available_cash_inr", "cash"):
        val = getattr(exec_bot, attr, None)
        if isinstance(val, (int, float)):
            return float(val)
    return float(fallback_initial)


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
    initial_cap = float(
        getattr(getattr(getattr(orch, "cfg", None), "pulsar", None), "initial_capital_inr", 100000.0)
        or 100000.0
    )
    cash = _read_cash(exec_bot, fallback_initial=initial_cap)
    realized_pnl = 0.0

    for contract, pos in list(positions.items()):
        symbol = extract_contract_symbol(contract)
        coin = symbol.split("-")[0].upper() if "-" in symbol else symbol.upper()
        spot_ltp = _extract_spot_ltp(latest_quotes, coin)
        entry_prem = float(
            (pos.get("entry_premium_inr") or pos.get("premium") or 0.0)
            if isinstance(pos, dict)
            else (getattr(pos, "entry_premium_inr", 0.0) or getattr(pos, "premium", 0.0) or 0.0)
        )
        entry_cost = float(
            (pos.get("total_cost_inr") or pos.get("total_cost") or pos.get("cost") or entry_prem)
            if isinstance(pos, dict)
            else (
                getattr(pos, "total_cost_inr", 0.0)
                or getattr(pos, "total_cost", 0.0)
                or getattr(pos, "cost", 0.0)
                or entry_prem
            )
        )
        qty = float(
            (pos.get("quantity") or pos.get("lots") or 1.0)
            if isinstance(pos, dict)
            else (getattr(pos, "quantity", 1.0) or getattr(pos, "lots", 1.0) or 1.0)
        )

        book = fetch_option_book_quote(symbol)
        if book.get("best_bid_usd", 0.0) > 0:
            mark_prem = round(float(book["best_bid_usd"]) * usd_inr_rate, 2)
        elif isinstance(pos, dict) and float(pos.get("mark_premium_inr") or 0.0) > 0:
            mark_prem = float(pos["mark_premium_inr"])
        elif has_premium_fn and spot_ltp is not None:
            mark_prem = float(exec_bot.current_premium_inr(pos, spot_ltp, usd_inr_rate))
        else:
            mark_prem = entry_prem

        if has_close_fn:
            try:
                exec_bot.close_position(symbol, mark_prem, reason, latest_candles.get(coin, ()))
                if symbol not in positions and not any(extract_contract_symbol(t) == symbol for t in closed_log):
                    closed_records.append({"contract": symbol, "reason": reason})
                continue
            except Exception:
                try:
                    exec_bot.close_position(coin, mark_prem, reason, latest_candles.get(coin, ()))
                    if symbol not in positions and not any(extract_contract_symbol(t) == symbol for t in closed_log):
                        closed_records.append({"contract": symbol, "reason": reason})
                    continue
                except Exception as exc:
                    print(f"[EOD close fallback {symbol}] {exc}", flush=True)

        exit_val = round(mark_prem * qty, 2) if mark_prem > 0 else entry_cost
        pnl = round(exit_val - entry_cost, 2)
        cash += max(0.0, exit_val)
        realized_pnl += pnl
        record = {
            "contract": symbol,
            "expiry": parse_contract_expiry(symbol),
            "reason": reason,
            "pnl": pnl,
            "closed_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        }
        closed_log.append(record)
        closed_records.append(record)
        positions.pop(contract, None)

    if not has_close_fn:
        for attr in ("cash_balance", "cash_inr", "available_cash_inr"):
            if hasattr(exec_bot, attr) and float(getattr(exec_bot, attr, 0.0) or 0.0) <= 0.0:
                setattr(exec_bot, attr, round(cash, 2))
        if hasattr(exec_bot, "realized_pnl_inr") and float(getattr(exec_bot, "realized_pnl_inr", 0.0) or 0.0) == 0.0:
            exec_bot.realized_pnl_inr = round(realized_pnl, 2)
    return closed_records


def summarize_session(orch: Any, session_id: str, extra_notes: list[str] | None = None) -> dict[str, Any]:
    exec_bot = getattr(orch, "exec_bot", None)
    positions = normalize_positions_by_contract(exec_bot) if exec_bot is not None else {}
    closed_trades = list(getattr(exec_bot, "closed_trades", []) or []) if exec_bot is not None else []
    pnls = [_trade_pnl(t) for t in closed_trades]
    wins = sum(1 for p in pnls if p > 0)
    losses = sum(1 for p in pnls if p < 0)
    realized_attr = getattr(exec_bot, "realized_pnl_inr", None) if exec_bot is not None else None
    net_pnl = round(float(realized_attr), 2) if (isinstance(realized_attr, (int, float)) and float(realized_attr) != 0.0) else round(sum(pnls), 2)
    initial_cap = float(getattr(getattr(getattr(orch, "cfg", None), "pulsar", None), "initial_capital_inr", 100000.0) or 100000.0)
    cash_left = _read_cash(exec_bot, fallback_initial=initial_cap) if exec_bot is not None else initial_cap
    trades_taken = int(getattr(exec_bot, "trades_taken", len(closed_trades) + len(positions)) or 0) if exec_bot else 0
    notes = list(extra_notes or []) or ["Session completed with live CoinDCX candle polling and EOD square-off check."]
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
    width, height = 1240, 760
    img = Image.new("RGB", (width, height), color=(15, 20, 30))
    draw = ImageDraw.Draw(img)
    title_font = _load_font(24)
    label_font = _load_font(17)
    value_font = _load_font(26)
    body_font = _load_font(16)

    draw.rectangle([24, 24, width - 24, 98], fill=(24, 34, 52), outline=(64, 156, 255), width=2)
    draw.text((44, 48), f"PULSAR EOD — {summary['session_id']}", fill=(240, 246, 255), font=title_font)
    ts_text = str(summary["generated_utc"])
    ts_bbox = draw.textbbox((0, 0), ts_text, font=label_font)
    draw.text((width - 44 - (ts_bbox[2] - ts_bbox[0]), 52), ts_text, fill=(150, 175, 205), font=label_font)

    metrics = [
        ("TRADES TAKEN", str(summary["trades_taken"])),
        ("W / L", f"{summary['wins']} / {summary['losses']}"),
        ("NET PNL", f"INR {summary['net_pnl']:+,.2f}"),
        ("CASH LEFT", f"INR {summary['cash_left']:,.2f}"),
    ]
    gap = 24
    box_w = (width - 48 - gap * 3) // 4
    for idx, (label, val) in enumerate(metrics):
        x0 = 24 + idx * (box_w + gap)
        draw.rectangle([x0, 122, x0 + box_w, 232], fill=(22, 30, 45), outline=(52, 70, 98), width=1)
        draw.text((x0 + 18, 138), label, fill=(140, 165, 195), font=label_font)
        color = (72, 220, 145) if "NET PNL" in label and summary["net_pnl"] >= 0 else (245, 248, 252)
        if "NET PNL" in label and summary["net_pnl"] < 0:
            color = (255, 105, 105)
        draw.text((x0 + 18, 178), val, fill=color, font=value_font)

    draw.rectangle([24, 256, width - 24, 514], fill=(20, 27, 40), outline=(52, 70, 98), width=1)
    draw.text((44, 274), "CLOSED & AUTO-SQUARED-OFF CONTRACTS", fill=(130, 195, 255), font=label_font)
    y = 312
    for trade in summary["closed_trades"][-7:]:
        raw_contract = _trade_field(trade, "contract_symbol", "contract", "symbol", default="UNKNOWN")
        reason = _trade_field(trade, "exit_reason", "reason", "status", default="CLOSED")
        pnl = _trade_pnl(trade)
        draw.text((44, y), f"• {format_expiry_tag(raw_contract)}  |  {reason}  |  PnL: INR {pnl:+,.2f}", fill=(225, 232, 242), font=body_font)
        y += 28
    if not summary["closed_trades"]:
        draw.text((44, 312), "• No trades closed during this session.", fill=(165, 178, 196), font=body_font)

    draw.rectangle([24, 538, width - 24, height - 24], fill=(20, 27, 40), outline=(52, 70, 98), width=1)
    draw.text((44, 556), "WHAT HAPPENED", fill=(255, 200, 90), font=label_font)
    y = 590
    for note in summary["notes"][-3:]:
        for wrapped in textwrap.wrap(f"• {note}", width=118)[:2]:
            if y > height - 46:
                break
            draw.text((44, y), wrapped, fill=(215, 224, 236), font=body_font)
            y += 24

    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    img.save(out_path, format="PNG")
    return out_path


def _telegram_targets(chat_ids: str | list[str] | tuple[str, ...]) -> list[str]:
    raw_items: list[str] = []
    if isinstance(chat_ids, str):
        raw_items = [part.strip() for part in re.split(r"[\s,;]+", chat_ids) if part.strip()]
    else:
        for item in chat_ids:
            if item:
                raw_items.extend(part.strip() for part in re.split(r"[\s,;]+", str(item)) if part.strip())
    seen: list[str] = []
    for item in raw_items:
        if item not in seen:
            seen.append(item)
    return seen


def send_telegram_text(token: str, chat_id: str | list[str] | tuple[str, ...], text: str) -> bool:
    targets = _telegram_targets(chat_id)
    if not token or not targets:
        return False
    any_ok = False
    for target in targets:
        try:
            resp = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={"chat_id": target, "text": text},
                timeout=15,
            )
            print(f"[TELEGRAM] TEXT {target} HTTP {resp.status_code}", flush=True)
            if resp.ok:
                any_ok = True
        except Exception as exc:
            print(f"[TELEGRAM] TEXT {target} ERROR -> {exc}", flush=True)
    return any_ok


def send_telegram_photo(
    token: str,
    chat_id: str | list[str] | tuple[str, ...],
    photo_path: str,
    caption: str = "",
) -> bool:
    targets = _telegram_targets(chat_id)
    if not token or not targets or not os.path.isfile(photo_path):
        return False
    any_ok = False
    for target in targets:
        try:
            with open(photo_path, "rb") as fh:
                resp = requests.post(
                    f"https://api.telegram.org/bot{token}/sendPhoto",
                    data={"chat_id": target, "caption": caption[:1024]},
                    files={"photo": (os.path.basename(photo_path), fh, "image/png")},
                    timeout=30,
                )
            print(f"[TELEGRAM] PHOTO {target} HTTP {resp.status_code}", flush=True)
            if resp.ok:
                any_ok = True
        except Exception as exc:
            print(f"[TELEGRAM] PHOTO {target} ERROR -> {exc}", flush=True)
    return any_ok

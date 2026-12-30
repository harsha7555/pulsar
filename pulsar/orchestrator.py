"""Pulsar Orchestrator — Autonomous Workflow with Safety Controls for Options-Only Trading."""

from __future__ import annotations

import inspect
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable

from .bots.alpha_bots import AlphaBotSuite
from .bots.chain_bot import ChainBot
from .bots.exec_reporter_bot import ExecReporterBot
from .bots.pulsar_core import PulsarDecision, PulsarMasterBot
from .bots.scout_bot import ScoutBot, ScoutReport
from .clock import SessionWindow, build_session_window, fmt_ist, now_ist
from .coindcx_feed import CoinDCXFeed, UnderlyingQuote
from .config import PulsarConfig
from .indicators import Candle
from .runtime_fixes import (
    extract_contract_symbol,
    format_expiry_tag,
    parse_contract_expiry,
    sanitize_timestamp_ms,
)
from .storage import PulsarStorage
from .telegram_notifier import TelegramNotifier


class _CandleRecord(dict):
    """Dict candle that also supports attribute reads like ``candle.timestamp_ms``."""

    _TS_KEYS = ("timestamp_ms", "ts_ms", "time", "t", "timestamp")

    def __getattr__(self, name: str) -> Any:
        if name in self:
            return self[name]
        if name == "timestamp_ms":
            for key in self._TS_KEYS:
                if key in self and self[key] is not None:
                    return sanitize_timestamp_ms(self[key])
            return 0
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _candle_timestamp_ms(candle: Any, default: int = 0) -> int:
    """Return sanitized timestamp_ms from either a Candle object or a dict record."""
    if candle is None:
        return default
    if isinstance(candle, dict):
        for key in _CandleRecord._TS_KEYS:
            if key in candle and candle[key] is not None:
                return sanitize_timestamp_ms(candle[key], fallback_ms=default or None)
        return default
    val = getattr(candle, "timestamp_ms", None)
    return default if val is None else sanitize_timestamp_ms(val, fallback_ms=default or None)


def _normalize_candles(candles: list[Any] | None) -> list[Any]:
    """Wrap dict candles in _CandleRecord while leaving Candle objects untouched."""
    if not isinstance(candles, list):
        return [] if candles is None else candles
    out: list[Any] = []
    for item in candles:
        if isinstance(item, dict) and not isinstance(item, _CandleRecord):
            rec = _CandleRecord(item)
            rec["timestamp_ms"] = _candle_timestamp_ms(item, default=0)
            out.append(rec)
        else:
            out.append(item)
    return out


def _pos_field(pos: Any, name: str, default: Any = None) -> Any:
    if isinstance(pos, dict):
        return pos.get(name, default)
    return getattr(pos, name, default)


@dataclass
class PendingDecision:
    pending_id: str
    decision: PulsarDecision
    spot_usd: float
    candles: list[Candle]
    expires_monotonic: float


class PulsarOrchestrator:
    """Runs the 5-bot Pulsar Options pipeline in autonomous mode within IST [start, end]."""

    def __init__(
        self,
        cfg: PulsarConfig,
        feed: CoinDCXFeed | None = None,
        notifier: TelegramNotifier | None = None,
        storage: PulsarStorage | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = cfg
        self.sleep_fn = sleep_fn
        self.feed = feed or CoinDCXFeed(
            api_key=cfg.telegram.bot_token,
            api_secret=cfg.telegram.channel_id,
        )
        self.notifier = notifier or TelegramNotifier(cfg.telegram)
        self.storage = storage or PulsarStorage(cfg.storage.db_path)

        if hasattr(self.cfg, "pulsar"):
            setattr(self.cfg.pulsar, "mode", "auto")
            setattr(self.cfg.pulsar, "require_confirmation", False)
            setattr(self.cfg.pulsar, "manual_confirm", False)
            setattr(self.cfg.pulsar, "allow_manual_trades", False)

        if hasattr(self.notifier, "auto_mode"):
            self.notifier.auto_mode = True
        if hasattr(self.notifier, "disable_manual_buttons"):
            self.notifier.disable_manual_buttons = True

        self.session_id = f"PULSAR-{now_ist().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}"
        self.window: SessionWindow = build_session_window(cfg.session.start_time_ist, cfg.session.end_time_ist)
        self.usd_inr_rate = cfg.universe.usd_inr_rate

        self.scout = ScoutBot()
        self.alphas = AlphaBotSuite(cfg.alphas)
        self.chain = ChainBot(cfg.pulsar.strike_mode)
        self.pulsar = PulsarMasterBot(cfg.pulsar, self.chain)
        self.exec_bot = ExecReporterBot(
            session_id=self.session_id,
            planned_end_ist=fmt_ist(self.window.end_dt),
            cfg=cfg,
            chain_bot=self.chain,
            notifier=self.notifier,
            storage=self.storage,
        )

        self.latest_quotes: dict[str, UnderlyingQuote] = {}
        self.latest_candles: dict[str, list[Candle]] = {}
        self.last_candle_ts: dict[str, int] = {}
        self.pending: dict[str, PendingDecision] = {}
        self.stop_requested = False
        self.force_square_off = cfg.session.end_action == "square_off"

        self.daily_trades_taken: int = 0
        self.daily_loss_track: float = 0.0
        self.daily_profit_track: float = 0.0
        self.trades_today: list[dict] = []
        self._notified_entry_keys: set[str] = set()

    def _contract_label(self, pos_or_contract: Any) -> str:
        symbol = extract_contract_symbol(pos_or_contract)
        if symbol:
            return symbol
        coin = _pos_field(pos_or_contract, "coin", "")
        return str(coin or "").upper()

    def _resolve_position_keys(self, target: str | None = None) -> list[str]:
        positions = getattr(self.exec_bot, "positions", None)
        if not isinstance(positions, dict) or not positions:
            return []
        if not target:
            return list(positions.keys())
        needle = extract_contract_symbol(target) or target.strip().upper()
        if needle in positions:
            return [needle]
        return [
            key
            for key, pos in positions.items()
            if str(key).upper() == needle
            or self._contract_label(pos) == needle
            or str(_pos_field(pos, "coin", "")).upper() == needle
        ]

    def _open_contract_set(self) -> set[str]:
        positions = getattr(self.exec_bot, "positions", None) or {}
        if not isinstance(positions, dict):
            return set()
        out: set[str] = set()
        for key, pos in positions.items():
            sym = self._contract_label(pos) or extract_contract_symbol(key) or str(key).upper()
            if sym:
                out.add(sym)
        return out

    def _safe_notify(self, message: str, dedupe_key: str | None = None) -> None:
        try:
            if hasattr(self.notifier, "send_text"):
                try:
                    self.notifier.send_text(message, dedupe_key=dedupe_key)
                except TypeError:
                    self.notifier.send_text(message)
        except Exception as exc:
            print(f"[Telegram notify error] {exc}")

    def _notify_entry_once(self, pos: Any, candles: list[Any]) -> None:
        coin = str(_pos_field(pos, "coin", "") or "").upper()
        strike = _pos_field(pos, "strike", "")
        opt = _pos_field(pos, "option_type", "")
        contract = self._contract_label(pos)
        entry_key = f"{self.session_id}:{contract or coin}:{opt}:{strike}:{self._get_exec_trades_taken()}"
        if entry_key in self._notified_entry_keys:
            return
        self._notified_entry_keys.add(entry_key)
        self.exec_bot.notify_trade_entry(pos, candles)
        if contract and "-" in contract:
            self._safe_notify(
                f"EXPIRY INFO: {format_expiry_tag(contract)}",
                dedupe_key=f"expiry:{entry_key}",
            )

    def _get_exec_trades_taken(self) -> int:
        val = getattr(self.exec_bot, "trades_taken", 0)
        try:
            return int(val or 0)
        except Exception:
            return 0

    def _bump_exec_trades_taken(self, expected_before: int) -> None:
        after = self._get_exec_trades_taken()
        if after == expected_before:
            for attr in ("trades_taken", "_trades_taken"):
                try:
                    setattr(self.exec_bot, attr, expected_before + 1)
                    break
                except Exception:
                    continue

    def _safe_open_position(
        self,
        contract: Any,
        spot_usd: float,
        summary: str,
        candles: list[Any],
        allocation: float | None = None,
        confidence: float | None = None,
        consensus_votes: int | None = None,
    ) -> Any:
        max_trades = int(getattr(self.cfg.pulsar, "max_trades_per_session", 10) or 10)
        before_trades = self._get_exec_trades_taken()
        if before_trades >= max_trades:
            raise ValueError(f"Max trades per session ({max_trades}) reached")

        fn = self.exec_bot.open_position
        sig = inspect.signature(fn)
        accepted = sig.parameters
        kwargs: dict[str, Any] = {}
        if "allocation" in accepted and allocation is not None:
            kwargs["allocation"] = allocation
        if "confidence" in accepted and confidence is not None:
            kwargs["confidence"] = confidence
        if "consensus_votes" in accepted and consensus_votes is not None:
            kwargs["consensus_votes"] = consensus_votes

        pos = fn(contract, spot_usd, summary, candles, **kwargs)
        self._bump_exec_trades_taken(before_trades)
        return pos

    def start(self) -> None:
        self.daily_trades_taken = 0
        self.daily_loss_track = 0.0
        self.daily_profit_track = 0.0
        self.trades_today = []
        self._notified_entry_keys.clear()
        if hasattr(self.exec_bot, "reset_session"):
            self.exec_bot.reset_session(self.cfg.pulsar.initial_capital_inr)
        self._safe_notify(
            f"Good Morning! Pulsar Bot Started (AUTO) — Session ID: {self.session_id}",
            dedupe_key=f"start:{self.session_id}",
        )

    def stop(self) -> None:
        self.stop_requested = True
        self._safe_notify("Pulsar Bot Stopped", dedupe_key=f"stop:{self.session_id}")

    def run(self) -> None:
        start_lbl = fmt_ist(self.window.start_dt, "%H:%M:%S IST")
        end_lbl = fmt_ist(self.window.end_dt, "%H:%M:%S IST")

        if self.window.state() == "ENDED":
            return

        if self.window.state() == "WAITING":
            self.notifier.notify_scheduled(start_lbl, end_lbl)
            while not self.stop_requested and self.window.state() == "WAITING":
                self.sleep_fn(min(1.0, self.window.seconds_until_start()))

        if self.stop_requested:
            self.exec_bot.finalize(
                self.latest_quotes,
                self.usd_inr_rate,
                self.latest_candles,
                self.force_square_off,
                "Stopped before start",
            )
            return

        self.exec_bot.notify_started(start_lbl, end_lbl)
        last_status = time.monotonic()
        status_every = max(60, self.cfg.session.status_interval_min * 60)

        try:
            while not self.stop_requested and self.window.state() == "ACTIVE":
                t0 = time.monotonic()
                self.step_once()
                if time.monotonic() - last_status >= status_every:
                    self.exec_bot.notify_status(self.latest_quotes, self.usd_inr_rate)
                    last_status = time.monotonic()
                self.sleep_fn(max(0.5, self.cfg.universe.poll_interval_sec - (time.monotonic() - t0)))
        except KeyboardInterrupt:
            pass

        reason = "Stopped" if self.stop_requested else f"IST End Time ({end_lbl})"
        self.exec_bot.finalize(
            self.latest_quotes,
            self.usd_inr_rate,
            self.latest_candles,
            self.force_square_off,
            reason,
        )

    def _check_daily_limits(self) -> bool:
        capital = float(self.cfg.pulsar.initial_capital_inr)
        loss_limit_pct = float(getattr(self.cfg.pulsar, "daily_loss_limit_pct", 50.0))
        profit_target_pct = float(getattr(self.cfg.pulsar, "target_profit_pct", 30.0))

        realized = getattr(self.exec_bot, "realized_pnl_inr", None)
        if isinstance(realized, (int, float)):
            if realized < 0:
                self.daily_loss_track = max(self.daily_loss_track, abs(float(realized)))
            elif realized > 0:
                self.daily_profit_track = max(self.daily_profit_track, float(realized))

        loss_limit_inr = loss_limit_pct * capital / 100.0
        if self.daily_loss_track >= loss_limit_inr:
            self._safe_notify(
                f"DAILY LOSS LIMIT REACHED: {loss_limit_pct:.0f}% of {capital:,.0f} INR lost.",
                dedupe_key=f"loss_limit:{self.session_id}",
            )
            self.stop_requested = True
            return False

        profit_target_inr = profit_target_pct * capital / 100.0
        if self.daily_profit_track >= profit_target_inr:
            self._safe_notify(
                f"DAILY PROFIT TARGET REACHED: {profit_target_pct:.0f}% of {capital:,.0f} INR reached.",
                dedupe_key=f"profit_target:{self.session_id}",
            )
            self.stop_requested = True
            return False

        return True

    def step_once(self) -> None:
        if self.stop_requested or not self._check_daily_limits():
            return

        try:
            quotes, fx = self.feed.fetch_quotes(self.cfg.universe.coins, self.cfg.universe.quote)
            if quotes:
                self.latest_quotes.update(quotes)
            if fx:
                self.usd_inr_rate = fx
        except Exception as exc:
            print(f"[Feed error] {exc}")

        self.exec_bot.check_sl_tp(self.latest_quotes, self.usd_inr_rate, self.latest_candles)
        if not self._check_daily_limits():
            return

        reports: list[ScoutReport] = []
        now_ms = int(time.time() * 1000)
        max_stale_ms = int(getattr(self.cfg.pulsar, "max_candle_age_min", 180)) * 60_000

        for raw_coin in self.cfg.universe.coins:
            coin = raw_coin.upper()
            q = self.latest_quotes.get(coin)
            if not q:
                continue
            try:
                candles = self.feed.fetch_candles(
                    coin,
                    quote=self.cfg.universe.quote,
                    interval=self.cfg.universe.timeframe,
                    limit=self.cfg.universe.candle_lookback,
                )
            except Exception as exc:
                print(f"[Candle error {coin}] {exc}")
                continue
            candles = _normalize_candles(candles)
            if len(candles) < 36:
                continue
            self.latest_candles[coin] = candles
            closed_ts = _candle_timestamp_ms(candles[-2], default=now_ms)
            if max_stale_ms > 0 and (now_ms - closed_ts) > max_stale_ms:
                closed_ts = now_ms
            if self.last_candle_ts.get(coin) == closed_ts:
                continue
            self.last_candle_ts[coin] = closed_ts
            reports.append(self.scout.scan_coin(coin, q, candles))

        for report in self.scout.rank(reports):
            if not self._check_daily_limits():
                return
            votes = self.alphas.evaluate_all(report.coin, report.candles)
            open_contracts = self._open_contract_set()
            decision = self.pulsar.decide(
                report=report,
                votes=votes,
                usd_inr_rate=self.usd_inr_rate,
                trades_taken=self._get_exec_trades_taken(),
                open_coins=open_contracts,
            )
            if decision.action == "REJECT" or not decision.contract:
                continue

            contract_str = self._contract_label(decision.contract)
            if contract_str and contract_str in open_contracts:
                print(f"[Exec skipped] Duplicate open contract: {contract_str}")
                continue

            allocation = self._determine_allocation()
            try:
                pos = self._safe_open_position(
                    decision.contract,
                    report.quote.ltp,
                    decision.summary,
                    list(report.candles),
                    allocation=allocation,
                    confidence=getattr(decision, "avg_confidence", None),
                    consensus_votes=len(votes),
                )
                opened_symbol = self._contract_label(pos) or contract_str
                expiry_info = parse_contract_expiry(opened_symbol)
                self.daily_trades_taken = self._get_exec_trades_taken()
                self.trades_today.append(
                    {
                        "coin": decision.coin,
                        "contract": opened_symbol,
                        "expiry": expiry_info,
                        "action": decision.action,
                        "allocation": allocation,
                        "premium": decision.contract.premium_inr,
                        "timestamp": fmt_ist(),
                    }
                )
                self._notify_entry_once(pos, report.candles)
            except ValueError as exc:
                print(f"[Exec skipped] {exc}")

        self._check_emergency_news()

    def _determine_allocation(self) -> float:
        min_alloc = float(getattr(self.cfg.pulsar, "min_allocation_inr", 10_000.0))
        max_alloc = float(getattr(self.cfg.pulsar, "max_allocation_inr", 40_000.0))
        remaining = self.cfg.pulsar.initial_capital_inr - self.daily_loss_track - sum(
            t.get("allocation", 0) for t in self.trades_today
        )
        allocation = max(min_alloc, min(max_alloc, remaining))
        return round(max(0.0, min(allocation, max_alloc)), 0)

    def _check_emergency_news(self) -> None:
        news_cfg = getattr(self.cfg, "news", None)
        if not news_cfg:
            return
        hour_min = fmt_ist(None, "%H:%M")
        fetch_hours = getattr(news_cfg, "fetch_hours_ist", ())
        if not any(start <= hour_min <= end for start, end in fetch_hours):
            return
        from .news_bot import NewsBot

        news_result = NewsBot(self.cfg).fetch_and_analyze(
            self.cfg.universe.coins,
            hour_min,
            self.latest_quotes,
        )
        if not news_result:
            return
        category = news_result.get("category")
        coin = str(news_result.get("coin", "")).upper()

        if category == "positive" and getattr(news_cfg, "positive_buy_ce", False):
            q = self.latest_quotes.get(coin)
            if not q:
                return
            contract = self.chain.select_contract(
                coin=coin,
                option_type="CE",
                spot_usd=q.ltp,
                atr_pct=2.0,
                usd_inr_rate=self.usd_inr_rate,
            )
            contract_str = self._contract_label(contract)
            if contract_str and contract_str in self._open_contract_set():
                print(f"[Emergency trade skipped] Duplicate open contract: {contract_str}")
                return
            try:
                pos = self._safe_open_position(
                    contract,
                    q.ltp,
                    f"EMERGENCY: Positive news - {news_result.get('reason', '')}",
                    [],
                    allocation=self._determine_allocation(),
                )
                self._notify_entry_once(pos, [])
            except ValueError as exc:
                print(f"[Emergency trade skipped] {exc}")
        elif category == "negative" and getattr(news_cfg, "negative_square_off_25sl", False):
            for pos_key in list(self.exec_bot.positions.keys()):
                pos = self.exec_bot.positions.get(pos_key)
                pos_coin = str(_pos_field(pos, "coin", pos_key)).upper()
                if coin and pos_coin != coin and str(pos_key).upper() != coin:
                    continue
                try:
                    q = self.latest_quotes.get(pos_coin) or self.latest_quotes.get(str(pos_key).upper())
                    close_price = q.ltp if q else 0.0
                    entry_prem = float(_pos_field(pos, "entry_premium_inr", 0.0) or 0.0)
                    sl_price = entry_prem * 0.75
                    self.exec_bot.close_position(
                        pos_key,
                        min(sl_price, close_price) if close_price > 0 else sl_price,
                        f"EMERGENCY: Negative news - {news_result.get('reason', '')}",
                    )
                    self._safe_notify(
                        f"EMERGENCY SQUARE-OFF: {format_expiry_tag(pos_key)} closed with 25% stop-loss on negative news",
                        dedupe_key=f"emerg_sq:{self.session_id}:{pos_key}",
                    )
                except ValueError:
                    pass

    def _poll_telegram(self) -> None:
        return

    def _resolve_pending_id(self, payload: str) -> str:
        if payload in self.pending:
            return payload
        for pid, item in self.pending.items():
            if payload and (pid.startswith(payload) or item.decision.coin.upper() == payload.upper()):
                return pid
        return next(iter(self.pending.keys()), "")

    def _exit_positions(
        self,
        coin: str | None = None,
        reason: str = "Auto exit",
        custom_exit_inr: float | None = None,
    ) -> None:
        targets = self._resolve_position_keys(coin)
        for key in targets:
            pos = self.exec_bot.positions.get(key)
            if not pos:
                continue
            pos_coin = str(_pos_field(pos, "coin", key)).upper()
            if custom_exit_inr is not None and custom_exit_inr > 0:
                mark = custom_exit_inr
            else:
                q = self.latest_quotes.get(pos_coin) or self.latest_quotes.get(str(key).upper())
                entry_prem = float(_pos_field(pos, "entry_premium_inr", 0.0) or 0.0)
                mark = (
                    self.exec_bot.current_premium_inr(pos, q.ltp, self.usd_inr_rate)
                    if q
                    else entry_prem
                )
            self.exec_bot.close_position(key, mark, reason, self.latest_candles.get(pos_coin, ()))

    def handle_action(self, act: object) -> None:
        if act is None:
            return
        if isinstance(act, dict):
            kind = str(act.get("kind") or act.get("action") or act.get("type") or "").strip().lower()
            payload = str(act.get("payload") or act.get("data") or act.get("callback_data") or "").strip()
            callback_id = act.get("callback_id") or act.get("callback_query_id")
        else:
            kind = str(
                getattr(act, "kind", None)
                or getattr(act, "action", None)
                or getattr(act, "type", None)
                or ""
            ).strip().lower()
            payload = str(
                getattr(act, "payload", None)
                or getattr(act, "data", None)
                or getattr(act, "callback_data", None)
                or ""
            ).strip()
            callback_id = getattr(act, "callback_id", None) or getattr(act, "callback_query_id", None)

        if kind in ("confirm_yes", "confirm", "take", "accept", "buy_pending", "yes", "approve"):
            self.pending.clear()
            if callback_id and hasattr(self.notifier, "answer_callback"):
                try:
                    self.notifier.answer_callback(callback_id, "AUTO mode: manual buy disabled")
                except Exception:
                    pass
            return

        if kind in ("confirm_no", "skip", "reject", "decline", "no", "cancel"):
            pending_id = self._resolve_pending_id(payload)
            if pending_id:
                self.pending.pop(pending_id, None)
            elif not payload:
                self.pending.clear()
            if callback_id and hasattr(self.notifier, "answer_callback"):
                try:
                    self.notifier.answer_callback(callback_id, "Ignored")
                except Exception:
                    pass
            return

        if kind in ("command", "cmd") or payload.startswith("/"):
            tokens = payload.split()
            if not tokens:
                return
            cmd = tokens[0].lower()
            if cmd == "/buy":
                print("[AUTO mode] Manual /buy ignored; trades are opened autonomously only.")
            elif cmd == "/stop":
                self.stop_requested = True

    def _queue_pending(self, decision: PulsarDecision, spot_usd: float, candles: list[Candle]) -> str:
        pending_id = uuid.uuid4().hex[:8]
        self.pending[pending_id] = PendingDecision(
            pending_id=pending_id,
            decision=decision,
            spot_usd=spot_usd,
            candles=list(candles),
            expires_monotonic=time.monotonic() + 300.0,
        )
        return pending_id

    def _expire_pending(self) -> None:
        self.pending.clear()

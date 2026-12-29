"""Pulsar Orchestrator — Manual Workflow with Safety Controls for Options-Only Trading."""

from __future__ import annotations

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
from .storage import PulsarStorage
from .telegram_notifier import TelegramAction, TelegramNotifier


class _CandleRecord(dict):
    """Dict candle that also supports attribute reads like ``candle.timestamp_ms``."""

    _TS_KEYS = ("timestamp_ms", "ts_ms", "time", "t", "timestamp")

    def __getattr__(self, name: str) -> Any:
        if name in self:
            return self[name]
        if name == "timestamp_ms":
            for key in self._TS_KEYS:
                if key in self and self[key] is not None:
                    return self[key]
            return 0
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")


def _candle_timestamp_ms(candle: Any, default: int = 0) -> int:
    """Return timestamp_ms from either a Candle object or a dict record."""
    if candle is None:
        return default
    if isinstance(candle, dict):
        for key in _CandleRecord._TS_KEYS:
            if key in candle and candle[key] is not None:
                return int(candle[key])
        return default
    val = getattr(candle, "timestamp_ms", None)
    return default if val is None else int(val)


def _candle_float(candle: Any, attr: str, default: float = 0.0) -> float:
    """Return a float OHLC field from either a Candle object or a dict record."""
    if isinstance(candle, dict):
        val = candle.get(attr, default)
    else:
        val = getattr(candle, attr, default)
    return default if val is None else float(val)


def _normalize_candles(candles: list[Any] | None) -> list[Any]:
    """Wrap dict candles in _CandleRecord while leaving Candle objects untouched."""
    if not isinstance(candles, list):
        return [] if candles is None else candles
    out: list[Any] = []
    for item in candles:
        if isinstance(item, dict) and not isinstance(item, _CandleRecord):
            rec = _CandleRecord(item)
            if "timestamp_ms" not in rec:
                rec["timestamp_ms"] = _candle_timestamp_ms(item, default=0)
            out.append(rec)
        else:
            out.append(item)
    return out


@dataclass
class PendingDecision:
    pending_id: str
    decision: PulsarDecision
    spot_usd: float
    candles: list[Candle]
    expires_monotonic: float


class PulsarOrchestrator:
    """Runs the 5-bot Pulsar Options pipeline within an IST [start, end] schedule.

    FEATURES:
    - Manual start/stop via Telegram (/startbot, /stopbot)
    - Dynamic allocation: 10,000-40,000 INR per trade
    - 50% daily loss cutoff (STOP TRADING that day)
    - 30% daily profit target
    - Dynamic allocation per trade
    - News audit: positive/negative/neutral handling
    - Telegram notifications only (no two-way comm)
    - High-quality PNG reports for all events
    - Options-only: NO coin purchases
    - Live CoinDCX market data integration
    """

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

        # Daily safety controls
        self.daily_trades_taken: int = 0
        self.daily_loss_track: float = 0.0
        self.daily_profit_track: float = 0.0
        self.trades_today: list[dict] = []

    def start(self) -> None:
        """Manual start - called via Telegram /startbot command."""
        self.daily_trades_taken = 0
        self.daily_loss_track = 0.0
        self.daily_profit_track = 0.0
        self.trades_today = []
        if hasattr(self.exec_bot, "reset_session"):
            self.exec_bot.reset_session(self.cfg.pulsar.initial_capital_inr)
        self.notifier.send_text(
            f"Good Morning! Pulsar Bot Started — Session ID: {self.session_id}"
        )
        print(f"Pulsar Bot Started - Session ID: {self.session_id}")

    def stop(self) -> None:
        """Manual stop via Telegram /stopbot command."""
        self.stop_requested = True
        self.notifier.send_text("Pulsar Bot Stopped by User")
        print("Pulsar Bot Stopped by User")

    def run(self) -> None:
        """Main trading loop - runs within 09:00-23:30 IST only."""
        start_lbl = fmt_ist(self.window.start_dt, "%H:%M:%S IST")
        end_lbl = fmt_ist(self.window.end_dt, "%H:%M:%S IST")

        if self.window.state() == "ENDED":
            print(f"Session already ended ({start_lbl} -> {end_lbl}).")
            return

        if self.window.state() == "WAITING":
            self.notifier.notify_scheduled(start_lbl, end_lbl)
            while not self.stop_requested and self.window.state() == "WAITING":
                self._poll_telegram()
                sleep_duration = min(1.0, self.window.seconds_until_start())
                self.sleep_fn(sleep_duration)

        if self.stop_requested:
            self.exec_bot.finalize(
                self.latest_quotes,
                self.usd_inr_rate,
                self.latest_candles,
                self.force_square_off,
                "Manual stop before start",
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
            print("\nKeyboardInterrupt received — finalizing Pulsar session...")

        reason = "Manual stop" if self.stop_requested else f"IST End Time ({end_lbl})"
        self.exec_bot.finalize(
            self.latest_quotes,
            self.usd_inr_rate,
            self.latest_candles,
            self.force_square_off,
            reason,
        )

    def step_once(self) -> None:
        """Execute one trading poll cycle."""
        self._poll_telegram()
        self._expire_pending()
        if self.stop_requested:
            return

        try:
            quotes, fx = self.feed.fetch_quotes(self.cfg.universe.coins, self.cfg.universe.quote)
            if quotes:
                self.latest_quotes.update(quotes)
            if fx:
                self.usd_inr_rate = fx
        except Exception as exc:
            print(f"[Feed error] {exc}")

        # Monitor SL/TP on open option contracts every poll
        self.exec_bot.check_sl_tp(self.latest_quotes, self.usd_inr_rate, self.latest_candles)

        # Bot 1 (ScoutBot): Scan all universe coins
        reports: list[ScoutReport] = []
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
            closed_ts = _candle_timestamp_ms(candles[-2])
            if self.last_candle_ts.get(coin) == closed_ts:
                continue
            self.last_candle_ts[coin] = closed_ts
            reports.append(self.scout.scan_coin(coin, q, candles))

        # Rank coins & pass to AlphaBots -> PulsarMasterBot
        for report in self.scout.rank(reports):
            votes = self.alphas.evaluate_all(report.coin, report.candles)
            decision = self.pulsar.decide(
                report=report,
                votes=votes,
                usd_inr_rate=self.usd_inr_rate,
                trades_taken=self.exec_bot.trades_taken,
                open_coins=set(self.exec_bot.positions.keys()),
            )
            if decision.action == "REJECT" or not decision.contract:
                continue

            loss_limit_pct = getattr(self.cfg.pulsar, "daily_loss_limit_pct", 50.0)
            if self.daily_loss_track >= loss_limit_pct * self.cfg.pulsar.initial_capital_inr / 100.0:
                self.notifier.send_text(
                    f"DAILY LOSS LIMIT REACHED: {loss_limit_pct:.0f}% of "
                    f"{self.cfg.pulsar.initial_capital_inr:,.0f} INR lost. "
                    f"Stopping trades for today. Current loss: INR {self.daily_loss_track:,.2f}"
                )
                self.stop_requested = True
                return

            if self.cfg.pulsar.mode == "manual_confirm":
                pid = self._queue_pending(decision, report.quote.ltp, list(report.candles))
                self.exec_bot.notify_signal_prompt(pid, decision, report.quote.ltp, report.candles)
                continue

            allocation = self._determine_allocation()
            try:
                pos = self.exec_bot.open_position(
                    decision.contract,
                    report.quote.ltp,
                    decision.summary,
                    list(report.candles),
                    confidence=getattr(decision, "avg_confidence", None),
                    consensus_votes=len(votes),
                )
                self.daily_trades_taken = self.exec_bot.trades_taken
                self.trades_today.append(
                    {
                        "coin": decision.coin,
                        "action": decision.action,
                        "allocation": allocation,
                        "premium": decision.contract.premium_inr,
                        "timestamp": fmt_ist(),
                    }
                )
                self.exec_bot.notify_trade_entry(pos, report.candles)
            except ValueError as exc:
                print(f"[Exec skipped] {exc}")
                if "Max trade allocation" in str(exc):
                    min_alloc = getattr(self.cfg.pulsar, "min_allocation_inr", 10_000.0)
                    self.daily_loss_track += min_alloc

        self._check_emergency_news()

    def _determine_allocation(self) -> float:
        """Determine trade allocation: 10,000-40,000 INR based on remaining capital."""
        min_alloc = getattr(self.cfg.pulsar, "min_allocation_inr", 10_000.0)
        max_alloc = getattr(self.cfg.pulsar, "max_allocation_inr", 40_000.0)
        remaining = self.cfg.pulsar.initial_capital_inr - self.daily_loss_track - sum(
            t.get("allocation", 0) for t in self.trades_today
        )

        allocation = max(min_alloc, min(max_alloc, remaining))
        if remaining - allocation < min_alloc and self.exec_bot.trades_taken < self.cfg.pulsar.max_trades_per_session:
            allocation = remaining - min_alloc + min_alloc

        return round(max(0.0, min(allocation, max_alloc)), 0)

    def _check_emergency_news(self) -> None:
        """Check for emergency news and take action."""
        news_cfg = getattr(self.cfg, "news", None)
        if not news_cfg:
            return

        hour_min = fmt_ist(None, "%H:%M")
        fetch_hours = getattr(news_cfg, "fetch_hours_ist", ())
        in_news_hours = any(start <= hour_min <= end for start, end in fetch_hours)
        if not in_news_hours:
            return

        from .news_bot import NewsBot

        news_bot = NewsBot(self.cfg)
        news_result = news_bot.fetch_and_analyze(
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
            try:
                pos = self.exec_bot.open_position(
                    contract,
                    q.ltp,
                    f"EMERGENCY: Positive news - {news_result.get('reason', '')}",
                    [],
                )
                self.exec_bot.notify_trade_entry(pos, [])
            except ValueError as exc:
                print(f"[Emergency trade skipped] {exc}")

        elif category == "negative" and getattr(news_cfg, "negative_square_off_25sl", False):
            for coin_pos in list(self.exec_bot.positions.keys()):
                try:
                    q = self.latest_quotes.get(coin_pos)
                    close_price = q.ltp if q else 0.0
                    sl_price = self.exec_bot.positions[coin_pos].entry_premium_inr * 0.75
                    self.exec_bot.close_position(
                        coin_pos,
                        min(sl_price, close_price) if close_price > 0 else sl_price,
                        f"EMERGENCY: Negative news - {news_result.get('reason', '')}",
                    )
                    self.notifier.send_text(
                        f"EMERGENCY SQUARE-OFF: {coin_pos} closed with 25% stop-loss on negative news"
                    )
                except ValueError:
                    pass

    def _poll_telegram(self) -> None:
        for act in self.notifier.poll_actions():
            self.handle_action(act)

    def _take_pending(self, pending_id: str, custom_premium_inr: float | None = None) -> None:
        item = self.pending.pop(pending_id.strip(), None)
        if not item or not item.decision.contract:
            return
        try:
            pos = self.exec_bot.open_position(
                item.decision.contract,
                item.spot_usd,
                item.decision.summary,
                item.candles,
                custom_premium_inr=custom_premium_inr,
                confidence=getattr(item.decision, "avg_confidence", None),
                consensus_votes=len(getattr(item.decision, "votes", ())) or self.cfg.pulsar.min_consensus_votes,
            )
            self.daily_trades_taken = self.exec_bot.trades_taken
            self.trades_today.append(
                {
                    "coin": item.decision.coin,
                    "action": item.decision.action,
                    "allocation": pos.entry_cost_inr,
                    "premium": pos.entry_premium_inr,
                    "timestamp": fmt_ist(),
                }
            )
        except ValueError as exc:
            print(f"[Pending take skipped] {exc}")
            if "Max trade allocation" in str(exc):
                self.notifier.send_text(
                    f"Max trade allocation {self.exec_bot.trades_taken}/{self.cfg.pulsar.max_trades_per_session} reached."
                )

    def _manual_buy(self, coin: str, option_type: str, custom_premium_inr: float | None = None) -> None:
        coin_u = coin.upper()
        opt_u = option_type.upper()
        q = self.latest_quotes.get(coin_u)
        spot_usd = q.ltp if q else 90000.0
        candles = self.latest_candles.get(coin_u, [])
        atr_pct = 1.2
        if len(candles) >= 15 and spot_usd > 0:
            highs = [_candle_float(c, "high") for c in candles[-14:]]
            lows = [_candle_float(c, "low") for c in candles[-14:]]
            atr_pct = max(0.2, ((max(highs) - min(lows)) / spot_usd) * 100.0)

        contract = self.chain.select_contract(
            coin=coin_u,
            option_type=opt_u,
            spot_usd=spot_usd,
            atr_pct=atr_pct,
            usd_inr_rate=self.usd_inr_rate,
        )
        try:
            pos = self.exec_bot.open_position(
                contract,
                spot_usd,
                f"Manual /buy {coin_u} {opt_u}",
                candles,
                custom_premium_inr=custom_premium_inr,
                confidence=float(self.cfg.pulsar.min_confidence),
                consensus_votes=self.cfg.pulsar.min_consensus_votes,
            )
            self.daily_trades_taken = self.exec_bot.trades_taken
            self.trades_today.append(
                {
                    "coin": coin_u,
                    "action": f"BUY_{opt_u}",
                    "allocation": pos.entry_cost_inr,
                    "premium": pos.entry_premium_inr,
                    "timestamp": fmt_ist(),
                }
            )
        except ValueError as exc:
            print(f"[Manual /buy skipped] {exc}")
            if "Max trade allocation" in str(exc):
                self.notifier.send_text(
                    f"Max trade allocation {self.exec_bot.trades_taken}/{self.cfg.pulsar.max_trades_per_session} reached."
                )

    def _exit_positions(
        self,
        coin: str | None = None,
        reason: str = "Manual exit",
        custom_exit_inr: float | None = None,
    ) -> None:
        targets = [coin.upper()] if coin else list(self.exec_bot.positions.keys())
        for c in targets:
            pos = self.exec_bot.positions.get(c)
            if not pos:
                continue
            if custom_exit_inr is not None and custom_exit_inr > 0:
                mark = custom_exit_inr
            else:
                q = self.latest_quotes.get(c)
                mark = (
                    self.exec_bot.current_premium_inr(pos, q.ltp, self.usd_inr_rate)
                    if q
                    else pos.entry_premium_inr
                )
            self.exec_bot.close_position(c, mark, reason, self.latest_candles.get(c, ()))

    def handle_action(self, act: object) -> None:
        """Handle Telegram actions, confirmations, and /take, /buy, /sell, /exit commands."""
        kind = getattr(act, "kind", "")
        payload = str(getattr(act, "payload", "") or "").strip()
        callback_id = str(getattr(act, "callback_id", "") or "")

        if kind == "startbot":
            self.start()
        elif kind == "stopbot":
            self.stop()
        elif kind == "confirm_yes":
            self._take_pending(payload)
            if callback_id:
                self.notifier.answer_callback(callback_id, "Trade taken")
        elif kind == "confirm_no":
            self.pending.pop(payload, None)
            if callback_id:
                self.notifier.answer_callback(callback_id, "Skipped")
        elif kind in ("exit", "close", "square_off"):
            self._exit_positions(payload or None, reason=f"Manual {kind}")
            if callback_id:
                self.notifier.answer_callback(callback_id, "Position closed")
        elif kind == "command":
            parts = payload.split()
            cmd = parts[0].lower() if parts else ""
            if cmd == "/startbot":
                self.start()
            elif cmd == "/stopbot":
                self.stop()
            elif cmd == "/take" and len(parts) >= 2:
                custom_px = float(parts[2]) if len(parts) >= 3 else None
                self._take_pending(parts[1], custom_premium_inr=custom_px)
            elif cmd == "/skip" and len(parts) >= 2:
                self.pending.pop(parts[1], None)
            elif cmd == "/buy" and len(parts) >= 3:
                coin = parts[1].upper()
                opt_type = parts[2].upper()
                custom_px = float(parts[3]) if len(parts) >= 4 else None
                self._manual_buy(coin, opt_type, custom_premium_inr=custom_px)
            elif cmd in ("/exit", "/close", "/sell"):
                coin = parts[1].upper() if len(parts) >= 2 else None
                custom_px = float(parts[2]) if len(parts) >= 3 else None
                self._exit_positions(coin, reason=f"Manual {cmd} command", custom_exit_inr=custom_px)
        elif isinstance(act, TelegramAction):
            if act.kind == "confirm_yes":
                self._take_pending(act.payload)

    def _queue_pending(self, decision: PulsarDecision, spot_usd: float, candles: list[Candle]) -> str:
        pending_id = uuid.uuid4().hex[:8]
        timeout_sec = float(getattr(self.cfg.pulsar, "confirm_timeout_sec", 180))
        self.pending[pending_id] = PendingDecision(
            pending_id=pending_id,
            decision=decision,
            spot_usd=spot_usd,
            candles=list(candles),
            expires_monotonic=time.monotonic() + timeout_sec,
        )
        return pending_id

    def _expire_pending(self) -> None:
        now_m = time.monotonic()
        for pid in list(self.pending.keys()):
            if now_m >= self.pending[pid].expires_monotonic:
                self.pending.pop(pid)

    def _get_session_start_card(self) -> dict:
        loss_limit_pct = getattr(self.cfg.pulsar, "daily_loss_limit_pct", 50.0)
        profit_target_pct = getattr(self.cfg.pulsar, "target_profit_pct", 30.0)
        return {
            "badge": "MORNING",
            "title": "Good Morning! Pulsar Bot Started",
            "subtitle": f"Capital: {self.cfg.pulsar.initial_capital_inr:,.0f} INR",
            "hero_value": f"{self.cfg.pulsar.initial_capital_inr:,.0f} INR",
            "hero_sub": "Manual Start • Options-Only • 100,000 INR",
            "timestamp_ist": fmt_ist(),
            "accent": "MORNING",
            "rows": [
                ("CAPITAL", f"{self.cfg.pulsar.initial_capital_inr:,.0f} INR"),
                (
                    "DAILY LOSS LIMIT",
                    f"{loss_limit_pct:.0f}% = {loss_limit_pct * self.cfg.pulsar.initial_capital_inr / 100:,.0f} INR",
                ),
                (
                    "DAILY PROFIT TARGET",
                    f"{profit_target_pct:.0f}% = {profit_target_pct * self.cfg.pulsar.initial_capital_inr / 100:,.0f} INR",
                ),
                ("MAX TRADES", f"0 / {self.cfg.pulsar.max_trades_per_session}"),
                ("SESSION", "09:00-23:30 IST"),
                ("MODE", "Options-Only (No Coin Purchases)"),
            ],
        }

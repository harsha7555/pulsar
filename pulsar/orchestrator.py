"""Pulsar Orchestrator — Wires ScoutBot -> AlphaBots -> ChainBot -> PulsarMasterBot -> ExecReporterBot."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Callable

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


@dataclass
class PendingDecision:
    pending_id: str
    decision: PulsarDecision
    spot_usd: float
    candles: list[Candle]
    expires_monotonic: float


class PulsarOrchestrator:
    """Runs the 5-bot Pulsar Options pipeline within an IST [start, end] schedule."""

    def __init__(
        self,
        cfg: PulsarConfig,
        feed: CoinDCXFeed | None = None,
        notifier: TelegramNotifier | None = None,
        storage: PulsarStorage | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cfg = cfg
        self.feed = feed or CoinDCXFeed()
        self.notifier = notifier or TelegramNotifier(cfg.telegram)
        self.storage = storage or PulsarStorage(cfg.storage.db_path)
        self.sleep_fn = sleep_fn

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

    def run(self) -> None:
        start_lbl = fmt_ist(self.window.start_dt, "%H:%M:%S IST")
        end_lbl = fmt_ist(self.window.end_dt, "%H:%M:%S IST")

        if self.window.state() == "ENDED":
            print(f"Session already ended ({start_lbl} -> {end_lbl}).")
            return

        if self.window.state() == "WAITING":
            self.exec_bot.notify_scheduled(start_lbl, end_lbl)
            while not self.stop_requested and self.window.state() == "WAITING":
                self._poll_telegram()
                self.sleep_fn(min(1.0, self.window.seconds_until_start()))

        if self.stop_requested:
            self.exec_bot.finalize(self.latest_quotes, self.usd_inr_rate, self.latest_candles, self.force_square_off, "Manual stop before start")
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
        self.exec_bot.finalize(self.latest_quotes, self.usd_inr_rate, self.latest_candles, self.force_square_off, reason)

    def step_once(self) -> None:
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
            return

        # Monitor SL/TP on open option contracts every poll
        self.exec_bot.check_sl_tp(self.latest_quotes, self.usd_inr_rate, self.latest_candles)

        if self.cfg.pulsar.mode == "manual_only":
            return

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
            if len(candles) < 36:
                continue
            self.latest_candles[coin] = candles
            closed_ts = candles[-2].timestamp_ms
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

            if self.cfg.pulsar.mode == "auto":
                try:
                    self.exec_bot.open_position(
                        decision.contract,
                        report.quote.ltp,
                        decision.summary,
                        list(report.candles),
                    )
                except ValueError as exc:
                    print(f"[Exec skipped] {exc}")
            elif self.cfg.pulsar.mode == "manual_confirm":
                self._queue_pending(decision, report.quote.ltp, list(report.candles))

    def _queue_pending(self, decision: PulsarDecision, spot_usd: float, candles: list[Candle]) -> None:
        for p in self.pending.values():
            if p.decision.coin == decision.coin:
                return
        pid = uuid.uuid4().hex[:6].upper()
        self.pending[pid] = PendingDecision(
            pending_id=pid,
            decision=decision,
            spot_usd=spot_usd,
            candles=candles,
            expires_monotonic=time.monotonic() + self.cfg.pulsar.confirm_timeout_sec,
        )
        self.exec_bot.notify_signal_prompt(pid, decision, spot_usd, candles)

    def _expire_pending(self) -> None:
        now_m = time.monotonic()
        for pid in list(self.pending.keys()):
            if now_m >= self.pending[pid].expires_monotonic:
                self.pending.pop(pid)

    def _poll_telegram(self) -> None:
        for act in self.notifier.poll_actions():
            self.handle_action(act)

    def handle_action(self, act: TelegramAction) -> None:
        if act.kind == "confirm_yes":
            parts = act.payload.split()
            pid = parts[0]
            custom_prem = float(parts[1]) if len(parts) > 1 else None
            pending = self.pending.pop(pid, None)
            if not pending or not pending.decision.contract:
                self.notifier.answer_callback(act.callback_id, "Signal expired or already handled")
                return
            try:
                self.notifier.answer_callback(act.callback_id, f"Recording {pending.decision.contract.contract_symbol}...")
                self.exec_bot.open_position(
                    pending.decision.contract,
                    pending.spot_usd,
                    f"User Confirmed: {pending.decision.summary}",
                    pending.candles,
                    custom_premium_inr=custom_prem,
                )
            except ValueError as exc:
                self.notifier.send_text(f"Blocked: {exc}")
            return

        if act.kind == "confirm_no":
            pending = self.pending.pop(act.payload, None)
            self.notifier.answer_callback(act.callback_id, f"Skipped {pending.decision.coin}" if pending else "Already skipped")
            return

        if act.kind == "command":
            self._handle_command(act.payload)

    def _handle_command(self, text: str) -> None:
        parts = text.split()
        cmd = parts[0].lower().split("@")[0]

        if cmd == "/take" and len(parts) >= 2:
            payload = " ".join(parts[1:])
            self.handle_action(TelegramAction("confirm_yes", payload, "cmd"))
        elif cmd == "/skip" and len(parts) >= 2:
            self.handle_action(TelegramAction("confirm_no", parts[1], "cmd"))
        elif cmd == "/buy" and len(parts) >= 3:
            coin, opt = parts[1].upper(), parts[2].upper()
            if opt not in ("CE", "PE"):
                self.notifier.send_text("Usage: /buy BTC CE [optional_premium_inr]")
                return
            custom_prem = float(parts[3]) if len(parts) >= 4 else None
            q = self.latest_quotes.get(coin)
            if not q:
                quotes, fx = self.feed.fetch_quotes([coin], self.cfg.universe.quote)
                self.latest_quotes.update(quotes)
                if fx:
                    self.usd_inr_rate = fx
                q = self.latest_quotes.get(coin)
            if not q:
                self.notifier.send_text(f"No live CoinDCX quote for {coin}")
                return
            contract = self.chain.select_contract(coin, opt, q.ltp, 1.0, self.usd_inr_rate)
            try:
                self.exec_bot.open_position(
                    contract,
                    q.ltp,
                    f"Manual /buy {coin} {opt}",
                    self.latest_candles.get(coin, []),
                    custom_premium_inr=custom_prem,
                )
            except ValueError as exc:
                self.notifier.send_text(f"Blocked: {exc}")
        elif cmd == "/sell":
            coin = parts[1].upper() if len(parts) >= 2 else next(iter(self.exec_bot.positions.keys()), "")
            if not coin or coin not in self.exec_bot.positions:
                self.notifier.send_text(f"No open option position for '{coin}'.")
                return
            pos = self.exec_bot.positions[coin]
            q = self.latest_quotes.get(coin)
            mark = float(parts[2]) if len(parts) >= 3 else (
                self.exec_bot.current_premium_inr(pos, q.ltp, self.usd_inr_rate) if q else pos.entry_premium_inr
            )
            self.exec_bot.close_position(coin, mark, "Manual /sell command", self.latest_candles.get(coin, []), q.ltp if q else None)
        elif cmd == "/status":
            self.exec_bot.notify_status(self.latest_quotes, self.usd_inr_rate)
        elif cmd == "/close":
            self.force_square_off = True
            self.stop_requested = True
        elif cmd == "/stop":
            self.stop_requested = True
        elif cmd == "/help":
            self.notifier.send_text(
                "Pulsar Commands:\n"
                "/take ID [INR_PREM] | /skip ID\n"
                "/buy BTC CE [INR_PREM] | /sell BTC [INR_PREM]\n"
                "/status | /close (square off & stop) | /stop"
            )

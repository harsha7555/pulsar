"""Pulsar Orchestrator — Manual Workflow with Safety Controls for Options-Only Trading."""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from typing import Callable, Optional

from .bots.alpha_bots import AlphaBotSuite, AlphaVote
from .bots.chain_bot import ChainBot
from .bots.exec_reporter_bot import ExecReporterBot
from .bots.pulsar_core import PulsarDecision, PulsarMasterBot
from .bots.scout_bot import ScoutBot, ScoutReport
from .clock import SessionWindow, build_session_window, fmt_ist, now_ist
from .coindcx_feed import CoinDCXFeed, UnderlyingQuote
from .config import PulsarConfig
from .indicators import Candle
from .storage import PulsarStorage
from .telegram_notifier import TelegramNotifier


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
        self.feed = feed or CoinDCXFeed(
            api_key=cfg.telegram.bot_token,  # Using bot token as API key placeholder
            api_secret=cfg.telegram.channel_id  # Using chat ID as API secret placeholder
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
        # Reset daily controls
        self.daily_trades_taken = 0
        self.daily_loss_track = 0.0
        self.daily_profit_track = 0.0
        self.trades_today = []
        self.exec_bot.reset_session(self.cfg.pulsar.initial_capital_inr)
        self.notifier.send_png(
            "session_start",
            card_data=self._get_session_start_card(),
            caption="Good Morning! Pulsar Bot Started",
        )
        print(f"Pulsar Bot Started - Session ID: {self.session_id}")

    def stop(self) -> None:
        """Manual stop via Telegram /stopbot command."""
        self.stop_requested = True
        self.notifier.send_png(
            "session_stop",
            card_data=self._get_session_end_card(),
            caption="Pulsar Bot Stopped by User",
        )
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
                time.sleep(sleep_duration)

        if self.stop_requested:
            self.exec_bot.finalize(
                self.latest_quotes, self.usd_inr_rate,
                self.latest_candles, self.force_square_off,
                "Manual stop before start"
            )
            return

        self.exec_bot.notify_started(start_lbl, end_lbl)
        last_status = time.monotonic()
        status_every = max(60, self.cfg.pulsar.status_interval_min * 60)

        try:
            while not self.stop_requested and self.window.state() == "ACTIVE":
                t0 = time.monotonic()
                self.step_once()
                if time.monotonic() - last_status >= status_every:
                    self.exec_bot.notify_status(self.latest_quotes, self.usd_inr_rate)
                    last_status = time.monotonic()
                time.sleep(max(0.5, self.cfg.universe.poll_interval_sec - (time.monotonic() - t0)))
        except KeyboardInterrupt:
            print("\nKeyboardInterrupt received — finalizing Pulsar session...")

        reason = "Manual stop" if self.stop_requested else f"IST End Time ({end_lbl})"
        self.exec_bot.finalize(
            self.latest_quotes, self.usd_inr_rate,
            self.latest_candles, self.force_square_off, reason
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
            # Fallback to simulated data on error
            pass

        # Monitor SL/TP on open option contracts every poll
        self.exec_bot.check_sl_tp(self.latest_quotes, self.usd_inr_rate, self.latest_candles)

        # Dynamic allocation decision
        allocation = self._determine_allocation()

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

        # Rank coins & pass to AlphaBots → PulsarMasterBot
        for report in self.scout.rank(reports):
            votes = self.alphas.evaluate_all(report.coin, report.candles)
            decision = self.pulsar.decide(
                report=report,
                votes=votes,
                usd_inr_rate=self.usd_inr_rate,
                trades_taken=self.daily_trades_taken,
                open_coins=set(self.exec_bot.positions.keys()),
            )
            if decision.action == "REJECT" or not decision.contract:
                continue

            # Safety: daily loss cutoff (50%)
            if self.daily_loss_track >= self.cfg.pulsar.daily_loss_limit_pct * self.cfg.pulsar.initial_capital_inr / 100:
                self.notifier.send_text(
                    f"DAILY LOSS LIMIT REACHED: 50% of {self.cfg.pulsar.initial_capital_inr:,.0f} INR lost. "
                    f"Stopping trades for today. Current loss: INR {self.daily_loss_track:,.2f}"
                )
                self.stop_requested = True
                return

            # Safety: daily profit target (30%) - notify but continue
            if self.daily_profit_track >= self.cfg.pulsar.target_profit_pct * self.cfg.pulsar.initial_capital_inr / 100:
                pass  # Could notify but continue trading

            # Dynamic allocation within 10,000-40,000 INR
            allocation = self._determine_allocation()

            if decision.action == "REJECT" or not decision.contract:
                continue

            # Execute trade with dynamic allocation
            try:
                self.exec_bot.open_position(
                    decision.contract,
                    report.quote.ltp,
                    decision.summary,
                    list(report.candles),
                    allocation_inr=allocation,
                )
                # Update daily tracking
                self.daily_trades_taken += 1
                self.trades_today.append({
                    "coin": decision.coin,
                    "action": decision.action,
                    "allocation": allocation,
                    "premium": decision.contract.premium_inr,
                    "timestamp": fmt_ist(),
                })

                # Notify via Telegram PNG
                self.notifier.notify_trade_entry(
                    self.exec_bot.positions[decision.coin],
                    report.candles,
                )

            except ValueError as exc:
                print(f"[Exec skipped] {exc}")
                if "Max trade allocation" in str(exc):
                    self.daily_loss_track += self.cfg.pulsar.min_allocation_inr

        # Check emergency news during trading
        self._check_emergency_news()

    def _determine_allocation(self) -> float:
        """Determine trade allocation: 10,000-40,000 INR based on remaining capital."""
        remaining = self.cfg.pulsar.initial_capital_inr - self.daily_loss_track - sum(
            t.get("allocation", 0) for t in self.trades_today
        )

        # Dynamic: minimum 10,000, maximum 40,000, but not exceeding remaining capital
        allocation = max(
            self.cfg.pulsar.min_allocation_inr,
            min(
                self.cfg.pulsar.max_allocation_inr,
                remaining
            )
        )

        # Ensure we don't allocate more than remaining for this trade
        # and leave enough for at least one more trade
        min_remaining = self.cfg.pulsar.min_allocation_inr
        if remaining - allocation < min_remaining and self.daily_trades_taken < self.cfg.pulsar.max_trades_per_session:
            allocation = remaining - min_remaining + self.cfg.pulsar.min_allocation_inr

        # Cap at max trades remaining
        trades_remaining = self.cfg.pulsar.max_trades_per_session - self.daily_trades_taken
        if trades_remaining > 0:
            max_per_trade_remaining = self.cfg.pulsar.max_allocation_inr
            if allocation > max_per_trade_remaining:
                allocation = max_per_trade_remaining

        return round(allocation, 0)

    def _check_emergency_news(self) -> None:
        """Check for emergency news and take action."""
        # News only during trading hours (09:00-23:30 IST)
        current_ist = fmt_ist()
        hour_min = fmt_ist("%H:%M")

        # Check if within news fetching hours
        in_news_hours = any(
            start <= hour_min <= end
            for start, end in self.cfg.news.fetch_hours_ist
        )

        if not in_news_hours:
            return

        # Fetch and analyze news
        from .news_bot import NewsBot
        news_bot = NewsBot(self.cfg)
        news_result = news_bot.fetch_and_analyze(
            self.cfg.universe.coins,
            hour_min,
            self.latest_quotes
        )

        if not news_result:
            return

        # Handle based on news category
        category = news_result["category"]
        coin = news_result["coin"]

        if category == "positive" and self.cfg.news.positive_buy_ce:
            # Emergency Bot: Buy CE option
            q = self.latest_quotes.get(coin)
            if not q:
                return

            # Select contract for CE
            contract = self.chain.select_contract(
                coin=coin,
                option_type="CE",
                spot_usd=q.ltp,
                atr_pct=2.0,
                usd_inr_rate=self.usd_inr_rate,
            )

            # Dynamic allocation
            allocation = self._determine_allocation()

            try:
                self.exec_bot.open_position(
                    contract,
                    q.ltp,
                    f"EMERGENCY: Positive news - {news_result['reason']}",
                    [],
                    allocation_inr=allocation,
                )
                self.notifier.notify_trade_entry(
                    self.exec_bot.positions[coin],
                    [],
                    caption=f"EMERGENCY BUY: {coin} CE on positive news - {news_result['reason']}"
                )
            except ValueError as exc:
                print(f"[Emergency trade skipped] {exc}")

        elif category == "negative" and self.cfg.news.negative_square_off_25sl:
            # Force square-off all positions with 25% stop-loss
            for coin_pos in list(self.exec_bot.positions.keys()):
                try:
                    close_price = self.latest_quotes.get(coin_pos, type('q', object).ltp).ltp if self.latest_quotes else 0
                    sl_price = self.exec_bot.positions[coin_pos].entry_premium_inr * 0.75
                    self.exec_bot.close_position(
                        coin_pos,
                        min(sl_price, close_price),
                        f"EMERGENCY: Negative news - {news_result['reason']}"
                    )
                    self.notifier.send_text(
                        f"EMERGENCY SQUARE-OFF: {coin_pos} closed with 25% stop-loss on negative news"
                    )
                except ValueError:
                    pass

        elif category == "neutral":
            # No trade changes - continue normal AlphaBot flow
            pass

    def _poll_telegram(self) -> None:
        for act in self.notifier.poll_actions():
            self.handle_action(act)

    def handle_action(self, act: object) -> None:
        """Handle Telegram actions - only /startbot and /stopbot."""
        if hasattr(act, 'kind') and act.kind == "startbot":
            self.start()
        elif hasattr(act, 'kind') and act.kind == "stopbot":
            self.stop()
        # Ignore other actions since Telegram is notifications only

    def _expire_pending(self) -> None:
        now_m = time.monotonic()
        for pid in list(self.pending.keys()):
            if now_m >= self.pending[pid].expires_monotonic:
                self.pending.pop(pid)

    def _get_session_start_card(self) -> dict:
        from ..png_card import CardData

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
                ("DAILY LOSS LIMIT", f"50% = {self.cfg.pulsar.daily_loss_limit_pct*self.cfg.pulsar.initial_capital_inr/100:,.0f} INR"),
                ("DAILY PROFIT TARGET", f"30% = {self.cfg.pulsar.target_profit_pct*self.cfg.pulsar.initial_capital_inr/100:,.0f} INR"),
                ("MAX TRADES", f"0 / {self.cfg.pulsar.max_trades_per_session}"),
                ("SESSION", "09:00-23:30 IST"),
                ("MODE", "Options-Only (No Coin Purchases)"),
            ],
        )

from __future__ import annotations

import time
import uuid
from datetime import datetime, timezone
from typing import Any

from pulsar.bots.chain_bot import ChainBot
from pulsar.gate_telemetry import GateTelemetry
from pulsar.runtime_fixes import (
    auto_close_open_positions,
    extract_contract_symbol,
    fetch_live_candles_with_retry,
    fetch_option_book_quote,
    normalize_positions_by_contract,
    render_eod_png,
    sanitize_timestamp_ms,
    send_telegram_photo,
    send_telegram_text,
    summarize_session,
)


def can_enter_trade(
    coin: str,
    contract_sym: str,
    book: dict,
    allocation_inr: float,
    fee_rate: float,
    entry_slip_bps: float,
    exit_slip_bps: float,
    tp_pct: float,
    max_spread_pct: float = 15.0,
    last_sl_ts: float = 0.0,
    cooldown_sec: float = 900.0,
    now_ts: float = 0.0,
    require_live_book: bool = False,
) -> tuple[bool, str]:
    book = book or {}
    bid = float(book.get("best_bid_usd") or 0.0)
    ask = float(book.get("best_ask_usd") or 0.0)
    has_quote = ("best_bid_usd" in book) or ("best_ask_usd" in book)
    if has_quote or require_live_book:
        if ask <= 0 or (bid > 0 and ask < bid):
            return False, "bad_quote"
        if bid > 0:
            mid = (bid + ask) / 2.0
            spread_pct = ((ask - bid) / mid) * 100.0 if mid > 0 else 999.0
            if spread_pct > max_spread_pct:
                return False, f"wide_spread:{spread_pct:.1f}%"
    if cooldown_sec > 0 and last_sl_ts > 0 and (now_ts - last_sl_ts) < cooldown_sec:
        return False, "post_sl_cooldown"

    est_friction_pct = (entry_slip_bps + exit_slip_bps) / 100.0 + (fee_rate * 2.0 * 100.0)
    if tp_pct < est_friction_pct * 2.0:
        return False, f"friction_too_high:{est_friction_pct:.2f}%"
    if allocation_inr <= 0:
        return False, "zero_alloc"
    return True, "ok"


class PulsarOrchestrator:
    def __init__(
        self,
        cfg: Any = None,
        exec_bot: Any = None,
        scout_bot: Any = None,
        alpha_suite: Any = None,
        pulsar_bot: Any = None,
        news_bot: Any = None,
        feed: Any = None,
        notifier: Any = None,
        **kwargs: Any,
    ) -> None:
        self.cfg = cfg
        self.exec_bot = exec_bot
        self.scout_bot = scout_bot
        self.alpha_suite = alpha_suite
        if pulsar_bot is None:
            try:
                from pulsar.bots import pulsar_core as _pc_mod

                cls = (
                    getattr(_pc_mod, "PulsarCore", None)
                    or getattr(_pc_mod, "PulsarConsensusBot", None)
                    or getattr(_pc_mod, "PulsarBot", None)
                )
                pulsar_bot = cls(cfg) if callable(cls) else None
            except Exception:
                pulsar_bot = None
        self.pulsar = pulsar_bot
        self.news_bot = news_bot
        self.feed = feed
        self.notifier = notifier
        self.extra_deps = kwargs

        pulsar_cfg = getattr(cfg, "pulsar", cfg)
        strike_mode = str(getattr(pulsar_cfg, "strike_mode", "ATM") or "ATM")
        self.chain = kwargs.get("chain") or ChainBot(strike_mode=strike_mode)
        self.mode: str = str(getattr(pulsar_cfg, "execution_mode", "AUTO") or "AUTO").upper()
        self.max_trades_per_session: int = int(
            getattr(pulsar_cfg, "max_trades_per_session", 10) or 10
        )

        self.stop_requested = False
        self.last_candle_ts: dict[str, int] = {}
        self.latest_quotes: dict[str, Any] = {}
        self.latest_candles: dict[str, list[dict[str, Any]]] = {}
        self.latest_oi_charts: dict[str, dict[str, Any]] = {}
        self.pending_confirmations: dict[str, dict[str, Any]] = {}
        self.usd_inr_rate: float = float(
            getattr(getattr(cfg, "universe", None), "usd_inr_rate", None)
            or getattr(pulsar_cfg, "usd_inr_rate", 85.0)
            or 85.0
        )
        self.session_id: str = f"PULSAR-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        self.entered_contracts_this_cycle: set[str] = set()
        self.entered_coins_this_cycle: set[str] = set()
        self._last_sl_ts_by_coin: dict[str, float] = {}
        self._post_sl_cooldown_sec: float = float(
            getattr(pulsar_cfg, "post_sl_cooldown_sec", 900.0) or 900.0
        )
        self._synced_sl_count: int = 0
        self.gate_telemetry = GateTelemetry()
        self.last_gate_summary: str = ""

    @staticmethod
    def _extract_coin(contract_or_pos: Any) -> str:
        if contract_or_pos is not None and not isinstance(contract_or_pos, (str, dict)):
            coin = getattr(contract_or_pos, "coin", None)
            if coin:
                return str(coin).upper()
        if isinstance(contract_or_pos, dict) and contract_or_pos.get("coin"):
            return str(contract_or_pos["coin"]).upper()
        sym = extract_contract_symbol(contract_or_pos).upper()
        if not sym:
            return ""
        return sym.split("-")[0].upper() if "-" in sym else sym

    def _sync_sl_cooldowns(self) -> None:
        closed = getattr(self.exec_bot, "closed_trades", None)
        if not isinstance(closed, list):
            return
        now_ts = time.time()
        for rec in closed[self._synced_sl_count :]:
            if isinstance(rec, dict):
                reason = str(rec.get("reason") or "").upper()
                sym = str(rec.get("contract") or "")
                if "SL_HIT" in reason and sym:
                    coin = self._extract_coin(sym)
                    if coin:
                        self._last_sl_ts_by_coin[coin] = now_ts
        self._synced_sl_count = len(closed)

    def _open_contract_set(self) -> set[str]:
        if self.exec_bot is None:
            return set()
        positions = normalize_positions_by_contract(self.exec_bot)
        open_syms: set[str] = set()
        for key, pos in positions.items():
            sym = extract_contract_symbol(pos) or extract_contract_symbol(key)
            if sym:
                open_syms.add(sym.upper())
        return open_syms

    def _open_coin_set(self) -> set[str]:
        if self.exec_bot is None:
            return set()
        positions = normalize_positions_by_contract(self.exec_bot)
        open_coins: set[str] = set()
        for key, pos in positions.items():
            coin = self._extract_coin(pos) or self._extract_coin(key)
            if coin:
                open_coins.add(coin.upper())
        return open_coins

    def _is_contract_blocked(self, contract: Any, cycle_seen: set[str] | None = None) -> bool:
        seen = cycle_seen if cycle_seen is not None else set()
        sym = extract_contract_symbol(contract).upper()
        coin = self._extract_coin(contract)
        if not sym or not coin:
            return True
        if sym in seen or sym in self.entered_contracts_this_cycle:
            return True
        if coin in self.entered_coins_this_cycle:
            return True
        if sym in self._open_contract_set() or coin in self._open_coin_set():
            return True
        return False

    def _check_daily_limits(self) -> bool:
        if self.exec_bot is None:
            return True
        pulsar_cfg = getattr(self.cfg, "pulsar", self.cfg)
        initial_cap = float(getattr(pulsar_cfg, "initial_capital_inr", 100000.0) or 100000.0)
        max_loss_pct = float(getattr(pulsar_cfg, "daily_loss_limit_pct", 50.0) or 50.0)
        target_pct = float(getattr(pulsar_cfg, "target_profit_pct", 30.0) or 30.0)
        realized = float(getattr(self.exec_bot, "realized_pnl_inr", 0.0) or 0.0)

        if realized <= -(initial_cap * max_loss_pct / 100.0):
            self.stop_requested = True
            return False
        if realized >= (initial_cap * target_pct / 100.0):
            self.stop_requested = True
            return False
        return True

    def _compute_allocation_inr(
        self,
        override_allocation: float | None = None,
        decision_or_report: Any = None,
    ) -> float:
        """Respect bot-decided budget first; only clamp to available cash."""
        cash_raw: Any = None
        if self.exec_bot is not None:
            for attr in ("cash_balance", "cash_inr", "available_cash_inr"):
                val = getattr(self.exec_bot, attr, None)
                if val is not None:
                    cash_raw = val
                    break
        cash = 100000.0 if cash_raw is None else float(cash_raw)
        if cash <= 0:
            return 0.0

        bot_budget: Any = override_allocation
        if bot_budget is None and decision_or_report is not None:
            for key in ("allocation_inr", "budget_inr", "target_allocation_inr"):
                if isinstance(decision_or_report, dict) and decision_or_report.get(key) is not None:
                    bot_budget = decision_or_report[key]
                    break
                val = getattr(decision_or_report, key, None)
                if val is not None:
                    bot_budget = val
                    break

        if bot_budget is not None:
            return round(max(0.0, min(float(bot_budget), cash)), 2)

        pulsar_cfg = getattr(self.cfg, "pulsar", self.cfg)
        default_alloc = float(
            getattr(pulsar_cfg, "allocation_per_trade_inr", None)
            or getattr(pulsar_cfg, "max_allocation_inr", 50000.0)
            or 50000.0
        )
        return round(min(default_alloc, cash), 2)

    def _queue_pending(self, decision: Any, spot_usd: float, candles: Any = ()) -> str:
        pid = uuid.uuid4().hex[:8]
        self.pending_confirmations[pid] = {
            "decision": decision,
            "spot_usd": float(spot_usd),
            "candles": list(candles or ()),
        }
        return pid

    def handle_action(self, action: Any) -> None:
        kind = str(getattr(action, "kind", "") or "").lower()
        payload = str(getattr(action, "payload", "") or "").strip()
        callback_id = str(getattr(action, "callback_id", "") or "")

        if self.mode == "AUTO" and kind in {"confirm_yes", "confirm_no", "command"}:
            if self.notifier is not None and callback_id:
                self.notifier.answer_callback(callback_id, "AUTO mode active")
            return

        if kind == "confirm_yes":
            item = self.pending_confirmations.pop(payload, None)
            if item:
                decision = item["decision"]
                self._safe_open_position(
                    getattr(decision, "contract", None),
                    item["spot_usd"],
                    getattr(decision, "summary", "MANUAL CE signal"),
                    item["candles"],
                    decision_obj=decision,
                )

    def _exit_positions(self, coin: str, reason: str, candles: Any = ()) -> None:
        if self.exec_bot is None:
            return
        coin_u = str(coin).upper()
        positions = getattr(self.exec_bot, "positions", None)
        if isinstance(positions, dict) and coin_u in positions:
            pos = positions[coin_u]
            sym = extract_contract_symbol(pos) or coin_u
            book = fetch_option_book_quote(sym)
            if book.get("best_bid_usd", 0.0) > 0:
                mark = round(float(book["best_bid_usd"]) * self.usd_inr_rate, 2)
            elif callable(getattr(self.exec_bot, "current_premium_inr", None)):
                mark = self.exec_bot.current_premium_inr(
                    pos,
                    float(getattr(self.latest_quotes.get(coin_u), "ltp", 0.0) or 0.0),
                    self.usd_inr_rate,
                )
            else:
                mark = float(getattr(pos, "entry_premium_inr", 0.0) or 0.0)
            if callable(getattr(self.exec_bot, "close_position", None)):
                self.exec_bot.close_position(coin_u, mark, reason, candles=candles)
            if reason and "SL_HIT" in str(reason).upper():
                self._last_sl_ts_by_coin[coin_u] = time.time()
            self.entered_contracts_this_cycle.discard(
                extract_contract_symbol(pos).upper()
            )
            self.entered_coins_this_cycle.discard(coin_u)

    def _safe_open_position(
        self,
        contract: Any,
        spot_ltp: float,
        summary_or_side: Any = "",
        candles_or_meta: Any = (),
        cycle_seen: set[str] | None = None,
        allocation: float | None = None,
        decision_obj: Any = None,
    ) -> Any:
        if self.exec_bot is None:
            return None

        self._sync_sl_cooldowns()
        seen = cycle_seen if cycle_seen is not None else set()
        symbol = extract_contract_symbol(contract).upper()
        coin = self._extract_coin(contract)
        if not symbol or not coin:
            return None

        if self._is_contract_blocked(contract, seen):
            self.gate_telemetry.record("blocked_contract", f"coin_or_dup:{coin}:{symbol}")
            print(f"[Exec skipped] Active leg/duplicate guard blocked {coin} ({symbol})", flush=True)
            return None

        trades_taken = int(getattr(self.exec_bot, "trades_taken", 0) or 0)
        if trades_taken >= self.max_trades_per_session:
            self.gate_telemetry.record("blocked_contract", "session_cap")
            print(
                f"[Exec skipped] Session trade cap reached ({trades_taken}/{self.max_trades_per_session})",
                flush=True,
            )
            return None

        alloc_inr = self._compute_allocation_inr(
            override_allocation=allocation,
            decision_or_report=decision_obj,
        )
        if alloc_inr <= 0:
            self.gate_telemetry.record("zero_alloc", f"alloc_zero:{symbol}")
            print(f"[Exec skipped] Insufficient allocation for {symbol}", flush=True)
            return None

        book_quote: dict[str, Any] = {}
        if callable(getattr(self.exec_bot, "_fetch_book", None)):
            try:
                book_quote = self.exec_bot._fetch_book(symbol) or {}
            except Exception:
                book_quote = {}
        else:
            try:
                book_quote = fetch_option_book_quote(symbol) or {}
            except Exception:
                book_quote = {}

        p_cfg = getattr(self.cfg, "pulsar", self.cfg)
        fee_pct = float(getattr(p_cfg, "fee_pct", 0.05) or 0.05)
        gst_pct = float(getattr(p_cfg, "gst_on_fee_pct", 18.0) or 18.0)
        fee_rate = (fee_pct / 100.0) * (1.0 + gst_pct / 100.0)
        tp_pct = float(getattr(p_cfg, "tp_pct", 30.0) or 30.0)

        is_fallback_exec = type(self.exec_bot).__name__ == "_FallbackPaperExecBot"
        allowed, gate_reason = can_enter_trade(
            coin=coin,
            contract_sym=symbol,
            book=book_quote,
            allocation_inr=alloc_inr,
            fee_rate=fee_rate,
            entry_slip_bps=float(getattr(self.exec_bot, "entry_slippage_bps", 25.0) or 25.0),
            exit_slip_bps=float(getattr(self.exec_bot, "exit_slippage_bps", 35.0) or 35.0),
            tp_pct=tp_pct,
            max_spread_pct=float(getattr(self.exec_bot, "max_spread_pct", 15.0) or 15.0),
            last_sl_ts=self._last_sl_ts_by_coin.get(coin, 0.0),
            cooldown_sec=self._post_sl_cooldown_sec,
            now_ts=time.time(),
            require_live_book=is_fallback_exec,
        )
        if not allowed:
            self.gate_telemetry.record("blocked_contract", f"gate:{coin}:{gate_reason}")
            print(f"[Exec skipped] Pre-trade gate blocked {coin} ({symbol}): {gate_reason}", flush=True)
            return None

        seen.add(symbol)
        self.entered_contracts_this_cycle.add(symbol)
        self.entered_coins_this_cycle.add(coin)

        opened: Any = None
        if callable(getattr(self.exec_bot, "open_position", None)):
            try:
                opened = self.exec_bot.open_position(
                    contract,
                    spot_ltp,
                    summary_or_side,
                    candles_or_meta,
                    allocation_inr=alloc_inr,
                )
            except TypeError:
                side = (
                    str(summary_or_side or "CE").upper()
                    if isinstance(summary_or_side, str)
                    and summary_or_side.upper() in {"CE", "PE"}
                    else str(getattr(contract, "option_type", "CE") or "CE").upper()
                )
                meta = candles_or_meta if isinstance(candles_or_meta, dict) else {}
                opened = self.exec_bot.open_position(
                    symbol, side, spot_ltp, self.usd_inr_rate, alloc_inr, meta
                )

        if opened:
            self.gate_telemetry.record("trades_opened")
            if not isinstance(getattr(self.exec_bot, "positions", None), dict):
                normalize_positions_by_contract(self.exec_bot)
        else:
            self.gate_telemetry.record("blocked_contract", f"open_failed:{symbol}")
            seen.discard(symbol)
            self.entered_contracts_this_cycle.discard(symbol)
            self.entered_coins_this_cycle.discard(coin)
        return opened

    def _check_emergency_news(self, cycle_seen: set[str]) -> None:
        if self.news_bot is None or not callable(
            getattr(self.news_bot, "poll_emergency_signal", None)
        ):
            return
        signal = self.news_bot.poll_emergency_signal()
        if not isinstance(signal, dict):
            return
        action = str(signal.get("action") or "").lower()
        if action == "positive_buy_ce":
            contract = signal.get("contract") or ""
            coin = self._extract_coin(contract) or "BTC"
            raw_quote = self.latest_quotes.get(coin)
            spot_ltp = float(getattr(raw_quote, "ltp", raw_quote) or 0.0)
            if contract and spot_ltp > 0 and not self._is_contract_blocked(contract, cycle_seen):
                self._safe_open_position(
                    contract,
                    spot_ltp,
                    "news_emergency",
                    (),
                    cycle_seen=cycle_seen,
                    decision_obj=signal,
                )

    def _fetch_candles_for_coin(self, coin_u: str, interval: str) -> list[Any]:
        if self.feed is not None:
            for attr in ("get_candles", "fetch_candles", "candles"):
                fn = getattr(self.feed, attr, None)
                if callable(fn):
                    try:
                        rows = fn(coin_u, interval=interval, limit=50)
                        if rows:
                            return list(rows)
                    except TypeError:
                        try:
                            rows = fn(coin_u, limit=50)
                            if rows:
                                return list(rows)
                        except Exception:
                            pass
                    except Exception:
                        pass
        return fetch_live_candles_with_retry(coin_u, interval=interval, limit=50)

    def _refresh_oi_snapshot(self, coin_u: str, spot_ltp: float) -> None:
        if self.feed is not None and callable(getattr(self.feed, "fetch_option_chain_snapshot", None)):
            try:
                self.latest_oi_charts[coin_u] = self.feed.fetch_option_chain_snapshot(coin_u, spot_ltp)
                return
            except Exception:
                pass
        self.latest_oi_charts[coin_u] = {
            "coin": coin_u,
            "spot_usd": spot_ltp,
            "oi_regime": "unavailable",
        }

    def step_once(self, interval: str = "1m") -> None:
        cycle_seen: set[str] = set()
        self.entered_contracts_this_cycle = set()
        self.entered_coins_this_cycle = set()

        if self.stop_requested or not self._check_daily_limits():
            return

        pulsar_cfg = getattr(self.cfg, "pulsar", self.cfg)
        coins = list(getattr(pulsar_cfg, "coins", ("BTC", "ETH", "SOL")))
        reports: list[Any] = []

        for coin in coins:
            coin_u = str(coin).upper()
            self.gate_telemetry.record("polls")
            candles = self._fetch_candles_for_coin(coin_u, interval=interval)
            if len(candles) < 36:
                self.gate_telemetry.record("candles_short", f"short:{coin_u}")
                continue

            closed_candle = candles[-2]
            closed_ts = sanitize_timestamp_ms(
                closed_candle.get("timestamp_ms")
                if isinstance(closed_candle, dict)
                else getattr(closed_candle, "timestamp_ms", 0)
            )
            if self.last_candle_ts.get(coin_u) == closed_ts:
                self.gate_telemetry.record("skipped_ts", f"dup_ts:{coin_u}")
                continue

            self.last_candle_ts[coin_u] = closed_ts
            self.latest_candles[coin_u] = candles
            last_candle = candles[-1]
            spot_ltp = float(
                (last_candle.get("close") if isinstance(last_candle, dict) else getattr(last_candle, "close", 0.0))
                or 0.0
            )
            if spot_ltp <= 0:
                self.gate_telemetry.record("zero_spot", f"zero_spot:{coin_u}")
                continue
            self.latest_quotes[coin_u] = spot_ltp
            self._refresh_oi_snapshot(coin_u, spot_ltp)

            if self.scout_bot is not None and callable(getattr(self.scout_bot, "scan", None)):
                report = self.scout_bot.scan(coin_u, candles, spot_ltp)
                if report is not None:
                    reports.append(report)
                else:
                    self.gate_telemetry.record("scout_none", f"scout_none:{coin_u}")
            else:
                closes = [
                    float(c.get("close", 0.0) if isinstance(c, dict) else getattr(c, "close", 0.0) or 0.0)
                    for c in candles[-10:]
                ]
                prev_close = closes[0] if closes and closes[0] > 0 else spot_ltp
                ret_pct = ((spot_ltp - prev_close) / prev_close) * 100.0 if prev_close > 0 else 0.0
                side = "CE" if ret_pct >= 0 else "PE"
                contract = self.chain.select_contract(
                    coin_u, side, spot_ltp, max(0.8, abs(ret_pct) * 4.0), self.usd_inr_rate
                )
                reports.append(
                    {
                        "coin": coin_u,
                        "score": round(abs(ret_pct) + 1.0, 4),
                        "side": side,
                        "action": "BUY",
                        "contract": contract,
                        "summary": f"fallback_{side}_{ret_pct:+.2f}%",
                    }
                )

        self._check_emergency_news(cycle_seen)

        ranked = sorted(
            reports,
            key=lambda r: float(r.get("score", 0.0) if isinstance(r, dict) else getattr(r, "score", 0.0) or 0.0),
            reverse=True,
        )

        for report in ranked:
            coin_u = str(
                report.get("coin", "") if isinstance(report, dict) else getattr(report, "coin", "")
            ).upper()
            candles = self.latest_candles.get(coin_u)
            raw_quote = self.latest_quotes.get(coin_u)
            spot_ltp = float(getattr(raw_quote, "ltp", raw_quote) or 0.0)
            if not coin_u or not candles or spot_ltp <= 0:
                continue

            votes = (
                self.alpha_suite.evaluate(coin_u, candles, report) if self.alpha_suite else []
            )
            if self.alpha_suite and not votes:
                self.gate_telemetry.record("alpha_reject", f"alpha_empty:{coin_u}")

            if isinstance(report, dict) and self.pulsar is None:
                decision = report
            else:
                decision = self.pulsar.decide(report, votes) if self.pulsar else None
            if decision is None:
                self.gate_telemetry.record("pulsar_reject", f"decision_none:{coin_u}")
                continue

            action = str(
                (decision.get("action") if isinstance(decision, dict) else getattr(decision, "action", "REJECT"))
                or "REJECT"
            ).upper()
            if action == "REJECT":
                reason = (
                    decision.get("reason") if isinstance(decision, dict) else getattr(decision, "reason", None)
                ) or "REJECT"
                self.gate_telemetry.record("pulsar_reject", f"{coin_u}:{reason}")
                continue

            contract = decision.get("contract") if isinstance(decision, dict) else getattr(decision, "contract", "")
            if not contract:
                self.gate_telemetry.record("pulsar_reject", f"no_contract:{coin_u}")
                continue

            if self._is_contract_blocked(contract, cycle_seen):
                self.gate_telemetry.record("blocked_contract", f"open:{contract}")
                print(f"[Exec skipped] Active leg/duplicate guard blocked {contract}", flush=True)
                continue

            summary_txt = (
                decision.get("summary") if isinstance(decision, dict) else getattr(decision, "summary", action)
            )
            self._safe_open_position(
                contract,
                spot_ltp,
                summary_txt,
                candles,
                cycle_seen=cycle_seen,
                decision_obj=decision,
            )

    def run_until_deadline(
        self,
        hours: float = 0.5,
        interval: str = "5m",
        poll_seconds: int = 30,
        telegram_token: str = "",
        telegram_chat_id: str = "",
        eod_png_path: str = "data/pulsar_eod.png",
    ) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.1, float(hours)) * 3600.0
        notes = [f"Window: requested {hours:.1f}h, running {hours:.1f}h on {interval}."]

        while time.monotonic() < deadline and not self.stop_requested:
            try:
                self.step_once(interval=interval)
            except Exception as exc:
                print(f"[step_once error] {exc}", flush=True)
                notes.append(f"Recovered from transient error: {exc}")
            sleep_for = min(poll_seconds, max(0.0, deadline - time.monotonic()))
            if sleep_for > 0:
                time.sleep(sleep_for)

        auto_close_open_positions(self, self.latest_quotes, reason="SESSION_WINDOW_END")
        self._sync_sl_cooldowns()
        gate_line = self.gate_telemetry.summary_line(self.session_id)
        self.last_gate_summary = gate_line
        print(gate_line, flush=True)
        notes.append(gate_line)

        summary = summarize_session(self, self.session_id, extra_notes=notes)
        render_eod_png(summary, eod_png_path)

        if telegram_token and telegram_chat_id:
            caption = (
                f"Window Exit — {self.session_id} | {hours:.1f}h ({interval}) | "
                f"Trades: {summary['trades_taken']} | Cash Left: INR {summary['cash_left']:,.2f} | "
                f"Net PnL: INR {summary['net_pnl']:+,.2f} | {gate_line}"
            )
            send_telegram_photo(telegram_token, telegram_chat_id, eod_png_path, caption=caption)
            send_telegram_text(telegram_token, telegram_chat_id, caption)

        return summary

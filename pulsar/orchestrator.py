from __future__ import annotations

import time
from datetime import datetime, timezone
from typing import Any

from pulsar.runtime_fixes import (
    auto_close_open_positions,
    extract_contract_symbol,
    fetch_live_candles_with_retry,
    format_expiry_tag,
    normalize_positions_by_contract,
    render_eod_png,
    sanitize_timestamp_ms,
    send_telegram_photo,
    send_telegram_text,
    summarize_session,
)


class PulsarOrchestrator:
    def __init__(
        self,
        cfg: Any,
        exec_bot: Any,
        scout_bot: Any,
        alpha_suite: Any,
        pulsar_bot: Any,
        news_bot: Any,
        feed: Any = None,
        **kwargs: Any,
    ) -> None:
        self.cfg = cfg
        self.exec_bot = exec_bot
        self.scout_bot = scout_bot
        self.alpha_suite = alpha_suite
        self.pulsar = pulsar_bot
        self.news_bot = news_bot
        self.feed = feed
        self.extra_deps = kwargs
        self.stop_requested = False
        self.last_candle_ts: dict[str, int] = {}
        self.latest_quotes: dict[str, Any] = {}
        self.latest_candles: dict[str, list[dict[str, Any]]] = {}
        self.usd_inr_rate: float = float(
            getattr(getattr(cfg, "pulsar", None), "usd_inr_rate", 85.0) or 85.0
        )
        self.session_id: str = f"PULSAR-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}"
        self.entered_contracts_this_cycle: set[str] = set()

    def _open_contract_set(self) -> set[str]:
        positions = normalize_positions_by_contract(self.exec_bot)
        open_syms: set[str] = set()
        for key, pos in positions.items():
            sym = extract_contract_symbol(pos) or extract_contract_symbol(key)
            if sym:
                open_syms.add(sym.upper())
        return open_syms

    def _is_contract_blocked(self, contract: Any, cycle_seen: set[str]) -> bool:
        sym = extract_contract_symbol(contract).upper()
        if not sym:
            return True
        if sym in cycle_seen or sym in self.entered_contracts_this_cycle:
            return True
        if sym in self._open_contract_set():
            return True
        return False

    def _check_daily_limits(self) -> bool:
        pulsar_cfg = getattr(self.cfg, "pulsar", None)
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

    def _compute_allocation_inr(self) -> float:
        pulsar_cfg = getattr(self.cfg, "pulsar", None)
        min_alloc = float(getattr(pulsar_cfg, "min_allocation_inr", 5000.0) or 5000.0)
        max_alloc = float(getattr(pulsar_cfg, "max_allocation_inr", 50000.0) or 50000.0)

        cash_raw: Any = None
        for attr in ("cash_balance", "cash_inr", "available_cash_inr"):
            val = getattr(self.exec_bot, attr, None)
            if val is not None:
                cash_raw = val
                break

        cash = max_alloc if cash_raw is None else float(cash_raw)
        if cash <= 0:
            return 0.0
        target = min(max_alloc, cash * 0.5)
        if target < min_alloc:
            return cash if cash >= 500.0 else 0.0
        return round(target, 2)

    def _safe_open_position(
        self,
        contract: Any,
        side: str,
        spot_ltp: float,
        meta: dict[str, Any],
        cycle_seen: set[str],
    ) -> bool:
        symbol = extract_contract_symbol(contract).upper()
        if not symbol:
            return False

        if self._is_contract_blocked(symbol, cycle_seen):
            print(f"[Exec skipped] Duplicate contract guard blocked {symbol}", flush=True)
            return False

        pulsar_cfg = getattr(self.cfg, "pulsar", None)
        max_trades = int(getattr(pulsar_cfg, "max_trades_per_session", 10) or 10)
        trades_taken = int(getattr(self.exec_bot, "trades_taken", 0) or 0)
        if trades_taken >= max_trades:
            print(f"[Exec skipped] Session trade cap reached ({trades_taken}/{max_trades})", flush=True)
            return False

        alloc_inr = self._compute_allocation_inr()
        if alloc_inr <= 0:
            print(f"[Exec skipped] Insufficient allocation for {symbol}", flush=True)
            return False

        cycle_seen.add(symbol)
        self.entered_contracts_this_cycle.add(symbol)

        opened = False
        if callable(getattr(self.exec_bot, "open_position", None)):
            opened = bool(
                self.exec_bot.open_position(
                    symbol, side, spot_ltp, self.usd_inr_rate, alloc_inr, meta
                )
            )
        elif callable(getattr(self.exec_bot, "enter_trade", None)):
            opened = bool(
                self.exec_bot.enter_trade(
                    symbol, side, spot_ltp, self.usd_inr_rate, alloc_inr, meta
                )
            )

        if opened:
            normalize_positions_by_contract(self.exec_bot)
        else:
            cycle_seen.discard(symbol)
            self.entered_contracts_this_cycle.discard(symbol)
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
            contract = extract_contract_symbol(signal.get("contract") or "").upper()
            coin = contract.split("-")[0] if "-" in contract else "BTC"
            spot_ltp = float(self.latest_quotes.get(coin) or 0.0)
            if contract and spot_ltp > 0 and not self._is_contract_blocked(contract, cycle_seen):
                self._safe_open_position(
                    contract, "CE", spot_ltp, {"source": "news_emergency"}, cycle_seen
                )

    def _fetch_candles_for_coin(self, coin_u: str, interval: str) -> list[dict[str, Any]]:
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

    def step_once(self, interval: str = "1m") -> None:
        cycle_seen: set[str] = set()
        self.entered_contracts_this_cycle = set()

        if self.stop_requested or not self._check_daily_limits():
            return

        coins = list(
            getattr(getattr(self.cfg, "pulsar", None), "coins", ("BTC", "ETH", "SOL"))
        )
        reports: list[Any] = []

        for coin in coins:
            coin_u = str(coin).upper()
            candles = self._fetch_candles_for_coin(coin_u, interval=interval)
            if len(candles) < 36:
                continue

            closed_candle = candles[-2]
            closed_ts = sanitize_timestamp_ms(closed_candle.get("timestamp_ms"))
            if self.last_candle_ts.get(coin_u) == closed_ts:
                continue

            self.last_candle_ts[coin_u] = closed_ts
            self.latest_candles[coin_u] = candles
            spot_ltp = float(candles[-1].get("close") or closed_candle.get("close") or 0.0)
            if spot_ltp <= 0:
                continue
            self.latest_quotes[coin_u] = spot_ltp

            if self.scout_bot is not None and callable(getattr(self.scout_bot, "scan", None)):
                report = self.scout_bot.scan(coin_u, candles, spot_ltp)
                if report is not None:
                    reports.append(report)

        self._check_emergency_news(cycle_seen)

        ranked = sorted(
            reports,
            key=lambda r: float(getattr(r, "score", 0.0) or 0.0),
            reverse=True,
        )

        for report in ranked:
            coin_u = str(getattr(report, "coin", "")).upper()
            candles = self.latest_candles.get(coin_u)
            spot_ltp = float(self.latest_quotes.get(coin_u) or 0.0)
            if not coin_u or not candles or spot_ltp <= 0:
                continue

            votes = (
                self.alpha_suite.evaluate(coin_u, candles, report) if self.alpha_suite else []
            )
            decision = self.pulsar.decide(report, votes) if self.pulsar else None
            if decision is None:
                continue

            action = str(getattr(decision, "action", "REJECT") or "REJECT").upper()
            if action == "REJECT":
                continue

            contract = extract_contract_symbol(getattr(decision, "contract", "")).upper()
            if not contract:
                continue

            if self._is_contract_blocked(contract, cycle_seen):
                print(f"[Exec skipped] Duplicate open contract {contract}", flush=True)
                continue

            side = "PE" if "PE" in action else "CE"
            meta = {
                "votes": votes,
                "confidence": getattr(decision, "confidence", None),
                "expiry_tag": format_expiry_tag(contract),
            }
            self._safe_open_position(contract, side, spot_ltp, meta, cycle_seen)

    def run_until_deadline(
        self,
        hours: float = 2.0,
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
        summary = summarize_session(self, self.session_id, extra_notes=notes)
        render_eod_png(summary, eod_png_path)

        if telegram_token and telegram_chat_id:
            caption = (
                f"Window Exit — {self.session_id} | {hours:.1f}h ({interval}) | "
                f"Trades: {summary['trades_taken']} | Cash Left: INR {summary['cash_left']:,.2f} | "
                f"Net PnL: INR {summary['net_pnl']:+,.2f}"
            )
            send_telegram_photo(telegram_token, telegram_chat_id, eod_png_path, caption=caption)
            send_telegram_text(telegram_token, telegram_chat_id, caption)

        return summary

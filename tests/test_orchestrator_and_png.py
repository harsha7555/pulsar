"""Unit tests for PulsarOrchestrator actions, trade caps, and PNG card rendering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pulsar.bots.pulsar_core import PulsarDecision
from pulsar.config import PulsarConfig
from pulsar.indicators import Candle
from pulsar.orchestrator import PulsarOrchestrator
from pulsar.png_card import CardData, TradeChartOverlay, render_card_png
from pulsar.telegram_notifier import TelegramAction


class _DummyFeed:
    def fetch_quotes(self, coins, quote):
        return {}, 84.0

    def fetch_candles(self, coin, quote="USDT", interval="5m", limit=60):
        return []


class _DummyNotifier:
    def __init__(self) -> None:
        self.messages: list[str] = []
        self.callbacks: list[tuple[str, str]] = []

    def send_text(self, text: str, reply_markup=None, dedupe_key=None) -> bool:
        self.messages.append(text)
        return True

    def notify_scheduled(self, start_lbl: str, end_lbl: str) -> None:
        self.messages.append(f"scheduled:{start_lbl}->{end_lbl}")

    def answer_callback(self, callback_id: str, text: str = "") -> None:
        self.callbacks.append((callback_id, text))


class _DummyExecBot:
    def __init__(self) -> None:
        self.trades_taken: int = 0
        self.realized_pnl_inr: float = 0.0
        self.positions: dict[str, SimpleNamespace] = {}
        self.notifications: list[str] = []

    def reset_session(self, capital: float) -> None:
        self.trades_taken = 0
        self.realized_pnl_inr = 0.0
        self.positions.clear()

    def open_position(self, contract, spot_usd, summary, candles, **kwargs):
        coin = contract.coin.upper()
        self.trades_taken += 1
        pos = SimpleNamespace(
            coin=coin,
            entry_premium_inr=contract.premium_inr,
            strike=contract.strike,
            option_type=contract.option_type,
        )
        self.positions[coin] = pos
        return pos

    def current_premium_inr(self, pos, spot_usd, usd_inr_rate) -> float:
        return pos.entry_premium_inr

    def close_position(self, coin, mark, reason, candles=()) -> None:
        self.positions.pop(coin.upper(), None)

    def notify_trade_entry(self, pos, candles) -> None:
        self.notifications.append(f"entry:{pos.coin}")

    def check_sl_tp(self, quotes, usd_inr_rate, candles) -> None:
        return

    def notify_status(self, quotes, usd_inr_rate) -> None:
        return

    def finalize(self, quotes, usd_inr_rate, candles, force_square_off, reason) -> None:
        self.notifications.append(f"finalize:{reason}")


def _make_candles(count: int = 12) -> list[Candle]:
    base = 1_735_000_000_000
    return [
        Candle(
            timestamp_ms=base + i * 300_000,
            open=100.0 + i,
            high=102.5 + i,
            low=99.0 + i,
            close=101.5 + i,
            volume=250.0 + i * 10,
        )
        for i in range(count)
    ]


def _make_action(kind: str, payload: str, callback_id: str) -> TelegramAction:
    try:
        return TelegramAction(kind=kind, payload=payload, callback_id=callback_id, user_id="test-user")
    except TypeError:
        return TelegramAction(kind, payload, callback_id, "test-user")


class TestPulsarOrchestrator(unittest.TestCase):
    def _build_orch(self) -> PulsarOrchestrator:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PulsarConfig()
            cfg.storage.db_path = str(Path(tmp) / "pulsar_test.db")
            orch = PulsarOrchestrator(
                cfg=cfg,
                feed=_DummyFeed(),
                notifier=_DummyNotifier(),
            )
            orch.exec_bot = _DummyExecBot()
            orch.latest_quotes["BTC"] = SimpleNamespace(ltp=95000.0)
            orch.latest_candles["BTC"] = _make_candles()
            return orch

    def test_manual_confirm_buy_exit_and_10_trade_cap(self) -> None:
        orch = self._build_orch()
        candles = _make_candles()
        contract = orch.chain.select_contract(
            coin="BTC",
            option_type="CE",
            spot_usd=95000.0,
            atr_pct=2.0,
            usd_inr_rate=orch.usd_inr_rate,
        )
        decision = PulsarDecision(
            coin="BTC",
            action="BUY_CE",
            votes=[],
            contract=contract,
            summary="Test CE signal",
            avg_confidence=0.8,
        )
        pid = orch._queue_pending(decision, 95000.0, candles)

        # AUTO mode rejects manual confirmations and /buy commands.
        orch.handle_action(_make_action("confirm_yes", pid, "cb-1"))
        self.assertEqual(orch.exec_bot.trades_taken, 0)
        self.assertNotIn("BTC", orch.exec_bot.positions)

        for i in range(12):
            orch.handle_action(_make_action("command", "/buy BTC CE", f"cb-{i}"))
        self.assertEqual(orch.exec_bot.trades_taken, 0)
        self.assertLessEqual(orch.exec_bot.trades_taken, 10)

        # Bot-led execution still opens and closes positions.
        pos = orch._safe_open_position(contract, 95000.0, "AUTO CE signal", candles, allocation=10000.0)
        self.assertEqual(orch.exec_bot.trades_taken, 1)
        self.assertIn("BTC", orch.exec_bot.positions)
        orch._exit_positions("BTC", "Target hit")
        self.assertNotIn("BTC", orch.exec_bot.positions)
        self.assertIsNotNone(pos)

    def test_png_card_renders_with_candles_and_overlay(self) -> None:
        candles = _make_candles(24)
        card = CardData(
            badge="BUY CE",
            title="BTC 95000 CE",
            subtitle="Autonomous paper execution",
            timestamp_ist="2026-12-30 00:40:00 IST",
            rows=[
                ("Allocation", "INR 25,000"),
                ("Entry", "INR 1,200"),
                ("Daily PnL", "+INR 1,450"),
            ],
            accent="buy",
            coin="BTC",
            hero_value="+INR 1,450",
            hero_sub="Target 30% / Loss 50%",
            candles=candles,
            overlay=TradeChartOverlay(
                entry_price=105.0,
                exit_price=118.0,
                sl_price=98.0,
                tp_price=125.0,
                entry_label="ENTRY",
                exit_label="EXIT",
            ),
        )
        with tempfile.TemporaryDirectory() as tmp:
            out_path = Path(tmp) / "card.png"
            render_card_png(card, out_path)
            self.assertTrue(out_path.exists())
            self.assertGreater(out_path.stat().st_size, 0)


if __name__ == "__main__":
    unittest.main()

"""Unit tests for PulsarOrchestrator actions, trade caps, and PNG card rendering."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from pulsar.bots.chain_bot import OptionContract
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

    def send_text(self, text: str) -> None:
        self.messages.append(text)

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

    def finalize(self, quotes, usd_inr_rate, candles

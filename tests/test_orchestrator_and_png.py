import tempfile
import unittest
from pathlib import Path

from pulsar.bots.alpha_bots import AlphaVote
from pulsar.bots.pulsar_core import PulsarDecision
from pulsar.coindcx_feed import UnderlyingQuote
from pulsar.config import PulsarConfig
from pulsar.indicators import Candle
from pulsar.orchestrator import PulsarOrchestrator
from pulsar.storage import PulsarStorage
from pulsar.telegram_notifier import TelegramAction


class _MockFeed:
    def fetch_quotes(self, coins, quote="USDT"):
        return {
            "BTC": UnderlyingQuote("BTC", "BTCUSDT", "B-BTC_USDT", 90000.0, 90010.0, 90005.0, 1766646000000),
        }, 85.5

    def fetch_candles(self, coin, quote="USDT", interval="15m", limit=160):
        return [Candle(1766646000000 + i * 900_000, 90000 + i * 20, 90080 + i * 20, 89950 + i * 20, 90040 + i * 20, 40.0) for i in range(45)]


class _MockNotifier:
    def __init__(self) -> None:
        self.pngs: list[Path] = []
        self.texts: list[str] = []
        self.actions: list[TelegramAction] = []

    def send_png(self, png_path, caption="", inline_buttons=None) -> bool:
        self.pngs.append(Path(png_path))
        return True

    def send_text(self, text: str) -> bool:
        self.texts.append(text)
        return True

    def answer_callback(self, callback_id: str, text: str) -> None:
        pass

    def poll_actions(self):
        out = list(self.actions)
        self.actions.clear()
        return out


class TestPulsarOrchestrator(unittest.TestCase):
    def test_manual_confirm_buy_exit_and_10_trade_cap(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = PulsarConfig()
            cfg.universe.coins = ["BTC"]
            cfg.session.start_time_ist = "now"
            cfg.session.end_time_ist = "23:59"
            cfg.pulsar.mode = "manual_confirm"
            cfg.pulsar.max_trades_per_session = 10
            cfg.storage.db_path = str(Path(tmp) / "pulsar.db")
            cfg.storage.png_dir = str(Path(tmp) / "cards")

            notifier = _MockNotifier()
            store = PulsarStorage(cfg.storage.db_path)
            orch = PulsarOrchestrator(cfg, feed=_MockFeed(), notifier=notifier, storage=store)
            orch.latest_quotes, _ = orch.feed.fetch_quotes(["BTC"])
            orch.latest_candles["BTC"] = orch.feed.fetch_candles("BTC")

            contract = orch.chain.select_contract("BTC", "CE", 90005.0, 1.2, 85.5)
            dec = PulsarDecision(
                "BTC",
                "TAKE_CE",
                contract,
                82,
                [AlphaVote("MomentumAlpha", "BTC", "CE", 82, "Test")],
                "Test Consensus",
            )
            orch._queue_pending(dec, 90005.0, orch.latest_candles["BTC"])
            pid = next(iter(orch.pending.keys()))

            # Approve via /take with exact INR fill premium
            notifier.actions.append(TelegramAction("command", f"/take {pid} 3500", "u1"))
            orch._poll_telegram()
            self.assertEqual(orch.exec_bot.trades_taken, 1)
            self.assertIn("BTC", orch.exec_bot.positions)

            # Close manually via /sell at higher premium
            notifier.actions.append(TelegramAction("command", "/sell BTC 4900", "u1"))
            orch._poll_telegram()
            self.assertEqual(len(orch.exec_bot.positions), 0)
            self.assertEqual(len(orch.exec_bot.closed_trades), 1)
            self.assertGreater(orch.exec_bot.closed_trades[0].net_pnl_inr, 0.0)

            # Exhaust remaining 9 trade slots and verify 11th is blocked
            for i in range(9):
                notifier.actions.append(TelegramAction("command", f"/buy BTC CE 3000", "u1"))
                orch._poll_telegram()
                notifier.actions.append(TelegramAction("command", "/sell BTC 3100", "u1"))
                orch._poll_telegram()

            self.assertEqual(orch.exec_bot.trades_taken, 10)
            notifier.actions.append(TelegramAction("command", "/buy BTC PE 3000", "u1"))
            orch._poll_telegram()
            self.assertEqual(orch.exec_bot.trades_taken, 10)
            self.assertTrue(any("10/10" in t for t in notifier.texts))

            for p in notifier.pngs:
                self.assertTrue(p.exists())
                self.assertTrue(p.read_bytes().startswith(b"\x89PNG\r\n\x1a\n"))
            store.close()


if __name__ == "__main__":
    unittest.main()

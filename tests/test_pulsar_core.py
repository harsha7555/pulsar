import unittest
from datetime import datetime

from pulsar.bots.alpha_bots import AlphaBotSuite, AlphaVote
from pulsar.bots.chain_bot import ChainBot
from pulsar.bots.pulsar_core import PulsarMasterBot
from pulsar.bots.scout_bot import ScoutBot
from pulsar.clock import IST
from pulsar.coindcx_feed import UnderlyingQuote
from pulsar.config import AlphaConfig, DecisionConfig
from pulsar.indicators import Candle


def _trending_candles(start: float = 90000.0, step: float = 80.0, count: int = 50) -> list[Candle]:
    base_ms = 1766646000000
    out = []
    px = start
    for i in range(count):
        vol = 30.0 if i < count - 2 else 95.0
        out.append(Candle(base_ms + i * 900_000, px, px + abs(step) * 1.4, px - abs(step) * 0.4, px + step, vol))
        px += step
    return out


class TestPulsarBots(unittest.TestCase):
    def test_chain_bot_selects_atm_ce_and_pe(self) -> None:
        cb = ChainBot("ATM")
        ref = datetime(2026, 12, 25, 13, 10, 0, tzinfo=IST)
        ce = cb.select_contract("BTC", "CE", 90210.0, 1.2, 85.5, ref=ref)
        pe = cb.select_contract("ETH", "PE", 3422.0, 1.5, 85.5, ref=ref)

        self.assertEqual(ce.strike, 90000.0)
        self.assertEqual(ce.contract_symbol, "BTC-25DEC26-90000-CE")
        self.assertGreater(ce.premium_inr, 0.0)

        self.assertEqual(pe.strike, 3400.0)
        self.assertEqual(pe.contract_symbol, "ETH-25DEC26-3400-PE")

    def test_scout_and_pulsar_consensus_and_10_cap(self) -> None:
        candles = _trending_candles(90000.0, 120.0, 50)
        q = UnderlyingQuote("BTC", "BTCUSDT", "B-BTC_USDT", 95800.0, 95810.0, 95805.0, 1766690000000)
        scout = ScoutBot(min_adx=10.0, max_spread_pct=0.25)
        rep = scout.scan_coin("BTC", q, candles)
        self.assertTrue(rep.tradeable)
        self.assertEqual(rep.trend_bias, "BULL")

        pulsar = PulsarMasterBot(DecisionConfig(min_consensus_votes=2, max_trades_per_session=10))
        votes = [
            AlphaVote("MomentumAlpha", "BTC", "CE", 84, "Aligned bull"),
            AlphaVote("OIWallAlpha", "BTC", "CE", 76, "Cleared 95000 wall"),
            AlphaVote("LiquiditySweepAlpha", "BTC", "WAIT", 15, "None"),
        ]
        dec = pulsar.decide(rep, votes, usd_inr_rate=85.5, trades_taken=0, open_coins=set())
        self.assertEqual(dec.action, "TAKE_CE")
        self.assertIsNotNone(dec.contract)
        assert dec.contract is not None
        self.assertEqual(dec.contract.option_type, "CE")

        # Enforce strict 10-trade limit
        blocked = pulsar.decide(rep, votes, usd_inr_rate=85.5, trades_taken=10, open_coins=set())
        self.assertEqual(blocked.action, "REJECT")
        self.assertIn("10/10", blocked.summary)

    def test_alpha_bots_run_all_four(self) -> None:
        candles = _trending_candles(3300.0, 8.0, 60)
        suite = AlphaBotSuite(AlphaConfig())
        votes = suite.evaluate_all("ETH", candles)
        self.assertEqual(len(votes), 4)

    def test_default_capital_one_lakh_and_validation(self) -> None:
        from pulsar.config import PulsarConfig

        cfg = PulsarConfig()
        self.assertEqual(cfg.pulsar.initial_capital_inr, 100_000.0)
        self.assertEqual(cfg.pulsar.allocation_per_trade_inr, 10_000.0)
        cfg.pulsar.initial_capital_inr = 250_000.0
        cfg.pulsar.allocation_per_trade_inr = 25_000.0
        cfg.validate()


if __name__ == "__main__":
    unittest.main()

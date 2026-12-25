"""CLI entry point for Pulsar Multi-Bot Options Decision System."""

from __future__ import annotations

import argparse
from pathlib import Path

from .bots.alpha_bots import AlphaBotSuite
from .bots.chain_bot import ChainBot
from .bots.scout_bot import ScoutBot
from .clock import fmt_ist, now_ist
from .coindcx_feed import CoinDCXFeed
from .config import PulsarConfig, VALID_END_ACTIONS, VALID_MODES, VALID_STRIKE_MODES
from .indicators import Candle
from .orchestrator import PulsarOrchestrator
from .png_card import CardData, TradeChartOverlay, render_card_png
from .storage import PulsarStorage
from .telegram_notifier import TelegramNotifier


def _ask(prompt: str, default: str) -> str:
    val = input(f"{prompt} [{default}]: ").strip()
    return val or default


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pulsar Bot — CoinDCX CE/PE Multi-Bot Options System (IST)")
    parser.add_argument("--config", default="config.local.json", help="Path to JSON config")
    parser.add_argument("--bot-token", help="Telegram Bot Token (overrides config)")
    parser.add_argument("--channel-id", help="Telegram Group or Channel ID (overrides config)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_live = sub.add_parser("live", help="Run IST live Pulsar multi-bot session")
    p_live.add_argument("--start", help="IST start time HH:MM or 'now'")
    p_live.add_argument("--end", help="IST end time HH:MM (e.g. 23:30)")
    p_live.add_argument("--mode", choices=VALID_MODES)
    p_live.add_argument("--coins", help="Comma-separated coins, e.g. BTC,ETH,SOL")
    p_live.add_argument("--strike", choices=VALID_STRIKE_MODES)
    p_live.add_argument("--capital", type=float, help="Paper capital in INR (default 100000 = 1 Lakh)")
    p_live.add_argument("--alloc", type=float, help="Per-trade allocation in INR (default 10000)")
    p_live.add_argument("--max-trades", type=int)
    p_live.add_argument("--end-action", choices=VALID_END_ACTIONS)
    p_live.add_argument("--interactive", action="store_true")

    sub.add_parser("scan", help="Run one live ScoutBot + AlphaBots + ChainBot scan on CoinDCX")
    sub.add_parser("status", help="Show latest Pulsar SQLite session status")

    p_png = sub.add_parser("test-png", help="Render sample Pulsar PNG card (and send to Telegram if configured)")
    p_png.add_argument("--kind", choices=("morning", "buy", "sell"), default="buy")
    p_png.add_argument("--out", default="data/cards/pulsar_sample.png")

    args = parser.parse_args(argv)
    cfg_file = args.config if Path(args.config).exists() else ("config.json" if Path("config.json").exists() else None)
    cfg = PulsarConfig.load(cfg_file)
    if args.bot_token:
        cfg.telegram.bot_token = args.bot_token.strip()
    if args.channel_id:
        cfg.telegram.channel_id = args.channel_id.strip()

    if args.command == "live":
        if args.interactive:
            print(f"Current Indian Time (IST): {fmt_ist()}")
            cfg.session.start_time_ist = _ask("Start time IST (HH:MM or 'now')", now_ist().strftime("%H:%M"))
            cfg.session.end_time_ist = _ask("End time IST (HH:MM)", cfg.session.end_time_ist)
            cfg.pulsar.mode = _ask("Mode (manual_confirm / auto / manual_only)", cfg.pulsar.mode)
            cfg.pulsar.strike_mode = _ask("Strike selection (ATM / OTM1)", cfg.pulsar.strike_mode)
            cfg.pulsar.initial_capital_inr = float(
                _ask("Paper capital INR (1 Lakh = 100000)", f"{cfg.pulsar.initial_capital_inr:.0f}")
            )
            cfg.pulsar.max_trades_per_session = int(_ask("Max trade allocation", str(cfg.pulsar.max_trades_per_session)))
            default_alloc = round(cfg.pulsar.initial_capital_inr / cfg.pulsar.max_trades_per_session, 2)
            cfg.pulsar.allocation_per_trade_inr = float(
                _ask("Per-trade allocation INR", f"{default_alloc:.0f}")
            )
            cfg.session.end_action = _ask("End action (hold / square_off)", cfg.session.end_action)

        if args.start:
            cfg.session.start_time_ist = args.start
        if args.end:
            cfg.session.end_time_ist = args.end
        if args.mode:
            cfg.pulsar.mode = args.mode
        if args.coins:
            cfg.universe.coins = [c.strip().upper() for c in args.coins.split(",") if c.strip()]
        if args.strike:
            cfg.pulsar.strike_mode = args.strike
        if args.capital is not None:
            cfg.pulsar.initial_capital_inr = args.capital
        if args.alloc is not None:
            cfg.pulsar.allocation_per_trade_inr = args.alloc
        if args.max_trades is not None:
            cfg.pulsar.max_trades_per_session = args.max_trades
        if args.end_action:
            cfg.session.end_action = args.end_action

        cfg.validate()
        PulsarOrchestrator(cfg).run()
        return 0

    if args.command == "scan":
        feed = CoinDCXFeed()
        quotes, fx = feed.fetch_quotes(cfg.universe.coins, cfg.universe.quote)
        usd_inr = fx or cfg.universe.usd_inr_rate
        scout = ScoutBot()
        alphas = AlphaBotSuite(cfg.alphas)
        chain = ChainBot(cfg.pulsar.strike_mode)
        reports = []
        for c in cfg.universe.coins:
            q = quotes.get(c)
            if not q:
                continue
            candles = feed.fetch_candles(c, cfg.universe.quote, cfg.universe.timeframe, cfg.universe.candle_lookback)
            reports.append(scout.scan_coin(c, q, candles))
        for r in scout.rank(reports):
            votes = alphas.evaluate_all(r.coin, r.candles)
            vtxt = ", ".join(f"{v.bot_name}:{v.direction}({v.confidence}%)" for v in votes)
            atm_ce = chain.select_contract(r.coin, "CE", r.quote.ltp, r.atr_pct, usd_inr)
            print(f"[{r.coin}] Spot=${r.quote.ltp:,.2f} | Score={r.score} | ADX={r.adx_val} | {atm_ce.contract_symbol}~INR {atm_ce.premium_inr:,.1f} | {vtxt}")
        return 0

    if args.command == "status":
        store = PulsarStorage(cfg.storage.db_path)
        sess = store.get_latest_session()
        if not sess:
            print("No Pulsar sessions recorded yet.")
            return 0
        print("Session:", sess)
        print("Open Option Positions:", store.get_open_positions())
        print("Closed Option Trades:", len(store.get_session_trades(sess["session_id"])))
        return 0

    if args.command == "test-png":
        now_ms = int(now_ist().timestamp() * 1000)
        candles = [
            Candle(now_ms - (35 - i) * 900_000, 90000 + i * 60, 90220 + i * 60, 89900 + i * 60, 90120 + i * 60, 20 + i)
            for i in range(35)
        ]
        if args.kind == "morning":
            card = CardData(
                badge="GOOD MORNING",
                title="Good Morning! Pulsar Core Live",
                subtitle="5-Bot Options Engine Active  |  Coins: BTC, ETH, SOL",
                hero_value="INR 100,000",
                hero_sub=f"Started @ {fmt_ist(None, '%H:%M:%S IST')}",
                timestamp_ist=fmt_ist(),
                accent="MORNING",
                rows=[
                    ("SESSION START", "09:00:00 IST"),
                    ("SESSION END", "23:30:00 IST"),
                    ("PRODUCT", "OPTIONS CE / PE"),
                    ("MAX ALLOCATION", "0 / 10 TRADES"),
                    ("CONSENSUS", "2+ AlphaBots"),
                    ("COINS", "BTC, ETH, SOL"),
                ],
                series=[100000, 100450, 101200, 101900],
            )
        elif args.kind == "sell":
            card = CardData(
                badge="CE CLOSED",
                coin="BTC",
                title="CLOSED BTC-25DEC26-90000-CE",
                subtitle="Target Hit (>= INR 4,800.00)",
                hero_value="+INR 1,580.00",
                hero_sub=f"+49.38%  |  Closed @ {fmt_ist(None, '%H:%M:%S IST')}",
                timestamp_ist=fmt_ist(),
                accent="PROFIT",
                rows=[
                    ("COIN / CONTRACT", "BTC CE (90,000)"),
                    ("ENTRY TIME (IST)", "12:51:14 IST"),
                    ("CLOSE TIME (IST)", fmt_ist(None, "%H:%M:%S IST")),
                    ("HOLD DURATION", "16m 08s"),
                    ("ENTRY PREM", "INR 3,200.00"),
                    ("EXIT PREM", "INR 4,800.00"),
                    ("FEES + GST", "INR 20.00"),
                    ("NET PNL", "+INR 1,580.00"),
                    ("CASH BALANCE", "INR 101,580.00"),
                ],
                candles=candles,
                overlay=TradeChartOverlay(entry_price=90600.0, exit_price=92100.0, entry_label="ENTRY", exit_label="CLOSE"),
            )
        else:
            card = CardData(
                badge="BUY CE 1/10",
                coin="BTC",
                title="TAKEN: BTC-25DEC26-90000-CE",
                subtitle="OPTIONS BUY CE  |  Pulsar Consensus CE [3/4 bots]",
                hero_value="INR 3,200.00",
                hero_sub=f"Taken @ {fmt_ist(None, '%H:%M:%S IST')}",
                timestamp_ist=fmt_ist(),
                accent="BUY",
                rows=[
                    ("COIN / CONTRACT", "BTC CE (90,000)"),
                    ("TRADE TYPE", "OPTIONS BUY CE"),
                    ("ENTRY TIME (IST)", fmt_ist(None, "%H:%M:%S IST")),
                    ("PREMIUM PRICE", "INR 3,200.00"),
                    ("SL / TP PREM", "2,400.0 / 4,800.0"),
                    ("TRADES USED", "1 / 10"),
                ],
                candles=candles,
                overlay=TradeChartOverlay(entry_price=92100.0, entry_label="BUY CE"),
            )
        out = render_card_png(card, args.out)
        print(f"Rendered sample PNG: {out}")
        notifier = TelegramNotifier(cfg.telegram)
        if notifier.active:
            print("Sent to Telegram:", notifier.send_png(out, caption="Pulsar Bot Test PNG"))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())

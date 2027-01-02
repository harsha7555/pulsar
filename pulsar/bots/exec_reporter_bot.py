"""Bot 5: ExecReporterBot — Tracks CE/PE positions, SL/TP, 10-trade cap, and sends realistic Telegram PNGs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Sequence

from .chain_bot import ChainBot, OptionContract
from .pulsar_core import PulsarDecision
from ..clock import fmt_ist, format_duration, now_ist
from ..coindcx_feed import UnderlyingQuote
from ..config import PulsarConfig
from ..indicators import Candle
from ..png_card import CardData, TradeChartOverlay, render_card_png
from ..storage import PulsarStorage
from ..telegram_notifier import TelegramNotifier


@dataclass
class OptionPosition:
    coin: str
    contract: OptionContract
    qty: float
    entry_premium_inr: float
    entry_cost_inr: float
    entry_fee_inr: float
    sl_premium_inr: float
    tp_premium_inr: float
    entry_spot_usd: float
    opened_dt: datetime
    opened_ist: str
    opened_hms_ist: str
    order_type: str
    reason: str


@dataclass
class ClosedOptionTrade:
    coin: str
    contract: OptionContract
    qty: float
    entry_premium_inr: float
    exit_premium_inr: float
    fees_inr: float
    net_pnl_inr: float
    pnl_pct: float
    opened_ist: str
    opened_hms_ist: str
    closed_ist: str
    closed_hms_ist: str
    duration_str: str
    exit_reason: str


class ExecReporterBot:
    """Manages live/signal-assisted CoinDCX CE/PE positions and emits realistic PNG receipts."""

    def __init__(
        self,
        session_id: str,
        planned_end_ist: str,
        cfg: PulsarConfig,
        chain_bot: ChainBot,
        notifier: TelegramNotifier,
        storage: PulsarStorage,
        entry_slippage_bps: float = 0.0,
        exit_slippage_bps: float = 0.0,
        max_spread_pct: float = 15.0,
    ) -> None:
        self.session_id = session_id
        self.started_ist = fmt_ist()
        self.planned_end_ist = planned_end_ist
        self.cfg = cfg
        self.chain_bot = chain_bot
        self.notifier = notifier
        self.storage = storage
        self.entry_slippage_bps = float(entry_slippage_bps or 0.0)
        self.exit_slippage_bps = float(exit_slippage_bps or 0.0)
        self.max_spread_pct = float(max_spread_pct or 15.0)

        self.cash_inr = cfg.pulsar.initial_capital_inr
        self.trades_taken = 0
        self.total_fees_inr = 0.0
        self.positions: dict[str, OptionPosition] = {}
        self.closed_trades: list[ClosedOptionTrade] = []
        self.equity_history: list[float] = [cfg.pulsar.initial_capital_inr]
        self.status = "ACTIVE"
        self.limit_notified = False
        self._png_seq = 0

        self.png_dir = Path(cfg.storage.png_dir)
        self.png_dir.mkdir(parents=True, exist_ok=True)
        self._sync_session()

    def _fee_rate(self) -> float:
        base = self.cfg.pulsar.fee_pct / 100.0
        return base * (1.0 + self.cfg.pulsar.gst_on_fee_pct / 100.0)

    @staticmethod
    def _slip_mult(bps: float, side: str) -> float:
        b = max(0.0, float(bps or 0.0)) / 10000.0
        return (1.0 + b) if side.upper() == "BUY" else max(0.0, 1.0 - b)

    def _sync_session(self, ended_ist: str | None = None) -> None:
        self.storage.upsert_session(
            {
                "session_id": self.session_id,
                "started_ist": self.started_ist,
                "planned_end_ist": self.planned_end_ist,
                "ended_ist": ended_ist,
                "mode": self.cfg.pulsar.mode,
                "initial_capital_inr": self.cfg.pulsar.initial_capital_inr,
                "cash_inr": self.cash_inr,
                "trades_taken": self.trades_taken,
                "max_trades": self.cfg.pulsar.max_trades_per_session,
                "total_fees_inr": self.total_fees_inr,
                "status": self.status,
            }
        )

    def _emit_png(
        self,
        tag: str,
        card: CardData,
        caption: str = "",
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> Path:
        self._png_seq += 1
        out = self.png_dir / f"{self.session_id}_{self._png_seq:04d}_{tag}.png"
        render_card_png(card, out)
        print(f"[{card.timestamp_ist}] [{card.badge}] {card.title} -> {out}")
        self.notifier.send_png(out, caption=caption, inline_buttons=buttons)
        return out

    def open_position(
        self,
        contract: OptionContract,
        spot_usd: float,
        reason: str,
        candles: Sequence[Candle] = (),
        custom_premium_inr: float | None = None,
        confidence: float | None = None,
        consensus_votes: int | None = None,
    ) -> OptionPosition:
        if self.trades_taken >= self.cfg.pulsar.max_trades_per_session:
            raise ValueError(
                f"Max trade allocation reached ({self.trades_taken}/{self.cfg.pulsar.max_trades_per_session})"
            )
        if contract.coin in self.positions:
            raise ValueError(f"Position already open for {contract.coin}")

        base_prem_inr = custom_premium_inr if (custom_premium_inr and custom_premium_inr > 0) else contract.premium_inr
        prem_inr = round(base_prem_inr * self._slip_mult(self.entry_slippage_bps, "BUY"), 2)
        if hasattr(self.cfg.pulsar, "compute_trade_allocation") and confidence is not None:
            votes = consensus_votes if consensus_votes is not None else self.cfg.pulsar.min_consensus_votes
            target_budget = self.cfg.pulsar.compute_trade_allocation(
                available_capital_inr=self.cash_inr,
                confidence=confidence,
                consensus_votes=votes,
            )
        else:
            target_budget = min(self.cfg.pulsar.allocation_per_trade_inr, self.cash_inr * 0.5)
        budget = min(target_budget, self.cash_inr)

        fee_rate = self._fee_rate()
        qty = round((budget / (1.0 + fee_rate)) / max(1.0, prem_inr), 4)
        if qty <= 0:
            raise ValueError("Insufficient capital for option contract")

        cost = qty * prem_inr
        fee = cost * fee_rate
        self.cash_inr -= cost + fee
        self.total_fees_inr += fee
        self.trades_taken += 1

        sl_prem = round(prem_inr * (1.0 - self.cfg.pulsar.sl_pct / 100.0), 2)
        tp_prem = round(prem_inr * (1.0 + self.cfg.pulsar.tp_pct / 100.0), 2)
        opened_dt = now_ist()

        pos = OptionPosition(
            coin=contract.coin,
            contract=contract,
            qty=qty,
            entry_premium_inr=prem_inr,
            entry_cost_inr=cost,
            entry_fee_inr=fee,
            sl_premium_inr=sl_prem,
            tp_premium_inr=tp_prem,
            entry_spot_usd=spot_usd,
            opened_dt=opened_dt,
            opened_ist=fmt_ist(opened_dt),
            opened_hms_ist=fmt_ist(opened_dt, "%H:%M:%S IST"),
            order_type=f"OPTIONS BUY {contract.option_type}",
            reason=reason,
        )
        self.positions[contract.coin] = pos
        self.storage.upsert_position(
            {
                "coin": pos.coin,
                "session_id": self.session_id,
                "contract_symbol": contract.contract_symbol,
                "option_type": contract.option_type,
                "strike": contract.strike,
                "qty": pos.qty,
                "entry_premium_inr": pos.entry_premium_inr,
                "sl_premium_inr": pos.sl_premium_inr,
                "tp_premium_inr": pos.tp_premium_inr,
                "opened_ist": pos.opened_ist,
                "reason": pos.reason,
            }
        )
        self._sync_session()
        self.notify_trade_entry(pos, candles)
        if self.trades_taken >= self.cfg.pulsar.max_trades_per_session and not self.limit_notified:
            self.notify_max_limit()
        return pos

    def current_premium_inr(self, pos: OptionPosition, spot_usd: float, usd_inr_rate: float) -> float:
        prem_usd = self.chain_bot.reprice_usd(
            spot_usd=spot_usd,
            strike=pos.contract.strike,
            expiry_dt=pos.contract.expiry_ist,
            iv=pos.contract.iv,
            option_type=pos.contract.option_type,
        )
        return round(prem_usd * usd_inr_rate * self._slip_mult(self.exit_slippage_bps, "SELL"), 2)

    def close_position(
        self,
        coin: str,
        exit_premium_inr: float,
        exit_reason: str,
        candles: Sequence[Candle] = (),
        exit_spot_usd: float | None = None,
        pre_slipped: bool = False,
    ) -> ClosedOptionTrade:
        c = coin.upper()
        if c not in self.positions:
            raise ValueError(f"No open option position for {c}")
        pos = self.positions.pop(c)
        effective_exit_prem = (
            float(exit_premium_inr)
            if pre_slipped
            else round(float(exit_premium_inr) * self._slip_mult(self.exit_slippage_bps, "SELL"), 2)
        )
        proceeds = pos.qty * effective_exit_prem
        exit_fee = proceeds * self._fee_rate()
        self.cash_inr += proceeds - exit_fee
        self.total_fees_inr += exit_fee

        total_fees = pos.entry_fee_inr + exit_fee
        net_pnl = (proceeds - pos.entry_cost_inr) - total_fees
        pnl_pct = (net_pnl / pos.entry_cost_inr * 100.0) if pos.entry_cost_inr > 0 else 0.0
        closed_dt = now_ist()

        trade = ClosedOptionTrade(
            coin=c,
            contract=pos.contract,
            qty=pos.qty,
            entry_premium_inr=pos.entry_premium_inr,
            exit_premium_inr=effective_exit_prem,
            fees_inr=total_fees,
            net_pnl_inr=net_pnl,
            pnl_pct=pnl_pct,
            opened_ist=pos.opened_ist,
            opened_hms_ist=pos.opened_hms_ist,
            closed_ist=fmt_ist(closed_dt),
            closed_hms_ist=fmt_ist(closed_dt, "%H:%M:%S IST"),
            duration_str=format_duration(pos.opened_dt, closed_dt),
            exit_reason=exit_reason,
        )
        self.closed_trades.append(trade)
        self.storage.delete_position(c)
        self.storage.insert_trade(
            {
                "session_id": self.session_id,
                "coin": trade.coin,
                "contract_symbol": trade.contract.contract_symbol,
                "option_type": trade.contract.option_type,
                "qty": trade.qty,
                "entry_premium_inr": trade.entry_premium_inr,
                "exit_premium_inr": trade.exit_premium_inr,
                "fees_inr": trade.fees_inr,
                "net_pnl_inr": trade.net_pnl_inr,
                "opened_ist": trade.opened_ist,
                "closed_ist": trade.closed_ist,
                "duration_str": trade.duration_str,
                "exit_reason": trade.exit_reason,
            }
        )
        self._sync_session()
        self.notify_trade_exit(trade, candles, exit_spot_usd or pos.entry_spot_usd, pos.entry_spot_usd)
        return trade

    def check_sl_tp(
        self,
        quotes: dict[str, UnderlyingQuote],
        usd_inr_rate: float,
        candles_by_coin: dict[str, Sequence[Candle]],
    ) -> list[ClosedOptionTrade]:
        exits: list[ClosedOptionTrade] = []
        for coin in list(self.positions.keys()):
            q = quotes.get(coin)
            if not q:
                continue
            pos = self.positions[coin]
            mark_inr = self.current_premium_inr(pos, q.ltp, usd_inr_rate)
            if mark_inr <= pos.sl_premium_inr:
                exits.append(
                    self.close_position(
                        coin,
                        mark_inr,
                        f"Stop-Loss Hit (<= INR {pos.sl_premium_inr:,.2f})",
                        candles_by_coin.get(coin, ()),
                        q.ltp,
                        pre_slipped=True,
                    )
                )
            elif mark_inr >= pos.tp_premium_inr:
                exits.append(
                    self.close_position(
                        coin,
                        mark_inr,
                        f"Target Hit (>= INR {pos.tp_premium_inr:,.2f})",
                        candles_by_coin.get(coin, ()),
                        q.ltp,
                        pre_slipped=True,
                    )
                )
        return exits

    def mark_to_market(self, quotes: dict[str, UnderlyingQuote], usd_inr_rate: float) -> tuple[float, float]:
        val = 0.0
        unreal = 0.0
        for coin, pos in self.positions.items():
            q = quotes.get(coin)
            prem = self.current_premium_inr(pos, q.ltp, usd_inr_rate) if q else pos.entry_premium_inr
            cur_val = pos.qty * prem
            val += cur_val
            unreal += cur_val - pos.entry_cost_inr
        return self.cash_inr + val, unreal

    # --- Realistic Telegram PNG Notifications ---

    def notify_scheduled(self, start_ist: str, end_ist: str) -> None:
        card = CardData(
            badge="GOOD MORNING",
            title="Good Morning! Pulsar Bot Scheduled",
            subtitle=f"Waiting for IST start @ {start_ist}  |  Coins: {', '.join(self.cfg.universe.coins)}",
            hero_value=start_ist,
            hero_sub="Scheduled IST Start",
            timestamp_ist=fmt_ist(),
            accent="MORNING",
            rows=[
                ("START TIME (IST)", start_ist),
                ("END TIME (IST)", end_ist),
                ("PRODUCT", "COINDCX OPTIONS (CE / PE)"),
                ("MODE", self.cfg.pulsar.mode.upper()),
                ("MAX TRADES", f"0 / {self.cfg.pulsar.max_trades_per_session}"),
                ("CAPITAL", f"INR {self.cash_inr:,.0f}"),
            ],
        )
        self._emit_png("scheduled", card, caption="Good Morning! Pulsar Bot scheduled for your IST window.")

    def notify_started(self, start_ist: str, end_ist: str) -> None:
        card = CardData(
            badge="GOOD MORNING",
            title="Good Morning! Pulsar Core Live",
            subtitle=f"5-Bot Options Engine Active  |  Coins: {', '.join(self.cfg.universe.coins)}",
            hero_value=f"INR {self.cash_inr:,.0f}",
            hero_sub=f"Started @ {fmt_ist(None, '%H:%M:%S IST')}",
            timestamp_ist=fmt_ist(),
            accent="MORNING",
            rows=[
                ("SESSION START", start_ist),
                ("SESSION END", end_ist),
                ("PRODUCT", "OPTIONS CE / PE"),
                ("DECISION RULE", f"{self.cfg.pulsar.min_consensus_votes}+ AlphaBots Consensus"),
                ("MAX ALLOCATION", f"0 / {self.cfg.pulsar.max_trades_per_session} TRADES"),
                ("END ACTION", self.cfg.session.end_action.upper()),
            ],
            series=self.equity_history,
        )
        self._emit_png("started", card, caption="Good Morning! Pulsar Multi-Bot Options Terminal is LIVE.")

    def notify_signal_prompt(
        self,
        pending_id: str,
        decision: PulsarDecision,
        spot_usd: float,
        candles: Sequence[Candle],
    ) -> None:
        assert decision.contract is not None
        c = decision.contract
        slots = f"{self.trades_taken}/{self.cfg.pulsar.max_trades_per_session}"
        card = CardData(
            badge=f"PULSAR {c.option_type} SIGNAL",
            coin=c.coin,
            title=f"BUY {c.contract_symbol}",
            subtitle=decision.summary,
            hero_value=f"INR {c.premium_inr:,.2f}",
            hero_sub=f"Conf {decision.avg_confidence}%  |  @ {fmt_ist(None, '%H:%M:%S IST')}",
            timestamp_ist=fmt_ist(),
            accent="ALERT",
            rows=[
                ("COIN / OPTION", f"{c.coin} {c.option_type} (Strike {c.strike:,.0f})"),
                ("EXPIRY (IST)", f"{c.expiry_tag} 17:30 IST"),
                ("SIGNAL TIME", fmt_ist(None, "%H:%M:%S IST")),
                ("UNDERLYING", f"${spot_usd:,.2f}"),
                ("TRADES USED", slots),
                ("TAP OR REPLY", f"/take {pending_id} [INR_PRICE]"),
            ],
            candles=candles,
            overlay=TradeChartOverlay(entry_price=spot_usd, entry_label=f"{c.option_type}"),
        )
        buttons = [
            [
                {"text": f"Take {c.coin} {c.option_type}", "callback_data": f"TAKE:{pending_id}"},
                {"text": "Skip Trade", "callback_data": f"SKIP:{pending_id}"},
            ]
        ]
        self._emit_png(
            f"signal_{c.coin}_{c.option_type}",
            card,
            caption=f"Pulsar Decision [{pending_id}]: {c.contract_symbol} (~INR {c.premium_inr:,.2f}). Execute on CoinDCX Options Chain & tap Take.",
            buttons=buttons,
        )

    def notify_trade_entry(self, pos: OptionPosition, candles: Sequence[Candle]) -> None:
        c = pos.contract
        card = CardData(
            badge=f"BUY {c.option_type} {self.trades_taken}/{self.cfg.pulsar.max_trades_per_session}",
            coin=pos.coin,
            title=f"TAKEN: {c.contract_symbol}",
            subtitle=f"{pos.order_type}  |  {pos.reason}",
            hero_value=f"INR {pos.entry_premium_inr:,.2f}",
            hero_sub=f"Taken @ {pos.opened_hms_ist}",
            timestamp_ist=pos.opened_ist,
            accent="BUY",
            rows=[
                ("COIN / CONTRACT", f"{pos.coin} {c.option_type} ({c.strike:,.0f})"),
                ("TRADE TYPE", pos.order_type),
                ("ENTRY TIME (IST)", pos.opened_hms_ist),
                ("PREMIUM PRICE", f"INR {pos.entry_premium_inr:,.2f}"),
                ("QUANTITY", f"{pos.qty:.4f} lots"),
                ("SL / TP PREM", f"{pos.sl_premium_inr:,.1f} / {pos.tp_premium_inr:,.1f}"),
                ("COST + FEE+GST", f"INR {pos.entry_cost_inr:,.2f} (+{pos.entry_fee_inr:.2f})"),
                ("TRADES USED", f"{self.trades_taken} / {self.cfg.pulsar.max_trades_per_session}"),
                ("CASH LEFT", f"INR {self.cash_inr:,.2f}"),
            ],
            candles=candles,
            overlay=TradeChartOverlay(entry_price=pos.entry_spot_usd, entry_label=f"BUY {c.option_type}"),
        )
        self._emit_png(
            f"buy_{pos.coin}_{c.option_type}",
            card,
            caption=f"TAKEN {c.contract_symbol} @ INR {pos.entry_premium_inr:,.2f} at {pos.opened_hms_ist} ({self.trades_taken}/{self.cfg.pulsar.max_trades_per_session})",
        )

    def notify_trade_exit(
        self,
        trade: ClosedOptionTrade,
        candles: Sequence[Candle],
        exit_spot_usd: float,
        entry_spot_usd: float,
    ) -> None:
        accent = "PROFIT" if trade.net_pnl_inr >= 0 else "LOSS"
        sign = "+" if trade.net_pnl_inr >= 0 else ""
        card = CardData(
            badge=f"{trade.contract.option_type} CLOSED",
            coin=trade.coin,
            title=f"CLOSED {trade.contract.contract_symbol}",
            subtitle=f"{trade.exit_reason}",
            hero_value=f"{sign}INR {trade.net_pnl_inr:,.2f}",
            hero_sub=f"{sign}{trade.pnl_pct:.2f}%  |  Closed @ {trade.closed_hms_ist}",
            timestamp_ist=trade.closed_ist,
            accent=accent,
            rows=[
                ("COIN / CONTRACT", f"{trade.coin} {trade.contract.option_type} ({trade.contract.strike:,.0f})"),
                ("ENTRY TIME (IST)", trade.opened_hms_ist),
                ("CLOSE TIME (IST)", trade.closed_hms_ist),
                ("HOLD DURATION", trade.duration_str),
                ("ENTRY PREM", f"INR {trade.entry_premium_inr:,.2f}"),
                ("EXIT PREM", f"INR {trade.exit_premium_inr:,.2f}"),
                ("FEES + GST", f"INR {trade.fees_inr:,.2f}"),
                ("NET PNL", f"{sign}INR {trade.net_pnl_inr:,.2f}"),
                ("CASH BALANCE", f"INR {self.cash_inr:,.2f}"),
            ],
            candles=candles,
            overlay=TradeChartOverlay(
                entry_price=entry_spot_usd,
                exit_price=exit_spot_usd,
                entry_label="ENTRY",
                exit_label="CLOSE",
            ),
        )
        self._emit_png(
            f"close_{trade.coin}_{trade.contract.option_type}",
            card,
            caption=f"CLOSED {trade.contract.contract_symbol} at {trade.closed_hms_ist} ({trade.duration_str}) | Net {sign}INR {trade.net_pnl_inr:,.2f}",
        )

    def notify_max_limit(self) -> None:
        self.limit_notified = True
        card = CardData(
            badge="LIMIT 10/10",
            title="MAX TRADE ALLOCATION REACHED",
            subtitle="Pulsar blocked new entries; managing open CE/PE SL & TP only",
            timestamp_ist=fmt_ist(),
            accent="LIMIT",
            rows=[
                ("TRADES TAKEN", f"{self.trades_taken} / {self.cfg.pulsar.max_trades_per_session}"),
                ("OPEN POSITIONS", str(len(self.positions))),
                ("CASH BALANCE", f"INR {self.cash_inr:,.2f}"),
            ],
            series=self.equity_history,
        )
        self._emit_png("max_limit", card, caption="Max allocation 10/10 reached. No more new trades this session.")

    def notify_status(self, quotes: dict[str, UnderlyingQuote], usd_inr_rate: float) -> None:
        equity, unreal = self.mark_to_market(quotes, usd_inr_rate)
        self.equity_history.append(equity)
        realized = sum(t.net_pnl_inr for t in self.closed_trades)
        card = CardData(
            badge="PULSAR STATUS",
            title=f"EQUITY: INR {equity:,.2f}",
            subtitle=f"Open: {', '.join(p.contract.contract_symbol for p in self.positions.values()) or 'None'}",
            timestamp_ist=fmt_ist(),
            accent="INFO",
            rows=[
                ("CASH BALANCE", f"INR {self.cash_inr:,.2f}"),
                ("TRADES USED", f"{self.trades_taken} / {self.cfg.pulsar.max_trades_per_session}"),
                ("REALIZED PNL", f"INR {realized:+,.2f}"),
                ("UNREALIZED PNL", f"INR {unreal:+,.2f}"),
                ("FEES + GST", f"INR {self.total_fees_inr:,.2f}"),
                ("STATUS TIME", fmt_ist(None, "%H:%M:%S IST")),
            ],
            series=self.equity_history[-40:],
        )
        self._emit_png("status", card)

    def finalize(
        self,
        quotes: dict[str, UnderlyingQuote],
        usd_inr_rate: float,
        candles_by_coin: dict[str, Sequence[Candle]],
        square_off: bool,
        end_reason: str,
    ) -> None:
        if square_off:
            for coin in list(self.positions.keys()):
                pos = self.positions[coin]
                q = quotes.get(coin)
                mark = self.current_premium_inr(pos, q.ltp, usd_inr_rate) if q else pos.entry_premium_inr
                self.close_position(
                    coin,
                    mark,
                    "Session End Square-Off",
                    candles_by_coin.get(coin, ()),
                    q.ltp if q else None,
                    pre_slipped=True if q else False,
                )

        self.status = "ENDED"
        self._sync_session(ended_ist=fmt_ist())
        equity, unreal = self.mark_to_market(quotes, usd_inr_rate)
        self.equity_history.append(equity)
        wins = sum(1 for t in self.closed_trades if t.net_pnl_inr > 0)
        losses = sum(1 for t in self.closed_trades if t.net_pnl_inr <= 0)
        realized = sum(t.net_pnl_inr for t in self.closed_trades)

        card = CardData(
            badge="SESSION END",
            title=f"FINAL EQUITY: INR {equity:,.2f}",
            subtitle=end_reason,
            timestamp_ist=fmt_ist(),
            accent="END",
            rows=[
                ("TRADES TAKEN", f"{self.trades_taken} / {self.cfg.pulsar.max_trades_per_session}"),
                ("CLOSED W / L", f"{wins} W / {losses} L"),
                ("REALIZED PNL", f"INR {realized:+,.2f}"),
                ("UNREALIZED PNL", f"INR {unreal:+,.2f}"),
                ("FEES + GST", f"INR {self.total_fees_inr:,.2f}"),
                ("CLOSED AT (IST)", fmt_ist(None, "%H:%M:%S IST")),
            ],
            series=self.equity_history,
        )
        self._emit_png("session_end", card, caption=f"Pulsar Session Ended ({end_reason}). Equity: INR {equity:,.2f}")

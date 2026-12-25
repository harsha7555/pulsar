"""Bot 4: PulsarMasterBot — The final decision-maker combining ScoutBot, AlphaBots, and ChainBot."""

from __future__ import annotations

from dataclasses import dataclass

from ..config import DecisionConfig
from .alpha_bots import AlphaVote
from .chain_bot import ChainBot, OptionContract
from .scout_bot import ScoutReport


@dataclass(frozen=True)
class PulsarDecision:
    """Final authoritative trade decision issued by Pulsar Core."""

    coin: str
    action: str               # "TAKE_CE", "TAKE_PE", or "REJECT"
    contract: OptionContract | None
    avg_confidence: int
    votes: list[AlphaVote]
    summary: str


class PulsarMasterBot:
    """Aggregates ScoutBot + AlphaBots + ChainBot and applies strict risk & 10-trade cap rules."""

    def __init__(self, cfg: DecisionConfig, chain_bot: ChainBot | None = None) -> None:
        self.cfg = cfg
        self.chain_bot = chain_bot or ChainBot(cfg.strike_mode)

    def decide(
        self,
        report: ScoutReport,
        votes: list[AlphaVote],
        usd_inr_rate: float,
        trades_taken: int,
        open_coins: set[str],
    ) -> PulsarDecision:
        if trades_taken >= self.cfg.max_trades_per_session:
            return PulsarDecision(
                report.coin, "REJECT", None, 0, votes,
                f"Max trade allocation reached ({trades_taken}/{self.cfg.max_trades_per_session})",
            )

        if report.coin in open_coins:
            return PulsarDecision(report.coin, "REJECT", None, 0, votes, f"Position already open on {report.coin}")

        if len(open_coins) >= self.cfg.max_open_positions:
            return PulsarDecision(
                report.coin, "REJECT", None, 0, votes,
                f"Max open positions ({len(open_coins)}/{self.cfg.max_open_positions})",
            )

        if not report.tradeable:
            return PulsarDecision(report.coin, "REJECT", None, 0, votes, f"Scout rejected: {report.skip_reason}")

        ce_votes = [v for v in votes if v.direction == "CE" and v.confidence >= self.cfg.min_confidence]
        pe_votes = [v for v in votes if v.direction == "PE" and v.confidence >= self.cfg.min_confidence]

        # Reject conflicting split signals
        if ce_votes and pe_votes and len(ce_votes) == len(pe_votes):
            return PulsarDecision(report.coin, "REJECT", None, 0, votes, "Conflicting CE vs PE AlphaBot votes")

        chosen_side = ""
        winning_votes: list[AlphaVote] = []
        if len(ce_votes) >= self.cfg.min_consensus_votes and len(ce_votes) > len(pe_votes):
            chosen_side, winning_votes = "CE", ce_votes
        elif len(pe_votes) >= self.cfg.min_consensus_votes and len(pe_votes) > len(ce_votes):
            chosen_side, winning_votes = "PE", pe_votes
        else:
            # High-conviction single-bot override check
            best_ce = max((v for v in ce_votes), key=lambda v: v.confidence, default=None)
            best_pe = max((v for v in pe_votes), key=lambda v: v.confidence, default=None)
            if best_ce and best_ce.confidence >= self.cfg.single_bot_override_confidence and not pe_votes:
                chosen_side, winning_votes = "CE", [best_ce]
            elif best_pe and best_pe.confidence >= self.cfg.single_bot_override_confidence and not ce_votes:
                chosen_side, winning_votes = "PE", [best_pe]

        if not chosen_side:
            return PulsarDecision(
                report.coin, "REJECT", None, 0, votes,
                f"No consensus (CE={len(ce_votes)}, PE={len(pe_votes)}, need {self.cfg.min_consensus_votes})",
            )

        avg_conf = int(sum(v.confidence for v in winning_votes) / len(winning_votes))
        contract = self.chain_bot.select_contract(
            coin=report.coin,
            option_type=chosen_side,
            spot_usd=report.quote.ltp,
            atr_pct=report.atr_pct,
            usd_inr_rate=usd_inr_rate,
        )
        voters = ", ".join(f"{v.bot_name}({v.confidence}%)" for v in winning_votes)
        summary = f"Pulsar Consensus {chosen_side} [{len(winning_votes)}/{len(votes)} bots]: {voters}"
        return PulsarDecision(
            coin=report.coin,
            action=f"TAKE_{chosen_side}",
            contract=contract,
            avg_confidence=avg_conf,
            votes=votes,
            summary=summary,
        )

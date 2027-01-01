from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class GateTelemetry:
    polls: int = 0
    candles_short: int = 0
    skipped_ts: int = 0
    zero_spot: int = 0
    scout_none: int = 0
    alpha_reject: int = 0
    pulsar_reject: int = 0
    blocked_contract: int = 0
    zero_alloc: int = 0
    trades_opened: int = 0
    reasons: dict[str, int] = field(default_factory=dict)

    def record(self, bucket: str, reason: str | None = None) -> None:
        if hasattr(self, bucket) and isinstance(getattr(self, bucket), int):
            setattr(self, bucket, getattr(self, bucket) + 1)
        if reason:
            key = " ".join(str(reason).split())[:80]
            self.reasons[key] = self.reasons.get(key, 0) + 1

    def summary_line(self, session_id: str = "") -> str:
        prefix = f"[{session_id}] " if session_id else ""
        top = (
            ", ".join(
                f"{k}={v}"
                for k, v in sorted(self.reasons.items(), key=lambda kv: kv[1], reverse=True)[:3]
            )
            or "none"
        )
        return (
            f"{prefix}[GATE-SUMMARY] polls={self.polls} short={self.candles_short} "
            f"dup_ts={self.skipped_ts} zero_spot={self.zero_spot} "
            f"scout_none={self.scout_none} alpha_rej={self.alpha_reject} "
            f"pulsar_rej={self.pulsar_reject} blocked={self.blocked_contract} "
            f"zero_alloc={self.zero_alloc} opened={self.trades_opened} top=({top})"
        )

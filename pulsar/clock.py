"""IST (Asia/Kolkata) timezone, session scheduling, and exact duration utilities."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _load_ist() -> tzinfo:
    try:
        return ZoneInfo("Asia/Kolkata")
    except ZoneInfoNotFoundError:
        return timezone(timedelta(hours=5, minutes=30), name="IST")


IST: tzinfo = _load_ist()


def now_ist() -> datetime:
    """Return current timezone-aware datetime in IST."""
    return datetime.now(IST)


def ms_to_ist(timestamp_ms: int) -> datetime:
    """Convert UTC epoch milliseconds to an IST datetime."""
    return datetime.fromtimestamp(timestamp_ms / 1000.0, tz=IST)


def fmt_ist(dt: datetime | None = None, fmt: str = "%Y-%m-%d %H:%M:%S IST") -> str:
    """Format datetime in IST."""
    return (dt or now_ist()).astimezone(IST).strftime(fmt)


def format_duration(start_dt: datetime, end_dt: datetime) -> str:
    """Format elapsed duration down to exact seconds."""
    total = max(0, int((end_dt - start_dt).total_seconds()))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h}h {m:02d}m {s:02d}s"
    return f"{m:02d}m {s:02d}s"


def parse_hhmm(value: str) -> tuple[int, int]:
    parts = value.strip().split(":")
    if len(parts) != 2:
        raise ValueError(f"Expected HH:MM time, got '{value}'")
    h, m = int(parts[0]), int(parts[1])
    if not (0 <= h <= 23 and 0 <= m <= 59):
        raise ValueError(f"Invalid HH:MM time '{value}'")
    return h, m


@dataclass(frozen=True)
class SessionWindow:
    """IST [start_dt, end_dt) execution window."""

    start_dt: datetime
    end_dt: datetime

    def state(self, current: datetime | None = None) -> str:
        now = (current or now_ist()).astimezone(IST)
        if now < self.start_dt:
            return "WAITING"
        if now >= self.end_dt:
            return "ENDED"
        return "ACTIVE"

    def seconds_until_start(self, current: datetime | None = None) -> float:
        now = (current or now_ist()).astimezone(IST)
        return max(0.0, (self.start_dt - now).total_seconds())


def build_session_window(
    start_time_ist: str,
    end_time_ist: str,
    reference: datetime | None = None,
) -> SessionWindow:
    """Build IST SessionWindow from 'now' or 'HH:MM' strings."""
    ref = (reference or now_ist()).astimezone(IST)
    if start_time_ist.strip().lower() == "now":
        start_dt = ref
    else:
        sh, sm = parse_hhmm(start_time_ist)
        start_dt = ref.replace(hour=sh, minute=sm, second=0, microsecond=0)

    eh, em = parse_hhmm(end_time_ist)
    end_dt = start_dt.replace(hour=eh, minute=em, second=0, microsecond=0)
    if end_dt <= start_dt:
        end_dt += timedelta(days=1)
    return SessionWindow(start_dt=start_dt, end_dt=end_dt)

"""Timezone-aware clocks used by the application and the simulator."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol
from zoneinfo import ZoneInfo


DEMO_TIMEZONE = ZoneInfo("Asia/Kolkata")


class Clock(Protocol):
    def now(self) -> datetime:
        """Return the current timezone-aware instant."""


def ensure_aware(value: datetime, tz: ZoneInfo = DEMO_TIMEZONE) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=tz)
    return value.astimezone(tz)


def parse_datetime(value: str | None, tz: ZoneInfo = DEMO_TIMEZONE) -> datetime | None:
    if value is None or not isinstance(value, str) or not value.strip():
        return None
    candidate = value.strip()
    if candidate.endswith("Z"):
        candidate = candidate[:-1] + "+00:00"
    try:
        return ensure_aware(datetime.fromisoformat(candidate), tz)
    except ValueError:
        return None


def format_datetime(value: datetime) -> str:
    return ensure_aware(value).isoformat(timespec="seconds")


@dataclass(frozen=True)
class FixedClock:
    value: datetime

    def now(self) -> datetime:
        return ensure_aware(self.value)


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(timezone.utc).astimezone(DEMO_TIMEZONE)

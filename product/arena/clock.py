"""XNYS session times for the arena (design harness-llm.md 2.3-2.4).

Open 09:30 and close 16:00 New York time, 13:00 on early-close days (from the same exchange calendar the frozen data
layer uses). Times handed to the frozen engine are rounded UP to the second, so a veto returned 400 ms after the open
is written as one second after it and judged late by the engine's string comparison.
"""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from product.harness.data import xnys_calendar

NY = ZoneInfo("America/New_York")
ENGINE_FMT = "%Y-%m-%dT%H:%M:%SZ"


def sessions(start: str, end: str) -> tuple[list[str], set[str]]:
    """Trading days in [start, end] and the early-close days among them (start == end allowed)."""
    hi = max(end, (date.fromisoformat(start) + timedelta(days=1)).isoformat())
    cal, early = xnys_calendar(start, hi)
    keep = [d for d in cal if start <= d <= end]
    return keep, {d for d in early if d in keep}


def next_session(day: str) -> str:
    d = date.fromisoformat(day)
    cal, _ = sessions((d + timedelta(days=1)).isoformat(), (d + timedelta(days=12)).isoformat())
    return cal[0]


def open_utc(day: str) -> datetime:
    return datetime.combine(date.fromisoformat(day), time(9, 30), NY).astimezone(UTC)


def close_utc(day: str, early: set[str]) -> datetime:
    t = time(13, 0) if day in early else time(16, 0)
    return datetime.combine(date.fromisoformat(day), t, NY).astimezone(UTC)


def to_engine(moment: datetime) -> str:
    """UTC string for the frozen engine, rounded up to the whole second."""
    m = moment.astimezone(UTC)
    if m.microsecond:
        m = m.replace(microsecond=0) + timedelta(seconds=1)
    return m.strftime(ENGINE_FMT)


def to_ms(moment: datetime) -> str:
    m = moment.astimezone(UTC)
    return m.strftime("%Y-%m-%dT%H:%M:%S.") + f"{m.microsecond // 1000:03d}Z"


def parse_utc(text: str) -> datetime:
    t = text.strip().replace("Z", "+00:00")
    if len(t) == 16:                      # minute precision 'YYYY-MM-DDTHH:MM'
        t += ":00+00:00"
    m = datetime.fromisoformat(t)
    return m.replace(tzinfo=UTC) if m.tzinfo is None else m.astimezone(UTC)


def ceil_second(moment: datetime) -> datetime:
    return moment if not moment.microsecond else moment.replace(microsecond=0) + timedelta(seconds=1)


def is_finite(x: float) -> bool:
    return isinstance(x, (int, float)) and math.isfinite(x)

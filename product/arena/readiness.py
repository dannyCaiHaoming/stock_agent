"""Session completeness and data readiness (design harness-llm.md 2.3 step 1).

The arena decides by itself; it does not trust the data layer. The denominator of "had a price yesterday" comes from
the last accepted day's snapshot (the warm-up snapshot on the first day), never from the new panel: build_panel skips
a name whose whole price history failed, which would drop it from numerator and denominator alike.
"""

from __future__ import annotations

import math
from typing import Iterable

from product.harness.data import Panel
from product.harness.spec import HEDGE_MENU

FIELDS = ("o", "h", "l", "c", "v")
MAX_MISSING = 0.01


def required_etfs(cash_proxy: str = "BIL") -> list[str]:
    return sorted(set(HEDGE_MENU) | {"SPY", cash_proxy})


def _bar_ok(panel: Panel, ticker: str, i: int, fields: Iterable[str] = ("o", "c")) -> bool:
    a = panel.data.get(ticker)
    if a is None:
        return False
    for f in fields:
        x = float(a[f][i])
        if not math.isfinite(x) or (f != "v" and x <= 0):
            return False
    return True


def snapshot(panel: Panel, i: int) -> list[str]:
    """Stocks (not ETFs) with an open and a close on session i."""
    return sorted(k for k in panel.data if k not in panel.etfs and _bar_ok(panel, k, i))


def check(panel: Panel, day: str, prev_snapshot: Iterable[str], etfs: Iterable[str]) -> list[str]:
    """Problems that make `day` not ready; empty = ready."""
    if not panel.calendar or panel.calendar[-1] != day:
        return [f"CALENDAR_END: panel ends {panel.calendar[-1] if panel.calendar else None}, wanted {day}"]
    i = len(panel.calendar) - 1
    problems = [f"ETF_BAR_MISSING: {e}" for e in etfs if not _bar_ok(panel, e, i, FIELDS)]
    base = sorted(set(prev_snapshot))
    if not base:
        problems.append("NO_BASELINE_SNAPSHOT")
        return problems
    missing = [k for k in base if not _bar_ok(panel, k, i)]
    if len(missing) / len(base) > MAX_MISSING:
        problems.append(f"STOCK_BARS_MISSING: {len(missing)}/{len(base)} > {MAX_MISSING:.0%}")
    return problems

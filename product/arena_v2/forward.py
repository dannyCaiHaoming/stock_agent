"""Forward panels as traded on the day (design harness-v2-hardening.md D4, Gemini hardening r2 #3).

The frozen panel builder (product/harness/data.py build_panel) reads Yahoo prices without `as_of`: a session recorded
after a later split would then come back on the post-split basis. This builder is the same loop with `as_of` = the
target session's date, so the data tool undoes every split after that day and the prices, dividends and volumes are
those of the day itself; a later split whose ratio cannot be read marks the ticker as corporate_action_unparsed. It is
data acquisition: what it returns reaches an official ledger only through the accepted tape (fingerprinted per day).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Iterable, Mapping
from zoneinfo import ZoneInfo

from product.harness.data import Panel, _retry, eight_k_202_times, series_from_response, xnys_calendar

NY = ZoneInfo("America/New_York")


def as_of_end(day: str) -> str:
    """The data tool's `as_of` for "as traded on `day`": the bare date, which it reads as the end of that New York
    day for a past session and clamps to now on the evening of the session itself (a full timestamp later than now
    would be refused as AS_OF_IN_FUTURE; Gemini quick check #1)."""
    date.fromisoformat(day)
    return day


def build(names: Mapping[str, str], etfs: Iterable[str], *, start: str, end: str, sec_start: str,
          role: str = "forward") -> Panel:
    from product.mcp import data_tools
    calendar, early = xnys_calendar(start, end)
    data, sector, filings = {}, {}, {}
    meta: dict[str, Any] = {"start": start, "end": end, "sec_start": sec_start, "missing_prices": {},
                            "missing_filings": {}, "corporate_action_unparsed": [], "as_of": as_of_end(end)}
    allnames = [(t, s, False) for t, s in sorted(names.items())] + [(e, e, True) for e in sorted(set(etfs))]
    for tk, sec, is_etf in allnames:
        try:
            resp = _retry(lambda: data_tools.get_price_history(tk, start=start, end=end, max_rows=6000,
                                                               as_of=as_of_end(end)))
            arr, flag = series_from_response(resp, calendar)
            if resp.get("unparsed_splits_after_cutoff"):
                flag = flag or "CORPORATE_ACTION_UNPARSED after the cutoff"
        except Exception as exc:  # noqa: BLE001 - recorded, not hidden
            arr, flag = None, f"{type(exc).__name__}: {str(exc)[:120]}"
        if arr is None:
            meta["missing_prices"][tk] = flag
            continue
        if flag:
            meta["corporate_action_unparsed"].append(tk)
        data[tk] = arr
        sector[tk] = sec
        if not is_etf:
            try:
                filings[tk] = _retry(lambda: eight_k_202_times(tk, sec_start, end))
            except Exception as exc:  # noqa: BLE001
                meta["missing_filings"][tk] = f"{type(exc).__name__}: {str(exc)[:120]}"
                filings[tk] = []
    meta["corporate_action_unparsed"] = sorted(meta["corporate_action_unparsed"])
    return Panel(calendar, data, sector, set(e for e in etfs if e in data), filings, early, role, meta)

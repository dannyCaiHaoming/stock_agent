"""classify_decision_event: which decision event group (E2 / E1 / E0) a stock is in at as_of (protocol v1 §2)."""

from __future__ import annotations

import json
from datetime import UTC, datetime, time as dtime, timedelta
from typing import Any

from product.deterministic import decision_events as de
from product.deterministic import key_moments as km
from product.mcp import data_tools, settings
from product.mcp.data_tools import NEW_YORK, DataToolError, _cutoff
from product.mcp.provenance import iso_utc, parse_timestamp

FILINGS_LIMIT = 40  # 8-Ks, newest first; a 3-session lookback needs far fewer
MAX_LOOKBACK = 20


# Yahoo profile sector -> SPDR sector ETF, the same table scripts/build-signal-events.py used to build meta.json.
SECTOR_ETF = {"Technology": "XLK", "Communication Services": "XLC", "Consumer Cyclical": "XLY",
              "Consumer Defensive": "XLP", "Healthcare": "XLV", "Financial Services": "XLF", "Industrials": "XLI",
              "Energy": "XLE", "Basic Materials": "XLB", "Utilities": "XLU", "Real Estate": "XLRE"}
_PROFILE_SECTOR: dict[str, tuple[str, str]] = {}


def _benchmark_with_source(ticker: str) -> tuple[str, str]:
    """(sector ETF, source). The signals meta.json mapping first (the universe the statistics were built on); a stock
    outside it falls back to its current Yahoo profile sector, as meta.json itself was built. Sector labels are
    current, not point-in-time; they rarely change. no_sector only when neither gives a mapped sector."""
    path = settings.cache().root / "derived" / "signals" / "meta.json"
    mapping = json.loads(path.read_text(encoding="utf-8")).get("benchmarks", {}) if path.exists() else {}
    if mapping.get(ticker):
        return mapping[ticker], "signals_meta"
    if ticker not in _PROFILE_SECTOR:
        from product.mcp import context_tools
        try:
            snapshot = context_tools.get_peer_snapshot([ticker])
            columns, rows = snapshot["columns"], snapshot["rows"]
            sector = rows[0][columns.index("sector")] if rows and "sector" in columns else None
        except Exception:  # noqa: BLE001 - no profile simply means no sector
            sector = None
        etf = SECTOR_ETF.get(sector or "")
        _PROFILE_SECTOR[ticker] = (etf, "yahoo_profile_current") if etf else (de.NO_SECTOR, "none")
    return _PROFILE_SECTOR[ticker]


def _benchmark(ticker: str) -> str:
    return _benchmark_with_source(ticker)[0]


def _closes(ticker: str, start: str, end: str, as_of: str | None, last_complete: str) -> tuple[dict[str, float], dict]:
    """Adjusted closes by date up to the last completed session on or before as_of, plus the price provenance."""
    result = data_tools.get_price_history(ticker, start=start, end=end, as_of=as_of, max_rows=1200)
    return ({r[0]: float(r[5] or r[4]) for r in result["rows"] if (r[5] or r[4]) and r[0] <= last_complete},
            result["provenance"])


def classify_decision_event(ticker: str, as_of: str | None = None, lookback_sessions: int = 3) -> dict[str, Any]:
    """Decision event group for `ticker` as of the last completed session on or before as_of.

    E2 = key moment with 5-session deviation vs the sector ETF |z| >= 2 (60 sessions); E1 = earnings 8-K (2.02)
    whose D0 excess vs the sector ETF < -5% (20 sessions), only D0-close data used; both -> E2 with overlap;
    otherwise E0 (60 sessions). Window = the last `lookback_sessions` sessions including the as_of session.
    """
    ticker = data_tools._ticker(ticker).replace(".", "-")
    if not 1 <= int(lookback_sessions) <= MAX_LOOKBACK:
        raise DataToolError(f"LOOKBACK_INVALID: 1-{MAX_LOOKBACK} sessions")
    cutoff = _cutoff(as_of)
    cutoff_ny = cutoff.astimezone(NEW_YORK)
    # a session's close is only known after 16:00 New York
    last_day = cutoff_ny.date() if cutoff_ny.time() >= dtime(16, 0) else cutoff_ny.date() - timedelta(days=1)
    last_complete, end = last_day.isoformat(), cutoff_ny.date().isoformat()
    start = str(int(end[:4]) - 3) + end[4:]
    benchmark, benchmark_source = _benchmark_with_source(ticker)
    closes, price_prov = _closes(ticker, start, end, as_of, last_complete)
    dates = sorted(closes)
    if len(dates) < 2:
        raise DataToolError("HISTORY_TOO_SHORT: needs prices")
    e2_available = len(dates) > km.MIN_HISTORY  # key moments need about 260 sessions; E1 does not
    inputs = [price_prov]
    bench = None
    if benchmark != de.NO_SECTOR:
        bench, bench_prov = _closes(benchmark, start, end, as_of, last_complete)
        inputs.append(bench_prov)
    moments = km.detect(dates, [closes[d] for d in dates]) if e2_available else []
    filings = data_tools.list_filings(ticker, forms=["8-K"], limit=FILINGS_LIMIT, as_of=as_of)
    inputs.append(filings["provenance"])
    earnings = [{"accession": row[0],
                 "accepted_ny": parse_timestamp(row[3]).astimezone(NEW_YORK).strftime("%Y-%m-%dT%H:%M")}
                for row in filings["rows"] if "2.02" in (row[5] or "").split(",")]
    out = de.classify(dates, closes, bench, moments, earnings, lookback_sessions=int(lookback_sessions))
    return {
        "ticker": ticker, "as_of": dates[-1], "benchmark": benchmark, "benchmark_source": benchmark_source, "lookback_sessions": int(lookback_sessions),
        "history_sessions": len(dates), "e2_available": e2_available,
        **out,
        "provenance": {
            "source_id": "decision-events-v1", "as_of": dates[-1], "retrieved_at": iso_utc(datetime.now(UTC)),
            "inputs": [{k: p.get(k) for k in ("source_id", "as_of", "retrieved_at")} for p in inputs],
            "notes": "Protocol v1 section 2. E2 = key_moments.detect moment with |5-session deviation vs sector ETF "
                     "in daily vol| >= 2; E1 = Item 2.02 8-K with D0 excess vs sector ETF < -5% (D0 per EDGAR "
                     "acceptance time), only data up to D0 close; both -> E2, overlap flagged. No sector mapping "
                     "-> benchmark no_sector, neither E2 nor E1. e2_available = false when the history is too short for key "
                     "moments (E1 and E0 still work). late_sessions = sessions from the event date to "
                     "as_of. horizon_days is fixed by group, not chosen.",
        },
    }


def _next_regular_open(d0: str) -> datetime:
    """The first XNYS regular open after the close of session `d0` (UTC). Raises when the calendar is unusable."""
    import exchange_calendars as xcals
    import pandas as pd
    calendar = xcals.get_calendar("XNYS")
    close = calendar.session_close(pd.Timestamp(d0))
    return calendar.next_open(close).to_pydatetime().astimezone(UTC)


def _entry_window(out: dict[str, Any], cutoff: datetime, raw_dates: list[str]) -> dict[str, Any]:
    """entry_window / next_open_at / entry_window_source for the earnings_follow result `out`.
    before_next_open: D0 is the last completed session and the cutoff is before the next regular open;
    missed_next_open: the cutoff is at or after that open, or the price data already holds a session after D0
    (including a discarded incomplete one); session_unknown: no D0, or the calendar is unusable."""
    source = f"XNYS exchange_calendars; cutoff={iso_utc(cutoff)}"
    unknown = {"entry_window": "session_unknown", "next_open_at": None, "entry_window_source": source}
    d0 = out.get("d0")
    if not out.get("eligible") or not d0:
        return unknown
    try:
        next_open = _next_regular_open(d0)
    except Exception:  # noqa: BLE001 - calendar missing or out of range: say unknown, never guess
        return unknown
    later = any(d > d0 for d in raw_dates)
    if cutoff >= next_open or later:
        window = "missed_next_open"
    elif out.get("d0_is_last_session"):
        window = "before_next_open"
    else:
        return {**unknown, "next_open_at": iso_utc(next_open)}
    return {"entry_window": window, "next_open_at": iso_utc(next_open), "entry_window_source": source}


def earnings_follow_levels(ticker: str, as_of: str | None = None) -> dict[str, Any]:
    """Entry condition and invalidation level of the earnings_follow template at the last completed session."""
    ticker = data_tools._ticker(ticker).replace(".", "-")
    cutoff_ny = _cutoff(as_of).astimezone(NEW_YORK)
    last_day = cutoff_ny.date() if cutoff_ny.time() >= dtime(16, 0) else cutoff_ny.date() - timedelta(days=1)
    last_complete, end = last_day.isoformat(), cutoff_ny.date().isoformat()
    start = str(int(end[:4]) - 3) + end[4:]
    benchmark, benchmark_source = _benchmark_with_source(ticker)
    head = {"ticker": ticker, "benchmark": benchmark, "benchmark_source": benchmark_source}
    if benchmark == de.NO_SECTOR:
        return {**head, "eligible": False, "reason": de.NO_SECTOR}
    result = data_tools.get_price_history(ticker, start=start, end=end, as_of=as_of, max_rows=1200)
    rows = result["rows"]
    if result.get("last_row_incomplete_session") and rows:
        rows = rows[:-1]
    rows = [r for r in rows if r[0] <= last_complete and (r[5] or r[4])]
    closes = {r[0]: float(r[5] or r[4]) for r in rows}
    # same basis as the adjusted close: scale the raw low by adj_close / close
    lows = {r[0]: float(r[3]) * float(r[5] or r[4]) / float(r[4]) for r in rows if r[3] and r[4]}
    dates = sorted(closes)
    if len(dates) < 2:
        raise DataToolError("HISTORY_TOO_SHORT: needs prices")
    bench, bench_prov = _closes(benchmark, start, end, as_of, last_complete)
    filings = data_tools.list_filings(ticker, forms=["8-K"], limit=FILINGS_LIMIT, as_of=as_of)
    earnings = [{"accession": row[0],
                 "accepted_ny": parse_timestamp(row[3]).astimezone(NEW_YORK).strftime("%Y-%m-%dT%H:%M")}
                for row in filings["rows"] if "2.02" in (row[5] or "").split(",")]
    out = de.earnings_follow(dates, closes, lows, bench, earnings)
    out = {**out, **_entry_window(out, _cutoff(as_of), [r[0] for r in result["rows"]])}
    inputs = [result["provenance"], bench_prov, filings["provenance"]]
    return {
        **head, "as_of": dates[-1], **out,
        "provenance": {
            "source_id": "earnings-follow-v1", "as_of": dates[-1], "retrieved_at": iso_utc(datetime.now(UTC)),
            "inputs": [{k: p.get(k) for k in ("source_id", "as_of", "retrieved_at")} for p in inputs],
            "notes": "Phase A S1a definition. D0 per EDGAR acceptance time of the latest Item 2.02 8-K within 120 "
                     "sessions; reaction = D0 excess vs sector ETF, qualifies at >= +5%; sigma = stdev of 20 daily "
                     "returns to D0; stop = D0 low bounded to [1, 4] sigma of the D0 close; lows scaled to the "
                     "adjusted-close basis. Only qualifies and d0_is_last_session allow next-open entry.",
        },
    }

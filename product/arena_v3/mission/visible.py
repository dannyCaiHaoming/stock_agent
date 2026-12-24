"""Prices as a model may see them (design harness-v3-mission.md §9.4 rule 3; audit r1 B1, r2 B1-R2-1 and B1-R2-2).

The host panel was downloaded after the decision day. Its adjusted close carries every split and dividend up to the
download in its level; and because the provider rounds on that later scale, both the adjusted close and the per-share
prices restored from it keep a trace of a later split below a cent, which six-digit returns pass on. So nothing a model
gets is computed from the host's adjusted close, or from a price below a cent: `arrays` shows the traded prices in
cents and rebuilds the total-return series from them with the splits and dividends inside the shown history only, and
every tool computes from that. The host's own arrays are untouched: route A, the engine and the settlement read them.

Nor does a model see a time later than the cutoff (`later_time`): on a historical day the time the host fetched
something would tell it that the day is replayed (first real sessions, 2026-12-24)."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime, timedelta
from typing import Any, Mapping, Sequence

import numpy as np

PRICES = ("o", "h", "l", "c")


def _cents(x: np.ndarray) -> np.ndarray:
    """Whole cents, four decimals below one dollar; float noise goes first, so half a cent always rounds one way."""
    x = np.round(np.asarray(x, dtype=float), 6)
    with np.errstate(invalid="ignore"):
        return np.where(np.abs(x) >= 1, np.round(x, 2), np.round(x, 4))


def price(x: Any) -> float | None:
    """One price as displayed; None when there is none."""
    if not isinstance(x, (int, float)) or isinstance(x, bool) or not math.isfinite(x):
        return None
    return float(_cents(x))


def total_return(c: np.ndarray, split: np.ndarray, div: np.ndarray) -> np.ndarray:
    """The total-return series of displayed closes that equals the close on the last session with one. Between two
    neighbouring closes: today's / (the earlier one per today's share - the dividends in between), the provider's own
    convention. NaN where there is no close, and before a step that cannot be computed."""
    out = np.full(len(c), np.nan)
    with np.errstate(invalid="ignore"):
        ok = np.flatnonzero(np.isfinite(c) & (c > 0))
    if not len(ok):
        return out
    shares = np.cumprod(split)                                   # shares today per share held at the start
    paid = np.cumsum(div * shares)
    j, i = ok[:-1], ok[1:]
    base = (c[j] * shares[j] - (paid[i] - paid[j])) / shares[i]
    step = np.where(base > 0, base, np.nan) / c[i]               # earlier value per unit of the later one
    out[ok] = c[ok[-1]] * np.append(np.cumprod(step[::-1])[::-1], 1.0)
    return out


def arrays(calendar: Sequence[str], a: Mapping[str, np.ndarray], decision_day: str) -> dict[str, np.ndarray]:
    """The sessions through the decision day: open, high, low, close in cents, whole volume, splits, dividends in
    cents, and `adj` rebuilt from them (`total_return`). `adj` is missing where the host has none. Applying it to its
    own result changes nothing."""
    n = sum(1 for d in calendar if d <= decision_day)
    cut = {f: np.asarray(a[f], dtype=float)[:n] for f in (*PRICES, "adj", "v", "split", "div")}
    out = {f: _cents(cut[f]) for f in PRICES}
    out.update(v=np.round(cut["v"]), split=cut["split"].copy(), div=np.round(np.round(cut["div"], 6), 2))
    out["adj"] = np.where(np.isfinite(cut["adj"]), total_return(out["c"], out["split"], out["div"]), np.nan)
    return out


# a calendar date with a time of day, ISO 8601 extended or compact, `T` in either case or a space, optional seconds and
# fraction, optional zone (Z, UTC, GMT or a numeric offset); the whole value, nothing around it
_TIME = re.compile(r"\s*(\d{4})-?(\d\d)-?(\d\d)(?:T|\s+)(\d\d)(?::?(\d\d)(?::?(\d\d)(?:[.,](\d+))?)?)?"
                   r"\s*(Z|UTC|GMT|([+-])(\d\d)(?::?(\d\d))?)?\s*", re.IGNORECASE)
# fields that quote others (or the model's own search words) word for word: content, whatever they say. None is any
# place in a list; a key is itself, also a numeric one or one with a slash
QUOTED = {"get_filing_text": (("text",), ("query",), ("matches", None, "text")), "get_news": (("items", None, "title"),),
          "get_attention": (("samples", None, "title"), ("samples", None, "text"))}


def _later(m: re.Match, cutoff: datetime) -> bool:
    """Later than the cutoff to the last digit given; without a zone UTC; no real time or offset (25:00) counts as later."""
    y, mo, d, h, mi, s, frac, _, sign, zh, zm = m.groups()
    if int(zh or 0) >= 24 or int(zm or 0) >= 60:
        return True
    try:
        t = datetime(int(y), int(mo), int(d), int(h), int(mi or 0), int(s or 0), int(((frac or "") + "000000")[:6]), UTC)
        t -= (-1 if sign == "-" else 1) * timedelta(hours=int(zh or 0), minutes=int(zm or 0))
    except (OverflowError, ValueError):
        return True
    return t > cutoff or (t == cutoff and (frac or "")[6:].strip("0") != "")


def later_time(x: Any, cutoff: datetime, quoted: Sequence[tuple] = (), path: str = "", place: tuple = ()) -> str | None:
    """The path of the first value that is a time of day later than the cutoff, or None. Plain dates (a meeting, a
    period's end), times inside a text and the `quoted` places are content, not the host's clock."""
    if isinstance(x, Mapping):
        parts = ((k, str(k), v) for k, v in x.items())
    elif isinstance(x, (list, tuple)):
        parts = ((k, None, v) for k, v in enumerate(x))
    else:
        m = _TIME.fullmatch(x) if isinstance(x, str) else None
        return path if m is not None and place not in quoted and _later(m, cutoff) else None
    return next((p for k, at, v in parts
                 if (p := later_time(v, cutoff, quoted, f"{path}/{k}", (*place, at))) is not None), None)


# ---------------------------------------------------------------- values the host or a strategy computed from its prices

def market_state(row: Mapping[str, Any] | None) -> dict[str, Any]:
    """The registered market-state columns, four decimals."""
    return {k: round(v, 4) if isinstance(v, float) else v for k, v in sorted((row or {}).items()) if k != "date"}


def candidate(s: Mapping[str, Any]) -> dict[str, Any]:
    """A T0006 candidate's mechanical priority (a return: three decimals) and stop (its price in cents, sigma four
    decimals). The plugin computed them from the host's prices, so they are shown no finer than the decision needs."""
    p, stop = s.get("priority"), s.get("stop")
    if isinstance(stop, Mapping):
        stop = {k: price(v) if k in ("price", "raw") else round(v, 4) if isinstance(v, float) else v
                for k, v in stop.items()}
    return {"mechanical_priority": round(p, 3) if isinstance(p, float) else p, "stop": stop}


POSITION_PRICES = ("open_px", "initial_stop", "stop", "hard", "R0", "last_px")
CASH_UNIT = 1000.0


def account(state: Mapping[str, Any]) -> dict[str, Any]:
    """Route B's account from the engine's pre-queue state. Exact totals next to share counts give the hidden digits
    back (long exposure / shares), so: the long exposure is that of the displayed positions at their displayed prices,
    cash and the short side are shown to a thousand dollars, the equity is their sum."""
    long = sum(float(p["shares"]) * float(p["last_px"]) for p in state["positions"])
    if abs(long - float(state["long_exposure"])) > 1e-6 * max(1.0, abs(long)):
        raise ValueError("ACCOUNT_EXPOSURE: the listed positions are not the long exposure")
    shown = [{k: price(v) if k in POSITION_PRICES else v for k, v in p.items()} for p in state["positions"]]
    cash, short = (round(float(state[k]) / CASH_UNIT) * CASH_UNIT for k in ("cash", "short_exposure"))
    long = round(sum(p["shares"] * p["last_px"] for p in shown), 2)
    return {"equity": round(cash + long - short, 2), "cash": cash, "long_exposure": long, "short_exposure": short,
            "positions": shown,
            **{k: state[k] for k in ("pending", "free_long_slots", "sector_counts", "sector_cap", "exiting")}}

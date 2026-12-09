"""Point-in-time data panel of the Harness (frozen). Design: harness-core.md sections 3.3-3.4, 4.

A Panel holds, for every ticker on one trading calendar (XNYS sessions): actual traded OHLC (Yahoo split-adjusted
prices put back on the per-share basis of their own day), Yahoo adj_close (trusted side only: it gives the total-return
ratio between consecutive sessions), actual volume, cash dividend per actual share on the ex-date, split ratio on its
effective date, plus 8-K Item 2.02 EDGAR acceptance times. Arrays are NaN where a ticker has no session.

Eligibility is the trusted-side reader of day t for one strategy. day_payload() builds the only data a plugin host
receives for day t (section 3.3): actual bars of that day, the total-return ratio since the previous session, the
tradable lists and the events that became visible that day.
"""

from __future__ import annotations

import bisect
import hashlib
import io
import json
import math
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any, Iterable, Mapping

import numpy as np

FIELDS = ("o", "h", "l", "c", "adj", "v", "div", "split")
REGULAR_CLOSE = "16:00"
EARLY_CLOSE = "13:00"
SHORT_MIN_ADV = 1e7
UNTRADABLE_ADV = 5e6


class PanelError(ValueError):
    pass


def close_time(day: str, early_closes: Iterable[str]) -> str:
    return EARLY_CLOSE if day in set(early_closes) else REGULAR_CLOSE


def p_d0(stamp: str, calendar: list[str], early_closes: Iterable[str]) -> tuple[int, int] | None:
    """(P index, D0 index) for an EDGAR acceptance time 'YYYY-MM-DDTHH:MM' (New York), using the session's actual
    close C (16:00, or 13:00 on early-close days): before 09:30 on a session -> P = previous session, D0 = that day;
    [09:30, C) -> P = previous, D0 = next session; at or after C, or on a non-session day -> P = that session (or the
    last session before), D0 = next session. D0 may equal len(calendar) (not yet observed). None without a usable time
    or without a P."""
    if len(stamp) < 16:
        return None
    day, hhmm = stamp[:10], stamp[11:16]
    if not calendar or day < calendar[0]:
        return None
    pos = bisect.bisect_left(calendar, day)
    if pos < len(calendar) and calendar[pos] == day:
        if hhmm < "09:30":
            p, d0 = pos - 1, pos
        elif hhmm < close_time(day, early_closes):
            p, d0 = pos - 1, pos + 1
        else:
            p, d0 = pos, pos + 1
    else:
        p = bisect.bisect_right(calendar, day) - 1
        d0 = p + 1
    return (p, d0) if p >= 0 else None


def compute_events(calendar: list[str], accepted: list[str], early_closes: Iterable[str]) -> list[tuple]:
    """(accepted_ny, p_index, d0_index, visible_index) per filing; one per D0, earliest acceptance first.
    Visible: acceptance strictly before that session's actual close -> that session's close; otherwise the next
    session's close (16:00 exactly, after hours, weekends, holidays, after an early close)."""
    early = set(early_closes)
    out, seen = [], set()
    for stamp in sorted(accepted):
        loc = p_d0(stamp, calendar, early)
        if loc is None:
            continue
        p, d0 = loc
        if d0 in seen:
            continue
        day, hhmm = stamp[:10], stamp[11:16]
        pos = bisect.bisect_left(calendar, day)
        if pos < len(calendar) and calendar[pos] == day and hhmm < close_time(day, early):
            visible = pos
        else:
            visible = bisect.bisect_right(calendar, day)
        seen.add(d0)
        out.append((stamp, p, d0, visible))
    return out


@dataclass
class Panel:
    calendar: list[str]
    data: dict[str, dict[str, np.ndarray]]          # ticker -> field -> array(T)
    sector: dict[str, str]                           # ticker -> sector ETF (ETFs map to themselves)
    etfs: set[str]
    filings: dict[str, list[str]]                    # ticker -> 8-K 2.02 acceptance times 'YYYY-MM-DDTHH:MM' (NY)
    early_closes: set[str] = field(default_factory=set)
    role: str = "dev"
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.T = len(self.calendar)
        self.index = {d: i for i, d in enumerate(self.calendar)}
        for t, arrays in self.data.items():
            for f in FIELDS:
                if f not in arrays or len(arrays[f]) != self.T:
                    raise PanelError(f"PANEL_SHAPE: {t}.{f}")
        self.unparsed = set(self.meta.get("corporate_action_unparsed", []))
        self._derive()

    def _derive(self) -> None:
        self.valid: dict[str, np.ndarray] = {}
        self.dvol: dict[str, np.ndarray] = {}
        self.adv20: dict[str, np.ndarray] = {}
        self.hist: dict[str, np.ndarray] = {}
        self.tr: dict[str, np.ndarray] = {}
        for t, a in self.data.items():
            ok = np.isfinite(a["c"]) & (a["c"] > 0) & np.isfinite(a["o"]) & (a["o"] > 0)
            self.valid[t] = ok
            dv = np.where(ok, a["c"] * np.nan_to_num(a["v"], nan=0.0), np.nan)
            self.dvol[t] = dv
            self.adv20[t] = rolling_median_valid(dv, ok, 20)
            self.hist[t] = np.cumsum(ok)
            g = np.full(self.T, np.nan)
            prev = None
            for i in np.flatnonzero(ok):
                adj = a["adj"][i]
                if prev is not None and np.isfinite(adj) and np.isfinite(a["adj"][prev]) and a["adj"][prev] > 0:
                    g[i] = adj / a["adj"][prev]
                elif prev is None:
                    g[i] = 1.0
                prev = i
            self.tr[t] = g
        self.events = {t: compute_events(self.calendar, times, self.early_closes) for t, times in self.filings.items()}
        self.visible_on: dict[int, list[tuple[str, tuple]]] = {}
        for t, evs in self.events.items():
            for e in evs:
                self.visible_on.setdefault(e[3], []).append((t, e))

    def tickers(self) -> list[str]:
        return sorted(t for t in self.data if t not in self.etfs)

    def truncated(self, end: int) -> "Panel":
        """Sessions 0..end only; filings not yet public by that session's close are dropped."""
        cut = {t: {f: a[f][: end + 1].copy() for f in FIELDS} for t, a in self.data.items()}
        last = self.calendar[end]
        stamp_cut = f"{last}T{close_time(last, self.early_closes)}"
        filings = {t: [x for x in times if x[:10] < last or (x[:10] == last and x[:16] < stamp_cut)]
                   for t, times in self.filings.items()}
        return Panel(self.calendar[: end + 1], cut, dict(self.sector), set(self.etfs), filings,
                     set(self.early_closes), self.role, dict(self.meta, truncated_at=last))

    def fingerprint(self) -> str:
        h = hashlib.sha256()
        h.update(json.dumps([self.calendar, sorted(self.sector.items()), sorted(self.etfs),
                             {k: v for k, v in sorted(self.filings.items())}, sorted(self.early_closes), self.role,
                             sorted(self.unparsed)], sort_keys=True).encode())
        for t in sorted(self.data):
            for f in FIELDS:
                h.update(t.encode() + b"|" + f.encode())
                h.update(np.ascontiguousarray(self.data[t][f], dtype=np.float64).tobytes())
        return h.hexdigest()

    def to_bytes(self) -> bytes:
        buf = io.BytesIO()
        arrays = {f"{t}|{f}": np.asarray(a[f], dtype=np.float64) for t, a in self.data.items() for f in FIELDS}
        header = {"calendar": self.calendar, "sector": self.sector, "etfs": sorted(self.etfs), "filings": self.filings,
                  "early_closes": sorted(self.early_closes), "role": self.role, "meta": self.meta}
        arrays["__header__"] = np.frombuffer(json.dumps(header).encode(), dtype=np.uint8)
        np.savez_compressed(buf, **arrays)
        return buf.getvalue()

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Panel":
        z = np.load(io.BytesIO(raw), allow_pickle=False)
        header = json.loads(bytes(z["__header__"]).decode())
        data: dict[str, dict[str, np.ndarray]] = {}
        for key in z.files:
            if key == "__header__":
                continue
            t, f = key.split("|")
            data.setdefault(t, {})[f] = z[key]
        return cls(header["calendar"], data, header["sector"], set(header["etfs"]), header["filings"],
                   set(header["early_closes"]), header["role"], header["meta"])

    def renamed(self, alias: Mapping[str, str], role: str) -> "Panel":
        """Copy with stock tickers replaced by aliases (holdout); ETFs keep their symbols."""
        def a(t: str) -> str:
            return t if t in self.etfs else alias[t]
        return Panel(self.calendar, {a(t): v for t, v in self.data.items()},
                     {a(t): s for t, s in self.sector.items()}, set(self.etfs),
                     {a(t): v for t, v in self.filings.items()}, set(self.early_closes), role,
                     {**{k: v for k, v in self.meta.items() if k != "corporate_action_unparsed"},
                      "corporate_action_unparsed": sorted(a(t) for t in self.unparsed if t in self.data)})


def rolling_median_valid(values: np.ndarray, ok: np.ndarray, n: int) -> np.ndarray:
    """Median of the last n valid values ending at each valid index; carried to the next valid index (NaN before)."""
    out = np.full(len(values), np.nan)
    idx = np.flatnonzero(ok)
    if len(idx) < n:
        return out
    med = np.median(np.lib.stride_tricks.sliding_window_view(values[idx], n), axis=1)
    pos = idx[n - 1:]
    for k, start in enumerate(pos):
        end = pos[k + 1] if k + 1 < len(pos) else len(values)
        out[start:end] = med[k]
    return out


class Eligibility:
    """Trusted-side day-t reader with one strategy's eligibility rules."""

    def __init__(self, panel: Panel, *, min_price: float, min_adv: float, min_history: int,
                 etf_trades: Iterable[str] = ()):
        self.p = panel
        self.etf_trades = set(etf_trades)
        floor_adv = max(float(min_adv), UNTRADABLE_ADV)
        self.elig: dict[str, np.ndarray] = {}
        self.short_elig: dict[str, np.ndarray] = {}
        for t in panel.data:
            a = panel.data[t]
            adv = np.nan_to_num(panel.adv20[t])
            ok = panel.valid[t] & (np.nan_to_num(a["c"]) >= min_price) & (adv >= floor_adv) & (panel.hist[t] >= min_history)
            self.elig[t] = ok
            self.short_elig[t] = ok & (adv >= max(floor_adv, SHORT_MIN_ADV))
        self.stocks = panel.tickers()

    def universe(self, t: int) -> list[str]:
        names = [x for x in self.stocks if self.elig[x][t]]
        return names + sorted(x for x in self.etf_trades if x in self.elig and self.elig[x][t])

    def shortable(self, t: int) -> list[str]:
        names = [x for x in self.stocks if self.short_elig[x][t]]
        return names + sorted(x for x in self.etf_trades if x in self.short_elig and self.short_elig[x][t])

    def tradable(self, ticker: str, t: int, side: int) -> bool:
        arr = (self.short_elig if side < 0 else self.elig).get(ticker)
        return bool(arr is not None and arr[t])

    def ever_eligible(self, ticker: str, start: int, end: int) -> bool:
        arr = self.elig.get(ticker)
        return bool(arr is not None and arr[start:end + 1].any())

    def sector_of(self, ticker: str) -> str:
        return self.p.sector.get(ticker, "SPY")


def day_payload(panel: Panel, elig: Eligibility, t: int) -> dict[str, Any]:
    """The plugin host's input for session t: nothing after t, no adj_close level."""
    bars = {}
    for tk, a in panel.data.items():
        if not panel.valid[tk][t]:
            continue
        g = panel.tr[tk][t]
        bars[tk] = [float(a["o"][t]), float(a["h"][t]), float(a["l"][t]), float(a["c"][t]),
                    float(np.nan_to_num(a["v"][t])), float(panel.dvol[tk][t]),
                    float(g) if np.isfinite(g) else None]
    events = [[tk, e[0], e[1], e[2]] for tk, e in sorted(panel.visible_on.get(t, []))]
    return {"t": t, "date": panel.calendar[t], "bars": bars, "universe": elig.universe(t),
            "shortable": elig.shortable(t), "events": events}


# ---------------------------------------------------------------- building from the data layer

def _f(x: Any) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return float("nan")
    return v if math.isfinite(v) else float("nan")


def series_from_response(response: Mapping[str, Any], calendar: list[str]) -> tuple[dict[str, np.ndarray] | None, str | None]:
    """Arrays on `calendar` from a data_tools.get_price_history response.
    Returns (arrays, None), (arrays, "CORPORATE_ACTION_UNPARSED ...") when a split ratio cannot be read (prices are
    then left split-adjusted and the ticker is flagged), or (None, reason) when unusable."""
    from product.deterministic.plan_math import restore_split_prices, split_factor
    rows = [r for r in response["rows"] if r[4] not in (None, "")]
    if response.get("last_row_incomplete_session") and rows:
        rows = rows[:-1]                      # forward mode: the session is not over yet (design section 3.4)
    splits = [list(s) for s in response.get("splits") or []]
    traded, unreadable = restore_split_prices(rows, splits)
    flag = f"CORPORATE_ACTION_UNPARSED {unreadable}" if unreadable else None
    idx = {d: i for i, d in enumerate(calendar)}
    T = len(calendar)
    arr = {f: np.full(T, np.nan) for f in FIELDS}
    arr["div"][:] = 0.0
    arr["split"][:] = 1.0
    for raw, tr in zip(rows, traded):
        i = idx.get(raw[0])
        if i is None:
            continue
        arr["o"][i], arr["h"][i], arr["l"][i], arr["c"][i] = (_f(tr[1]), _f(tr[2]), _f(tr[3]), _f(tr[4]))
        arr["adj"][i] = _f(raw[5]) if raw[5] not in (None, "") else _f(raw[4])
        arr["v"][i] = _f(tr[6])

    def later_factor(day: str) -> float:
        f = 1.0
        for sday, ratio in splits:
            k = split_factor(ratio)
            if day < sday and k is not None:
                f *= k
        return f

    for day, amount in response.get("dividends") or []:
        if not calendar or day < calendar[0] or not np.isfinite(_f(amount)):
            continue                          # before the panel, or an unreadable amount
        j = bisect.bisect_left(calendar, day)
        if j < T:
            arr["div"][j] += _f(amount) * later_factor(day)
    for day, ratio in splits:
        k = split_factor(ratio)
        if not calendar or day < calendar[0]:
            continue
        j = bisect.bisect_left(calendar, day)
        if j < T and k is not None:
            arr["split"][j] *= k
    if not np.isfinite(arr["c"]).any():
        return None, "NO_ROWS_ON_CALENDAR"
    return arr, flag


def eight_k_202_times(ticker: str, start: str, end: str) -> list[str]:
    """Acceptance times (NY 'YYYY-MM-DDTHH:MM') of 8-K and 8-K/A filings with Item 2.02, from every SEC history page
    that reaches back to `start`."""
    from datetime import UTC
    from zoneinfo import ZoneInfo
    from product.mcp import data_tools
    from product.mcp.provenance import parse_timestamp
    ny = ZoneInfo("America/New_York")
    identity = data_tools.resolve_company(ticker)
    client = data_tools._sec()
    cutoff = datetime.combine(date.fromisoformat(end), time(23, 59), ny).astimezone(UTC)
    years = cutoff.year - int(start[:4]) + 1
    filings, _ = data_tools._submissions(identity, client, cutoff, history_years=years)
    out = []
    for f in filings.values():
        if f["form"].upper() not in ("8-K", "8-K/A") or "2.02" not in (f.get("items") or []):
            continue
        stamp = parse_timestamp(f["published_at"]).astimezone(ny).strftime("%Y-%m-%dT%H:%M")
        if start <= stamp[:10] <= end:
            out.append(stamp)
    return sorted(out)


def xnys_calendar(start: str, end: str) -> tuple[list[str], set[str]]:
    """Sessions and early-close days from the locked XNYS calendar (product/mcp/live/market.py)."""
    from zoneinfo import ZoneInfo
    from product.mcp.live.market import ExchangeCalendar
    cal = ExchangeCalendar(start=start, end=end)
    ny = ZoneInfo("America/New_York")
    days, early = [], set()
    for day, close in sorted(cal._closes.items()):
        days.append(day)
        if datetime.fromisoformat(close.replace("Z", "+00:00")).astimezone(ny).strftime("%H:%M") != REGULAR_CLOSE:
            early.add(day)
    return days, early


def build_panel(names: Mapping[str, str], etfs: Iterable[str], *, start: str, end: str, sec_start: str,
                role: str, progress=None) -> Panel:
    """Fetch prices (Yahoo via data_tools) and 8-K 2.02 times (SEC) for `names` (ticker -> sector ETF) and `etfs`.
    Coverage problems are recorded in meta, never silently dropped."""
    from product.mcp import data_tools
    calendar, early = xnys_calendar(start, end)
    data, sector, filings = {}, {}, {}
    meta: dict[str, Any] = {"start": start, "end": end, "sec_start": sec_start, "missing_prices": {},
                            "missing_filings": {}, "corporate_action_unparsed": []}
    allnames = [(t, s, False) for t, s in sorted(names.items())] + [(e, e, True) for e in sorted(set(etfs))]
    for n, (tk, sec, is_etf) in enumerate(allnames):
        if progress:
            progress(n, len(allnames), tk)
        try:
            resp = _retry(lambda: data_tools.get_price_history(tk, start=start, end=end, max_rows=6000))
            arr, flag = series_from_response(resp, calendar)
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


def _retry(fn, attempts: int = 4):
    import time as _time
    for k in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001
            msg = f"{type(exc).__name__} {exc}".lower()
            transient = any(m in msg for m in ("timeout", "temporar", "connection", "remote", "429", "502", "503",
                                               "incompleteread", "reset"))
            if not transient or k == attempts - 1:
                raise
            _time.sleep(5 * (k + 1))

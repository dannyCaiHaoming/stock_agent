"""Leak probe (frozen): an independent rebuild of the plugin host's input stream from raw sources.

It does not call data.py's event, eligibility or payload functions. From raw Yahoo rows, raw 8-K acceptance times and
the XNYS session closes it rebuilds each session's payload, feeds a fresh plugin host, and on the probe days asks for
decisions with the same request the official run used (positions, parameters). Any difference in candidates, manage
actions or hedge targets is a mismatch (LEAK_PROBE_MISMATCH). Design: harness-core.md section 3.7.
"""

from __future__ import annotations

import bisect
import hashlib
import math
import random
import statistics
from collections import deque
from typing import Any, Callable, Mapping, Sequence


def _split_factor(ratio: str) -> float | None:
    try:
        a, b = (float(x) for x in str(ratio).split(":"))
    except (TypeError, ValueError):
        return None
    return a / b if a > 0 and b > 0 else None


def raw_series(response: Mapping[str, Any], calendar: Sequence[str]) -> dict[str, list]:
    """Own as-traded rebuild: price x product of later split factors, volume / the same."""
    splits = [(d, _split_factor(r)) for d, r in response.get("splits") or []]
    pos = {d: i for i, d in enumerate(calendar)}
    T = len(calendar)
    out = {k: [None] * T for k in ("o", "h", "l", "c", "adj", "v")}
    for row in response["rows"]:
        i = pos.get(row[0])
        if i is None or row[4] in (None, ""):
            continue
        f = 1.0
        for d, k in splits:
            if k and row[0] < d:
                f *= k
        vals = [float(x) if x not in (None, "") else float("nan") for x in row[1:7]]
        o, h, lo, c, adj, v = vals
        out["o"][i], out["h"][i], out["l"][i], out["c"][i] = o * f, h * f, lo * f, c * f
        out["adj"][i] = adj if not math.isnan(adj) else c
        out["v"][i] = (v / f) if not math.isnan(v) else 0.0
    return out


def _visible_and_d0(stamp: str, calendar: Sequence[str], closes: Mapping[str, str]) -> tuple[int, int, int] | None:
    """(visible index, P index, D0 index) by a second, separate reading of the rule."""
    day, hm = stamp[:10], stamp[11:16]
    if len(stamp) < 16:
        return None
    k = bisect.bisect_left(calendar, day)
    session = k < len(calendar) and calendar[k] == day
    close = closes.get(day, "16:00")
    if session and hm < "09:30":
        p, d0, vis = k - 1, k, k
    elif session and hm < close:
        p, d0, vis = k - 1, k + 1, k
    elif session:
        p, d0, vis = k, k + 1, k + 1
    else:
        p = k - 1
        d0 = vis = k
    return (vis, p, d0) if p >= 0 else None


class IndependentStream:
    def __init__(self, calendar: Sequence[str], closes: Mapping[str, str], raw: Mapping[str, Mapping[str, list]],
                 filings: Mapping[str, Sequence[str]], etfs: set[str], *, min_price: float, min_adv: float,
                 min_history: int, etf_trades: Sequence[str] = ()):
        self.cal, self.closes, self.raw, self.etfs = list(calendar), dict(closes), raw, set(etfs)
        self.min_price, self.min_adv, self.min_hist = float(min_price), max(float(min_adv), 5e6), int(min_history)
        self.etf_trades = set(etf_trades)
        self.window: dict[str, deque] = {tk: deque(maxlen=20) for tk in raw}
        self.count: dict[str, int] = {tk: 0 for tk in raw}
        self.prev_adj: dict[str, float] = {}
        self.adv: dict[str, float | None] = {tk: None for tk in raw}
        self.vis: dict[int, list] = {}
        seen: dict[tuple[str, int], str] = {}
        for tk, times in filings.items():
            for stamp in sorted(times):
                loc = _visible_and_d0(stamp, self.cal, self.closes)
                if loc is None:
                    continue
                vis, p, d0 = loc
                if (tk, d0) in seen:
                    continue
                seen[(tk, d0)] = stamp
                self.vis.setdefault(vis, []).append([tk, stamp, p, d0])

    def payload(self, t: int) -> dict[str, Any]:
        bars, uni, sho = {}, [], []
        for tk, a in self.raw.items():
            c, o = a["c"][t], a["o"][t]
            if c is None or o is None or not (c > 0 and o > 0) or math.isnan(c) or math.isnan(o):
                continue
            adj = a["adj"][t]
            g = (adj / self.prev_adj[tk]) if (tk in self.prev_adj and self.prev_adj[tk] and adj == adj) else (
                None if tk in self.prev_adj else 1.0)
            if adj == adj:
                self.prev_adj[tk] = adj
            dv = c * (a["v"][t] or 0.0)
            self.window[tk].append(dv)
            self.count[tk] += 1
            if len(self.window[tk]) == 20:
                self.adv[tk] = statistics.median(self.window[tk])
            bars[tk] = [o, a["h"][t], a["l"][t], c, a["v"][t] or 0.0, dv, g]
            adv = self.adv[tk] or 0.0
            ok = c >= self.min_price and adv >= self.min_adv and self.count[tk] >= self.min_hist
            if tk in self.etfs and tk not in self.etf_trades:
                continue
            if ok:
                uni.append(tk)
                if adv >= max(self.min_adv, 1e7):
                    sho.append(tk)
        stocks_u = sorted(x for x in uni if x not in self.etfs)
        stocks_s = sorted(x for x in sho if x not in self.etfs)
        return {"t": t, "date": self.cal[t], "bars": bars,
                "universe": stocks_u + sorted(x for x in uni if x in self.etfs),
                "shortable": stocks_s + sorted(x for x in sho if x in self.etfs),
                "events": sorted(self.vis.get(t, []))}


def _close(a: Any, b: Any, tol: float = 1e-6) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        try:
            a, b = float(a), float(b)
        except (TypeError, ValueError):
            return False
        return abs(a - b) <= tol * max(1.0, abs(a), abs(b))
    return a == b


def same_decision(x: Mapping[str, Any], y: Mapping[str, Any]) -> bool:
    """Equal candidates (ticker, side, stop parameters, priority), manage actions and hedge targets, numbers within
    a relative 1e-6 (split restoration rounds prices to 6 decimals)."""
    sx = sorted(x.get("signals") or [], key=lambda s: (s["ticker"], s["side"]))
    sy = sorted(y.get("signals") or [], key=lambda s: (s["ticker"], s["side"]))
    if len(sx) != len(sy):
        return False
    for a, b in zip(sx, sy):
        if (a["ticker"], a["side"]) != (b["ticker"], b["side"]) or a["stop"].get("type") != b["stop"].get("type"):
            return False
        if not _close(a["priority"], b["priority"]):
            return False
        if set(a["stop"]) != set(b["stop"]) or not all(_close(a["stop"][k], b["stop"][k]) for k in a["stop"]):
            return False
    mx, my = x.get("manage") or {}, y.get("manage") or {}
    if set(mx) != set(my) or any(mx[k].get("kind") != my[k].get("kind") or
                                 not _close(mx[k].get("price", 0.0), my[k].get("price", 0.0)) for k in mx):
        return False
    hx, hy = x.get("hedge") or {}, y.get("hedge") or {}
    return set(hx) == set(hy) and all(_close(hx[k], hy[k]) for k in hx)


def probe_days(decided: Sequence[int], first: int, last: int, cfg: Mapping[str, Any]) -> list[int]:
    seed = int(hashlib.sha256(cfg["probe"]["seed"].encode()).hexdigest(), 16)
    rng = random.Random(seed)
    sig_days = sorted(d for d in decided if first <= d <= last)
    pick = rng.sample(sig_days, min(len(sig_days), int(cfg["probe"]["signal_days"])))
    rest = [d for d in range(first, last + 1) if d not in set(pick)]
    pick += rng.sample(rest, min(len(rest), int(cfg["probe"]["random_days"])))
    return sorted(pick)


def run_probe(stream: IndependentStream, requests: Mapping[int, Mapping[str, Any]],
              official: Mapping[int, Mapping[str, Any]], days: Sequence[int], factory: Callable, source: str,
              sector: Mapping[str, str], etfs: Sequence[str]) -> dict[str, Any]:
    dec = factory(source, sector, list(etfs), len(stream.cal))
    mismatches, checked = [], 0
    want = set(days)
    try:
        for t in range(0, max(days) + 1 if days else 0):
            req = requests.get(t) if t in want else None
            res = dec.day(stream.payload(t), req)
            if t in want and req is not None:
                checked += 1
                b = official.get(t, {})
                if not same_decision(res, b):
                    mismatches.append({"t": t, "date": stream.cal[t],
                                       "independent": len(res.get("signals") or []),
                                       "official": len(b.get("signals") or [])})
    finally:
        dec.close()
    return {"days": [stream.cal[t] for t in days], "checked": checked, "mismatches": len(mismatches),
            "detail": mismatches[:5]}

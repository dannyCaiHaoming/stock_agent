"""Leak probe v2. Design: harness-v2-core.md section 3.4.

(a) The frozen v1 independent rebuild of the host's input stream (raw Yahoo rows, raw 8-K times, XNYS closes) plus
an independent, loop-based market_state rebuilt day by day from the same raw rows and a second reading of the macro
panel file (it does not call product.harness_v2.data). A fresh v2 host is fed that stream; on the probe days the
decisions (candidates, manage actions, hedge targets) and every market_state field must equal the official run's.
(b) Truncation: market_state recomputed on the panel truncated at each probe day equals the full-panel value.
"""

from __future__ import annotations

import json
import math
import statistics
from collections import deque
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from product.harness import probe as v1p

SPDR = ("XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLU", "XLRE")
THEMES = ("SMH", "IGV", "XBI", "ITA", "KRE", "XHB", "GDX", "TAN", "URA", "ARKK") + SPDR
STATE_COLS = {"vix": "vix", "vix_term": "vix_vix3m", "credit_chg20": "hyg_ief_chg20"}


def read_regime(path: Path, calendar: Sequence[str]) -> dict[str, dict[str, float | None]]:
    days = set(calendar)
    out = {}
    for line in Path(path).read_text().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if r.get("date") not in days:
            continue
        out[r["date"]] = {k: (float(r[c]) if isinstance(r.get(c), (int, float)) and math.isfinite(r[c]) else None)
                          for k, c in STATE_COLS.items()}
    return out


class _Win:
    """Sum and NaN count of the last n appended values (n calendar sessions)."""

    def __init__(self, n: int):
        self.n, self.q, self.s, self.bad = n, deque(), 0.0, 0

    def push(self, x: float) -> None:
        self.q.append(x)
        if math.isfinite(x):
            self.s += x
        else:
            self.bad += 1
        if len(self.q) > self.n:
            y = self.q.popleft()
            if math.isfinite(y):
                self.s -= y
            else:
                self.bad -= 1

    def mean(self) -> float:
        return self.s / self.n if len(self.q) == self.n and self.bad == 0 else math.nan


class IndependentStream2(v1p.IndependentStream):
    def __init__(self, *args: Any, sector: Mapping[str, str], regime: Mapping[str, Mapping[str, Any]],
                 etf_min_adv: float, etf_min_adv_short: float, **kw: Any):
        super().__init__(*args, **kw)
        self.sector = dict(sector)
        self.regime = dict(regime)
        self.etf_min_adv, self.etf_min_adv_short = float(etf_min_adv), float(etf_min_adv_short)
        self.level: dict[str, deque] = {tk: deque(maxlen=121) for tk in self.raw}
        self.ma50 = {tk: _Win(50) for tk in self.raw}
        self.dv20 = {tk: _Win(20) for tk in self.raw}
        self.dv120 = {tk: _Win(120) for tk in self.raw}

    def payload(self, t: int) -> dict[str, Any]:
        p = super().payload(t)
        # ETF menu floor (v2): trade >= etf_min_adv, short >= etf_min_adv_short
        etf_ok = {tk for tk in self.etfs if (self.adv.get(tk) or 0.0) >= self.etf_min_adv}
        etf_sh = {tk for tk in self.etfs if (self.adv.get(tk) or 0.0) >= self.etf_min_adv_short}
        p["universe"] = [x for x in p["universe"] if x not in self.etfs or x in etf_ok]
        p["shortable"] = [x for x in p["shortable"] if x not in self.etfs or x in etf_sh]
        p["market_state"] = self._state(t, p["bars"])
        return p

    def _state(self, t: int, bars: Mapping[str, list]) -> dict[str, Any]:
        for tk, a in self.raw.items():
            ok = tk in bars
            lvl = (a["adj"][t] if ok else math.nan)
            lvl = lvl if (lvl is not None and lvl == lvl) else math.nan
            self.level[tk].append(lvl)
            self.ma50[tk].push(lvl)
            dv = bars[tk][5] if ok else math.nan
            self.dv20[tk].push(dv)
            self.dv120[tk].push(dv)
        d = self.cal[t]
        reg = self.regime.get(d) or {}
        st: dict[str, Any] = {"day": d, **{k: reg.get(k) for k in STATE_COLS}}
        ab = []
        for e in SPDR:
            if e not in self.raw:
                continue
            m, x = self.ma50[e].mean(), self.level[e][-1]
            if math.isfinite(m) and math.isfinite(x):
                ab.append(x > m)
        st["sector_above50"] = (sum(ab) / len(ab)) if len(ab) == len(SPDR) else None

        def ret(tk: str, n: int) -> float:
            q = self.level[tk]
            if len(q) <= n:
                return math.nan
            a, b = q[-1], q[-1 - n]
            return a / b - 1.0 if math.isfinite(a) and math.isfinite(b) else math.nan

        stocks = [tk for tk in self.raw if tk not in self.etfs]
        live = []
        for tk in stocks:
            if tk not in bars:
                continue
            c = bars[tk][3]
            adv = self.adv.get(tk) or 0.0
            if c >= 5.0 and adv >= 5e6 and self.count[tk] >= 60:
                live.append(tk)
        a50 = [self.level[tk][-1] > self.ma50[tk].mean() for tk in live
               if math.isfinite(self.ma50[tk].mean()) and math.isfinite(self.level[tk][-1])]
        u20 = [ret(tk, 20) > 0 for tk in live if math.isfinite(ret(tk, 20))]
        st["stock_above50"] = (sum(a50) / len(a50)) if a50 else None
        st["stock_up20"] = (sum(u20) / len(u20)) if u20 else None
        themes = {}
        for e in THEMES:
            if e not in self.raw:
                continue
            rs = {}
            for n in (20, 60, 120):
                a, b = ret(e, n), (ret("SPY", n) if "SPY" in self.raw else math.nan)
                rs[n] = (a - b) if math.isfinite(a) and math.isfinite(b) else None
            m20, m120 = self.dv20[e].mean(), self.dv120[e].mean()
            dvr = m20 / m120 if math.isfinite(m20) and math.isfinite(m120) and m120 > 0 else None
            themes[e] = {"rs20": rs[20], "rs60": rs[60], "rs120": rs[120], "dv_ratio": dvr}
        st["themes"] = themes
        sectors = {}
        for e in SPDR:
            mem = [tk for tk in live if self.sector.get(tk, "SPY") == e]
            up = [ret(tk, 20) > 0 for tk in mem if math.isfinite(ret(tk, 20))]
            abv = [self.level[tk][-1] > self.ma50[tk].mean() for tk in mem
                   if math.isfinite(self.ma50[tk].mean()) and math.isfinite(self.level[tk][-1])]
            num = sum(self.dv20[tk].mean() for tk in mem
                      if math.isfinite(self.dv20[tk].mean()) and math.isfinite(self.dv120[tk].mean()))
            den = sum(self.dv120[tk].mean() for tk in mem
                      if math.isfinite(self.dv20[tk].mean()) and math.isfinite(self.dv120[tk].mean()))
            sectors[e] = {"n": len(mem), "up20_share": (sum(up) / len(up)) if up else None,
                          "above50_share": (sum(abv) / len(abv)) if abv else None,
                          "dv_ratio": (num / den) if den > 0 else None}
        st["sectors"] = sectors
        return st


def _close(a: Any, b: Any, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_close(a[k], b[k], tol) for k in a)
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))
    return a == b


def same_state(x: Mapping[str, Any] | None, y: Mapping[str, Any] | None) -> bool:
    return _close(dict(x or {}), dict(y or {}))


def run_probe(stream: IndependentStream2, requests: Mapping[int, Mapping[str, Any]],
              official: Mapping[int, Mapping[str, Any]], official_states: Mapping[int, Mapping[str, Any]],
              days: Sequence[int], factory: Callable, source: str, sector: Mapping[str, str],
              etfs: Sequence[str]) -> dict[str, Any]:
    dec = factory(source, sector, list(etfs), len(stream.cal))
    mismatches, checked, state_bad = [], 0, []
    want = set(days)
    try:
        for t in range(0, max(days) + 1 if days else 0):
            pay = stream.payload(t)
            req = requests.get(t) if t in want else None
            res = dec.day(pay, req)
            if t in want:
                if not same_state(pay["market_state"], official_states.get(t)):
                    state_bad.append(stream.cal[t])
                if req is not None:
                    checked += 1
                    if not v1p.same_decision(res, official.get(t, {})):
                        mismatches.append({"t": t, "date": stream.cal[t]})
    finally:
        dec.close()
    return {"days": [stream.cal[t] for t in days], "checked": checked,
            "mismatches": len(mismatches) + len(state_bad), "decision_mismatches": mismatches[:5],
            "state_mismatch_days": state_bad[:5]}


def truncation_check(panel: Any, sent: Mapping[int, Mapping[str, Any]], days: Sequence[int],
                     states_fn: Callable[[Any], list]) -> dict[str, Any]:
    """`sent`: the state the official host actually received on each day (session t -> state)."""
    bad = []
    for t in days:
        st = states_fn(panel.truncated(t))
        if not same_state(st[t], sent.get(t)):
            bad.append(panel.calendar[t])
    return {"days": len(days), "mismatches": len(bad), "detail": bad[:5]}

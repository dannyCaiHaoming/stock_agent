"""Point-in-time data additions of Harness v2. Design: harness-v2-core.md sections 3.3, 3.4, 3.6.

- Eligibility2: v1 eligibility plus the ETF menu's liquidity floor (20-day median dollar volume >= 50M to trade,
  >= 100M to short).
- regime snapshot: the columns Harness v2 uses from the repository's point-in-time macro panel
  (scripts/build-macro-panel.py), aligned to the panel calendar; FRED observation dates must be before the row date.
- market_states(): one MarketState dict per session, each computed only from panel rows <= t and the snapshot row t.
- day_payload2(): the v1 payload plus that day's market_state.
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

import numpy as np

from product.harness.data import Eligibility, Panel, day_payload

REPO = Path(__file__).resolve().parents[2]
MACRO_PANEL = REPO / ".local" / "cache" / "derived" / "macro" / "panel.jsonl"
SNAP_DIR = REPO / ".local" / "harness" / "panels"
SPDR = ("XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLU", "XLRE")
THEMES = ("SMH", "IGV", "XBI", "ITA", "KRE", "XHB", "GDX", "TAN", "URA", "ARKK") + SPDR
# Yahoo market closes only (known at the close). FRED series are excluded: the macro panel reads FRED's current
# vintage, so an observation date does not prove the value was published then or never revised (design v2 3.3).
REGIME_COLS = {"vix": "vix", "vix_term": "vix_vix3m", "credit_chg20": "hyg_ief_chg20"}


class DataError(ValueError):
    pass


class Eligibility2(Eligibility):
    def __init__(self, panel: Panel, *, min_price: float, min_adv: float, min_history: int,
                 etf_trades: Iterable[str] = (), etf_min_adv: float = 5e7, etf_min_adv_short: float = 1e8):
        super().__init__(panel, min_price=min_price, min_adv=min_adv, min_history=min_history, etf_trades=etf_trades)
        for etf in self.etf_trades:
            if etf not in panel.data:
                continue
            adv = np.nan_to_num(panel.adv20[etf])
            self.elig[etf] = self.elig[etf] & (adv >= etf_min_adv)
            self.short_elig[etf] = self.short_elig[etf] & (adv >= etf_min_adv_short)

    def tradable(self, ticker: str, t: int, side: int) -> bool:
        """An ETF is tradable only when the strategy lists it in etf_trades (v1 checked every panel code)."""
        if ticker in self.p.etfs and ticker not in self.etf_trades:
            return False
        return super().tradable(ticker, t, side)


# ---------------------------------------------------------------- regime snapshot

def build_regime_snapshot(calendar: Sequence[str], source: Path = MACRO_PANEL) -> dict[str, Any]:
    """{"rows": {date: {field: value|None}}, "first", "last", "source_sha256"}: whitelisted columns only."""
    raw = source.read_bytes()
    rows = {}
    for line in raw.decode().splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        rows[r["date"]] = r
    out = {}
    for d in calendar:
        r = rows.get(d)
        if r is None:
            continue
        rec = {}
        for name, col in REGIME_COLS.items():
            v = r.get(col)
            rec[name] = float(v) if isinstance(v, (int, float)) and math.isfinite(v) else None
        out[d] = rec
    days = sorted(out)
    return {"rows": out, "first": days[0] if days else None, "last": days[-1] if days else None,
            "source_sha256": hashlib.sha256(raw).hexdigest()}


def snapshot_sha(snap: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(snap["rows"], sort_keys=True, allow_nan=False).encode()).hexdigest()


def load_or_build_snapshot(calendar: Sequence[str]) -> dict[str, Any]:
    snap = build_regime_snapshot(calendar)
    sha = snapshot_sha(snap)
    path = SNAP_DIR / f"regime-v2-{sha[:16]}.json"
    if not path.exists():
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({**snap, "sha256": sha}, sort_keys=True))
        tmp.replace(path)
    return {**snap, "sha256": sha}


def combined_fingerprint(panel: Panel, snap: Mapping[str, Any]) -> str:
    return hashlib.sha256(f"{panel.fingerprint()}|regime-v2|{snap['sha256']}".encode()).hexdigest()


# ---------------------------------------------------------------- market state (trusted side)

def _rolling_mean(x: np.ndarray, n: int) -> np.ndarray:
    """Mean of the last n values ending at each index; NaN if any value in the window is NaN or fewer than n."""
    out = np.full(x.shape, np.nan)
    if len(x) < n:
        return out
    c = np.cumsum(np.nan_to_num(x), axis=0)
    bad = np.cumsum(~np.isfinite(x), axis=0)
    c = np.concatenate([np.zeros((1,) + x.shape[1:]), c])
    bad = np.concatenate([np.zeros((1,) + x.shape[1:]), bad])
    s = c[n:] - c[:-n]
    b = bad[n:] - bad[:-n]
    m = s / n
    m[b > 0] = np.nan
    out[n - 1:] = m
    return out


def _ratio(x: np.ndarray, n: int) -> np.ndarray:
    out = np.full(x.shape, np.nan)
    out[n:] = x[n:] / x[:-n] - 1.0
    return out


def _f(v: Any) -> float | None:
    return float(v) if v is not None and np.isfinite(v) else None


def market_states(panel: Panel, elig: Eligibility, snap: Mapping[str, Any] | None,
                  upto: int | None = None) -> list[dict[str, Any]]:
    """MarketState dicts for sessions 0..upto (default all). Row t uses panel rows <= t only: every window ends at t
    and the stock set is the eligible universe of day t."""
    T = panel.T if upto is None else upto + 1
    cal = panel.calendar[:T]
    stocks = [s for s in elig.stocks]
    # total-return levels on valid sessions only (the same definition the independent probe rebuilds)
    adj = {k: np.where(panel.valid[k][:T], np.asarray(panel.data[k]["adj"][:T], dtype=float), np.nan) for k in panel.data}
    dvol = {k: np.asarray(panel.dvol[k][:T], dtype=float) for k in panel.data}
    spy = adj.get("SPY")
    etf_stats = {}
    for e in THEMES:
        if e not in adj:
            continue
        a = adj[e]
        etf_stats[e] = {"r20": _ratio(a, 20), "r60": _ratio(a, 60), "r120": _ratio(a, 120),
                        "ma50": _rolling_mean(a, 50), "dv20": _rolling_mean(dvol[e], 20),
                        "dv120": _rolling_mean(dvol[e], 120)}
    spy_r = {n: _ratio(spy, n) for n in (20, 60, 120)} if spy is not None else {}
    S = np.array([adj[s] for s in stocks]).reshape(len(stocks), T) if stocks else np.zeros((0, T))
    D = np.array([dvol[s] for s in stocks]).reshape(len(stocks), T) if stocks else np.zeros((0, T))
    ma50 = _rolling_mean(S.T, 50).T if len(stocks) else S
    r20 = _ratio(S.T, 20).T if len(stocks) else S
    dv20 = _rolling_mean(D.T, 20).T if len(stocks) else D
    dv120 = _rolling_mean(D.T, 120).T if len(stocks) else D
    sec_of = np.array([elig.sector_of(s) for s in stocks])
    rows_regime = (snap or {}).get("rows", {})
    out = []
    for t in range(T):
        d = cal[t]
        reg = rows_regime.get(d) or {}
        st = {"day": d, **{k: reg.get(k) for k in REGIME_COLS}}
        sab_ok = [(adj[e][t] > etf_stats[e]["ma50"][t]) for e in SPDR if e in etf_stats
                  and np.isfinite(etf_stats[e]["ma50"][t]) and np.isfinite(adj[e][t])]
        st["sector_above50"] = (sum(sab_ok) / len(sab_ok)) if len(sab_ok) == len(SPDR) else None   # all 11 or None
        if len(stocks):
            live = np.array([bool(elig.elig[s][t]) for s in stocks])
            ok50 = live & np.isfinite(ma50[:, t]) & np.isfinite(S[:, t])
            ok20 = live & np.isfinite(r20[:, t])
            st["stock_above50"] = float(np.mean(S[ok50, t] > ma50[ok50, t])) if ok50.any() else None
            st["stock_up20"] = float(np.mean(r20[ok20, t] > 0)) if ok20.any() else None
        else:
            live = np.zeros(0, dtype=bool)
            st["stock_above50"] = st["stock_up20"] = None
        themes = {}
        for e, s_ in etf_stats.items():
            rs = {}
            for n in (20, 60, 120):
                a, b = s_[f"r{n}"][t], (spy_r[n][t] if spy_r else np.nan)
                rs[n] = (a - b) if np.isfinite(a) and np.isfinite(b) else None
            dvr = s_["dv20"][t] / s_["dv120"][t] if np.isfinite(s_["dv20"][t]) and np.isfinite(s_["dv120"][t]) \
                and s_["dv120"][t] > 0 else None
            themes[e] = {"rs20": rs[20], "rs60": rs[60], "rs120": rs[120], "dv_ratio": _f(dvr)}
        st["themes"] = themes
        sectors = {}
        for e in SPDR:
            if not len(stocks):
                sectors[e] = {"n": 0, "up20_share": None, "above50_share": None, "dv_ratio": None}
                continue
            m = live & (sec_of == e)
            n = int(m.sum())
            m20 = m & np.isfinite(r20[:, t])
            m50 = m & np.isfinite(ma50[:, t]) & np.isfinite(S[:, t])
            mdv = m & np.isfinite(dv20[:, t]) & np.isfinite(dv120[:, t])
            up = float(np.mean(r20[m20, t] > 0)) if m20.any() else None
            ab = float(np.mean(S[m50, t] > ma50[m50, t])) if m50.any() else None
            num, den = float(np.sum(dv20[mdv, t])), float(np.sum(dv120[mdv, t]))
            sectors[e] = {"n": n, "up20_share": up, "above50_share": ab, "dv_ratio": (num / den) if den > 0 else None}
        st["sectors"] = sectors
        out.append(st)
    return out


def day_payload2(panel: Panel, elig: Eligibility, t: int, states: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    p = day_payload(panel, elig, t)
    p["market_state"] = states[t] if t < len(states) else None
    return p

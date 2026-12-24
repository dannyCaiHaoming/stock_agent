"""Mission research tools over one frozen version (design harness-v3-mission.md §3.2).

Every tool is a pure function of (frozen version, parameters): no clock, no network, no cache. Each returns
`(result, category, tickers)`; the server registers the result as evidence (`evidence.Registry`). Ticker sets are
filtered to the universe in parameters, nested parameters and results; outside it the tool raises `OUT_OF_UNIVERSE`.
SEC tools live in `sec_tools` (they read the frozen SEC objects).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Callable, Mapping

import numpy as np

from product.arena_v3 import snapshot as sn
from product.arena_v3.mission import chart as charts
from product.arena_v3.mission import visible

SECTOR_SPDRS = ("XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLU", "XLRE")
SCREEN_METRICS = ("rel_strength_20", "rel_strength_60", "return_5", "return_20", "breakout_distance",
                  "volume_surge", "drawdown_from_high")
MAX_SESSIONS, MAX_TOP = 520, 30


class ToolError(ValueError):
    """Refusal returned to the model; the message starts with a code."""


@dataclass(frozen=True)
class Universe:
    stocks: frozenset[str]                 # the development pool
    menu: frozenset[str]                   # the 24 ETF trade menu
    extra: frozenset[str]                  # SPY, QQQ, BIL and the sector SPDRs not already in the menu

    @property
    def all(self) -> frozenset[str]:
        return self.stocks | self.menu | self.extra

    def check(self, ticker: Any, path: str = "ticker") -> str:
        t = ticker.strip().upper() if isinstance(ticker, str) else None
        if not t or t not in self.all:
            raise ToolError(f"OUT_OF_UNIVERSE: {path}={ticker!r}")
        return t


def _r(x: float | None, nd: int = 6) -> float | None:
    return None if x is None or not math.isfinite(x) else round(float(x), nd)


class Tools:
    def __init__(self, view: sn.SnapshotView, universe: Universe):
        self.view, self.u = view, universe
        p = view.panel()
        self.day = view.decision_day
        if p.calendar[-1] != self.day:
            raise ToolError("PANEL_NOT_AT_DECISION_DAY")
        self.calendar, self.sector, self._host = list(p.calendar), dict(p.sector), p.data
        self._seen: dict[str, dict[str, np.ndarray]] = {}

    # ------------------------------------------------------------ series helpers
    def _a(self, t: str) -> dict[str, np.ndarray]:
        """The arrays every tool computes from: the model-visible ones (`visible.arrays`, design §9.4 rule 3), built
        once per name; the host's own never leave this method."""
        if t not in self._host:
            raise ToolError(f"SOURCE_UNAVAILABLE_AT_CUTOFF: no bars for {t} in this version")
        if t not in self._seen:
            self._seen[t] = visible.arrays(self.calendar, self._host[t], self.day)
        return self._seen[t]

    def _adj(self, t: str) -> np.ndarray:
        return np.asarray(self._a(t)["adj"], dtype=float)

    def _ret(self, t: str, n: int) -> float | None:
        a = self._adj(t)
        if len(a) <= n or not (math.isfinite(a[-1]) and math.isfinite(a[-1 - n]) and a[-1 - n] > 0):
            return None
        return a[-1] / a[-1 - n] - 1

    def _bench(self, t: str) -> str:
        if t in self.u.menu or t in self.u.extra:
            return "SPY"
        b = self.sector.get(t)
        return b if b in self._host else "SPY"

    def _stats(self, t: str, bench: str) -> dict[str, Any]:
        a = self._adj(t)
        fin = a[np.isfinite(a)]
        rets = {f"return_{n}": _r(self._ret(t, n)) for n in (5, 20, 60, 120)}
        rel = {}
        for n in (5, 20, 60, 120):
            x, y = self._ret(t, n), self._ret(bench, n)
            rel[f"rel_return_{n}"] = _r(x - y) if x is not None and y is not None else None
        lr = np.diff(np.log(a[-21:])) if len(a) >= 21 else np.array([])
        vol = float(np.std(lr, ddof=1) * math.sqrt(252)) if len(lr) == 20 and np.isfinite(lr).all() else None
        last = a[-252:]
        last = last[np.isfinite(last)]
        hi = float(last.max()) if len(last) else None
        peak, dd = -math.inf, 0.0
        for x in last:
            peak = max(peak, x)
            dd = min(dd, x / peak - 1)
        mas = {}
        for n in (20, 50, 200):
            w = a[-n:]
            mas[f"close_vs_sma{n}"] = _r(a[-1] / float(w.mean()) - 1) if len(w) == n and np.isfinite(w).all() else None
        return {"ticker": t, "benchmark": bench, "last_day": self.day, **rets, **rel, "vol_20_annualized": _r(vol),
                "distance_to_52w_high": _r(a[-1] / hi - 1) if hi and math.isfinite(a[-1]) else None,
                "max_drawdown_252": _r(dd) if len(last) else None, **mas, "sessions_available": int(len(fin))}

    # ------------------------------------------------------------ tools
    def get_price_history(self, ticker: str, sessions: int = 120) -> tuple[dict, str, list[str]]:
        t = self.u.check(ticker)
        if not isinstance(sessions, int) or not 1 <= sessions <= MAX_SESSIONS:
            raise ToolError(f"SESSIONS_INVALID: 1..{MAX_SESSIONS}")
        a = self._a(t)
        rows = []
        for i in range(max(0, len(self.calendar) - sessions), len(self.calendar)):
            vals = [_r(float(a[f][i])) for f in ("o", "h", "l", "c", "adj", "v")]
            rows.append([self.calendar[i], *vals])
        return ({"ticker": t, "columns": ["date", "open", "high", "low", "close", "adj_close", "volume"],
                 "rows": rows, "last_day": self.day, "complete_sessions_only": True}, "single", [t])

    def technical_stats(self, ticker: str, benchmark: str | None = None) -> tuple[dict, str, list[str]]:
        t = self.u.check(ticker)
        allowed = {"SPY", self._bench(t)}
        b = self.u.check(benchmark, "benchmark") if benchmark else self._bench(t)
        if b not in allowed:
            raise ToolError(f"BENCHMARK_INVALID: SPY or {self._bench(t)}")
        return self._stats(t, b), "single", [t]

    def get_chart(self, ticker: str, period: str = "daily", bars: int = 120) -> tuple[dict, str, list[str], bytes]:
        t = self.u.check(ticker)
        try:
            png, meta = charts.chart(t, self.calendar, self._a(t), period=period, bars=bars, decision_day=self.day)
        except charts.ChartError as exc:
            raise ToolError(str(exc)) from None
        import hashlib
        return meta | {"png_sha256": hashlib.sha256(png).hexdigest()}, "single", [t], png

    def screen_universe(self, metric: str, top: int = 20, sector: str | None = None) -> tuple[dict, str, list[str]]:
        if metric not in SCREEN_METRICS:
            raise ToolError(f"METRIC_INVALID: one of {', '.join(SCREEN_METRICS)}")
        if not isinstance(top, int) or not 1 <= top <= MAX_TOP:
            raise ToolError(f"TOP_INVALID: 1..{MAX_TOP}")
        if sector is not None and sector not in SECTOR_SPDRS:
            raise ToolError(f"SECTOR_INVALID: one of {', '.join(SECTOR_SPDRS)}")
        vals = {}
        for t in sorted(self.u.stocks):
            if t not in self._host or (sector and self.sector.get(t) != sector):
                continue
            v = self._metric(t, metric)
            if v is not None:
                vals[t] = v
        order = sorted(vals, key=lambda t: (-vals[t] if metric != "drawdown_from_high" else vals[t], t))[:top]
        rows = {t: {"value": _r(vals[t]), "sector": self.sector.get(t)} for t in order}
        return ({"metric": metric, "sector": sector, "ranked": order, "rows": rows, "eligible": len(vals),
                 "last_day": self.day}, "batch", order)

    def _metric(self, t: str, metric: str) -> float | None:
        if metric.startswith("rel_strength_"):
            n = int(metric.rsplit("_", 1)[1])
            x, y = self._ret(t, n), self._ret(self._bench(t), n)
            return None if x is None or y is None else x - y
        if metric.startswith("return_"):
            return self._ret(t, int(metric.rsplit("_", 1)[1]))
        a = self._adj(t)
        if metric == "volume_surge":
            v = np.asarray(self._a(t)["v"], dtype=float)
            base = v[-21:-1]
            return float(v[-1] / base.mean()) if len(base) == 20 and np.isfinite(base).all() and base.mean() > 0 \
                and math.isfinite(v[-1]) else None
        w = a[-252:]
        if len(w) < 60 or not np.isfinite(w).all():
            return None
        return float(a[-1] / w.max() - 1)                       # breakout_distance and drawdown_from_high

    def get_market_state(self) -> tuple[dict, str, list[str]]:
        rows = self.view.regime()
        row = rows.get(self.day)
        if row is None:
            raise ToolError("SOURCE_UNAVAILABLE_AT_CUTOFF: market state row")
        etfs = {}
        for e in sorted(self.u.menu):
            if e in self._host:
                rel = {}
                for n in (20, 60):
                    x, y = self._ret(e, n), self._ret("SPY", n)
                    rel[f"rel_return_{n}"] = _r(x - y) if x is not None and y is not None else None
                etfs[e] = rel
        above, up, n = 0, 0, 0
        for t in self.u.stocks:
            if t not in self._host:
                continue
            a = self._adj(t)
            w = a[-50:]
            if len(w) == 50 and np.isfinite(w).all():
                n += 1
                above += a[-1] > w.mean()
                r20 = self._ret(t, 20)
                up += bool(r20 is not None and r20 > 0)
        return ({"decision_day": self.day, "market_state": visible.market_state(row),
                 "etf_relative_strength_vs_spy": etfs,
                 "breadth": {"names": n, "share_above_sma50": _r(above / n if n else None),
                             "share_up_20": _r(up / n if n else None)}}, "public", [])

    def get_peers(self, ticker: str) -> tuple[dict, str, list[str]]:
        t = self.u.check(ticker)
        sector = self.sector.get(t)
        if t not in self.u.stocks or not sector:
            raise ToolError(f"NO_PEERS: {t} has no sector mapping in the pool")
        members = sorted(x for x in self.u.stocks if self.sector.get(x) == sector and x in self._host)
        rows = {}
        for x in members:
            s = self._stats(x, sector)
            rows[x] = {k: s[k] for k in ("return_20", "return_60", "rel_return_20", "rel_return_60",
                                         "vol_20_annualized", "distance_to_52w_high")}
        return {"ticker": t, "sector": sector, "rows": rows, "last_day": self.day}, "batch", members

    def _archive(self, source: str, ticker: str, days: int, cap: int) -> list[dict]:
        if not isinstance(days, int) or not 1 <= days <= cap:
            raise ToolError(f"DAYS_INVALID: 1..{cap}")
        since = (date.fromisoformat(self.day) - timedelta(days=days)).isoformat()
        try:
            recs = self.view.records(source, ticker)
        except sn.Unavailable:
            raise ToolError(f"SOURCE_UNAVAILABLE_AT_CUTOFF: {source}") from None
        return [r for r in recs if str(r.get("available_at", ""))[:10] >= since]

    def get_estimates(self, ticker: str, days: int = 30) -> tuple[dict, str, list[str]]:
        t = self.u.check(ticker)
        rows = []
        for r in self._archive("estimates", t, days, 60):
            c = r["content"]
            rows.append({"retrieved_at": r["available_at"], "price": c.get("price"),
                         "consensus": c.get("consensus"), "estimates": c.get("estimates")})
        return {"ticker": t, "captures": rows, "n": len(rows), "basis": "local daily archive, captured <= cutoff"}, \
            "single", [t]

    def get_news(self, ticker: str, days: int = 7) -> tuple[dict, str, list[str]]:
        t = self.u.check(ticker)
        seen, items = set(), []
        for r in self._archive("news", t, days, 30):
            for it in r["content"].get("items", []):
                key = it.get("news_id") or it.get("url") or it.get("title_clean")
                if key in seen:
                    continue
                seen.add(key)
                items.append({"title": it.get("title_clean"), "published_utc": (it.get("publish_time") or {}).get("utc"),
                              "domain": it.get("domain"), "type": it.get("news_type"), "first_seen": r["available_at"]})
        items.sort(key=lambda x: (str(x["published_utc"]), str(x["title"])), reverse=True)
        return {"ticker": t, "items": items[:50], "n": len(items)}, "single", [t]

    def get_attention(self, ticker: str, days: int = 7) -> tuple[dict, str, list[str]]:
        t = self.u.check(ticker)
        by_day: dict[str, int] = {}
        samples = []
        for r in self._archive("community", t, days, 7):
            posts = r["content"].get("posts", [])
            by_day[r["available_at"][:10]] = by_day.get(r["available_at"][:10], 0) + len(posts)
            samples.extend({"title": p.get("title"), "text": (p.get("text") or "")[:280]} for p in posts[:3])
        return {"ticker": t, "posts_by_capture_day": dict(sorted(by_day.items())), "samples": samples[:10],
                "note": "no account information is kept"}, "single", [t]


RESEARCH_TOOLS: dict[str, Callable[..., Any]] = {
    name: getattr(Tools, name) for name in ("get_price_history", "technical_stats", "get_chart", "screen_universe",
                                            "get_market_state", "get_peers", "get_estimates", "get_news",
                                            "get_attention")}
DEEP = ("get_price_history", "technical_stats", "get_chart", "get_estimates", "get_news", "get_attention")
BATCH = ("screen_universe", "get_market_state", "get_peers")


def universe_from(pool: Mapping[str, str] | list[str], menu: list[str] | tuple[str, ...]) -> Universe:
    stocks = frozenset(pool)
    m = frozenset(menu)
    return Universe(stocks=stocks, menu=m, extra=frozenset({"SPY", "QQQ", "BIL", *SECTOR_SPDRS}) - m)

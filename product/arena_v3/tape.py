"""Raw-signal tape and common questions of Harness V3 (design harness-v3.md 4.2, 4.3).

Raw-signal tape: a separate plugin host is fed the day payloads in sequence and, on each decision day, called with an
empty-position context (positions=[], manage=false, candidates=true) under the same parameter version the account
would use that day. What it returns is exactly what Engine2._queue would receive from that plugin, provided the
plugin's candidates do not read positions (true for T0006 and T0005; the differential check proves it per run).

Common questions: identity (experiment version, decision day, ticker, long); one question per ticker and day with the
set of its sources; sources are the day's tapes (T0006, T0005), on-time forward v2 nodes (S1a, S2) and 8 probes
ordered by sha256("v3probe:" + day + ":" + TICKER). A ticker that was a question in the previous 20 sessions is a
duplicate: scored and tradable, excluded from the main statistics.
"""

from __future__ import annotations

import hashlib
from typing import Any, Callable, Iterable, Mapping, Sequence

import numpy as np

from product.arena_v3.snapshot import at_or_before
from product.harness.data import Panel
from product.harness_v2.data import SPDR, day_payload2
from product.harness_v2.evaluate import make_elig

PROBES_PER_DAY = 8
PROBE_HISTORY = 130
PROBE_MIN_DVOL = 5e6
PROBE_MIN_PRICE = 5.0
DUP_WINDOW = 20
NODE_STRATEGIES = ("S1a", "S2")


class TapeError(RuntimeError):
    pass


def _h(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def cand_id(experiment: str, day: str, strategy_id: str, ticker: str, side: str) -> str:
    return _h(f"v3cand:{experiment}:{day}:{strategy_id}:{ticker}:{side}")[:16]


def question_id(experiment: str, day: str, ticker: str) -> str:
    return _h(f"v3q:{experiment}:{day}:{ticker.upper()}:long")[:16]


def version_at(schedule: Sequence[tuple[int, int]], t: int) -> int:
    """Engine.version_at for a schedule [(start index, version), ...]."""
    sched = sorted((int(a), int(b)) for a, b in schedule)
    v = sched[0][1]
    for start, ver in sched:
        if start <= t:
            v = ver
    return v


# ---------------------------------------------------------------- raw-signal tape

def signal_tape(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any], *,
                params_by_version: Mapping[int, Mapping[str, Any]], schedule: Sequence[tuple[int, int]],
                states: Sequence[Mapping[str, Any]], decider_factory: Callable, start: int, end: int
                ) -> dict[str, dict[str, Any]]:
    """{date: {"version", "signals"}} for sessions start..end; sessions before start are fed as warm-up."""
    elig = make_elig(panel, spec, cfg)
    decider = decider_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    out: dict[str, dict[str, Any]] = {}
    try:
        for t in range(0, start):
            decider.day(day_payload2(panel, elig, t, states), None)
        for t in range(start, end + 1):
            v = version_at(schedule, t)
            req = {"version": v, "params": {str(v): dict(params_by_version[v])}, "positions": [], "manage": False,
                   "candidates": True, "hedge": False}
            res = decider.day(day_payload2(panel, elig, t, states), req)
            if res.get("manage") or res.get("hedge"):
                raise TapeError(f"TAPE_CONTEXT: {panel.calendar[t]}: manage or hedge output in a candidates-only call")
            out[panel.calendar[t]] = {"version": v, "signals": list(res.get("signals") or [])}
    finally:
        decider.close()
    return out


def day_cand_ids(experiment: str, day: str, strategy_id: str, signals: Sequence[Mapping[str, Any]]) -> list[str]:
    """The cand_id of each emitted signal of one day, in emission order - the one rule every consumer uses (the
    public input, validation, B's ranking and the queue mapping; implementation audit r1 B12)."""
    seen: dict[str, int] = {}
    out = []
    for s in signals:
        key = f"{s.get('ticker')}:{s.get('side')}"
        n = seen.get(key, 0)
        seen[key] = n + 1
        cid = cand_id(experiment, day, strategy_id, str(s.get("ticker")), str(s.get("side")))
        out.append(cid if n == 0 else f"{cid}-{n}")
    return out


def tape_rows(experiment: str, strategy_id: str, tape: Mapping[str, Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Flat candidate rows with host-assigned cand_id (one per day, ticker and side; a repeated ticker keeps the
    first emission's id with an index suffix so no row is merged away)."""
    rows = []
    for day in sorted(tape):
        ids = day_cand_ids(experiment, day, strategy_id, tape[day]["signals"])
        for k, s in enumerate(tape[day]["signals"]):
            rows.append({"cand_id": ids[k], "day": day, "strategy_id": strategy_id,
                         "emit_index": k, "version": tape[day]["version"], **s})
    return rows


# ---------------------------------------------------------------- forward v2 nodes

def on_time_nodes(nodes: Iterable[Mapping[str, Any]], day: str, cutoff_utc: str, universe: set[str]
                  ) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Nodes that may become questions on `day` (design 3.3): date == day, detected_at <= cutoff, S1a/S2, in the
    universe. The caller passes only nodes it actually holds at freeze time. Returns (kept, counts of the rest)."""
    kept, skipped = [], {"other_day": 0, "late": 0, "other_strategy": 0, "outside_universe": 0}
    for n in nodes:
        if n.get("date") != day:
            skipped["other_day"] += 1
        elif n.get("strategy") not in NODE_STRATEGIES:
            skipped["other_strategy"] += 1
        elif not at_or_before(n.get("detected_at"), cutoff_utc):
            skipped["late"] += 1                       # after the cutoff, or no zoned time (unprovable): late
        elif str(n.get("ticker", "")).upper() not in universe:
            skipped["outside_universe"] += 1
        else:
            kept.append(dict(n))
    return kept, skipped


# ---------------------------------------------------------------- probes

def probe_eligible(panel: Panel, ticker: str, t: int) -> bool:
    """Fields up to t only: 130 complete sessions ending at t (open, high, low, close and volume all present), a
    sector SPDR mapping, 20-session mean dollar volume >= 5M, close >= 5."""
    if ticker in panel.etfs or ticker not in panel.data or panel.sector.get(ticker) not in SPDR or t < PROBE_HISTORY - 1:
        return False
    a, lo = panel.data[ticker], t - PROBE_HISTORY + 1
    for f in ("o", "h", "l", "c", "v"):                  # complete daily bars: OHLCV finite and positive (A3)
        w = np.asarray(a[f][lo:t + 1], dtype=float)
        if not (np.all(np.isfinite(w)) and np.all(w > 0)):
            return False
    dv = panel.dvol[ticker][t - 19:t + 1]
    return bool(np.all(np.isfinite(dv)) and float(np.mean(dv)) >= PROBE_MIN_DVOL
                and float(panel.data[ticker]["c"][t]) >= PROBE_MIN_PRICE)


def probe_key(day: str, ticker: str) -> str:
    return _h(f"v3probe:{day}:{ticker.upper()}")


def probes(panel: Panel, t: int, pool: Iterable[str], exclude: set[str], n: int = PROBES_PER_DAY) -> list[str]:
    day = panel.calendar[t]
    ok = [tk for tk in pool if tk not in exclude and probe_eligible(panel, tk, t)]
    return sorted(ok, key=lambda tk: probe_key(day, tk))[:n]


# ---------------------------------------------------------------- questions

def bench_of(panel: Panel, ticker: str) -> str:
    """y20 benchmark: the mapped sector SPDR for a stock, SPY for an ETF."""
    return "SPY" if ticker in panel.etfs else panel.sector.get(ticker, "SPY")


def questions_for_day(experiment: str, panel: Panel, t: int, *, tapes: Mapping[str, Sequence[Mapping[str, Any]]],
                      nodes: Sequence[Mapping[str, Any]], pool: Iterable[str], recent: Sequence[set[str]],
                      universe: set[str]) -> list[dict[str, Any]]:
    """The day's questions. `tapes`: strategy_id -> that day's candidate rows (tape_rows); `nodes`: on-time nodes;
    `recent`: ticker sets of the previous sessions' questions, most recent last (only the last 20 count)."""
    day = panel.calendar[t]
    src: dict[str, dict[str, Any]] = {}

    def add(tk: str, label: str, cid: str | None = None) -> None:
        tk = tk.upper()
        if tk not in universe:
            return
        q = src.setdefault(tk, {"sources": set(), "cand_ids": []})
        q["sources"].add(label)
        if cid:
            q["cand_ids"].append(cid)

    for sid, rows in sorted(tapes.items()):
        for r in rows:
            if r.get("side") == "long":
                add(str(r["ticker"]), sid, r.get("cand_id"))
    for n in nodes:
        add(str(n["ticker"]), f"node:{n.get('strategy')}:{n.get('type')}")
    window = set().union(*recent[-DUP_WINDOW:]) if recent else set()
    for tk in probes(panel, t, pool, exclude=set(src) | window):
        add(tk, "probe")
    out = []
    for tk in sorted(src):
        q = src[tk]
        out.append({"question_id": question_id(experiment, day, tk), "experiment_version": experiment,
                    "decision_day": day, "ticker": tk, "direction": "long", "sources": sorted(q["sources"]),
                    "cand_ids": sorted(q["cand_ids"]), "duplicate": tk in window, "bench": bench_of(panel, tk)})
    return out

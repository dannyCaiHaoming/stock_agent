"""Route B (design harness-v3-mission.md §8; first-round B9, A5; second-round A3, A4).

`RankedEngine` is `TapeEngine` with the day split at its decision boundary:
- `step_until_queue(t)`: corporate actions, open, intraday, close, risk checks, the account's own plugin call
  (`manage` as the spec says, `candidates=false`) and `apply_manage` — everything before `_queue`;
- `finish_queue(t, signals)`: `_queue(signals)`, the hedge targets and `_plan_preopen_hedges`, exactly as the
  original order runs them, also on a day without candidates.
`step(t)` is both halves with the mechanical tape, so the engine is route A when nothing is re-ranked. B's order is
its score (descending), then the registered tie key sha256(ticker), then the emission index, encoded as finite
priorities N, N-1, ...; skipped candidates are removed before `_queue`. Three read-only queue simulations run on isolated copies
of the saved pre-queue state.
"""

from __future__ import annotations

import copy
import json
from typing import Any, Mapping, Sequence

from product.arena_v3.ranked import TapeEngine
from product.arena_v3.store import canonical, sha256_hex
from product.harness.engine import EngineError


class RankedEngine(TapeEngine):
    def __init__(self, *args: Any, **kw: Any):
        super().__init__(*args, **kw)
        self._half: dict[str, Any] | None = None

    # ------------------------------------------------------------ the two halves
    def step_until_queue(self, t: int) -> None:
        if self._half is not None:
            raise EngineError(f"HALF_STEP_OPEN: {self._half['t']}")
        self._corporate_actions(t)
        self._open(t)
        self._intraday(t)
        self._closing(t)
        self._decide_risk(t, self.equity)
        version = self.version_at(t)
        needed = {version} | {p.params_version for p in self.positions.values()}
        views = [self.view(pos) for pos in self.positions.values()]
        req = {"version": version, "params": {str(v): self.params[v] for v in sorted(needed)},
               "positions": views, "manage": bool(self.pol.manage), "candidates": False,
               "hedge": bool(self.pol.hedge_instruments)}
        self.requests[t] = req
        res = self._send(t, req)
        if res.get("signals"):
            raise EngineError("TAPE_ENGINE: the account's own plugin call returned candidates")
        day = self.p.calendar[t]
        if day not in self.tape:
            raise EngineError(f"TAPE_MISSING: {day}")
        self.apply_manage(res.get("manage") or {})
        self._half = {"t": t, "version": version, "res": res, "views": views, "params": req["params"]}

    def finish_queue(self, t: int, signals: Sequence[Mapping[str, Any]]) -> None:
        h = self._half
        if h is None or h["t"] != t:
            raise EngineError(f"NO_HALF_STEP: {t}")
        signals = [dict(s) for s in signals]
        res = h["res"]
        if signals or res.get("manage") or res.get("hedge") is not None:
            self.decisions[t] = {"signals": signals, "manage": res.get("manage") or {}, "hedge": res.get("hedge"),
                                 "positions": h["views"], "version": h["version"], "params": h["params"]}
        self._queue(signals, t, h["version"])
        if self.pol.hedge_instruments and res.get("hedge") is not None:
            raw = {}
            for etf, w in res["hedge"].items():
                if etf not in self.pol.hedge_instruments:
                    self.note("HEDGE_INSTRUMENT_REJECTED")
                    continue
                raw[etf] = float(w)
            self.hedge_raw_targets = raw
        self._plan_preopen_hedges(t)
        self._half = None

    def step(self, t: int) -> None:
        self.step_until_queue(t)
        self.finish_queue(t, self.tape[self.p.calendar[t]])

    # ------------------------------------------------------------ B's private input and the saved state
    def pre_queue_state(self) -> dict[str, Any]:
        """The account at the decision boundary, in `_queue`'s own terms (slots and sectors count only positions
        not pending an exit; pending exits are listed apart)."""
        if self._half is None:
            raise EngineError("NO_HALF_STEP")
        t = self._half["t"]
        held = {k: p for k, p in self.positions.items() if not p.pending}
        sectors: dict[str, int] = {}
        for p in held.values():
            if p.side > 0:
                sectors[p.sector] = sectors.get(p.sector, 0) + 1
        ex = self.exposures(t)
        return {"t": t, "day": self.p.calendar[t], "equity": self.equity, "cash": self.cash,
                "long_exposure": ex["long"], "short_exposure": ex["short"],
                "positions": [{"position_id": f"B:{p.pid}", "ticker": p.ticker, "shares": p.shares,
                               "open_px": p.open_px, "initial_stop": p.initial_stop, "stop": p.stop,
                               "hard": p.hard, "held": p.held, "R0": p.R0, "last_px": p.last_px,
                               "exit_pending": bool(p.pending)} for p in sorted(self.positions.values(),
                                                                                key=lambda p: p.pid)],
                "pending": [{"ticker": o.ticker, "shares": o.shares, "order_no": o.order_no} for o in self.orders],
                "free_long_slots": self.pol.long_slots - sum(1 for p in held.values() if p.side > 0),
                "sector_counts": dict(sorted(sectors.items())), "sector_cap": self.pol.max_per_sector_long,
                "exiting": sorted(p.ticker for p in self.positions.values() if p.pending),
                "order_no": self.order_no, "notes": dict(sorted(self.notes.items()))}

    def state_digest(self) -> str:
        """Everything the day's queue and its next steps depend on (implementation audit r1 B11): the account at the
        boundary, the hedge book and its pre-open plan, and the identities of the rules - policy, costs, parameters,
        strategy, the panel and the day's tape."""
        import dataclasses
        t = self._half["t"] if self._half else None

        def plain(x: Any) -> Any:
            return dataclasses.asdict(x) if dataclasses.is_dataclass(x) else (vars(x) if hasattr(x, "__dict__") else x)
        body = {"state": self.pre_queue_state(),
                "hedges": [{"ticker": p.ticker, "side": p.side, "shares": p.shares, "open_px": p.open_px}
                           for _, p in sorted(self.hedges.items())],
                "hedge_raw_targets": dict(sorted(self.hedge_raw_targets.items())),
                "preopen_orders": [list(x) for x in self.preopen_orders],
                "policy": plain(self.pol), "costs": plain(self.costs),
                "params": {str(k): v for k, v in sorted(self.params.items())},
                "strategy": [self.sid, self.version], "panel": self.p.fingerprint(),
                "tape_day": self.tape.get(self.p.calendar[t]) if t is not None else None,
                # the eligibility the queue actually reads on this day (implementation audit r2 B11): who is
                # tradable long and short, which ETFs the strategy may trade, and the sector map
                "eligibility": None if t is None or self.elig is None else {
                    "long": sorted(k for k, a in self.elig.elig.items() if bool(a[t])),
                    "short": sorted(k for k, a in self.elig.short_elig.items() if bool(a[t])),
                    "etf_trades": sorted(self.elig.etf_trades), "etfs": sorted(self.p.etfs)},
                "sectors": dict(sorted(self.p.sector.items()))}
        return sha256_hex(canonical(json.loads(json.dumps(body, default=str, sort_keys=True))))

    def simulate(self, signals: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        """`_queue` on an isolated copy of the saved pre-queue state; the account itself is untouched."""
        h = self._half
        if h is None:
            raise EngineError("NO_HALF_STEP")
        start = self.state_digest()
        keep = {k: getattr(self, k) for k in ("decider", "p", "elig") if hasattr(self, k)}
        for k in keep:
            setattr(self, k, None)
        try:
            twin = copy.deepcopy(self)
        finally:
            for k, v in keep.items():
                setattr(self, k, v)
        for k, v in keep.items():
            setattr(twin, k, v)
        twin.queue_log = []
        twin._queue([dict(s) for s in signals], h["t"], h["version"])
        return {"start_sha256": start, "queue": twin.queue_log,
                "orders": [{"ticker": o.ticker, "shares": o.shares, "priority": o.priority, "order_no": o.order_no}
                           for o in twin.orders if o.order_no > self.order_no]}


def rank(tape: Sequence[Mapping[str, Any]], cand_ids: Sequence[str], scores: Mapping[str, float],
         take: Mapping[str, bool]) -> tuple[list[dict], list[dict]]:
    """B's queue input and the per-candidate mapping. `tape`: the day's raw signals in emission order with their
    `cand_ids` (`tape.day_cand_ids`); `scores`: ticker -> p; `take`: cand_id -> bool. Order: score descending, then
    the registered tie key sha256(ticker) (design §8.2; implementation audit r1 B12), then the emission index;
    priorities N, N-1, ... for the taken ones."""
    if len(cand_ids) != len(tape) or len(set(cand_ids)) != len(tape):
        raise EngineError("CAND_IDS: one distinct id per emitted signal")
    rows = []
    for i, (s, cid) in enumerate(zip(tape, cand_ids)):
        rows.append({"cand_id": cid, "emit_index": i, "ticker": s["ticker"], "score": float(scores[s["ticker"]]),
                     "take": bool(take[cid]), "signal": dict(s)})
    order = sorted(rows, key=lambda r: (-r["score"], b_tie_key(r["ticker"]), r["emit_index"]))
    taken = [r for r in order if r["take"]]
    n = len(taken)
    signals, mapping = [], []
    for k, r in enumerate(taken):
        signals.append(dict(r["signal"], priority=float(n - k)))
        mapping.append({"cand_id": r["cand_id"], "emit_index": r["emit_index"], "queue_input_index": k,
                        "priority": float(n - k), "mechanical_priority": r["signal"].get("priority")})
    for r in order:
        if not r["take"]:
            mapping.append({"cand_id": r["cand_id"], "emit_index": r["emit_index"], "queue_input_index": None,
                            "queue_result": "SKIPPED_BY_B", "order_no": None})
    return signals, mapping


def b_tie_key(ticker: str) -> str:
    """Route B's registered tie order: sha256 of the ticker (not the engine's own salted key)."""
    return sha256_hex(str(ticker).encode())


def bind_results(mapping: list[dict], queue_rows: Sequence[Mapping[str, Any]]) -> list[dict]:
    """Attach `_queue`'s result and order number to each taken candidate (raw_index is the queue input index)."""
    by_index = {r["raw_index"]: r for r in queue_rows}
    out = []
    for m in mapping:
        if m.get("queue_input_index") is None:
            out.append(dict(m))
            continue
        r = by_index.get(m["queue_input_index"])
        if r is None:
            raise EngineError(f"QUEUE_RESULT_MISSING: {m['cand_id']}")
        out.append(dict(m, queue_result=r["result"], order_no=r.get("order_no"), shares=r.get("shares", 0)))
    return sorted(out, key=lambda m: m["emit_index"])


def mechanical_scores(tape: Sequence[Mapping[str, Any]]) -> dict[str, float]:
    """Scores that reproduce the engine's own order (for the equivalence check)."""
    return {s["ticker"]: float(s.get("priority", 0.0)) for s in tape}

"""`mission_input/v1` (upstream harness-v3.md §5.2; design harness-v3-mission.md §8.1): the public part, identical for
B, C and D, built only from the frozen version; and a route's private part (policy, account, history, budget). Both are
stored as immutable objects; the ledgers keep digests only."""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from product.arena_v3 import snapshot as sn
from product.arena_v3 import tape as tp
from product.arena_v3.mission import visible

POLICY_V3 = {
    "long": "development-pool stocks and the 24 menu ETFs", "short": "HEDGE only, menu ETFs",
    "risk_per_lot_max": 0.015, "per_ticker_weight_max": 0.20, "long_slots": 16, "sector_max": 6,
    "long_exposure_max": 1.0, "hedge_rule": "short <= min(0.5*long, 1.3*equity - long, long)",
    "max_holding_sessions": 120, "stops": "T0006 hybrid stop, 3R hard stop, trail 2.5R below the best close after a 2R "
                                          "close MFE; hedges: initial invalidation and 3R hard stop only"}
POLICY_B = {"route": "B", "entries": "T0006 candidates only, queued by your score; exits and stops are mechanical",
            "long_slots": 16, "sector_max": 6, "risk_per_trade": 0.015, "per_ticker_weight_max": 0.20}


def _num(x: Any) -> float | None:
    return round(float(x), 6) if isinstance(x, (int, float)) and math.isfinite(x) else None


def public(view: sn.SnapshotView, *, experiment: str, next_open_utc: str, exec_day: str) -> dict:
    p = view.panel()
    t = len(p.calendar) - 1
    day = view.decision_day

    def card(tk: str) -> dict:
        a = p.data.get(tk)
        if a is None:
            return {"available": False}
        a = visible.arrays(p.calendar, a, day)                   # never the host's own adjusted close (§9.4 rule 3)
        adj = a["adj"]
        r20 = adj[t] / adj[t - 20] - 1 if t >= 20 and adj[t - 20] > 0 else float("nan")
        return {"last_close": _num(float(a["c"][t])), "return_20": _num(float(r20)), "sector": p.sector.get(tk)}
    questions = [{"question_id": q["question_id"], "ticker": q["ticker"], "sources": q["sources"],
                  "duplicate": q.get("duplicate", False), "benchmark": q.get("bench"), "fact_card": card(q["ticker"])}
                 for q in view.questions()]
    try:
        sig = view.tape("T0006").get("signals", [])
    except sn.Unavailable:
        sig = []
    ids = tp.day_cand_ids(experiment, day, "T0006", sig)
    tape = [{"cand_id": ids[i], "emit_index": i,
             "ticker": s["ticker"], "side": s["side"], **visible.candidate(s), "tag": s.get("tag")} for i, s in enumerate(sig)]
    try:
        regime = view.regime().get(day)
    except sn.Unavailable:
        regime = None
    return {"schema": "mission_input_public/v1", "experiment_version": experiment, "decision_day": day,
            "cutoff_utc": view.manifest["cutoff_utc"], "exec_day": exec_day, "next_open_utc": next_open_utc,
            "data_version": view.version, "questions": questions, "tape_t0006": tape,
            "market_state": visible.market_state(regime) or None}


def private(route: str, *, account: Mapping[str, Any], experiment: str, version: str, decision_day: str,
            history: Sequence[Mapping[str, Any]] = (), budget: Mapping[str, Any] | None = None,
            waits: Sequence[Mapping[str, Any]] = (), b_state_sha256: str | None = None) -> dict:
    """A route's private input, naming the experiment, version, day and route it belongs to (implementation audit
    r2 B3: the server refuses an input of another day or route); route B's also binds the pre-queue state digest
    the day plan registers."""
    out = {"schema": "mission_input_private/v1", "route": route, "experiment_version": experiment,
           "data_version": version, "decision_day": decision_day,
           "policy": POLICY_B if route == "B" else POLICY_V3, "account": dict(account),
           "history": list(history)[-20:], "waits": list(waits), "budget": dict(budget or {})}
    if route == "B":
        out["b_state_sha256"] = b_state_sha256
    return out


def empty_account(equity: float = 1_000_000.0) -> dict:
    return {"equity": equity, "cash": equity, "long_exposure": 0.0, "short_exposure": 0.0, "positions": [],
            "pending": [], "free_long_slots": 16, "sector_counts": {}, "exiting": []}

"""Forward accounts of an arena v2 or official v2 book (designs harness-v2-llm-events.md 2.3, harness-v2-daily.md 2.2).

The official account is a plain Engine2 in `forward` mode: no veto and no position action exist on its path. The shadow
account is a ShadowActionEngine that, before each session, receives the final entry vetoes and position actions whose
execution day is that session; the engine judges lateness against the session's regular open. Both replay from the
forward start with data fed from the first panel row, so a recorded day can always be reproduced exactly.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping, Sequence

from product.arena import clock
from product.arena.accounts import day_record
from product.arena_v2.engine import ShadowActionEngine
from product.harness.data import Panel
from product.harness_v2.data import day_payload2, market_states
from product.harness_v2.engine import Costs2, Engine2, Policy2
from product.harness_v2.evaluate import make_elig, state_elig


def _canon(x: Any) -> Any:
    """Six decimals, non-finite as None, tuples as lists: the JSON form a recorded day is compared in."""
    if isinstance(x, float):
        return round(x, 6) if x == x and abs(x) != float("inf") else None
    if isinstance(x, Mapping):
        return {str(k): _canon(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_canon(v) for v in x]
    return x


def states_of(panel: Panel, snap: Mapping[str, Any]) -> list[dict[str, Any]]:
    return market_states(panel, state_elig(panel), snap)


def make_engine2(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any],
                 params: Mapping[str, Any], decider_factory: Callable, states: Sequence[Mapping[str, Any]],
                 engine_cls: type = Engine2) -> tuple[Engine2, Any]:
    elig = make_elig(panel, spec, cfg)
    decider = decider_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    eng = engine_cls(panel, elig, Policy2.from_spec(spec, cfg), Costs2.from_config(cfg, 1.0), decider,
                     strategy_id=spec["strategy_id"], version=int(spec["version"]), params_by_version={0: dict(params)},
                     schedule=[(0, 0)], initial_equity=float(cfg["initial_equity"]), mode="forward",
                     payload_fn=lambda t: day_payload2(panel, elig, t, states))
    return eng, decider


def day_record2(eng: Engine2, d: int, new_log: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """v1 day record + what v2 adds: per-position MFE and unrealized R and the ETF flag, hedge legs, the pre-open hedge
    orders planned at this close, today's hedge checkpoints, the undecidable flags, notes, and position actions."""
    rec = day_record(eng, d, new_log)
    by_sig = {p.signal_id: p for p in eng.all_positions() if p.kind == "trade"}
    for r in rec["positions"]:
        p = by_sig.get(r["signal_id"]) if r.get("kind", "trade") == "trade" else None
        if p is not None:
            r["mfe_R"] = eng.mfe.get(p.pid, 0.0)
            r["unrealized_R"] = eng.pnl(p, p.last_px) / p.R0 if p.R0 else 0.0
            r["is_etf"] = eng.is_etf(p.ticker)
    rec["hedges"] = {e: {"side": h.side, "shares": h.shares, "last_px": h.last_px} for e, h in sorted(eng.hedges.items())}
    rec["preopen_orders"] = [[e, s, dl] for e, s, dl in eng.preopen_orders]
    rec["hedge_log"] = [{k: v for k, v in h.items() if k != "t"} for h in eng.hedge_log if h.get("t") == d]
    rec["hedge_invariant"] = bool(eng.hedge_invariant_broken)
    rec["unsettled"] = bool(eng.unsettled)
    rec["notes"] = dict(sorted(eng.notes.items()))
    if isinstance(eng, ShadowActionEngine):
        rec["actions"] = [{k: v for k, v in a.items() if k != "t"} for a in eng.action_log if a.get("t") == d]
        rec["protected"] = sorted(eng.protected)
    return json.loads(json.dumps(_canon(rec), sort_keys=True))


def replay2(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any], params: Mapping[str, Any],
            start: int, end: int, decider_factory: Callable, snap: Mapping[str, Any], *,
            vetoes_by_exec_day: Mapping[str, Sequence[Mapping[str, Any]]] | None = None,
            actions_by_exec_day: Mapping[str, Sequence[Mapping[str, Any]]] | None = None
            ) -> tuple[Engine2, list[dict]]:
    """One account over sessions [start, end]. Both inputs None = the official account (a plain Engine2)."""
    shadow = vetoes_by_exec_day is not None or actions_by_exec_day is not None
    states = states_of(panel, snap)
    eng, decider = make_engine2(panel, spec, source, cfg, params, decider_factory, states,
                                ShadowActionEngine if shadow else Engine2)
    records = []
    try:
        for t in range(0, start):
            eng.feed(t)
        for d in range(start, end + 1):
            day = panel.calendar[d]
            if shadow:
                cutoff = clock.to_engine(clock.open_utc(day))
                eng.apply_vetoes(list((vetoes_by_exec_day or {}).get(day, [])), cutoff)
                eng.apply_position_actions(list((actions_by_exec_day or {}).get(day, [])), cutoff)
            n0 = len(eng.order_log)
            eng.step(d)
            records.append(day_record2(eng, d, eng.order_log[n0:]))
    finally:
        decider.close()
    eng.states = states
    return eng, records


def official(panel, spec, source, cfg, params, start, end, decider_factory, snap):
    """The official account: no veto and no position action exist on this path."""
    return replay2(panel, spec, source, cfg, params, start, end, decider_factory, snap)


def shadow(panel, spec, source, cfg, params, start, end, decider_factory, snap, vetoes_by_exec_day,
           actions_by_exec_day):
    return replay2(panel, spec, source, cfg, params, start, end, decider_factory, snap,
                   vetoes_by_exec_day=vetoes_by_exec_day or {}, actions_by_exec_day=actions_by_exec_day or {})

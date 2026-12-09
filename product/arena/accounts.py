"""Official and shadow accounts, replayed day by day from the forward start (design harness-llm.md 2.3).

Both use the frozen engine in `forward` mode with the book's fixed parameters. The official account has no veto
argument at all. The shadow account gets, before `step(d)`, only the final VETO decisions for orders decided on the
previous session (cutoff = d's regular open, engine-format time); the frozen `apply_vetoes` does the rest.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Sequence

from product.arena import clock
from product.harness import harness_eval as he
from product.harness.data import Panel
from product.harness.api import StopLevel
from product.harness.engine import Costs, Engine, Policy


def _r(x: Any) -> Any:
    """Six decimals; non-finite as None (NaN would never compare equal in the history check)."""
    if isinstance(x, float):
        return round(float(x), 6) if x == x and abs(x) != float("inf") else None
    return x


def make_engine(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any],
                params: Mapping[str, Any], decider_factory: Callable) -> tuple[Engine, Any]:
    elig = he.make_elig(panel, spec)
    decider = decider_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    eng = Engine(panel, elig, Policy.from_spec(spec, cfg), Costs.from_config(cfg, 1.0), decider,
                 strategy_id=spec["strategy_id"], version=int(spec["version"]), params_by_version={0: dict(params)},
                 schedule=[(0, 0)], initial_equity=float(cfg["initial_equity"]), mode="forward")
    return eng, decider


def _stop(stop: Any) -> dict[str, Any]:
    if isinstance(stop, StopLevel):
        return {"type": "level", "price": _r(stop.price)}
    return {"type": "clip_open", "raw": _r(stop.raw), "sigma": _r(stop.sigma), "lo": _r(stop.lo), "hi": _r(stop.hi)}


def day_record(eng: Engine, d: int, new_log: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Everything the next run must reproduce for session d, and what a Daily Action List needs: open events (with
    the reason of an unfilled order), exits, positions (signal, current and hard stop, pending exit, sessions held),
    equity, and the pending opening orders with their stop rule, in queue order."""
    events = [{"signal_id": e["signal_id"], "ticker": e["ticker"], "side": e["side"], "status": e["status"],
               "queued_shares": e["shares"], "shares": e.get("filled_shares", e["shares"]),
               "fill_open": _r(e.get("fill_open")), "final_stop": _r(e.get("final_stop")),
               "reason": e.get("reason")}
              for e in new_log]
    exits = [{"ticker": p.ticker, "side": p.side, "shares": p.shares, "reason": p.exit_reason,
              "exit_px": _r(p.exit_px), "signal_id": p.signal_id, "kind": p.kind}
             for p in eng.closed if p.exit_idx == d]
    positions = sorted(({"signal_id": p.signal_id, "ticker": p.ticker, "side": p.side, "kind": p.kind,
                         "shares": p.shares, "open_px": _r(p.open_px), "entry_day": eng.p.calendar[p.entry_idx],
                         "stop": _r(p.stop), "hard": _r(p.hard) if p.hard is not None else None,
                         "pending": p.pending, "held": p.held, "last_px": _r(p.last_px), "sector": p.sector,
                         "tag": p.tag} for p in eng.all_positions()), key=lambda x: (x["ticker"], x["side"]))
    pending = [{"signal_id": o.signal_id, "ticker": o.ticker, "side": o.side, "shares": o.shares, "ref": _r(o.ref),
                "stop": _stop(o.stop), "priority": _r(o.priority), "order_no": o.order_no, "tag": o.tag,
                "decided_day": eng.p.calendar[o.decided_idx]} for o in eng.orders]
    return {"day": eng.p.calendar[d], "equity": _r(eng.equity), "cash": _r(eng.cash), "events": events,
            "exits": exits, "positions": positions, "pending": pending}


def replay(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any], params: Mapping[str, Any],
           start: int, end: int, decider_factory: Callable,
           vetoes_by_exec_day: Mapping[str, Sequence[Mapping[str, Any]]] | None = None) -> tuple[Engine, list[dict]]:
    """Run one account over sessions [start, end] (data fed from 0). `vetoes_by_exec_day` None = official account."""
    eng, decider = make_engine(panel, spec, source, cfg, params, decider_factory)
    records = []
    try:
        for t in range(0, start):
            eng.feed(t)
        for d in range(start, end + 1):
            day = panel.calendar[d]
            if vetoes_by_exec_day is not None:
                eng.apply_vetoes(list(vetoes_by_exec_day.get(day, [])), clock.to_engine(clock.open_utc(day)))
            n0 = len(eng.order_log)
            eng.step(d)
            records.append(day_record(eng, d, eng.order_log[n0:]))
    finally:
        decider.close()
    return eng, records


def official(panel, spec, source, cfg, params, start, end, decider_factory):
    """The official account: no veto input exists on this path."""
    return replay(panel, spec, source, cfg, params, start, end, decider_factory, None)


def shadow(panel, spec, source, cfg, params, start, end, decider_factory, vetoes_by_exec_day):
    return replay(panel, spec, source, cfg, params, start, end, decider_factory, vetoes_by_exec_day or {})

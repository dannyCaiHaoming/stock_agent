"""One arena v2 cycle, idempotent (design harness-v2-llm-events.md 2.3-2.4).

For each unrecorded session d up to the target, strictly in sequence:
  1. real clock past d's close + 2 h; panel ready (stocks against the last accepted snapshot, the v2 ETF menus and BIL)
     and d's three market_state columns present;
  2. undecided items of the previous session (entry vetoes of its shadow orders, position events of its shadow
     positions) become MISSED once d's open has passed - the model is never called after the fact;
  3. replay the official account (plain Engine2) and the shadow account (final vetoes and position actions) to d,
     recorded days with their recorded market_state columns, warm-up days with the rows frozen at book creation;
  4. every recorded session must be reproduced exactly, otherwise REPLAY_MISMATCH and stop (old records untouched);
  5. append d; 6. decide d's entry vetoes and position events while the clock is before the next open.
Clock, callers and fetchers are injected: `scripts/harness-arena-v2.py daily` passes the real ones, tests pass fakes.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Mapping, Sequence

from product.arena import clock, readiness
from product.arena import daily as v1daily
from product.arena import package
from product.arena_v2 import accounts, decide, events, regime
from product.harness.data import Panel

READY_DELAY = timedelta(hours=2)


@dataclass
class Context:
    book: Mapping[str, Any]
    spec: Mapping[str, Any]
    source: str
    cfg: Mapping[str, Any]
    panel_for: Callable[[str], Panel]                  # panel from data_start through the given session (inclusive)
    regime_for: Callable[[str], Mapping[str, Mapping[str, Any]]]   # fresh forward rows by date through the session
    decider_factory: Callable
    veto_caller: Callable[[str, Path, str], dict]      # entry veto (v1 two-call rule)
    caller: Callable[[str, Path, str, list], dict]     # position events
    veto_fetch: package.Fetch
    fetch: events.Fetch
    now: Callable[[], datetime]
    ledger_dir: Path
    run_dir: Path
    warmup_rows: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    log: list = field(default_factory=list)

    @property
    def params(self) -> Mapping[str, Any]:
        return self.book["forward"]["params"]


def _read(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def _append(path: Path, obj: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str) + "\n")


def days_path(ctx: Context) -> Path:
    return ctx.ledger_dir / "days.jsonl"


def actions_path(ctx: Context) -> Path:
    return ctx.ledger_dir / "actions.jsonl"


def _v1(ctx: Context) -> SimpleNamespace:
    """The v1 entry-veto functions read these attribute names (same files, same rules)."""
    return SimpleNamespace(ledger_dir=ctx.ledger_dir, run_dir=ctx.run_dir, now=ctx.now, caller=ctx.veto_caller,
                           fetch=ctx.veto_fetch)


def required_etfs(cfg: Mapping[str, Any]) -> list[str]:
    m = cfg["etf_menu"]
    return sorted(set(readiness.required_etfs()) | set(m["trade"]) | set(m["hedge"]) | {"BIL", "SPY"})


def fetch_problems(panel: Panel) -> list[str]:
    """A failed price or 8-K fetch is not 'no bar' or 'no filing' (hardening D4): the session is not ready."""
    meta = panel.meta or {}
    out = []
    for key, code in (("missing_prices", "PRICES_FETCH_FAILED"), ("missing_filings", "FILINGS_FETCH_FAILED")):
        bad = sorted(meta.get(key) or {})
        if bad:
            out.append(f"{code}: {len(bad)} ({', '.join(bad[:5])})")
    return out


def position_records(ctx: Context) -> dict[tuple[str, str], dict]:
    return {(r["position_id"], r["decision_day"]): r for r in _read(actions_path(ctx))}


def actions_by_exec_day(records: Sequence[Mapping[str, Any]]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    by_day: dict[str, list[Mapping[str, Any]]] = {}
    for r in records:
        by_day.setdefault(r["exec_day"], []).append(r)
    for day, rs in by_day.items():
        acts = decide.engine_actions(rs)
        if acts:
            out[day] = acts
    return out


def inputs_from_record(rec: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Detector inputs from a shadow day record (trade positions only; hedge legs are never event-managed)."""
    prot = set(rec.get("protected") or [])
    return [{k: p.get(k) for k in ("signal_id", "ticker", "side", "shares", "open_px", "entry_day", "stop", "hard",
                                   "held", "last_px", "pending", "sector", "unrealized_R", "mfe_R", "is_etf")}
            | {"protected": p["signal_id"] in prot}
            for p in rec["positions"] if p.get("kind", "trade") == "trade"]


def market_from_panel(panel: Panel, i: int) -> Callable[[Mapping[str, Any]], dict]:
    def closes(t: str) -> list[float] | None:
        a = panel.data.get(t)
        return None if a is None else [round(float(x), 4) for x in a["c"][max(0, i - 20):i + 1]]

    def f(pos: Mapping[str, Any]) -> dict:
        sec = pos.get("sector") or "SPY"
        return {"trading_day": panel.calendar[i], "ticker_closes_21d": closes(pos["ticker"]), "sector_etf": sec,
                "sector_closes_21d": closes(sec), "spy_closes_21d": closes("SPY"), "data_gaps": []}
    return f


def _prev_session(day: str) -> str:
    d0 = datetime.fromisoformat(day).date()
    cal, _ = clock.sessions((d0 - timedelta(days=12)).isoformat(), day)
    return cal[-2]


def _decide_positions(ctx: Context, rec: Mapping[str, Any], panel: Panel, i: int, early: set[str]) -> dict[str, int]:
    """Position events of session `rec` for every shadow position without a record yet (a model call only before the
    next open; afterwards decide() records MISSED with the default action)."""
    day = rec["day"]
    nxt = clock.next_session(day)
    have = position_records(ctx)
    todo = [p for p in inputs_from_record(rec["shadow"]) if (p["signal_id"], day) not in have]
    for p in todo:                                         # ESTIMATE_DOWN baseline: the last trigger of this position
        last = [r for (pid, d), r in sorted(have.items(), key=lambda kv: kv[0][1])
                if pid == p["signal_id"] and d < day and r.get("estimate")]
        p["estimate_baseline"] = last[-1]["estimate"]["after"] if last else None
    if not todo:
        return {"positions": 0}
    prev = _prev_session(day)
    _, early_prev = clock.sessions(prev, day)
    recs = decide.decide(todo, decision_day=day, prev_close=clock.close_utc(prev, early | early_prev),
                         close_at=clock.close_utc(day, early), next_open=clock.open_utc(nxt), exec_day=nxt,
                         fetch=ctx.fetch, caller=ctx.caller, run_dir=ctx.run_dir, now=ctx.now,
                         market_for=market_from_panel(panel, i))
    written, retry = [], 0
    for r in recs:
        if r["status"] == "NO_CALL" and r.get("data_errors"):
            if ctx.now() < clock.open_utc(nxt):
                retry += 1                                 # a data gap before the open: rerun tonight, nothing written
                continue
            r = {**r, "status": "MISSED"}                 # still unknown after the open: a missed decision
        written.append(r)
        _append(actions_path(ctx), r | {"noted_at": clock.to_ms(ctx.now())})
    return {"positions": len(written), "decided": sum(r["status"] == "DECIDED" for r in written),
            "missed": sum(r["status"] == "MISSED" for r in written), "retry_tonight": retry}


def _decide(ctx: Context, rec: Mapping[str, Any], panel: Panel, i: int, early: set[str]) -> dict[str, Any]:
    return {"vetoes": v1daily._filter(_v1(ctx), rec, panel, i, early),
            "positions": _decide_positions(ctx, rec, panel, i, early)}


def _rows_for(ctx: Context, recorded: Sequence[Mapping[str, Any]], day: str,
              fresh: Mapping[str, Mapping[str, Any]]) -> dict[str, Mapping[str, Any]]:
    rows = dict(ctx.warmup_rows)
    for r in recorded:
        rows[r["day"]] = r["regime"]
    rows[day] = fresh[day]
    return rows


def run(ctx: Context, target: str) -> dict[str, Any]:
    book = ctx.book
    cal, early = clock.sessions(book["forward_start"], target)
    recorded = _read(days_path(ctx))
    if [r["day"] for r in recorded] != cal[:len(recorded)]:
        raise RuntimeError("LEDGER_GAP: recorded sessions are not the first sessions from the forward start")
    status: dict[str, Any] = {"target": target, "appended": [], "stopped": None, "decisions": []}
    if recorded:                                   # same-night rerun or resume: finish the last recorded session
        last = recorded[-1]
        panel = ctx.panel_for(last["day"])
        status["decisions"].append({last["day"]: _decide(ctx, last, panel, len(panel.calendar) - 1, early)})
    for day in cal[len(recorded):]:
        if ctx.now() < clock.close_utc(day, early) + READY_DELAY:
            status["stopped"] = f"NOT_YET: {day}"
            break
        if recorded:
            v1daily._missed(_v1(ctx), recorded[-1], day)
        panel = ctx.panel_for(day)
        prev = recorded[-1]["snapshot"] if recorded else book["warmup"]["snapshot"]
        problems = readiness.check(panel, day, prev, required_etfs(ctx.cfg)) + fetch_problems(panel)
        fresh = ctx.regime_for(day)
        if not regime.complete(fresh.get(day)):
            problems.append(f"REGIME_NOT_READY: {day}")
        if problems:
            v1daily._report(_v1(ctx), f"not-ready-{day}.json", {"day": day, "problems": problems})
            status["stopped"] = f"DATA_NOT_READY: {day}: {'; '.join(problems)[:200]}"
            break
        snap = regime.snapshot(_rows_for(ctx, recorded, day, fresh), panel.calendar)
        start = panel.calendar.index(book["forward_start"])
        end = len(panel.calendar) - 1
        vbd = v1daily.vetoes_by_exec_day(v1daily.decisions(_v1(ctx)))
        abd = actions_by_exec_day(list(position_records(ctx).values()))
        _, rec_o = accounts.official(panel, ctx.spec, ctx.source, ctx.cfg, ctx.params, start, end,
                                     ctx.decider_factory, snap)
        eng_s, rec_s = accounts.shadow(panel, ctx.spec, ctx.source, ctx.cfg, ctx.params, start, end,
                                       ctx.decider_factory, snap, vbd, abd)
        bad = [old["day"] for k, old in enumerate(recorded)
               if old["official"] != rec_o[k] or old["shadow"] != rec_s[k]]
        if bad:
            v1daily._report(_v1(ctx), f"replay-mismatch-{day}.json", {"day": day, "sessions": bad,
                                                                     "calendar_end": panel.calendar[-1]})
            status["stopped"] = f"REPLAY_MISMATCH: {bad[:5]}"
            break
        new = {"day": day, "official": rec_o[-1], "shadow": rec_s[-1],
               "regime": {c: fresh[day][c] for c in regime.COLUMNS}, "snapshot": readiness.snapshot(panel, end),
               "appended_at": clock.to_ms(ctx.now())}
        _append(days_path(ctx), new)
        recorded.append(new)
        status["appended"].append(day)
        status["decisions"].append({day: _decide(ctx, new, panel, end, early)})
    return status


def summary(ledger: Path) -> dict[str, Any]:
    days = _read(ledger / "days.jsonl")
    vet = _read(ledger / "vetoes.jsonl")
    acts = _read(ledger / "actions.jsonl")
    if not days:
        return {"sessions": 0, "note": "waiting for the first forward session"}
    o, s = days[-1]["official"]["equity"], days[-1]["shadow"]["equity"]
    return {"sessions": len(days), "first": days[0]["day"], "last": days[-1]["day"], "official_equity": o,
            "shadow_equity": s, "shadow_minus_official": round(s - o, 2),
            "vetoes": sum(r.get("decision") == "VETO" for r in vet),
            "veto_missed": sum(r["status"] == "MISSED" for r in vet),
            "position_calls": sum(r["status"] == "DECIDED" for r in acts),
            "position_actions": sum(1 for r in acts if r["status"] == "DECIDED" and r["action"] != r.get("default")),
            "position_missed": sum(r["status"] == "MISSED" for r in acts),
            "late": sum(bool(r.get("late")) for r in acts) + sum(bool(r.get("late")) for r in vet)}

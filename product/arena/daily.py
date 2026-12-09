"""One arena cycle, idempotent (design harness-llm.md 2.3).

Order of work for each unrecorded session d up to the target, strictly in sequence:
  1. real clock past d's actual close + 2 h; panel ready (readiness.check against the last accepted snapshot);
  2. the previous session's shadow orders without a decision get MISSED (KEEP) once d's open has passed - the model
     is never called after the fact;
  3. replay the official account (no veto input) and the shadow account (final VETOs only) to d;
  4. every recorded session must be reproduced exactly, otherwise REPLAY_MISMATCH and stop (old records untouched);
  5. append d; 6. decide the shadow queue of d while the clock is before the next open.
The clock, the model caller and the data fetcher are injected: `scripts/harness-arena.py daily` passes the real ones,
`rehearse` a simulated clock (never reachable from `daily`).
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import accounts, clock, llm, package, readiness
from product.harness.data import Panel

READY_DELAY = timedelta(hours=2)


@dataclass
class Context:
    book: Mapping[str, Any]
    spec: Mapping[str, Any]
    source: str
    cfg: Mapping[str, Any]
    panel_for: Callable[[str], Panel]          # panel from data_start through the given session (inclusive)
    decider_factory: Callable
    caller: Callable[[str, Path, str], dict]
    fetch: package.Fetch
    now: Callable[[], datetime]
    ledger_dir: Path
    run_dir: Path
    log: list = field(default_factory=list)

    @property
    def params(self) -> Mapping[str, Any]:
        return self.book["forward"]["params"]


def _read(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def _append(path: Path, obj: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps(obj, sort_keys=True, ensure_ascii=False) + "\n")


def days_path(ctx: Context) -> Path:
    return ctx.ledger_dir / "days.jsonl"


def vetoes_path(ctx: Context) -> Path:
    return ctx.ledger_dir / "vetoes.jsonl"


def decisions(ctx: Context) -> dict[str, dict]:
    return {r["signal_id"]: r for r in _read(vetoes_path(ctx))}


def vetoes_by_exec_day(decided: Mapping[str, Mapping[str, Any]]) -> dict[str, list[dict]]:
    """Only final VETO decisions reach the engine (the frozen apply_vetoes does not read `decision`)."""
    out: dict[str, list[dict]] = {}
    for r in decided.values():
        if r.get("status") == "DECIDED" and r.get("decision") == "VETO":
            out.setdefault(r["exec_day"], []).append({"signal_id": r["signal_id"], "decided_at": r["decided_at"],
                                                      "model": r["model"], "input_sha256": r["input_sha256"]})
    return out


def _report(ctx: Context, name: str, body: Mapping[str, Any]) -> None:
    d = ctx.run_dir / "reports"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(json.dumps(body, indent=1, ensure_ascii=False, default=str))


def _missed(ctx: Context, rec: Mapping[str, Any], next_day: str) -> int:
    """MISSED (KEEP) for every shadow order of `rec` still undecided once `next_day`'s open has passed."""
    if ctx.now() < clock.open_utc(next_day):
        return 0
    have = decisions(ctx)
    n = 0
    for od in rec["shadow"]["pending"]:
        if od["signal_id"] not in have:
            _append(vetoes_path(ctx), {"signal_id": od["signal_id"], "decision_day": rec["day"],
                                       "exec_day": next_day, "status": "MISSED", "decision": "KEEP",
                                       "noted_at": clock.to_ms(ctx.now())})
            n += 1
    return n


def _filter(ctx: Context, rec: Mapping[str, Any], panel: Panel, i: int, early: set[str]) -> dict[str, int]:
    """Decide each undecided shadow order of session `rec` while the clock is before the next open."""
    day = rec["day"]
    nxt = clock.next_session(day)
    opens = clock.open_utc(nxt)
    close_at = clock.close_utc(day, early)
    counts = {"decided": 0, "missed": 0, "vetoed": 0}
    for od in rec["shadow"]["pending"]:
        if od["signal_id"] in decisions(ctx):
            continue
        if ctx.now() >= opens:
            counts["missed"] += _missed(ctx, rec, nxt)
            break
        pkg = package.build(od, panel, i, close_at, ctx.fetch)
        (ctx.run_dir / "inputs").mkdir(parents=True, exist_ok=True)
        (ctx.run_dir / "inputs" / f"{od['signal_id']}.json").write_text(json.dumps(pkg, indent=1, ensure_ascii=False))
        msg = package.render(pkg)
        wd = ctx.run_dir / "llm" / od["signal_id"]
        r1, r2 = ctx.caller(msg, wd, "run1"), ctx.caller(msg, wd, "run2")
        fin = llm.final(r1, r2)
        raw = clock.parse_utc(fin["decided_at_raw"])
        _append(vetoes_path(ctx), {
            "signal_id": od["signal_id"], "decision_day": day, "exec_day": nxt, "status": "DECIDED",
            "decision": fin["decision"], "decided_at_raw": fin["decided_at_raw"], "decided_at": fin["decided_at"],
            "late": raw > opens, "model": llm.MODEL, "input_sha256": pkg["input_sha256"],
            "unstable": fin["unstable"], "invalid_runs": fin["invalid_runs"],
            "runs": [{k: (clock.to_ms(v) if isinstance(v, datetime) else v) for k, v in r.items() if k != "reply"}
                     | {"reply": r.get("reply")} for r in (r1, r2)],
            "rejected_after_decision": pkg["rejected_after_decision"]})
        counts["decided"] += 1
        counts["vetoed"] += fin["decision"] == "VETO"
    return counts


def run(ctx: Context, target: str) -> dict[str, Any]:
    book = ctx.book
    cal, early = clock.sessions(book["forward_start"], target)
    recorded = _read(days_path(ctx))
    if [r["day"] for r in recorded] != cal[:len(recorded)]:
        raise RuntimeError("LEDGER_GAP: recorded sessions are not the first sessions from the forward start")
    status: dict[str, Any] = {"target": target, "appended": [], "stopped": None, "filter": []}
    if recorded:                                   # same-night rerun or resume: finish the last recorded session
        last = recorded[-1]
        if any(o["signal_id"] not in decisions(ctx) for o in last["shadow"]["pending"]):
            panel = ctx.panel_for(last["day"])
            status["filter"].append({last["day"]: _filter(ctx, last, panel, len(panel.calendar) - 1, early)})
    for day in cal[len(recorded):]:
        if ctx.now() < clock.close_utc(day, early) + READY_DELAY:
            status["stopped"] = f"NOT_YET: {day}"
            break
        if recorded:
            _missed(ctx, recorded[-1], day)
        panel = ctx.panel_for(day)
        prev = recorded[-1]["snapshot"] if recorded else book["warmup"]["snapshot"]
        problems = readiness.check(panel, day, prev, readiness.required_etfs())
        if problems:
            _report(ctx, f"not-ready-{day}.json", {"day": day, "problems": problems})
            status["stopped"] = f"DATA_NOT_READY: {day}: {'; '.join(problems)[:200]}"
            break
        start = panel.calendar.index(book["forward_start"])
        end = len(panel.calendar) - 1
        vbd = vetoes_by_exec_day(decisions(ctx))
        _, rec_o = accounts.official(panel, ctx.spec, ctx.source, ctx.cfg, ctx.params, start, end, ctx.decider_factory)
        eng_s, rec_s = accounts.shadow(panel, ctx.spec, ctx.source, ctx.cfg, ctx.params, start, end,
                                       ctx.decider_factory, vbd)
        bad = [old["day"] for k, old in enumerate(recorded)
               if old["official"] != rec_o[k] or old["shadow"] != rec_s[k]]
        if bad:
            _report(ctx, f"replay-mismatch-{day}.json", {"day": day, "sessions": bad,
                                                          "calendar_end": panel.calendar[-1]})
            status["stopped"] = f"REPLAY_MISMATCH: {bad[:5]}"
            break
        new = {"day": day, "official": rec_o[-1], "shadow": rec_s[-1], "snapshot": readiness.snapshot(panel, end),
               "shadow_notes": {k: v for k, v in eng_s.notes.items() if k.startswith("VETO")}}
        _append(days_path(ctx), new)
        recorded.append(new)
        status["appended"].append(day)
        status["filter"].append({day: _filter(ctx, new, panel, end, early)})
    return status

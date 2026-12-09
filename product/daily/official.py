"""Official account runner and demotion (design harness-daily.md 2.1, 2.5).

Official account only: frozen engine `forward` mode, no veto input, no shadow, no LLM. Each record carries the real
time it was appended and the arrears counted before the append (due sessions >= that day, the day itself included).
Demotion is recomputed from the whole ledger every run, so deleting a file cannot undo it: a gap, a reordering or a
missing ledger stops publication instead.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import accounts, clock, readiness

READY_DELAY = timedelta(hours=2)
STALL_LIMIT = 3
MDD_CAP = 0.35
MDD_MULTIPLE = 1.5


def _read(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def due_sessions(start: str, now: datetime) -> list[str]:
    """XNYS sessions from `start` whose close + 2 h is not later than `now`."""
    end = now.astimezone(clock.NY).date().isoformat()
    if end < start:
        return []
    cal, early = clock.sessions(start, end)
    return [d for d in cal if clock.close_utc(d, early) + READY_DELAY <= now]


def run(binding: Mapping[str, Any], cfg: Mapping[str, Any], *, ledger_dir: Path, panel_for: Callable,
        decider_factory: Callable, now: Callable[[], datetime], warmup_snapshot: list[str]) -> dict[str, Any]:
    start_day = binding["forward_start"]
    path = ledger_dir / "days.jsonl"
    recorded = _read(path)
    due = due_sessions(start_day, now())
    if [r["day"] for r in recorded] != due[:len(recorded)]:
        return {"stopped": "LEDGER_GAP", "appended": []}
    status: dict[str, Any] = {"stopped": None, "appended": []}
    for day in due[len(recorded):]:
        panel = panel_for(day)
        prev = recorded[-1]["snapshot"] if recorded else warmup_snapshot
        problems = readiness.check(panel, day, prev, readiness.required_etfs())
        if problems:
            status["stopped"] = f"DATA_NOT_READY: {day}: {'; '.join(problems)[:200]}"
            break
        s, e = panel.calendar.index(start_day), len(panel.calendar) - 1
        _, rec = accounts.official(panel, binding["spec"], binding["source"], cfg, binding["params"], s, e,
                                   decider_factory)
        bad = [old["day"] for k, old in enumerate(recorded) if old["official"] != rec[k]]
        if bad:
            status["stopped"] = f"REPLAY_MISMATCH: {bad[:5]}"
            break
        t = now()
        arrears = len([d for d in due_sessions(start_day, t) if d >= day])
        row = {"day": day, "official": rec[-1], "snapshot": readiness.snapshot(panel, e),
               "appended_at": clock.to_ms(t), "arrears_before_append": arrears}
        ledger_dir.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        recorded.append(row)
        status["appended"].append(day)
    status["recorded"] = recorded
    return status


def verify_history(binding: Mapping[str, Any], cfg: Mapping[str, Any], recorded: list[dict], panel: Any,
                   decider_factory: Callable) -> list[str]:
    """Before publishing (also on a same-day rerun): every recorded session must replay exactly."""
    if not recorded:
        return []
    s = panel.calendar.index(binding["forward_start"])
    e = panel.calendar.index(recorded[-1]["day"])
    _, rec = accounts.official(panel, binding["spec"], binding["source"], cfg, binding["params"], s, e,
                               decider_factory)
    return [old["day"] for k, old in enumerate(recorded) if k >= len(rec) or old["official"] != rec[k]]


def max_drawdown(initial: float, equities: list[float]) -> float:
    peak, worst = initial, 0.0
    for x in [initial, *equities]:
        peak = max(peak, x)
        worst = max(worst, 1 - x / peak)
    return worst


def demotion(binding: Mapping[str, Any], recorded: list[dict], now: datetime, initial: float) -> list[str]:
    """Reasons to demote (empty = not demoted), recomputed from the whole ledger."""
    start = binding["forward_start"]
    reasons = []
    days = [r["day"] for r in recorded]
    if days != sorted(days) or len(set(days)) != len(days):
        return ["LEDGER_ORDER"]
    due_now = due_sessions(start, now)
    if days != due_now[:len(days)]:
        return ["LEDGER_GAP"]
    arrears_now = len(due_now) - len(days)
    if arrears_now >= STALL_LIMIT:
        reasons.append(f"STALL_NOW: {arrears_now} due sessions unrecorded")
    for r in recorded:                                     # recomputed from appended_at, not trusted from the row
        a = len([d for d in due_sessions(start, clock.parse_utc(r["appended_at"])) if d >= r["day"]])
        if a >= STALL_LIMIT:
            reasons.append(f"STALL_HISTORY: {r['day']} appended with {a} due sessions outstanding")
            break
    h = binding.get("holdout_max_drawdown")
    limit = min(MDD_CAP, MDD_MULTIPLE * h) if isinstance(h, (int, float)) else MDD_CAP
    mdd = max_drawdown(initial, [float(r["official"]["equity"]) for r in recorded])
    if mdd > limit:
        reasons.append(f"DRAWDOWN: {mdd:.4f} > {limit:.4f}")
    return reasons

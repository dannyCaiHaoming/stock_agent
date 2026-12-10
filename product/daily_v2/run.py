"""v2 Daily Action List orchestration (design harness-v2-daily.md 2.7).

trusted snapshot -> bindings and current status -> official book (create or compare) -> official run -> replay check ->
demotion rules (rule S always on the valid prefix; rule D only after an exact replay) -> list, publish check, reconcile
-> files; the research appendix is written separately and never enters the official JSON or its hash. Every outside
effect is injected so the end-to-end tests run on synthetic registries and panels.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import clock
from product.daily_v2 import actions, appendix, binding as bd, official

REPO = Path(__file__).resolve().parents[2]


class DemoteError(RuntimeError):
    pass


def demote_subprocess(trial_id: str, reason: str) -> int:
    """The Gatekeeper's demote, in its own process (the only one that opens the private directory)."""
    out = subprocess.run([str(REPO / ".venv" / "bin" / "python"), "-I", "scripts/harness-v2.py", "demote", trial_id,
                          "--reason", reason], cwd=REPO, capture_output=True, text=True, timeout=1800)
    if out.returncode != 0:
        raise DemoteError((out.stderr or out.stdout).strip()[-300:])
    return int(json.loads(out.stdout.strip().splitlines()[-1])["seq"])


@dataclass
class Env:
    cfg: Mapping[str, Any]
    now: Callable[[], datetime]
    snapshot: Callable[[], dict]                               # trusted v2 registry snapshot (raises bd.Untrusted)
    frozen_inputs: Callable[[], dict]
    impl_sha: Callable[[], str]
    load_strategy: Callable[[str], tuple[dict, str, str, str]]
    pool: Mapping[str, str]
    panel_for: Callable[[str, str], Any]                       # (trial_id, day) -> panel through day
    regime_for: Callable[[str, str], Mapping[str, Any]]        # (trial_id, day) -> forward rows through day
    decider_factory: Callable
    demote: Callable[[str, str], int] = demote_subprocess
    arena_dir: Path = REPO / "evals" / "harness" / "arena-v2"
    out_dir: Path = REPO / ".local" / "runs" / "harness-daily-v2"
    nominal: Mapping[str, Any] = field(default_factory=dict)
    code: Callable[[], dict] = bd.official_code


def _demote(env: Env, tid: str, reasons: list[str]) -> dict[str, Any]:
    reason = "daily list circuit breaker: " + "; ".join(reasons)
    try:
        return {"demotion_seq": env.demote(tid, reason)}
    except Exception as exc:                                   # noqa: BLE001
        if "NOT_PROMOTED" in str(exc):
            try:
                from product.harness_v2 import gate as gate2
                cur = gate2.current_status(env.snapshot()["entries"], tid, bd.GATE_VERSION)
                if cur is not None and cur["kind"] == "demotion":
                    return {"demotion_seq": cur["seq"], "note": "already demoted"}
            except Exception:                                  # noqa: BLE001
                pass
        return {"warning": f"DEMOTION_WRITE_FAILED: {str(exc)[:200]}"}


def run_day(env: Env, day: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(official document, appendix document); both are also written under env.out_dir/<day>/. Any failure outside
    one sleeve still writes an (empty) official document with the error and the appendix."""
    try:
        return _run_day(env, day)
    except Exception as exc:                                   # noqa: BLE001
        now = env.now()
        doc = {"version": "daily-v2", "decision_day": day, "exec_day": clock.next_session(day),
               "generated_at": clock.to_ms(now), "historical": now > clock.open_utc(clock.next_session(day)),
               "sleeves": [], "excluded": [],
               "registry": {"lines": None, "sha256": ""}, "promotions": None,
               "warnings": [f"RUN_FAILED: {type(exc).__name__}: {str(exc)[:200]} — no list published"]}
        return _finish(env, doc, None)


def _run_day(env: Env, day: str) -> tuple[dict[str, Any], dict[str, Any]]:
    now = env.now()
    exec_day = clock.next_session(day)
    doc: dict[str, Any] = {"version": "daily-v2", "decision_day": day, "exec_day": exec_day,
                           "generated_at": clock.to_ms(now), "historical": now > clock.open_utc(exec_day),
                           "sleeves": [], "excluded": [], "warnings": []}
    entries = None
    try:
        snap = env.snapshot()
        entries = snap["entries"]
    except bd.Untrusted as exc:
        doc |= {"registry": {"lines": None, "sha256": ""}, "promotions": None, "untrusted": str(exc)}
        doc["warnings"].append(f"REGISTRY_UNTRUSTED: {exc} — no list published (this is not 'zero promotions')")
        return _finish(env, doc, None)
    fi = env.frozen_inputs()
    impl = env.impl_sha()
    binds, excluded = bd.bindings(entries, impl_sha=impl, combined_fp=fi["combined_fingerprint"],
                                  commit_sha=fi["holdout_commit"], load_strategy=env.load_strategy)
    doc |= {"registry": {"lines": snap["lines"], "sha256": snap["sha256"]}, "promotions": len(binds),
            "excluded": excluded}
    etfs = set(env.cfg["etf_menu"]["trade"]) | set(env.cfg["etf_menu"]["hedge"]) | {"BIL"}
    initial = float(env.cfg["initial_equity"])
    code = env.code()
    recon: dict[str, list[str]] = {}
    demoted_now: set[str] = set()
    for b in binds:
        try:
            _sleeve(env, doc, b, day, exec_day, etfs, initial, code, impl, recon, demoted_now)
        except Exception as exc:                               # noqa: BLE001 - one sleeve never stops the others
            doc["sleeves"].append({"trial_id": b["trial_id"], "sleeve": b["sleeve"],
                                   "strategy": f"{b['spec'].get('strategy_id')} v{b['spec'].get('version')}",
                                   "mechanism": (b["spec"].get("mechanism_hypothesis") or {}).get("mechanism_class"),
                                   "promotion_seq": b.get("promotion_seq"), "forward_start": b.get("forward_start"),
                                   "same_signals_as": b.get("same_signals_as"),
                                   "no_list": f"ERROR: {type(exc).__name__}: {str(exc)[:200]}"})
    for s in doc["sleeves"]:                                   # a base demoted in this run is no longer a twin
        if s.get("same_signals_as") in demoted_now:
            s["same_signals_as"] = None
    if recon:
        d = env.out_dir / day
        d.mkdir(parents=True, exist_ok=True)
        (d / "reconcile.json").write_text(json.dumps(recon, indent=1, ensure_ascii=False))
    doc["sleeves"].sort(key=lambda s: (s.get("sleeve") or "", s["trial_id"]))
    return _finish(env, doc, entries)


def _sleeve(env: Env, doc: dict, b: Mapping[str, Any], day: str, exec_day: str, etfs: set[str], initial: float,
            code: Mapping[str, str], impl: str, recon: dict[str, list[str]], demoted_now: set[str]) -> None:
    tid = b["trial_id"]
    ledger = env.arena_dir / f"official-{tid}"
    sleeve = {"trial_id": tid, "sleeve": b["sleeve"], "strategy": f"{b['spec']['strategy_id']} v{b['spec']['version']}",
              "mechanism": b["spec"]["mechanism_hypothesis"]["mechanism_class"],
              "promotion_seq": b["promotion_seq"], "forward_start": b["forward_start"],
              "same_signals_as": b.get("same_signals_as")}
    panel_for = (lambda t: (lambda d: env.panel_for(t, d)))(tid)
    regime_for = (lambda t: (lambda d: env.regime_for(t, d)))(tid)
    book, warm, probs = official.ensure_book(b, env.cfg, ledger_dir=ledger, impl_sha=impl, code=code,
                                             pool=env.pool, panel_for=panel_for, regime_for=regime_for)
    replay_ok, stopped, valid = False, None, []
    if probs:
        stopped = "; ".join(probs)
        valid, _ = official.read_prefix(ledger / "days.jsonl")
    else:
        st = official.run(b, env.cfg, ledger_dir=ledger, book=book, warm_rows=warm, panel_for=panel_for,
                          regime_for=regime_for, decider_factory=env.decider_factory, now=env.now)
        valid, stopped = st["recorded"], st["stopped"]
        if valid and not (stopped or "").startswith(("REPLAY_MISMATCH", "LEDGER_")):
            try:
                bad = official.verify_history(b, env.cfg, valid, panel_for(valid[-1]["day"]), warm,
                                              env.decider_factory)
            except Exception as exc:                       # noqa: BLE001 - no panel: no rule D today
                bad, stopped = ["PANEL"], stopped or f"REPLAY_UNAVAILABLE: {type(exc).__name__}"
            replay_ok = not bad
            if bad and bad != ["PANEL"]:
                stopped = f"REPLAY_MISMATCH: {bad[:5]}"
    reasons = official.demotion_reasons(b, valid, env.now(), initial, replay_ok)
    if reasons:
        res = _demote(env, tid, reasons)
        demoted_now.add(tid)
        doc["excluded"].append({"trial_id": tid, "reasons": ["DEMOTED"] + reasons, **res})
        if res.get("warning"):
            doc["warnings"].append(f"{tid}: {res['warning']}")
        return
    rec = next((r for r in valid if r["day"] == day), None)
    if stopped or rec is None:
        doc["sleeves"].append(sleeve | {"no_list": stopped or f"NOT_RECORDED: {day}"})
        return
    nominal = float(env.nominal.get(tid, env.nominal.get("default", initial)))
    s = actions.build_sleeve(b, rec, exec_day, nominal, etfs)
    s.update({k: sleeve[k] for k in ("sleeve", "same_signals_as")})
    problems, warns = actions.check_sleeve(s, rec, b, panel_for(day).sector, etfs)
    doc["warnings"] += [f"{tid}: {w}" for w in warns]
    if problems:
        doc["sleeves"].append(sleeve | {"no_list": "PUBLISH_CHECK: " + "; ".join(problems[:5])})
        return
    prev_day = next((r["day"] for r in reversed(valid) if r["day"] < day), None)
    prev_doc = env.out_dir / str(prev_day) / "action-list.json"
    if prev_day and prev_doc.exists():
        prev = next((x for x in json.loads(prev_doc.read_text())["sleeves"] if x["trial_id"] == tid
                     and "actions" in x), None)
        if prev:
            rp = actions.reconcile(prev, rec)
            if rp:
                recon[tid] = rp
            doc["warnings"] += [f"{tid} reconcile: {x}" for x in rp]
    doc["sleeves"].append(s)


def _finish(env: Env, doc: dict[str, Any], entries: list[dict] | None) -> tuple[dict, dict]:
    doc["content_sha256"] = actions.content_sha(doc)
    d = env.out_dir / doc["decision_day"]
    d.mkdir(parents=True, exist_ok=True)
    line = None
    app: dict[str, Any] = {}
    try:
        app = appendix.build(doc["decision_day"], env.arena_dir, appendix.tiers_from(entries))
        (d / "research-appendix.json").write_text(json.dumps(app, indent=1, ensure_ascii=False))
        (d / "research-appendix.md").write_text(appendix.render_md(app))
        line = appendix.summary_line(app)
    except Exception as exc:                                   # noqa: BLE001 - never blocks the official list
        app = {"error": f"APPENDIX_FAILED: {type(exc).__name__}: {str(exc)[:200]}"}
    (d / "action-list.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    (d / "action-list.md").write_text(actions.render_md(doc, line))
    return doc, app

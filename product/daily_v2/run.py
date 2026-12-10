"""v2 Daily Action List orchestration (design harness-v2-daily.md 2.7; harness-v2-hardening.md D1-D6).

trusted snapshot -> bindings and current status -> per official book, under its lock: create or compare the book, run
it on its accepted tape, replay check -> demotion rules (rule S on every parsable record, also after any error and for
promoted trials that fail their binding; rule D only after an exact replay) -> list, publish check, reconcile ->
files. The official JSON carries only the registry lines its state was derived from (`bindings_basis`); the whole
snapshot goes to receipt.json. The research appendix is written separately and never enters the official JSON or
its hashes. Every outside effect is injected so the end-to-end tests run on synthetic registries and panels.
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
    panel_for: Callable[[str, str], Any]                       # (trial_id, day) -> fresh panel through day
    regime_for: Callable[[str, str], Mapping[str, Any]]        # (trial_id, day) -> forward rows through day
    decider_factory: Callable
    demote: Callable[[str, str], int] = demote_subprocess
    arena_dir: Path = REPO / "evals" / "harness" / "arena-v2"
    out_dir: Path = REPO / ".local" / "runs" / "harness-daily-v2"
    tape_root: Path = REPO / ".local" / "harness" / "panels" / "official-v2"
    lock_dir: Path = REPO / ".local" / "harness" / "locks"
    nominal: Mapping[str, Any] = field(default_factory=dict)
    code: Callable[[], dict] = bd.official_code
    list_code: Callable[[], dict] = bd.list_code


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


def _base_doc(env: Env, day: str) -> dict[str, Any]:
    now = env.now()
    exec_day = clock.next_session(day)
    doc: dict[str, Any] = {"version": "daily-v2", "decision_day": day, "exec_day": exec_day,
                           "generated_at": clock.to_ms(now), "historical": now > clock.open_utc(exec_day),
                           "sleeves": [], "excluded": [], "warnings": [], "promotions": None, "bindings_basis": None}
    try:
        doc["list_code"] = env.list_code()
    except Exception as exc:                                   # noqa: BLE001
        doc["list_code"] = {"error": f"{type(exc).__name__}: {str(exc)[:120]}"}
    return doc


def run_day(env: Env, day: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(official document, appendix document); both are also written under env.out_dir/<day>/. Any failure outside
    one sleeve still writes an (empty) official document with the error and the appendix."""
    try:
        return _run_day(env, day)
    except Exception as exc:                                   # noqa: BLE001
        doc = _base_doc(env, day)
        doc["warnings"].append(f"RUN_FAILED: {type(exc).__name__}: {str(exc)[:200]} — no list published")
        return _finish(env, doc, None, {"error": "run failed before or while reading the registry"})


def _run_day(env: Env, day: str) -> tuple[dict[str, Any], dict[str, Any]]:
    doc = _base_doc(env, day)
    try:
        snap = env.snapshot()
    except bd.Untrusted as exc:
        doc["untrusted"] = str(exc)
        doc["warnings"].append(f"REGISTRY_UNTRUSTED: {exc} — no list published (this is not 'zero promotions'); "
                               f"no demotion can be written while the registry is untrusted")
        return _finish(env, doc, None, {"untrusted": str(exc)})
    entries = snap["entries"]
    receipt = {"registry_lines": snap["lines"], "registry_sha256": snap["sha256"], "verify": snap.get("verify"),
               "bindings": [], "demotions": []}
    initial = float(env.cfg["initial_equity"])
    demoted_now: set[str] = set()
    from product.harness_v2 import gate as gate2
    live = gate2.promoted_now(entries, bd.GATE_VERSION)
    doc["promotions"] = len(live)                              # currently promoted, bindable or not (astra r1 #10)
    try:
        fi = env.frozen_inputs()
        impl = env.impl_sha()
        code = env.code()
        binds, excluded = bd.bindings(entries, impl_sha=impl, combined_fp=fi["combined_fingerprint"],
                                      commit_sha=fi["holdout_commit"], load_strategy=env.load_strategy)
    except Exception as exc:                                   # noqa: BLE001 - rule S still runs (hardening D3)
        doc["warnings"].append(f"RUN_FAILED: {type(exc).__name__}: {str(exc)[:200]} — no list published")
        for pr in live:
            _stall_only(env, doc, receipt, pr["trial_id"], pr.get("ts"), initial, demoted_now)
        return _finish(env, doc, entries, receipt)
    line_sha = snap.get("line_sha") or {}
    receipt["bindings"] = [{"trial_id": x["trial_id"], "promotion_seq": x.get("promotion_seq"),
                            "lines": [[s, line_sha.get(s)] for s in x.get("basis_seqs", [])]}
                           for x in list(binds) + list(excluded)]
    doc |= {"bound": len(binds), "excluded": [bd.public_excluded(x) for x in excluded],
            "bindings_basis": [bd.public_basis(b) for b in binds]}
    etfs = set(env.cfg["etf_menu"]["trade"]) | set(env.cfg["etf_menu"]["hedge"]) | {"BIL"}
    recon: dict[str, list[str]] = {}
    for b in binds:
        try:
            _sleeve(env, doc, receipt, b, day, etfs, initial, code, impl, recon, demoted_now)
        except Exception as exc:                               # noqa: BLE001 - one sleeve never stops the others
            doc["sleeves"].append(_header(b) | {"no_list": f"ERROR: {type(exc).__name__}: {str(exc)[:200]}"})
    bound = {b["trial_id"] for b in binds}
    first: dict[str, Mapping[str, Any]] = {}
    for x in excluded:                                         # promoted but unbindable: rule S on its ledger
        if x.get("currently_promoted") and x["trial_id"] not in bound and x["trial_id"] not in first:
            first[x["trial_id"]] = x
    for tid, x in first.items():
        _stall_only(env, doc, receipt, tid, x.get("promoted_at"), initial, demoted_now)
    for s in doc["sleeves"]:                                   # a base demoted in this run is no longer a twin
        if s.get("same_signals_as") in demoted_now:
            s["same_signals_as"] = None
    if recon:
        d = env.out_dir / day
        d.mkdir(parents=True, exist_ok=True)
        (d / "reconcile.json").write_text(json.dumps(recon, indent=1, ensure_ascii=False))
    doc["sleeves"].sort(key=lambda s: (s.get("sleeve") or "", s["trial_id"]))
    return _finish(env, doc, entries, receipt)


def _header(b: Mapping[str, Any]) -> dict[str, Any]:
    spec = b.get("spec") or {}
    return {"trial_id": b["trial_id"], "sleeve": b.get("sleeve"),
            "strategy": f"{spec.get('strategy_id')} v{spec.get('version')}",
            "mechanism": (spec.get("mechanism_hypothesis") or {}).get("mechanism_class"),
            "batch_no": b.get("batch_no"), "promoted_at": b.get("promoted_at"), "forward_start": b.get("forward_start"),
            "same_signals_as": b.get("same_signals_as")}


def _record_demotion(doc: dict, receipt: dict, tid: str, reasons: list[str], res: Mapping[str, Any]) -> None:
    """The official JSON says that the trial was demoted and why; the registry sequence goes to receipt.json."""
    doc["excluded"].append({"trial_id": tid, "reasons": ["DEMOTED"] + reasons,
                            "demotion_written": "demotion_seq" in res, "currently_promoted": "demotion_seq" not in res})
    receipt["demotions"].append({"trial_id": tid, **res})
    if res.get("warning"):
        doc["warnings"].append(f"{tid}: {res['warning']}")


def _stall_only(env: Env, doc: dict, receipt: dict, tid: str, promoted_at: str | None, initial: float,
                demoted_now: set[str]) -> None:
    """Rule S for a currently promoted trial without a usable binding (or when the run failed after a trusted
    snapshot): its forward start follows from the promotion time; every parsable ledger record counts."""
    from product.arena import book as arena_book
    if tid in demoted_now or not promoted_at:
        return
    try:
        start = arena_book.first_session_after(clock.parse_utc(promoted_at))
        path = env.arena_dir / f"official-{tid}" / "days.jsonl"
        now = env.now()
        reasons = official.stall_reasons(start, official.parsable_rows(path, now), now,
                                         history=official.read_prefix(path)[0])
    except Exception as exc:                                   # noqa: BLE001
        doc["warnings"].append(f"{tid}: RULE_S_UNAVAILABLE: {type(exc).__name__}: {str(exc)[:120]}")
        return
    if reasons:
        res = _demote(env, tid, reasons)
        demoted_now.add(tid)
        _record_demotion(doc, receipt, tid, reasons, res)


def _sleeve(env: Env, doc: dict, receipt: dict, b: Mapping[str, Any], day: str, etfs: set[str], initial: float,
            code: Mapping[str, str], impl: str, recon: dict[str, list[str]], demoted_now: set[str]) -> None:
    tid = b["trial_id"]
    exec_day = doc["exec_day"]
    ledger = env.arena_dir / f"official-{tid}"
    path = ledger / "days.jsonl"
    sleeve = _header(b)
    panel_for = (lambda t: (lambda d: env.panel_for(t, d)))(tid)
    regime_for = (lambda t: (lambda d: env.regime_for(t, d)))(tid)
    valid, stopped, replay_ok, tape = [], None, False, None
    try:
        with official.ledger_lock(env.lock_dir, tid):
            book, warm, probs = official.ensure_book(b, env.cfg, ledger_dir=ledger, tape_dir=env.tape_root / tid,
                                                     impl_sha=impl, code=code, pool=env.pool, panel_for=panel_for,
                                                     regime_for=regime_for)
            if probs:
                stopped = "; ".join(probs)
            else:
                st = official.run(b, env.cfg, ledger_dir=ledger, tape_dir=env.tape_root / tid, book=book,
                                  warm_rows=warm, pool=env.pool, panel_for=panel_for, regime_for=regime_for,
                                  decider_factory=env.decider_factory, now=env.now)
                valid, stopped, tape = st["recorded"], st["stopped"], st["tape"]
                doc["warnings"] += [f"{tid}: {n}" for n in st["notes"]]
                if valid and tape is not None and not (stopped or "").startswith(("REPLAY_MISMATCH", "LEDGER_",
                                                                                     "TAPE_")):
                    bad = official.verify_history(b, env.cfg, valid, tape, warm, env.decider_factory)
                    replay_ok = not bad
                    if bad:
                        stopped = f"REPLAY_MISMATCH: {bad[:5]}"
    except Exception as exc:                                   # noqa: BLE001 - only this sleeve stops; rule S runs
        stopped, replay_ok = f"ERROR: {type(exc).__name__}: {str(exc)[:200]}", False
    if not valid:
        valid, _ = official.read_prefix(path)
    now = env.now()
    reasons = official.demotion_reasons(b, valid, now, initial, replay_ok, official.parsable_rows(path, now))
    if reasons:
        res = _demote(env, tid, reasons)
        demoted_now.add(tid)
        _record_demotion(doc, receipt, tid, reasons, res)
        return
    rec = next((r for r in valid if r["day"] == day), None)
    if stopped or rec is None or tape is None:
        doc["sleeves"].append(sleeve | {"no_list": stopped or f"NOT_RECORDED: {day}"})
        return
    nominal = float(env.nominal.get(tid, env.nominal.get("default", initial)))
    s = actions.build_sleeve(b, rec, exec_day, nominal, etfs)
    s.update({k: sleeve[k] for k in ("sleeve", "same_signals_as")})
    problems, warns = actions.check_sleeve(s, rec, b, tape.sector, etfs)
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
            i = tape.calendar.index(day)
            rp = actions.reconcile(prev, rec, split_of=lambda e: _split(tape, e, i),
                                   has_open=lambda e: _has_open(tape, e, i))
            if rp:
                recon[tid] = rp
            doc["warnings"] += [f"{tid} reconcile: {x}" for x in rp]
    doc["sleeves"].append(s)


def _split(tape: Any, etf: str, i: int) -> float:
    a = tape.data.get(etf)
    r = float(a["split"][i]) if a is not None else 1.0
    return r if r == r and r > 0 else 1.0


def _has_open(tape: Any, etf: str, i: int) -> bool:
    a = tape.data.get(etf)
    return bool(a is not None and a["o"][i] == a["o"][i] and a["o"][i] > 0)


def _finish(env: Env, doc: dict[str, Any], entries: list[dict] | None,
            receipt: Mapping[str, Any]) -> tuple[dict, dict]:
    doc["actions_sha256"] = actions.actions_sha(doc)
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
    (d / "receipt.json").write_text(json.dumps({**receipt, "decision_day": doc["decision_day"],
                                                "generated_at": doc["generated_at"],
                                                "content_sha256": doc["content_sha256"]}, indent=1))
    (d / "action-list.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    (d / "action-list.md").write_text(actions.render_md(doc, line))
    return doc, app

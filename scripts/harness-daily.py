"""Daily Action List entry (designs: fucxxx-codex-spec/designs/harness-v2-daily.md; v1: harness-daily.md).

  run [--day YYYY-MM-DD]          v2: trusted v2 registry snapshot -> currently promoted v2 strategies (Sleeve A/B/C)
                                  -> official books (created on first run) -> demotion breaker -> list (MD + JSON) and,
                                  separately, the research observation appendix
  init-official --trial T         v2: create the official book now (the same derivation `run` does)
  run-v1 [--day D]                the v1 list (gate v1 stopped sealing: it has no promotion; kept for reproducibility)
  init-official-v1 --trial T      the v1 official book
Run as: .venv/bin/python -I scripts/harness-daily.py <command>
Output (v2): .local/runs/harness-daily-v2/<decision day>/{action-list,research-appendix}.{md,json};
(v1): .local/runs/harness-daily/<decision day>/. Broker access stays read only: nothing is sent.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from product.arena import clock, readiness  # noqa: E402
from product.daily import actions, binding as bd, official  # noqa: E402
from product.harness import gatekeeper as gk, harness_eval as he  # noqa: E402

ARENA = REPO / "evals" / "harness" / "arena"
OUT = REPO / ".local" / "runs" / "harness-daily"
CONFIG = REPO / ".local" / "daily-config.json"            # nominal account size; never committed


def load_strategy(strategy_dir: str):
    d = gk.strategy_dir(strategy_dir)
    spec, source = gk.validate_strategy(d)
    rel = d.relative_to(REPO).as_posix()
    return spec, source, gk.sha_file(f"{rel}/spec.json"), gk.sha_file(f"{rel}/plugin.py")


def arena_tools():
    import importlib.util
    spec = importlib.util.spec_from_file_location("harness_arena", REPO / "scripts" / "harness-arena.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def research_summary() -> dict:
    out = {}
    tools = arena_tools()
    for d in sorted(ARENA.glob("research-*")):
        out[d.name] = tools.summary(d) | {"note": "internal research book: not advice, never part of the list"}
    return out


def cmd_run(a, cfg) -> tuple[dict, int]:
    now = datetime.now(UTC)
    tools = arena_tools()
    day = a.day or tools.last_finished_session(now)
    exec_day = clock.next_session(day)
    doc = {"decision_day": day, "exec_day": exec_day, "generated_at": clock.to_ms(now),
           "historical": now > clock.open_utc(exec_day), "sleeves": [], "excluded": [], "warnings": []}
    try:
        snap = bd.trusted_snapshot()
    except bd.Untrusted as exc:
        doc |= {"registry": {"lines": None, "sha256": ""}, "promotions": None, "untrusted": str(exc)}
        doc["warnings"].append(f"REGISTRY_UNTRUSTED: {exc} — no list published (this is not 'zero promotions')")
        return finish(doc), 1
    binds, excluded = bd.bindings(snap["entries"], cfg["gate_version"], load_strategy)
    doc |= {"registry": {"lines": snap["lines"], "sha256": snap["sha256"]}, "promotions": len(binds),
            "excluded": excluded}
    nominal_cfg = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    for b in binds:
        ledger = ARENA / f"official-{b['trial_id']}"
        book = json.loads((ledger / "book.json").read_text()) if (ledger / "book.json").exists() else None
        probs = bd.book_problems(b, book, gk.impl_sha())
        sleeve = {"trial_id": b["trial_id"], "strategy": f"{b['spec']['strategy_id']} v{b['spec']['version']}",
                  "mechanism": b["spec"]["mechanism_hypothesis"]["mechanism_class"]}
        if probs:
            doc["sleeves"].append(sleeve | {"no_list": "; ".join(probs)})
            continue
        cache = REPO / ".local" / "runs" / f"harness-arena-official-{b['trial_id']}" / "panels"
        panel_for = (lambda c: (lambda d: tools.forward_panel(d, cfg, c)))(cache)
        st = official.run(b, cfg, ledger_dir=ledger, panel_for=panel_for, decider_factory=gk._decider(True),
                          now=lambda: datetime.now(UTC), warmup_snapshot=book["warmup_snapshot"])
        recorded = st.get("recorded") or official._read(ledger / "days.jsonl")
        demoted = official.demotion(b, recorded, datetime.now(UTC), float(cfg["initial_equity"]))
        if demoted:
            doc["excluded"].append({"trial_id": b["trial_id"], "reasons": ["DEMOTED"] + demoted})
            continue
        rec = next((r for r in recorded if r["day"] == day), None)
        if st["stopped"] or rec is None:
            doc["sleeves"].append(sleeve | {"no_list": st["stopped"] or f"NOT_RECORDED: {day}"})
            continue
        bad = official.verify_history(b, cfg, [r for r in recorded if r["day"] <= day], panel_for(day),
                                      gk._decider(True))
        if bad:
            doc["sleeves"].append(sleeve | {"no_list": f"REPLAY_MISMATCH: {bad[:5]}"})
            continue
        nominal = float(nominal_cfg.get(b["trial_id"], nominal_cfg.get("default", cfg["initial_equity"])))
        s = actions.build_sleeve(b, rec, exec_day, nominal)
        problems, warns = actions.check_sleeve(s, rec, b["spec"], panel_for(day).sector)
        doc["warnings"] += [f"{b['trial_id']}: {w}" for w in warns]
        if problems:
            doc["sleeves"].append(sleeve | {"no_list": "PUBLISH_CHECK: " + "; ".join(problems[:5])})
            continue
        prev_day = next((r["day"] for r in reversed(recorded) if r["day"] < day), None)
        prev_doc = OUT / str(prev_day) / "action-list.json"
        if prev_day and prev_doc.exists():
            prev = next((x for x in json.loads(prev_doc.read_text())["sleeves"] if x["trial_id"] == b["trial_id"]
                         and "actions" in x), None)
            if prev:
                rp = actions.reconcile(prev, rec)
                (OUT / day).mkdir(parents=True, exist_ok=True)
                (OUT / day / "reconcile.json").write_text(json.dumps({"trial_id": b["trial_id"], "problems": rp},
                                                                    indent=1))
                doc["warnings"] += [f"{b['trial_id']} reconcile: {x}" for x in rp]
        doc["sleeves"].append(s)
    doc["research_summary"] = research_summary()
    return finish(doc), 0


def finish(doc: dict) -> dict:
    doc["content_sha256"] = actions.content_sha(doc)
    d = OUT / doc["decision_day"]
    d.mkdir(parents=True, exist_ok=True)
    (d / "action-list.json").write_text(json.dumps(doc, indent=1, ensure_ascii=False))
    (d / "action-list.md").write_text(actions.render_md(doc))
    return {"decision_day": doc["decision_day"], "exec_day": doc["exec_day"], "historical": doc["historical"],
            "registry_lines": doc["registry"]["lines"], "promotions": doc.get("promotions"),
            "sleeves": len(doc["sleeves"]), "actions": sum(len(s.get("actions", [])) for s in doc["sleeves"]),
            "excluded": doc["excluded"], "warnings": doc["warnings"], "content_sha256": doc["content_sha256"],
            "files": [str((d / f).relative_to(REPO)) for f in ("action-list.md", "action-list.json")]}


def cmd_init_official(a, cfg) -> dict:
    gk.require_impl_consistent()
    snap = bd.trusted_snapshot()
    binds, _ = bd.bindings(snap["entries"], cfg["gate_version"], load_strategy)
    b = next((x for x in binds if x["trial_id"] == a.trial), None)
    if b is None:
        raise SystemExit(f"NOT_PROMOTED: {a.trial} has no valid promotion in the trusted registry snapshot")
    ledger = ARENA / f"official-{a.trial}"
    if (ledger / "book.json").exists():
        raise SystemExit("BOOK_EXISTS")
    tools = arena_tools()
    warm = tools.last_finished_session(datetime.now(UTC))
    panel = tools.forward_panel(warm, cfg, REPO / ".local" / "runs" / f"harness-arena-official-{a.trial}" / "panels")
    book = {"kind": "official", "trial_id": a.trial, "promotion_seq": b["promotion_seq"],
            "forward_start": b["forward_start"], "params": b["params"], "params_table_sha256": b["params_table_sha256"],
            "code": bd.official_code(), "impl_sha256": gk.impl_sha(), "frozen_at": clock.to_ms(datetime.now(UTC)),
            "warmup_day": warm, "warmup_snapshot": readiness.snapshot(panel, len(panel.calendar) - 1)}
    ledger.mkdir(parents=True, exist_ok=True)
    (ledger / "book.json").write_text(json.dumps(book, indent=1, sort_keys=True) + "\n")
    return {k: book[k] for k in ("trial_id", "promotion_seq", "forward_start", "params")}


def v2_env(now=None):
    from product.arena_v2 import regime
    from product.daily_v2 import binding as bd2, official as off2, run as run2
    from product.harness import gatekeeper as g1
    from product.harness_v2 import gatekeeper as g2
    from product.harness_v2.runner import decider_factory
    cfg = g2.load_config()

    def load(strategy_dir: str):
        return g2.read_strategy(g2.strategy_dir(strategy_dir))

    def cache(tid: str) -> Path:
        return REPO / ".local" / "runs" / f"harness-daily-v2-official-{tid}"
    nominal = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    return run2.Env(cfg=cfg, now=now or (lambda: datetime.now(UTC)), snapshot=bd2.trusted_snapshot,
                    frozen_inputs=bd2.frozen_inputs, impl_sha=g2.impl_sha, load_strategy=load, pool=g1.dev_pool(),
                    panel_for=lambda tid, d: off2.forward_panel(d, cfg, cache(tid) / "panels"),
                    regime_for=lambda tid, d: regime.rows_through(d, cache(tid) / "regime"),
                    decider_factory=decider_factory(True), nominal=nominal)


def cmd_run_v2(a) -> tuple[dict, int]:
    from product.daily_v2 import run as run2
    env = v2_env()
    day = a.day or arena_tools().last_finished_session(env.now())
    doc, app = run2.run_day(env, day)
    out = REPO / ".local" / "runs" / "harness-daily-v2" / day
    return {"decision_day": doc["decision_day"], "exec_day": doc["exec_day"], "historical": doc["historical"],
            "registry_lines": (doc.get("registry") or {}).get("lines"), "promotions": doc.get("promotions"),
            "sleeves": len(doc["sleeves"]), "actions": sum(len(s.get("actions", [])) for s in doc["sleeves"]),
            "excluded": doc["excluded"], "warnings": doc["warnings"], "content_sha256": doc["content_sha256"],
            "appendix_sha256": app.get("appendix_sha256"), "appendix_error": app.get("error"),
            "files": [str((out / f).relative_to(REPO)) for f in ("action-list.md", "action-list.json",
                                                                 "research-appendix.md", "research-appendix.json")]}, \
        (1 if doc.get("untrusted") or any(w.startswith("RUN_FAILED") for w in doc["warnings"]) else 0)


def cmd_init_official_v2(a) -> dict:
    from product.daily_v2 import binding as bd2, official as off2
    env = v2_env()
    snap = env.snapshot()
    fi = env.frozen_inputs()
    binds, excluded = bd2.bindings(snap["entries"], impl_sha=env.impl_sha(), combined_fp=fi["combined_fingerprint"],
                                   commit_sha=fi["holdout_commit"], load_strategy=env.load_strategy)
    b = next((x for x in binds if x["trial_id"] == a.trial), None)
    if b is None:
        raise SystemExit(f"NOT_PROMOTED: {a.trial} has no valid current v2 promotion ({excluded})")
    book, _, probs = off2.ensure_book(b, env.cfg, ledger_dir=env.arena_dir / f"official-{a.trial}",
                                      impl_sha=env.impl_sha(), code=env.code(), pool=env.pool,
                                      panel_for=lambda d: env.panel_for(a.trial, d),
                                      regime_for=lambda d: env.regime_for(a.trial, d))
    if probs:
        raise SystemExit("; ".join(probs))
    return {k: book[k] for k in ("trial_id", "promotion_seq", "forward_start", "params")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="harness-daily")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("run", "run-v1"):
        p = sub.add_parser(name)
        p.add_argument("--day")
    for name in ("init-official", "init-official-v1"):
        p = sub.add_parser(name)
        p.add_argument("--trial", required=True)
    a = ap.parse_args(argv)
    gk._sec_env()                                   # point-in-time SEC data in the forward panel needs the user agent
    if a.cmd == "run":
        out, code = cmd_run_v2(a)
    elif a.cmd == "init-official":
        out, code = cmd_init_official_v2(a), 0
    else:
        cfg = he.load_config()
        if a.cmd == "run-v1":
            out, code = cmd_run(a, cfg)
        else:
            out, code = cmd_init_official(a, cfg), 0
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return code


if __name__ == "__main__":
    sys.exit(main())

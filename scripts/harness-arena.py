"""Forward arena CLI (design: fucxxx-codex-spec/designs/harness-llm.md).

  init --trial T0020          write the research book's freeze record (once)
  daily [--target YYYY-MM-DD] one idempotent cycle up to the target session (default: latest finished session)
  report                      official vs shadow summary of the research book
  rehearse --start D --end D  infrastructure rehearsal on history with a simulated clock (no gain claims)
Run as: .venv/bin/python -I scripts/harness-arena.py <command>
Ledger: evals/harness/arena/<book>/ ; run artifacts: .local/runs/harness-arena-<book>/ (rehearsal: its own run dir)
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from product.arena import accounts, book as bk, clock, daily, llm, package, readiness  # noqa: E402
from product.harness import gatekeeper as gk, harness_eval as he  # noqa: E402
from product.harness.data import build_panel  # noqa: E402
from product.harness.registry import Registry  # noqa: E402

BOOK_ID = "research-T0020"
LEDGER = REPO / "evals" / "harness" / "arena" / BOOK_ID
RUN_DIR = REPO / ".local" / "runs" / f"harness-arena-{BOOK_ID}"


def strategy(trial: str):
    reg = Registry()
    hyp = [e for e in reg.entries() if e["kind"] == "hypothesis" and e["trial_id"] == trial][-1]
    d = gk.strategy_dir(hyp["strategy_dir"])
    spec, source = gk.validate_strategy(d)
    rel = d.relative_to(REPO).as_posix()
    return reg, hyp, spec, source, rel


def forward_panel(day: str, cfg, cache_dir: Path):
    import hashlib
    pool = gk.dev_pool()
    key = hashlib.sha256(json.dumps([sorted(pool.items()), cfg["data_start"], day, cfg["sec_start"]]).encode()
                         ).hexdigest()[:16]
    path = cache_dir / f"forward-{day}-{key}.npz"
    from product.harness.data import Panel
    if path.exists():
        return Panel.from_bytes(path.read_bytes())
    gk._sec_env()
    panel = build_panel(pool, gk.bench_etfs(cfg), start=cfg["data_start"], end=day, sec_start=cfg["sec_start"],
                        role="forward")
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(panel.to_bytes())
    tmp.replace(path)
    return panel


def last_finished_session(now: datetime) -> str:
    d0 = now.astimezone(clock.NY).date()
    cal, early = clock.sessions((d0 - timedelta(days=12)).isoformat(), d0.isoformat())
    done = [d for d in cal if clock.close_utc(d, early) + daily.READY_DELAY <= now]
    return done[-1]


def cmd_init(a, cfg) -> dict:
    gk.require_impl_consistent()
    reg, hyp, spec, source, rel = strategy(a.trial)
    now = datetime.now(UTC)
    warm_day = last_finished_session(now)
    panel = forward_panel(warm_day, cfg, RUN_DIR / "panels")
    snap = readiness.snapshot(panel, len(panel.calendar) - 1)
    rec = bk.build_record(a.trial, registry_entries=reg.entries(), spec=spec, spec_sha=gk.sha_file(f"{rel}/spec.json"),
                          plugin_sha=gk.sha_file(f"{rel}/plugin.py"), strategy_dir=rel, runs_dir=REPO / ".local" / "runs",
                          pool=gk.dev_pool(), impl_sha=gk.impl_sha(), model_config_sha=llm.model_config_sha(),
                          frozen_at=now, warmup_snapshot=snap, warmup_day=warm_day)
    bk.write_book(LEDGER, rec)
    return {k: rec[k] for k in ("book", "trial_id", "forward_start", "frozen_at")} | {"forward": rec["forward"]}


def context(cfg, *, now, caller, fetch, panel_for, ledger, run_dir, book) -> daily.Context:
    _, _, spec, source, _ = strategy(book["trial_id"])
    return daily.Context(book=book, spec=spec, source=source, cfg=cfg, panel_for=panel_for,
                         decider_factory=gk._decider(True), caller=caller, fetch=fetch, now=now,
                         ledger_dir=ledger, run_dir=run_dir)


def cmd_daily(a, cfg) -> dict:
    gk.require_impl_consistent()
    book = json.loads((LEDGER / "book.json").read_text())
    _, _, spec, source, rel = strategy(book["trial_id"])
    bk.verify_book(book, impl_sha=gk.impl_sha(), model_config_sha=llm.model_config_sha(),
                   spec_sha=gk.sha_file(f"{rel}/spec.json"), plugin_sha=gk.sha_file(f"{rel}/plugin.py"),
                   pool=gk.dev_pool())
    now = lambda: datetime.now(UTC)                                    # noqa: E731 - the real clock only
    target = a.target or last_finished_session(now())
    ctx = context(cfg, now=now, caller=llm.call_cli, fetch=package.LiveFetch(),
                  panel_for=lambda d: forward_panel(d, cfg, RUN_DIR / "panels"), ledger=LEDGER, run_dir=RUN_DIR,
                  book=book)
    return daily.run(ctx, target)


def summary(ledger: Path) -> dict:
    days = daily._read(ledger / "days.jsonl")
    dec = daily._read(ledger / "vetoes.jsonl")
    if not days:
        return {"sessions": 0, "note": "waiting for the first forward session"}
    o, s = days[-1]["official"]["equity"], days[-1]["shadow"]["equity"]
    return {"sessions": len(days), "first": days[0]["day"], "last": days[-1]["day"], "official_equity": o,
            "shadow_equity": s, "shadow_minus_official": round(s - o, 2),
            "decided": sum(r["status"] == "DECIDED" for r in dec), "vetoes": sum(r.get("decision") == "VETO" for r in dec),
            "missed": sum(r["status"] == "MISSED" for r in dec), "unstable": sum(bool(r.get("unstable")) for r in dec),
            "late": sum(bool(r.get("late")) for r in dec), "invalid_runs": sum(r.get("invalid_runs", 0) for r in dec),
            "shadow_notes": days[-1].get("shadow_notes")}


def cmd_rehearse(a, cfg) -> dict:
    """History as if forward, with a simulated clock: infrastructure only, the model may remember this period."""
    gk.require_impl_consistent()
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    root = REPO / ".local" / "runs" / f"harness-arena-rehearsal-{stamp}"
    reg, hyp, spec, source, rel = strategy(a.trial)
    full = gk.dev_panel(cfg)
    cal, early = clock.sessions(a.start, a.end)
    first = full.calendar.index(cal[0])
    book = {"book": "rehearsal", "trial_id": a.trial, "forward_start": cal[0],
            "forward": bk.forward_params(a.trial, reg.entries(), spec, REPO / ".local" / "runs"),
            "warmup": {"snapshot": readiness.snapshot(full, first - 1)}}
    sim = {"now": None}
    real_calls = []

    def caller(msg, wd, tag):
        r = llm.call_cli(msg, wd, tag)
        real_calls.append(clock.to_ms(r["returned_at"]))
        r["real_returned_at"] = r["returned_at"]
        r["returned_at"] = sim["now"] + timedelta(seconds=1)          # simulated: decided before the next open
        return r
    ctx = daily.Context(book=book, spec=spec, source=source, cfg=cfg,
                        panel_for=lambda d: full.truncated(full.calendar.index(d)),
                        decider_factory=gk._decider(True), caller=caller if not a.no_model else _keep_caller(sim),
                        fetch=package.LiveFetch(), now=lambda: sim["now"], ledger_dir=root / "ledger", run_dir=root)
    log = []
    for d in cal:
        sim["now"] = clock.close_utc(d, early) + timedelta(hours=3)
        st = daily.run(ctx, d)
        log.append({"day": d, "appended": st["appended"], "stopped": st["stopped"], "filter": st["filter"]})
        if st["stopped"]:
            break
    out = {"run_dir": str(root.relative_to(REPO)), "sessions": len(cal), "log_tail": log[-3:],
           "summary": summary(root / "ledger"), "real_model_calls": len(real_calls)}
    (root / "rehearsal.json").write_text(json.dumps({"log": log, **out}, indent=1, default=str))
    return out


def _keep_caller(sim):
    def caller(msg, wd, tag):
        return {"valid": True, "decision": "KEEP", "reply": None, "returned_at": sim["now"] + timedelta(seconds=1),
                "init_clean": True, "error": None}
    return caller


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="harness-arena")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("--trial", default="T0020")
    p = sub.add_parser("daily")
    p.add_argument("--target")
    sub.add_parser("report")
    p = sub.add_parser("rehearse")
    p.add_argument("--trial", default="T0020")
    p.add_argument("--start", default="2026-09-01")
    p.add_argument("--end", default="2026-11-30")
    p.add_argument("--no-model", action="store_true", help="KEEP stand-in instead of model calls")
    a = ap.parse_args(argv)
    cfg = he.load_config()
    gk._sec_env()                                   # point-in-time SEC data in input packages needs the user agent
    if a.cmd == "init":
        out = cmd_init(a, cfg)
    elif a.cmd == "daily":
        out = cmd_daily(a, cfg)
    elif a.cmd == "report":
        out = summary(LEDGER)
    else:
        out = cmd_rehearse(a, cfg)
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

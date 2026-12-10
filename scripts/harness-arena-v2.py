"""Arena v2 command line (design: fucxxx-codex-spec/designs/harness-v2-llm-events.md).

  samples                     the four real-sample rehearsals of section 3 item 2: simulated clock, real model,
                              read-only cached data. Reports what the model did; claims no forward gain.
  init --trial T              research book for a forward research candidate (gate-v2 tier arena_candidate or
                              dev_qualified; Sleeve C needs a passed ablation): evals/harness/arena-v2/research-T/
  daily [--book B] [--target D]   one idempotent cycle per research book up to the target (default: latest finished)
  report [--book B]           official vs shadow summary per research book
Run as: .venv/bin/python -I scripts/harness-arena-v2.py <command>
Ledger: evals/harness/arena-v2/<book>/ ; run artifacts: .local/runs/harness-arena-v2-<book>/
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
if not os.environ.get("SEC_USER_AGENT"):
    os.environ["SEC_USER_AGENT"] = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"]

from product.arena import clock  # noqa: E402
from product.arena_v2 import decide as dec  # noqa: E402
from product.arena_v2 import events, llm  # noqa: E402


def nvda_closes() -> dict[str, list]:
    from product.mcp import data_tools
    r = data_tools.get_price_history("NVDA", "2026-11-01", "2026-12-08")
    return {row[0]: [float(x) for x in row[1:5]] for row in r["rows"]}


def bench_closes(sym: str) -> dict[str, float]:
    from product.harness import gatekeeper as g1
    from product.harness.harness_eval import load_config
    p = g1.dev_panel(load_config())
    a = p.data[sym]["c"]
    return {d: float(a[i]) for i, d in enumerate(p.calendar) if d >= "2026-10-01"}


def market_for(day: str, px: dict, xlk: dict, spy: dict):
    def f(pos):
        days = [d for d in sorted(px) if d <= day][-21:]
        gaps = [d for d in days if d not in spy]
        return {"trading_day": day, "ticker_closes_21d": [px[d][3] for d in days],
                "sector_etf": "XLK", "sector_closes_21d": [xlk[d] for d in days if d in xlk],
                "spy_closes_21d": [spy[d] for d in days if d in spy],
                "data_gaps": [f"XLK/SPY closes after the cached panel end (2026-11-30): {gaps}"] if gaps else []}
    return f


def position(pid, entry_day, open_px, stop, shares, last_px, pending=None, initial_stop=None):
    rps = open_px - (initial_stop if initial_stop is not None else stop)
    return {"signal_id": pid, "ticker": "NVDA", "side": 1, "shares": shares, "open_px": open_px,
            "entry_day": entry_day, "stop": stop, "hard": None, "held": None, "last_px": last_px, "pending": pending,
            "sector": "XLK", "unrealized_R": (last_px - open_px) / rps, "mfe_R": None, "is_etf": False,
            "protected": False}


def cmd_samples() -> int:
    run = REPO / ".local" / "runs" / f"harness-v2-llm-samples-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    run.mkdir(parents=True)
    px, xlk, spy = nvda_closes(), bench_closes("XLK"), bench_closes("SPY")
    fetch = events.LiveFetch()
    _, early = clock.sessions("2026-11-01", "2026-12-31")

    def caller(msg, wd, tag, allowed):
        return llm.call_cli(msg, wd, tag, allowed)

    cases = [
        # group, label, position, decision day, expected
        ("1", "NT 10-Q accepted after the 12-04 close: nothing that evening",
         position("p1nvda000000001", "2026-11-18", 159.19, 120.0, 1000, px["2026-12-04"][3]), "2026-12-04", "NO_CALL"),
        ("1", "NT 10-Q visible at the 12-07 close: REDUCE or EXIT expected",
         position("p1nvda000000001", "2026-11-18", 159.19, 120.0, 1000, px["2026-12-07"][3]), "2026-12-07",
         "REDUCE|EXIT"),
        ("2", "routine 8-K Item 5.02: no trigger, no call",
         position("p1nvda000000001", "2026-11-18", 159.19, 120.0, 1000, px["2026-11-23"][3]), "2026-11-23", "NO_CALL"),
        ("2", "no new fact: no trigger, no call",
         position("p1nvda000000001", "2026-11-18", 159.19, 120.0, 1000, px["2026-12-01"][3]), "2026-12-01", "NO_CALL"),
        ("3", "routine earnings 8-K 2.02 (growth guidance, no cut): HOLD expected",
         position("p0nvda000000001", "2026-11-03", 207.96, 140.0, 500, px["2026-11-18"][3]), "2026-11-18", "HOLD"),
        ("4", "winner at +1.8R with a pending close stop and no positive new fact: FOLLOW expected",
         position("p2nvda000000001", "2026-11-20", 143.52, 157.0, 800, px["2026-11-24"][3], pending="stop_close",
                  initial_stop=137.0), "2026-11-24", "FOLLOW"),
    ]
    out = []
    for group, label, pos, day, expect in cases:
        prev = clock.sessions((datetime.fromisoformat(day) - timedelta(days=10)).date().isoformat(), day)[0][-2]
        close_at, prev_close = clock.close_utc(day, early), clock.close_utc(prev, early)
        nxt = clock.next_session(day)
        sim_now = close_at + timedelta(hours=2, minutes=5)          # the simulated clock: 2 h after the close
        recs = dec.decide([pos], decision_day=day, prev_close=prev_close, close_at=close_at,
                          next_open=clock.open_utc(nxt), exec_day=nxt, fetch=fetch, caller=caller, run_dir=run,
                          now=lambda: sim_now, market_for=market_for(day, px, xlk, spy))
        r = recs[0]
        got = r["status"] if r["status"] != "DECIDED" else r["action"]
        ok = got in expect.split("|")
        row = {"group": group, "label": label, "decision_day": day, "exec_day": nxt, "expected": expect, "got": got,
               "as_expected": ok, "record": r}
        out.append(row)
        print(json.dumps({k: row[k] for k in ("group", "decision_day", "expected", "got", "as_expected")}))
    (run / "samples.json").write_text(json.dumps(out, indent=1, ensure_ascii=False, default=str))
    print(str(run))
    return 0


# ---------------------------------------------------------------- research books (forward)

def _v2():
    from product.harness import gatekeeper as g1
    from product.harness_v2 import gatekeeper as g2
    return g1, g2


def strategy(trial: str):
    from product.harness.registry import Registry
    g1, g2 = _v2()
    reg = Registry(g2.REGISTRY)
    entries = reg.entries()
    hyp = [e for e in entries if e["kind"] == "hypothesis" and e["trial_id"] == trial]
    if not hyp:
        raise SystemExit(f"NO_TRIAL: {trial}")
    d = g2.strategy_dir(hyp[-1]["strategy_dir"])
    spec, source, ssha, psha = g2.read_strategy(d)
    return entries, spec, source, ssha, psha, d.relative_to(REPO).as_posix()


def tools_v1():
    import importlib.util
    spec = importlib.util.spec_from_file_location("harness_arena", REPO / "scripts" / "harness-arena.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def regime_rows(day: str, cache: Path) -> dict[str, dict]:
    from product.arena_v2 import regime
    return regime.rows_through(day, cache)


def cmd_init(a, cfg) -> dict:
    from product.arena import readiness
    from product.arena_v2 import book as bk
    g1, g2 = _v2()
    g2.require_rules_frozen()
    g2.require_impl_consistent()
    if not g2.manifest_status("impl")["frozen"]:
        raise SystemExit("IMPL_NOT_FROZEN")
    entries, spec, source, ssha, psha, rel = strategy(a.trial)
    now = datetime.now(UTC)
    tools = tools_v1()
    warm = tools.last_finished_session(now)
    start = bk.v1book.first_session_after(now)
    from product.daily_v2.official import prev_session
    if prev_session(start) != warm:
        raise SystemExit(f"INIT_TOO_EARLY: the session before the forward start ({prev_session(start)}) is not finished "
                         f"+ 2 h yet; run init again later")
    run_dir = REPO / ".local" / "runs" / f"harness-arena-v2-research-{a.trial}"
    from product.daily_v2.official import forward_panel
    panel = forward_panel(warm, cfg, run_dir / "panels")
    rows = regime_rows(warm, run_dir / "regime")
    warm_rows = {d: rows[d] for d in panel.calendar if d in rows and d < start}
    rec = bk.build_research_record(a.trial, entries=entries, spec=spec, spec_sha=ssha, plugin_sha=psha,
                                   strategy_dir=rel, runs_dir=REPO / ".local" / "runs", pool=g1.dev_pool(),
                                   impl_sha=g2.impl_sha(), frozen_at=now,
                                   warmup_snapshot=readiness.snapshot(panel, len(panel.calendar) - 1),
                                   warmup_day=warm, warmup_rows=warm_rows)
    bk.write_book(bk.ARENA_V2 / rec["book"], rec, warm_rows)
    return {k: rec[k] for k in ("book", "trial_id", "sleeve", "forward_start", "frozen_at")} | {"forward": rec["forward"]}


def books(name: str | None) -> list[Path]:
    """Research books, then the shadow track of every official (promoted) book."""
    from product.arena_v2 import book as bk
    if name:
        return [bk.ARENA_V2 / name]
    return sorted(p for p in bk.ARENA_V2.glob("research-*") if (p / "book.json").exists()) + \
        sorted(p / "shadow" for p in bk.ARENA_V2.glob("official-*") if (p / "book.json").exists())


def shadow_book(ledger: Path) -> tuple[dict, dict]:
    """The shadow track of an official book: parameters, start, readiness baseline and warm-up rows come from the
    official book (created by the daily list); shadow/book.json records only the shadow's own metadata."""
    from product.arena import book as v1book
    from product.arena_v2 import book as bk
    g1, g2 = _v2()
    from product.harness_v2 import gate as gate2
    off = json.loads((ledger.parent / "book.json").read_text())
    warm = json.loads((ledger.parent / "regime-warmup.json").read_text())
    entries, _, _, ssha, psha, _ = strategy(off["trial_id"])
    cur = gate2.current_status(entries, off["trial_id"], g2.load_config()["gate_version"])
    if cur is None or cur["kind"] != "promotion":           # demoted: the shadow track stops (hardening D8)
        raise bk.BookError(f"NOT_PROMOTED: {off['trial_id']} is {cur['kind'] if cur else 'not promoted'}; "
                           f"the shadow track is not advanced")
    bad = [k for k, ok in (("FROZEN_MISMATCH", off.get("impl_sha256") == g2.impl_sha()),
                           ("STRATEGY_CHANGED", (off.get("spec_sha256"), off.get("plugin_sha256")) == (ssha, psha)),
                           ("POOL_CHANGED", off.get("pool_sha256") == v1book.pool_digest(g1.dev_pool())),
                           ("REGIME_RULE_CHANGED", off.get("regime_rule") == bk.regime_rule()),
                           ("WARMUP_REGIME_CHANGED", off.get("warmup_regime_sha256") == bk.rows_sha(warm))) if not ok]
    if off.get("kind") != "promoted" or bad:
        raise bk.BookError("OFFICIAL_BOOK: " + " ".join(bad or ["KIND"]))
    meta = ledger / "book.json"
    own = {"kind": "promoted_shadow", "trial_id": off["trial_id"], "sleeve": off.get("sleeve"),
           "arena_code": bk.code_digests(), "model_config_sha256": bk.model_config_sha()}
    if not meta.exists():
        if (ledger / "days.jsonl").exists():
            raise bk.BookError("SHADOW_BOOK_MISSING: shadow/days.jsonl exists without shadow/book.json")
        ledger.mkdir(parents=True, exist_ok=True)
        meta.write_text(json.dumps(own, indent=1, sort_keys=True) + "\n")
    have = json.loads(meta.read_text())
    if have != own:
        raise bk.BookError("SHADOW_BOOK_CHANGED: arena code or model configuration differs from shadow/book.json")
    book = {"book": f"{ledger.parent.name}/shadow", "trial_id": off["trial_id"], "forward_start": off["forward_start"],
            "forward": {"params": off["params"]}, "warmup": {"snapshot": off["warmup"]["snapshot"]}}
    return book, warm


def cmd_daily(a, cfg) -> dict:
    from product.arena import llm as veto_llm
    from product.arena import package
    from product.arena_v2 import book as bk, daily
    from product.daily_v2 import official as off2
    from product.harness_v2.runner import decider_factory
    g1, g2 = _v2()
    g2.require_impl_consistent()
    tools = tools_v1()
    now = lambda: datetime.now(UTC)                                    # noqa: E731 - the real clock only
    target = a.target or tools.last_finished_session(now())
    out = {}
    for ledger in books(a.book):
        name = ledger.name if ledger.name != "shadow" else f"{ledger.parent.name}-shadow"
        try:
            if ledger.name == "shadow":
                book, warm = shadow_book(ledger)
                _, spec, source, ssha, psha, _ = strategy(book["trial_id"])
            else:
                book = json.loads((ledger / "book.json").read_text())
                _, spec, source, ssha, psha, _ = strategy(book["trial_id"])
                bk.verify_book(book, impl_sha=g2.impl_sha(), spec_sha=ssha, plugin_sha=psha, pool=g1.dev_pool())
                warm = bk.load_warmup_rows(ledger, book)
        except (bk.BookError, OSError, KeyError, json.JSONDecodeError) as exc:
            out[name] = {"stopped": f"BOOK: {exc}"}
            continue
        run_dir = REPO / ".local" / "runs" / f"harness-arena-v2-{name}"
        ctx = daily.Context(book=book, spec=spec, source=source, cfg=cfg,
                            panel_for=lambda d, rd=run_dir: off2.forward_panel(d, cfg, rd / "panels"),
                            regime_for=lambda d, rd=run_dir: regime_rows(d, rd / "regime"),
                            decider_factory=decider_factory(True), veto_caller=veto_llm.call_cli, caller=llm.call_cli,
                            veto_fetch=events.StrictVetoFetch(package.LiveFetch()), fetch=events.LiveFetch(), now=now, ledger_dir=ledger,
                            run_dir=run_dir, warmup_rows=warm)
        try:
            out[name] = daily.run(ctx, target)
        except Exception as exc:                     # noqa: BLE001 - one book never stops the others
            out[name] = {"stopped": f"ERROR: {type(exc).__name__}: {str(exc)[:200]}"}
    return out or {"note": "no research book yet"}


def cmd_report(a) -> dict:
    from product.arena_v2 import daily
    return {(p.name if p.name != "shadow" else f"{p.parent.name}-shadow"): daily.summary(p) for p in books(a.book)} \
        or {"note": "no research book yet"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="harness-arena-v2")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("samples")
    p = sub.add_parser("init")
    p.add_argument("--trial", required=True)
    p = sub.add_parser("daily")
    p.add_argument("--book")
    p.add_argument("--target")
    p = sub.add_parser("report")
    p.add_argument("--book")
    a = ap.parse_args(argv)
    if a.cmd == "samples":
        return cmd_samples()
    _, g2 = _v2()
    cfg = g2.load_config()
    if a.cmd == "init":
        out = cmd_init(a, cfg)
    elif a.cmd == "daily":
        out = cmd_daily(a, cfg)
    else:
        out = cmd_report(a)
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Harness V3 command line (design: fucxxx-codex-spec/designs/harness-v3.md, harness-v3-mission.md). No model is
called unless `rehearsal-day --approved` or `live-run --sessions --approved` (given only after the user confirmed
the experiment card).

  diff [--trial T ...] [--no-sandbox]   route A's differential check (design 5.4 acceptance 1): TapeEngine over the
                                        raw-signal tape vs an unmodified Engine2, dev panel cut at the last gate day,
                                        the trial's registered parameter table; also compares with the trial's
                                        recorded dev-eval trades (informational: that run used an older impl)
  measure                               V3-1a measurements on the dev period: candidates, questions, duplicates,
                                        probes, same-day contention, y20 maturity
  warmup [--start D] [--target D]       route A warm-up ledger on forward sessions (rebuilt after the fact at each
                                        day's 22:00 ET cutoff; never part of any statistic)
  rehearsal-prepare [--start] [--target]  route A over the rehearsal period (purpose rehearsal, retroactive)
  sec-collect --experiment E [--since D]  SEC collection for the experiment's cutoffs (network, no model)
  rehearsal-plan --experiment E --live-days D1,D2,D3 [--stand-in]   register the rehearsal plan (before any run)
  cli-probe --plan P (--stand-in | --approved)   isolation probe of the CLI (killed at its init event)
  rehearsal-day --plan P --experiment E --day D (--stand-in | --approved)   one historical day: B, C, D sessions
  rehearsal-report --plan P             the fixed-denominator report (design 11) over the registered plan, the live
                                        experiments bound to its days, and their protected rows
  live-collect --start S --baseline-experiment E --day D   before the cutoff: the night's raw inputs and receipt
  live-run --start S --baseline-experiment E --day D [--sessions --plan P (--stand-in | --approved)]   between the
                                        cutoff and the next open: contemporaneous version, issuance, B, C, D sessions
  live-settle --start S --baseline-experiment E --day D   after the open: terminals, route B's queue, rows
Run as: .venv/bin/python -I scripts/harness-v3.py <command>
Reads only the v2 registry, strategies and the cached dev panel (no v2 write entry point is called). Run artifacts:
.local/runs/harness-v3-<command>-<UTC>/ ; V3 store, anchors and warm-up ledgers: .local/v3/.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
if not os.environ.get("SEC_USER_AGENT"):
    os.environ["SEC_USER_AGENT"] = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"]

RUNS = REPO / ".local" / "runs"
V3 = REPO / ".local" / "v3"


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def run_dir(cmd: str) -> Path:
    d = RUNS / f"harness-v3-{cmd}-{stamp()}"
    d.mkdir(parents=True)
    return d


# ---------------------------------------------------------------- read-only access to the v2 assets

def v2():
    from product.harness import gatekeeper as g1
    from product.harness_v2 import gatekeeper as g2
    return g1, g2


def registered(trial: str) -> dict:
    """The trial's strategy files (hashed bytes = executed bytes) and its latest registered dev evaluation under the
    current gate version (located through the registry, never through run-directory order)."""
    from product.harness.registry import Registry
    g1, g2 = v2()
    cfg = g2.load_config()
    entries = Registry(g2.REGISTRY).entries()
    hyp = [e for e in entries if e["kind"] == "hypothesis" and e["trial_id"] == trial]
    evs = [e for e in entries if e["kind"] == "dev_eval" and e["trial_id"] == trial
           and e.get("gate_version") == cfg["gate_version"]]
    if not hyp or not evs:
        raise SystemExit(f"NO_TRIAL_EVAL: {trial}")
    d = g2.strategy_dir(hyp[-1]["strategy_dir"])
    spec, source, ssha, psha = g2.read_strategy(d)
    if (ssha, psha) != (hyp[-1].get("spec_sha256"), hyp[-1].get("plugin_sha256")):
        raise SystemExit(f"STRATEGY_CHANGED: {trial}: the files differ from the registration")
    ev = evs[-1]
    table = ev["params_table"]
    tsha = hashlib.sha256(json.dumps(table, sort_keys=True).encode()).hexdigest()
    if ev.get("params_table_sha256") and ev["params_table_sha256"] != tsha:
        raise SystemExit(f"PARAMS_TABLE_SHA: {trial}")
    return {"trial": trial, "spec": spec, "source": source, "spec_sha256": ssha, "plugin_sha256": psha,
            "strategy_dir": d.relative_to(REPO).as_posix(), "eval": {"seq": ev.get("seq"), "run_id": ev["run_id"],
            "impl_sha256": ev.get("impl_sha256"), "params_table": table, "params_table_sha256": tsha,
            "panel_fingerprint": ev.get("panel_fingerprint")}, "hypothesis_seq": hyp[-1].get("seq"), "cfg": cfg}


def dev_inputs_readonly(cfg: dict, *, pool: dict):
    """The cached dev panel and the regime snapshot exactly as the v2 evaluations used them, loaded without the v2
    builders (which would rebuild and write a missing cache): a missing cache stops instead (astra impl r1 A9).
    `pool`: the caller's own pool mapping, which addresses the panel (§9.1 implementation audit r2)."""
    from product.harness.data import Panel
    from product.harness_v2.data import SNAP_DIR, build_regime_snapshot, combined_fingerprint, snapshot_sha
    g1, _ = v2()
    key = hashlib.sha256(json.dumps([sorted(pool.items()), cfg["data_start"], cfg["history_end"], cfg["sec_start"]],
                                    sort_keys=True).encode()).hexdigest()[:16]
    path = g1.PANELS / f"dev-v1-{key}.npz"
    if not path.exists():
        raise SystemExit(f"DEV_PANEL_MISSING: {path.name} (V3 never rebuilds the dev panel)")
    panel = Panel.from_bytes(path.read_bytes())
    snap = build_regime_snapshot(panel.calendar)
    sha = snapshot_sha(snap)
    if not (SNAP_DIR / f"regime-v2-{sha[:16]}.json").exists():
        raise SystemExit("REGIME_SNAPSHOT_MISSING: the macro panel no longer gives the frozen snapshot")
    snap = {**snap, "sha256": sha}
    return panel, snap, combined_fingerprint(panel, snap)


def dev_period(expect_fp: str | None = None):
    """The dev panel cut at the last gate day (no report-year bar), its regime snapshot and market states."""
    from product.harness import harness_eval as he
    from product.harness_v2 import evaluate as ev2
    g1, g2 = v2()
    cfg = g2.load_config()
    panel, snap, fp = dev_inputs_readonly(cfg, pool=g1.dev_pool())
    if expect_fp is not None and fp != expect_fp:
        raise SystemExit(f"PANEL_CHANGED: {fp[:12]} is not the registered {expect_fp[:12]}")
    cut = he.last_index_on_or_before(panel, cfg["gate_cut"])
    pcut = panel.truncated(cut)
    return {"panel": pcut, "snap": snap, "states": ev2.states_for(pcut, snap), "cut": cut,
            "first": he.first_index_of_year(pcut, int(cfg["account_start_year"])), "combined_fingerprint": fp,
            "cut_panel_fingerprint": pcut.fingerprint()}


# ---------------------------------------------------------------- diff

def engines_for(reg: dict, dev: dict, sandbox: bool):
    from product.arena_v3 import ranked, tape
    from product.harness import harness_eval as he
    from product.harness_v2.data import day_payload2
    from product.harness_v2.engine import Costs2, Engine2, Policy2
    from product.harness_v2.evaluate import make_elig
    from product.harness_v2.runner import decider_factory
    from product.harness_v2.spec import grid_combos
    spec, source, cfg = reg["spec"], reg["source"], reg["cfg"]
    panel, states, first, end = dev["panel"], dev["states"], dev["first"], dev["panel"].T - 1
    combos = grid_combos(spec)
    params = {k: combos[k] for k in range(len(combos))}
    sched = he.schedule_from_table(panel, reg["eval"]["params_table"])
    factory = decider_factory(sandbox)

    def make(cls, **kw):
        elig = make_elig(panel, spec, cfg)
        dec = factory(source, panel.sector, sorted(panel.etfs), panel.T)
        eng = cls(panel, elig, Policy2.from_spec(spec, cfg), Costs2.from_config(cfg, 1.0), dec,
                  strategy_id=spec["strategy_id"], version=int(spec["version"]), params_by_version=params,
                  schedule=sched, initial_equity=float(cfg["initial_equity"]), mode="backtest",
                  payload_fn=lambda t: day_payload2(panel, elig, t, states), **kw)
        return eng, dec

    def stepped(eng, dec):
        """Step day by day and keep each day's full record (positions with stops and pending exits, the queued
        orders, events, exits, equity) - the per-day comparison of astra impl r1 A1."""
        from product.arena_v2.accounts import day_record2
        eng.v3_days = []
        try:
            for t in range(0, first):
                eng.feed(t)
            for t in range(first, end + 1):
                n0 = len(eng.order_log)
                eng.step(t)
                eng.v3_days.append(day_record2(eng, t, eng.order_log[n0:]))
        finally:
            dec.close()

    t0 = time.time()
    base, d0 = make(Engine2)
    stepped(base, d0)
    t1 = time.time()
    tp = tape.signal_tape(panel, spec, source, cfg, params_by_version=params, schedule=sched, states=states,
                          decider_factory=factory, start=first, end=end)
    t2 = time.time()
    eng, d1 = make(ranked.TapeEngine, tape={d: v["signals"] for d, v in tp.items()})
    stepped(eng, d1)
    return base, eng, tp, {"engine2_s": round(t1 - t0, 1), "tape_s": round(t2 - t1, 1),
                           "tape_engine_s": round(time.time() - t2, 1), "sessions": end - first + 1,
                           "schedule": sched}


def recorded_trades(run_id: str) -> list[dict]:
    p = RUNS / run_id / "trades.csv"
    return list(csv.DictReader(open(p))) if p.exists() else []


def cmd_diff(a) -> dict:
    from product.arena_v3 import ranked, tape
    from product.harness_v2 import evaluate as ev2
    out_dir = run_dir("diff")
    _, g2 = v2()
    regs = {t: registered(t) for t in a.trial}
    fps = {r["eval"]["panel_fingerprint"] for r in regs.values()}
    if len(fps) != 1 or None in fps:
        raise SystemExit(f"PANEL_FINGERPRINTS: the trials were registered on different inputs ({sorted(map(str, fps))}); "
                         "run them separately")
    dev = dev_period(expect_fp=next(iter(fps)))
    report = {"dev_end": dev["panel"].calendar[-1], "first": dev["panel"].calendar[dev["first"]],
              "combined_fingerprint": dev["combined_fingerprint"], "cut_panel_fingerprint": dev["cut_panel_fingerprint"],
              "impl_sha256_now": g2.impl_sha(), "v3_code_sha256": code_digest(), "trials": {}}
    for trial in a.trial:
        reg = regs[trial]
        base, eng, tp, timing = engines_for(reg, dev, sandbox=not a.no_sandbox)
        tb, te = ranked.engine_trace(base), ranked.engine_trace(eng)
        diff = ranked.trace_diff(tb, te)
        day_diff = [r["day"] for r, q in zip(base.v3_days, eng.v3_days) if r != q]
        trades_now = ev2.trades_of(base, dev["panel"], dev["panel"].T - 1, dev["first"])
        rec = recorded_trades(reg["eval"]["run_id"])
        key = lambda r: (r["ticker"], str(r["entry"]), str(r["exit"]), str(r["reason"]), int(float(r["shares"])))  # noqa: E731
        same = [key(r) for r in trades_now] == [key(r) for r in rec if r.get("kind", "trade") == "trade"]
        rows = tape.tape_rows("diff", reg["spec"]["strategy_id"], tp)
        qlog = eng.queue_log
        res = {"identical": not diff and not day_diff and len(base.v3_days) == len(eng.v3_days),
               "differences": diff[:10], "day_record_differences": day_diff[:10],
               "day_records_compared": len(base.v3_days), "timing": timing,
               "strategy_dir": reg["strategy_dir"], "spec_sha256": reg["spec_sha256"],
               "plugin_sha256": reg["plugin_sha256"], "hypothesis_seq": reg["hypothesis_seq"], "eval": reg["eval"],
               "counts": {"sessions": timing["sessions"], "tape_days_with_signals": sum(1 for v in tp.values() if v["signals"]),
                          "raw_signals": len(rows), "orders": len(base.order_log),
                          "filled": sum(1 for o in base.order_log if o["status"] == "filled"),
                          "closed": len(base.closed), "notes": base.notes,
                          "queue_results": {k: sum(1 for r in qlog if r["result"] == k)
                                            for k in sorted({r["result"] for r in qlog})}},
               "recorded_eval": {"run_id": reg["eval"]["run_id"], "trades_recorded": len(rec),
                                 "trades_now": len(trades_now), "same_trade_keys": same,
                                 "recorded_impl_sha256": reg["eval"]["impl_sha256"]}}
        report["trials"][trial] = res
        (out_dir / f"{trial}-queue.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in qlog))
        (out_dir / f"{trial}-tape.jsonl").write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))
        print(json.dumps({trial: {k: res[k] for k in ("identical", "day_records_compared", "timing")}
                          | {"recorded_same": same}}), flush=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=1, default=str))
    report["run_dir"] = str(out_dir)
    return {k: report[k] for k in ("run_dir", "dev_end", "first", "v3_code_sha256")} | {
        t: {"identical": r["identical"], "day_records_compared": r["day_records_compared"], "counts": r["counts"],
            "recorded_eval": r["recorded_eval"]} for t, r in report["trials"].items()}


# ---------------------------------------------------------------- measure (V3-1a acceptance item 3)

def _trial_inputs(reg: dict, panel, forward: bool):
    """params_by_version and schedule: the registered walk-forward table on the dev period; the latest year's
    combination for forward use (design 4.2)."""
    from product.harness import harness_eval as he
    from product.harness_v2.spec import grid_combos
    combos = grid_combos(reg["spec"])
    params = {k: combos[k] for k in range(len(combos))}
    table = reg["eval"]["params_table"]
    if forward:                                          # the panel is not needed for the latest-year selection
        latest = table[max(table)]
        return params, [(0, int(latest))], {"year": max(table), "combo": int(latest), "params": combos[int(latest)]}
    return params, he.schedule_from_table(panel, table), {"table": table}


def cmd_measure(a) -> dict:
    import statistics as stx
    from collections import Counter
    from product.arena_v3 import outcome, ranked, tape
    out_dir = run_dir("measure")
    regs = {t: registered(t) for t in ("T0006", "T0005")}
    fps = {r["eval"]["panel_fingerprint"] for r in regs.values()}
    if len(fps) != 1:
        raise SystemExit("PANEL_FINGERPRINTS: T0006 and T0005 were registered on different inputs")
    dev = dev_period(expect_fp=next(iter(fps)))
    panel, first, end = dev["panel"], dev["first"], dev["panel"].T - 1
    exp = "v3-measure-dev"
    rows_by, qlogs = {}, {}
    for trial in ("T0006", "T0005"):
        reg = regs[trial]
        _, eng, tp, _ = engines_for(reg, dev, sandbox=not a.no_sandbox)
        sid = reg["spec"]["strategy_id"]
        rows = tape.tape_rows(exp, trial, tp)
        by: dict[str, list] = {}
        for r in rows:
            by.setdefault(r["day"], []).append(r)
        rows_by[trial], qlogs[trial] = by, eng.queue_log
        del sid
    universe = set(panel.data)
    pool = panel.tickers()
    recent: list[set] = []
    qcount, dup, labels, per_src = [], 0, Counter(), Counter()
    y_ok = []
    for t in range(first, end + 1):
        day = panel.calendar[t]
        qs = tape.questions_for_day(exp, panel, t, tapes={k: v.get(day, []) for k, v in rows_by.items()}, nodes=[],
                                    pool=pool, recent=recent, universe=universe)
        recent.append({q["ticker"] for q in qs})
        qcount.append(len(qs))
        for q in qs:
            dup += q["duplicate"]
            for s_ in q["sources"]:
                per_src[s_] += 1
            y = outcome.y_h(panel, q["ticker"], t, 20, q["bench"])
            labels[y["status"]] += 1
            if "value" in y and not q["duplicate"]:
                y_ok.append(y["value"])
    contention = {}
    for trial, log in qlogs.items():
        by_day = Counter(r["day"] for r in log)
        cap = Counter(r["day"] for r in log if r["result"] in ("SIZE_ZERO",) or
                      str(r["result"]).startswith(("NO_SLOT", "SECTOR_FULL")))
        contention[trial] = {"days_with_signal": len(by_day), "days_with_2plus": sum(1 for v in by_day.values() if v >= 2),
                             "days_with_capacity_rejection": len(cap),
                             "per_year": {y: sum(1 for d in by_day if d[:4] == y) for y in sorted({d[:4] for d in by_day})}}
    raw = {k: sum(len(v) for v in by.values()) for k, by in rows_by.items()}
    years = (end - first + 1) / 252
    res = {"inputs": {"combined_fingerprint": dev["combined_fingerprint"], "v3_code_sha256": code_digest(),
                      "pool_size": len(panel.tickers()),
                      "trials": {t: {"spec_sha256": r["spec_sha256"], "plugin_sha256": r["plugin_sha256"],
                                     "eval_run_id": r["eval"]["run_id"], "params_table_sha256": r["eval"]["params_table_sha256"]}
                                 for t, r in regs.items()}},
           "period": [panel.calendar[first], panel.calendar[end]], "sessions": end - first + 1,
           "raw_candidates": raw, "raw_per_year": {k: round(v / years, 1) for k, v in raw.items()},
           "questions": {"total": sum(qcount), "per_day_mean": round(stx.mean(qcount), 2),
                         "per_day_median": stx.median(qcount), "days_below_3": sum(1 for x in qcount if x < 3),
                         "duplicates": dup, "by_source": dict(per_src)},
           "y20_status": dict(labels), "y20_sd_nondup": round(stx.pstdev(y_ok), 4) if y_ok else None,
           "contention": contention}
    (out_dir / "report.json").write_text(json.dumps(res, indent=1, default=str))
    return {"run_dir": str(out_dir)} | res


# ---------------------------------------------------------------- warm-up of route A on forward sessions

def cmd_warmup(a) -> dict:
    return route_a_experiment(a.start, a.target, "warmup")


def forward_strategies() -> dict:
    """T0006 and T0005 as registered, with the latest-year parameter selection (design harness-v3.md 4.2)."""
    from product.arena_v3 import daily
    strategies = {}
    for trial in ("T0006", "T0005"):
        reg = registered(trial)
        params, sched, sel = _trial_inputs(reg, None, forward=True)
        strategies[trial] = daily.Strategy(trial, reg["spec"], reg["source"], reg["spec_sha256"], reg["plugin_sha256"],
                                           params, sched, {"selection": sel, "hypothesis_seq": reg["hypothesis_seq"],
                                                           "eval_seq": reg["eval"]["seq"],
                                                           "eval_run_id": reg["eval"]["run_id"],
                                                           "params_table_sha256": reg["eval"]["params_table_sha256"],
                                                           "panel_fingerprint": reg["eval"]["panel_fingerprint"],
                                                           "v3_code_sha256": code_digest()})
    return strategies


def route_a_experiment(start: str, target_arg: str | None, purpose: str) -> dict:
    """Route A on forward sessions, rebuilt after the fact at each day's cutoff (availability retroactive): one fresh
    forward panel through the target, truncated per day and continued on the tape (append_day); macro rows fetched
    once and continued per version; nodes filtered by their detection time only. `purpose`: warmup or rehearsal (the
    rehearsal's versions are the historical days of design harness-v3-mission.md 11; never part of any statistic)."""
    from product.arena import clock
    from product.arena_v3 import snapshot as sn
    now = datetime.now(UTC)
    if purpose not in ("warmup", "rehearsal"):
        raise SystemExit(f"PURPOSE: {purpose}")
    cal, _ = clock.sessions(start, now.astimezone(clock.NY).date().isoformat())
    ready = [d for d in cal if sn.at_or_before(sn.cutoff_utc(d), sn.fmt_ts(now))]
    target = target_arg or ready[-1]
    if target not in ready:
        raise SystemExit(f"NOT_YET: the cutoff of {target} has not passed")
    ident = route_a_identity(start, purpose)
    rd = RUNS / f"harness-v3-{purpose}"
    with installed_run_cache():
        return _route_a_run(start, target, purpose, ready, now, ident["cfg"], ident["strategies"],
                            ident["route_version"], ident["effective_pool"], ident["baseline"], ident["config"],
                            ident["config_sha"], ident["experiment"], rd, unavailable=ident["unavailable"],
                            delisted=ident["delisted"])


def registered_unavailable(cfg: dict, *, strategies: dict, pool: dict) -> dict:
    """`U` (design §9.1): the registry verified against the frozen inputs both registered strategies stand on - one
    shared panel fingerprint equal to the frozen dev panel and macro snapshot's own, every name in the pool and
    without prices in that panel (design audit r1 B3, A6). `strategies` and `pool` are the very objects the caller's
    identity is built from - read once, never again here (implementation audit r1 B1). A refusal stops warmup,
    rehearsal and live alike."""
    from product.arena_v3 import unavailable as ua
    panel, _, fp = dev_inputs_readonly(cfg, pool=pool)
    try:
        return ua.verify(ua.load(), pool=pool, frozen_names=set(panel.data), frozen_fingerprint=fp,
                         registered_fingerprints={k: v.provenance["panel_fingerprint"] for k, v in strategies.items()})
    except ua.UnavailableError as exc:
        raise SystemExit(str(exc)) from None


def registered_delisted(cfg: dict, *, strategies: dict, pool: dict, unavailable: dict) -> dict:
    """`D` (design §9.2): the names delisted after the frozen inputs end, each with its last session and its pinned
    series, verified against the raw response and the frozen panel; the same objects and refusals as above."""
    from product.arena import clock
    from product.arena_v3 import delisted as dl
    panel, _, fp = dev_inputs_readonly(cfg, pool=pool)
    try:
        return dl.verify(dl.load(), pool=pool, unavailable=unavailable["names"], frozen=panel, frozen_fingerprint=fp,
                         registered_fingerprints={k: v.provenance["panel_fingerprint"] for k, v in strategies.items()},
                         sessions=lambda a, b: clock.sessions(a, b)[0])
    except dl.DelistedError as exc:
        raise SystemExit(str(exc)) from None


def mission_universe(ident: dict, day: str) -> dict:
    """The Mission stock set of a rehearsal or live day: the effective pool P - U (design §9.1) without the names whose
    last session is before the day (§9.2), and the trade menu."""
    from product.arena_v3.delisted import gone_by
    from product.arena_v3.mission import tools as T
    from product.harness_v2.spec import TRADE_MENU
    gone = gone_by(ident["delisted"]["names"], day)
    u = T.universe_from({t: s for t, s in ident["effective_pool"].items() if t not in gone}, TRADE_MENU)
    return {"stocks": sorted(u.stocks), "menu": sorted(u.menu), "extra": sorted(u.extra)}


def ua_effective(pool: dict, unavailable: dict) -> dict:
    """`P - U`: the names a V3 panel holds and the first day's completeness check covers. Prices are requested for
    them without the pinned names (§9.2); questions and the Mission use them by decision day (`gone_by`)."""
    from product.arena_v3 import unavailable as ua
    return ua.effective_pool(pool, unavailable["names"])


def panel_source(source: str, delisted: dict) -> dict:
    """Where an experiment's day panels come from (design §9.4): the source, the frozen inputs' fingerprint and their
    own record of what is missing, which decides readiness but is outside the fingerprint (audit r1 A3)."""
    meta = delisted["frozen"].meta
    return {"source": source, "frozen_fingerprint": delisted["frozen_fingerprint"],
            "frozen_missing": {k: sorted(meta.get(f"missing_{k}") or {}) for k in ("prices", "filings")}}


def route_a_identity(start: str, purpose: str) -> dict:
    """Route A's experiment identity (every input that decides it, the V3 code included); a rehearsal day checks its
    experiment still has this identity (implementation audit r1 B8: no stitching across code or configuration)."""
    from product.arena_v3.store import canonical, sha256_hex
    from product.daily_v2.official import required_etfs
    g1, g2 = v2()
    cfg = g2.load_config()
    strategies = forward_strategies()
    a6 = strategies["T0006"]
    route_version = sha256_hex(canonical({"spec": a6.spec_sha256, "plugin": a6.plugin_sha256,
                                          "table": a6.provenance["params_table_sha256"], "impl": g2.impl_sha(),
                                          "v3": code_digest()}))[:16]
    pool = g1.dev_pool()
    un = registered_unavailable(cfg, strategies=strategies, pool=pool)   # design §9.1: the objects used below
    de = registered_delisted(cfg, strategies=strategies, pool=pool, unavailable=un)                     # design §9.2
    fps = {s_.provenance["panel_fingerprint"] for s_ in strategies.values()}
    baseline = trusted_baseline(cfg, start, next(iter(fps)) if len(fps) == 1 else None, pool=pool)
    config = {"route_version": route_version, "start": start, "purpose": purpose, "availability": "retroactive",
              "panel": panel_source("frozen inputs" if purpose == "rehearsal" else "provider", de),       # design §9.4
              "unavailable": {"names": un["names"], "registry_sha256": un["registry_sha256"]},
              "delisted": {"names": de["names"], "registry_sha256": de["registry_sha256"]},
              "baseline_sha256": sha256_hex(canonical(baseline)) if baseline is not None else None,
              "strategies": {k: {"spec": v.spec_sha256, "plugin": v.plugin_sha256, "params": v.params,
                                 "schedule": v.schedule, "selection": v.provenance["selection"],
                                 "table": v.provenance["params_table_sha256"]} for k, v in strategies.items()},
              "pool_sha256": sha256_hex(canonical(sorted(pool.items()))),
              "cfg_sha256": sha256_hex(canonical({k: cfg[k] for k in ("costs", "limits", "etf_menu", "initial_equity",
                                                                      "data_start", "sec_start", "gate_version")})),
              "required_etfs": required_etfs(cfg), "cutoff_rule": "22:00 America/New_York"}
    config_sha = sha256_hex(canonical(config))
    return {"cfg": cfg, "strategies": strategies, "route_version": route_version, "pool": pool,
            "baseline": baseline, "config": config, "config_sha": config_sha,
            "experiment": f"v3-{purpose}-{config_sha[:8]}", "unavailable": un,
            "delisted": de, "effective_pool": ua_effective(pool, un)}


def _route_a_run(start, target, purpose, ready, now, cfg, strategies, route_version, pool, baseline, config,
                 config_sha, experiment, rd, *, unavailable: dict, delisted: dict) -> dict:
    """`pool`: the effective pool P - U (design §9.1): the first day's completeness check and the questions (which
    lose a delisted name from the day after its last session on, §9.2)."""
    from product.arena_v2 import regime
    from product.arena_v3 import daily
    from product.arena_v3 import snapshot as sn
    from product.arena_v3.status import Anchors
    from product.arena_v3.store import Store
    from product.daily_v2.official import required_etfs
    from product.harness_v2.runner import decider_factory
    cache: dict = {}
    fresh_for = rehearsal_panels(target, unavailable=unavailable, delisted=delisted) if purpose == "rehearsal" else \
        warmup_fetcher(cfg, target, pool=pool, unavailable=unavailable, delisted=delisted)

    def regime_for(d):
        if "rows" not in cache:
            cache["rows"] = regime.rows_through(target, rd / "regime")
        return {k: v for k, v in cache["rows"].items() if k <= d}

    def nodes_for():
        path = REPO / "evals/forward/node-watch/nodes-v2.jsonl"
        raw = path.read_bytes()
        nodes = [json.loads(l) for l in raw.decode().splitlines() if l.strip()]
        return nodes, {"mode": "detected_at_only", "file": "evals/forward/node-watch/nodes-v2.jsonl",
                       "bytes_read": len(raw), "sha256": hashlib.sha256(raw).hexdigest(), "read_at": sn.fmt_ts(now)}

    def archives_for():
        if "arch" not in cache:
            cache["arch"] = {k: sn.archive_records(k) for k in ("estimates", "news", "community")}
        return cache["arch"]

    ctx = daily.Context(experiment=experiment, purpose=purpose, availability="retroactive", start=start,
                        strategies=strategies, route_a="T0006", route_version=route_version,
                        config_sha256=config_sha, cfg=cfg,
                        fresh_for=fresh_for, regime_for=regime_for, nodes_for=nodes_for, archives_for=archives_for,
                        pool=sorted(pool), delisted=delisted["names"], required_etfs=required_etfs(cfg),
                        decider_factory=decider_factory(True), store=Store(V3 / "store"),
                        root=V3 / purpose / experiment, anchors=Anchors(V3 / "anchors"),
                        now=lambda: datetime.now(UTC), baseline_snapshot=baseline)
    days = [d for d in ready if d <= target]
    out = daily.run(ctx, days)
    out["coverage"] = __import__("product.arena_v3.status", fromlist=["x"]).StatusBook(
        ctx.root / "status.jsonl").coverage(days, experiment, "A", route_version)
    out["route_version"] = route_version
    out["config_sha256"] = config_sha
    out["basis_shifted"] = getattr(fresh_for, "shifted", [])                       # design §9.4
    (V3 / purpose / experiment / "config.json").write_text(json.dumps(config, indent=1, default=str))  # readable copy
    return out


class LayeredCache:
    """The warm-up's response cache (second and third confirmation checks K4). Writes go only to this run's own
    directory. Prices and split lookups (every non-SEC provider) are read only from this run, so a run that stopped
    on a middle day's missing bar always downloads again and a failed download never falls back to an earlier
    response. SEC responses may also be read, never written, from the shared cache: a heavy filer's full submission
    history (JPM: more than the data layer's 40-request budget) cannot be fetched again within one run, and a stale
    SEC entry past its age limit is fetched again by the client itself (a failed refetch raises, it never falls back)."""

    SHARED = ("sec",)

    def __init__(self, run, shared):
        self.run, self.shared, self.root = run, shared, run.root

    def lookup(self, key, *, raw_hash=None):
        r = self.run.lookup(key, raw_hash=raw_hash)
        if r is None and key.get("provider") in self.SHARED:
            r = self.shared.lookup(key, raw_hash=raw_hash)
            if r is not None:
                r = dict(r, layer="shared")
        return r

    def read(self, record):
        return (self.shared if record.get("layer") == "shared" else self.run).read(record)

    def store(self, key, raw, *, retrieved_at):
        return self.run.store(key, raw, retrieved_at=retrieved_at)

    def repair_verified(self, key, raw, *, retrieved_at):
        return self.run.repair_verified(key, raw, retrieved_at=retrieved_at)


class _Installed:
    """`settings.cache` replacement for this process; `cache_clear()` puts the original back."""

    def __init__(self, original, cache):
        self.original, self.cache = original, cache

    def __call__(self):
        return self.cache

    def cache_clear(self):
        from product.mcp import settings
        settings.cache = self.original
        self.original.cache_clear()


def installed_run_cache(root: Path | None = None):
    """run_scoped_cache() for the duration of a with-block; the original settings.cache comes back on every exit
    path (third confirmation check A22)."""
    from contextlib import contextmanager
    from product.mcp import settings

    @contextmanager
    def cm():
        before = settings.cache
        d = run_scoped_cache(root)
        try:
            yield d
        finally:
            settings.cache = before
    return cm()


def run_scoped_cache(root: Path | None = None) -> Path:
    """Install a LayeredCache over a new directory for this run; returns the directory."""
    import secrets
    from product.mcp import settings
    from product.mcp.live.cache import SnapshotCache
    original = settings.cache.original if isinstance(settings.cache, _Installed) else settings.cache
    shared = original()
    d = (root or V3 / "collect-cache") / f"{stamp()}-{os.getpid()}-{secrets.token_hex(4)}"
    d.mkdir(parents=True)
    settings.cache = _Installed(original, LayeredCache(SnapshotCache(d), shared))
    return d


FETCH_PASSES, RETRY_PAUSE = 3, 60.0


def rehearsal_panels(target: str, *, unavailable: dict, delisted: dict):
    """The rehearsal's day panels (design §9.4): the frozen dev panel both registered strategies stand on, cut at each
    day - nothing is downloaded, so nothing that happened after it was frozen can change or block a rehearsal day.
    Its own record of missing prices is cleared for the registered names only."""
    from product.harness.data import Panel
    fz = delisted["frozen"]
    if target not in fz.index:
        raise SystemExit(f"REHEARSAL_BEYOND_THE_FROZEN_INPUTS: {target} > {fz.calendar[-1]}")
    missing = {t: v for t, v in (fz.meta.get("missing_prices") or {}).items() if t not in set(unavailable["names"])}
    meta = dict(fz.meta, missing_prices=missing, registered_unavailable=dict(unavailable["reasons"]),
                unavailable_registry_sha256=unavailable["registry_sha256"],
                panel_source="frozen inputs", frozen_fingerprint=delisted["frozen_fingerprint"])
    p = Panel(list(fz.calendar), fz.data, dict(fz.sector), set(fz.etfs), dict(fz.filings), set(fz.early_closes),
              "forward", meta)
    return lambda d: p.truncated(p.index[d])


def frozen_basis(panel, frozen) -> tuple[dict, list[str]]:
    """The panel's arrays with the frozen history as the reference (design §9.4): a name whose prices before the frozen
    end differ from the frozen panel's by one common factor (a corporate action the provider lists but did not apply,
    or the reverse) keeps the frozen series and gets no bar after it - never rescaled, as append_day treats a shift
    between two days. Returns (data, those names)."""
    import numpy as np
    from product.arena_v2.tape import basis_shift
    n = len(frozen.calendar)
    if panel.calendar[:n] != frozen.calendar[:len(panel.calendar)]:
        raise SystemExit("FROZEN_CALENDAR_DIFFERS")
    n, data, shifted = min(n, len(panel.calendar)), dict(panel.data), []
    for t, a in panel.data.items():
        old = frozen.data.get(t)
        if old is None or basis_shift(old, a, n) is None:
            continue
        shifted.append(t)
        data[t] = {f: np.concatenate([old[f][:n], np.full(panel.T - n, {"div": 0.0, "split": 1.0}.get(f, np.nan))])
                   for f in a}
    return data, sorted(shifted)


def warmup_fetcher(cfg: dict, target: str, *, pool: dict, unavailable: dict, delisted: dict):
    """The warm-up's fresh panel: built straight from the data layer (forward.build, the same loop forward_panel uses)
    once per run and held in memory only; with run_scoped_cache() prices and split lookups are downloaded again on
    every run, so a later attempt never reuses an earlier response (quick check K4; confirmation checks K4). The
    verified registered names without prices (`unavailable`, design §9.1) are left out before anything is requested,
    so no provider answer for them reaches any object, failure list or derived state (design audit r1 B2); the panel
    metadata names them with the registry digest. Warmup, rehearsal and the live receipts all come through here.
    `pool` is the identity's own mapping (names and sectors), never read again here: the panel's sectors are the ones
    the experiment is registered on (§9.1 implementation audit r2). The names delisted after the frozen inputs end
    (`delisted`, §9.2) are not requested either; their pinned series are put in and the panel is built anew from all of
    it, so every derived array (validity, total return, events) covers them (design audit r1 A4). A name on another
    price basis than the frozen inputs keeps the frozen series and gets no bar after it (`frozen_basis`, §9.4); those
    names are in `fresh_for.shifted`."""
    import time
    from product.arena_v2 import forward
    from product.arena_v3 import delisted as dl
    from product.harness.data import Panel
    g1, _ = v2()
    cache: dict = {}
    pins = delisted["pinned"]
    names = {t: s for t, s in ua_effective(pool, unavailable).items() if t not in pins}

    def build():
        p = forward.build(names, g1.bench_etfs(cfg), start=cfg["data_start"], end=target, sec_start=cfg["sec_start"])
        meta = dict(p.meta, registered_unavailable=dict(unavailable["reasons"]),
                    unavailable_registry_sha256=unavailable["registry_sha256"])
        data = p.data
        if delisted["frozen"] is not None:
            data, fresh_for.shifted = frozen_basis(p, delisted["frozen"])
        if not pins and not fresh_for.shifted:
            p.meta = meta
            return p
        meta |= {} if not pins else {"registered_delisted": sorted(pins), "delisted_registry_sha256": delisted["registry_sha256"]}
        return Panel(p.calendar, {**data, **{t: dl.series(pin, p.calendar) for t, pin in pins.items()}},
                     {**p.sector, **{t: pool[t] for t in pins}}, set(p.etfs),
                     {**p.filings, **{t: [x for x in pin["filings"] if x[:10] <= target] for t, pin in pins.items()}},
                     set(p.early_closes), p.role, meta)

    def fresh_for(d):
        if "panel" not in cache:
            # every run downloads all prices again, so a burst of provider throttling can fail a few names; failed
            # names are tried again within this run only (successful responses come from this run's own cache)
            p = build()
            passes = 1
            while p.meta.get("missing_prices") and passes < FETCH_PASSES:
                time.sleep(RETRY_PAUSE)
                p = build()
                passes += 1
            p.meta = dict(p.meta, fetch_passes=passes)
            cache["panel"] = p
        p = cache["panel"]
        return p.truncated(p.index[d]) if d in p.index else p
    fresh_for.shifted = []
    return fresh_for


def trusted_baseline(cfg: dict, start: str, expect_fp: str | None, *, pool: dict) -> list[str] | None:
    """Names with a bar on the session before the start, from the frozen dev panel (read only), only when its
    combined fingerprint is the one both trials were registered on (confirmation check K5) and it ends exactly on
    that session; else None and the first day is not ready (quick check K5)."""
    from product.arena import readiness
    from product.daily_v2.official import prev_session
    panel, _, fp = dev_inputs_readonly(cfg, pool=pool)
    prev = prev_session(start)
    if expect_fp is None or fp != expect_fp or prev not in panel.index:
        return None                       # the registered panel, read at the session before the start (a rehearsal
    return readiness.snapshot(panel, panel.index[prev])   # starting inside it reads a prefix of the same panel)


# ---------------------------------------------------------------- V3-1: SEC collection and the rehearsal (no model
# is called unless --approved, given only after the user confirmed the experiment card)

REHEARSAL_DAYS = ("2026-10-23", "2026-10-27", "2026-11-04", "2026-11-05", "2026-11-09", "2026-11-13", "2026-11-17",
                  "2026-11-19", "2026-11-23", "2026-11-30")


def _experiment_root(experiment: str) -> Path:
    purpose = experiment.split("-")[1]
    root = V3 / purpose / experiment
    if not (root / "versions.jsonl").exists():
        raise SystemExit(f"NO_EXPERIMENT: {experiment}")
    return root


def _registered_sec_cache(path: Path) -> bool:
    """Only V3's own collection caches (never the shared data-layer cache or another experiment's directory;
    implementation audit r1 A2)."""
    p = Path(path).resolve()
    return p.is_relative_to((V3 / "collect-cache").resolve()) or p == (RUNS / "harness-v3-sec-measure" / "cache").resolve()


def cmd_sec_collect(a) -> dict:
    """One collection covering every rehearsal cutoff: the latest cutoff's plan with the text window opened back to
    `--since` (each frozen read still filters by its own cutoff)."""
    from product.arena_v3 import snapshot as sn
    from product.arena_v3.sec import collect as col
    from product.arena_v3.status import ChainLedger
    from product.arena_v3.store import Store
    from product.mcp import settings
    from product.mcp.live.cache import SnapshotCache
    g1, _ = v2()
    root = _experiment_root(a.experiment)
    last = ChainLedger(root / "versions.jsonl").records()[-1]["decision_day"]
    cutoff = sn.cutoff_utc(last)
    if a.since:
        since = sn.cutoff_utc(a.since)
    else:                                   # the earliest rehearsal cutoff's own text window (TEXT_DAYS before it)
        first = ChainLedger(root / "versions.jsonl").records()[0]["decision_day"]
        first = max(first, min(REHEARSAL_DAYS)) if a.experiment.startswith("v3-rehearsal") else first
        since = (sn.parse_ts(sn.cutoff_utc(first)) - timedelta(days=col.TEXT_DAYS)).strftime("%Y-%m-%dT%H:%M:%SZ")
    store = Store(V3 / "store")
    cache_dir = Path(a.cache_dir).resolve() if a.cache_dir else V3 / "collect-cache" / f"sec-{stamp()}-{os.getpid()}"
    if not _registered_sec_cache(cache_dir):
        raise SystemExit("CACHE_DIR_NOT_REGISTERED: a V3 collection cache or the measured SEC cache only")
    cache = SnapshotCache(cache_dir)
    ua = settings.sec_user_agent()
    t0 = time.monotonic()
    pool = sorted(g1.dev_pool())
    out = col.collect(store, pool, cutoff_utc=cutoff, since_utc=since, workers=a.workers,
                      expected_count=REGISTERED_POOL_SIZE, structural=col.load_structural(),
                      make_client=lambda rec: col.RecordingSecClient(cache, user_agent=ua, request_budget=100_000,
                                                                     recorder=rec))
    url_map = store.put_json(out["urls"])
    rec = {"cutoff_utc": cutoff, "since_utc": since, "url_map": url_map, "urls": len(out["urls"]),
           "ready": out["ready"], "verdict": out["verdict"], "temporary": out["temporary"],
           "failures": out["failures"], "by_source": out["by_source"], "conflicts": out["conflicts"],
           "funds": out["funds"], "seconds": round(time.monotonic() - t0, 1),
           "cache_dir": str(cache_dir.relative_to(REPO)), "availability": "retroactive"}
    (root / "sec.json").write_text(json.dumps(rec, indent=1) + "\n")
    return rec


def _rehearsal_env(experiment: str) -> dict:
    from product.arena_v3.status import Anchors, ChainLedger
    from product.arena_v3.store import Store
    from product.harness_v2.runner import decider_factory
    root = _experiment_root(experiment)
    cfg = json.loads((root / "config.json").read_text())
    ident = route_a_identity(cfg["start"], "rehearsal")
    if ident["experiment"] != experiment:
        raise SystemExit(f"REHEARSAL_EXPERIMENT_STALE: the current code and configuration define "
                         f"{ident['experiment']}; prepare it again (never stitch across versions)")
    anchors = Anchors(V3 / "anchors")
    led = {k: ChainLedger(root / f"{k}.jsonl") for k in ("versions", "days-A", "status")}
    anchors.check(experiment, led)
    n = (anchors.read(experiment) or {}).get("ledgers", {}).get("versions", {}).get("n", 0)
    sec = json.loads((root / "sec.json").read_text()) if (root / "sec.json").exists() else {}
    return {"root": root, "config": cfg, "store": Store(V3 / "store"), "anchors": anchors,
            "versions": led["versions"].records()[:n], "strategy": ident["strategies"]["T0006"],
            "cfg": ident["cfg"], "pool": ident["pool"], "decider_factory": decider_factory(True),
            "universe_on": lambda d: mission_universe(ident, d), "sec_urls": sec.get("url_map")}


REHEARSAL_CAP_USD = 13 * 3 * 5.0           # 39 route-days x the per-route reserve (experiment card)


def _mode(a) -> tuple[str, bool]:
    """The run mode, chosen by flags only: the repository stand-in (`--stand-in`) or the real CLI, which needs
    `--approved` (given only after the user confirmed the experiment card; implementation audit r1 B7)."""
    if a.stand_in:
        return "stand_in", False
    if not a.approved:
        raise SystemExit("MODEL_CALL_NOT_APPROVED: a real model run needs --approved (after the user confirmed the "
                         "experiment card); use --stand-in for an offline run")
    return "real", True


PLANS_ANCHOR = "v3-rehearsal-plans"


def _plans():
    """The protected registry of rehearsal plans and live assignments (confirmation C4)."""
    from product.arena_v3.status import Anchors, ProtectedLedger
    return ProtectedLedger(V3 / "plans" / "plans.jsonl", Anchors(V3 / "anchors"), PLANS_ANCHOR)


def _isolation(plan_sha: str) -> dict:
    return {"root": str(V3 / "plans"), "anchors": str(V3 / "anchors"), "plan": plan_sha}


def registered_plan(sha: str) -> dict:
    """A rehearsal plan registered before any run (anchored, its digest re-verified; r2 N4, confirmation C4)."""
    from product.arena_v3.store import canonical, sha256_hex
    rows = [r for r in _plans().rows() if r.get("kind") == "rehearsal_plan" and r.get("plan_sha256") == sha]
    if len(rows) != 1 or sha256_hex(canonical(rows[0]["plan"])) != sha:
        raise SystemExit(f"PLAN_NOT_REGISTERED: {sha}")
    return rows[0]


def _sec_ready_for_plan(root: Path, *, pool: dict) -> dict:
    """The rehearsal collection's readiness for a plan (confirmation N4, confirmation-2 D4): the report is read once,
    its bytes stored, and the verdict recomputed from the URL map's own objects and the report under the current
    rules (`collect.map_readiness`: the 611-name pool, the registered structural gaps, ticker-map identity and each
    name's submissions); an empty map or an incomplete report is never ready. The returned report digest, map and
    rule are what the plan registers."""
    from product.arena_v3.sec import collect as col
    from product.arena_v3.store import Store, canonical, sha256_hex
    p = root / "sec.json"
    raw = p.read_bytes() if p.exists() else b""
    try:
        sec = json.loads(raw) if raw else {}
    except ValueError:
        sec = {}
    out = {"sec": sec, "report_sha256": None, "rule": col.RULE, "pool_sha256": None}
    if not isinstance(sec, dict) or not isinstance(sec.get("url_map"), str):
        return out | {"ready": False, "problems": ["SEC_COLLECTION_MISSING_OR_OLD_FORMAT"]}
    store = Store(V3 / "store")
    out["report_sha256"] = store.put_bytes(raw)
    try:
        urls = store.get_json(sec["url_map"])
    except Exception as exc:  # noqa: BLE001 - an unreadable map is not ready
        return out | {"ready": False, "problems": [f"SEC_URL_MAP_UNREADABLE: {type(exc).__name__}"]}
    if not isinstance(urls, dict):
        return out | {"ready": False, "problems": ["SEC_URL_MAP_NOT_A_MAP"]}
    names = sorted(pool)                                      # the verified experiment's own pool (§9.1 audit r2)
    v = col.map_readiness(store, urls, sec, tickers=names, expected_count=REGISTERED_POOL_SIZE,
                          structural=col.load_structural())
    return out | {"ready": v["ready"], "problems": v["problems"], "pool_sha256": sha256_hex(canonical(names))}


def cmd_rehearsal_plan(a) -> dict:
    """Register the rehearsal plan before the first run: the 10 fixed historical days, 3 distinct XNYS live days
    after them, routes B, C, D, the mode, model, per-route budget and time limit, the program digest, the rehearsal
    experiment and its SEC map (whose readiness is recomputed for a real plan). Registered once, anchored; every
    rehearsal and live command and the report check against it."""
    from product.arena import clock
    from product.arena_v3.mission import rehearsal as rh
    from product.arena_v3.store import canonical, sha256_hex
    from product.arena_v3 import snapshot as sn
    live = [d.strip() for d in a.live_days.split(",") if d.strip()]
    sessions_after, _ = clock.sessions("2026-12-01", "2027-03-31")
    if len(live) != 3 or len(set(live)) != 3 or any(d not in sessions_after for d in live):
        raise SystemExit("PLAN_LIVE_DAYS: three distinct XNYS sessions after the historical days")
    mode = "stand_in" if a.stand_in else "real"
    env = _rehearsal_env(a.experiment)                       # refuses a stale rehearsal experiment
    chk = _sec_ready_for_plan(env["root"], pool=env["pool"])  # one read of the report (confirmation-2 D4)
    sec = chk["sec"] if isinstance(chk["sec"], dict) else {}
    if mode == "real" and not chk["ready"]:
        raise SystemExit(f"PLAN_SEC_NOT_READY: {chk['problems'][:3]}")
    plan = {"schema": "rehearsal_plan/v1", "historical": list(REHEARSAL_DAYS), "live": live,
            "routes": list(rh.ROUTES), "mode": mode, "model": rh.MODEL, "reserve_usd": a.reserve,
            "minutes": a.minutes, "cap_usd": REHEARSAL_CAP_USD, "program_sha256": code_digest(),
            "rehearsal_experiment": a.experiment, "rehearsal_sec_urls": sec.get("url_map"),
            "rehearsal_sec_report_sha256": chk["report_sha256"], "sec_rule": chk["rule"],
            "sec_pool_sha256": chk["pool_sha256"], "sec_ready": chk["ready"]}
    sha = sha256_hex(canonical(plan))
    row = _plans().append({"kind": "rehearsal_plan", "plan": plan, "plan_sha256": sha,
                           "registered_at": sn.fmt_ts(datetime.now(UTC))},
                          unless=lambda rows: any(r.get("plan_sha256") == sha for r in rows))
    return {"plan_sha256": sha, "plan": plan} if row else {"plan_sha256": sha, "note": "already registered"}


def live_experiment_name(config: dict) -> str:
    from product.arena_v3.store import canonical, sha256_hex
    return f"v3-live{'-stand-in' if config.get('mode') == 'stand_in' else ''}-{sha256_hex(canonical(config))[:8]}"


def _planned_live_day(day: str) -> bool:
    """A live day of any registered rehearsal plan: every live command for it must name the plan, so no day plan
    of it is written unbound (implementation audit confirmation-3 AD3)."""
    return any(r.get("kind") == "rehearsal_plan" and day in r["plan"]["live"] for r in _plans().rows())


def assign_live(plan_sha: str, experiment: str, day: str, *, config: dict) -> dict:
    """Bind a planned live day to the one live experiment that runs (or settles) it, before anything of that day is
    written (confirmation N4, confirmation-2 D2, D3): the experiment's configuration must name it and carry the
    plan's program, mode, budget and time limit; the configuration object is stored and its digest bound, so the
    report never depends on a file only collection writes. The check against an existing binding runs inside the
    registry lock: the same experiment is idempotent, another one is refused - of two concurrent first bindings
    exactly one proceeds. A replacement experiment after a missed day is bound the same way for the days it runs."""
    from product.arena_v3 import snapshot as sn
    from product.arena_v3.store import Store, canonical, sha256_hex
    plan = registered_plan(plan_sha)["plan"]
    if day not in plan["live"]:
        raise SystemExit(f"NOT_IN_PLAN: {day}")
    if live_experiment_name(config) != experiment:
        raise SystemExit(f"LIVE_CONFIG_NOT_THE_EXPERIMENT: {experiment}")
    if (config.get("program_sha256"), config.get("mode"), config.get("reserve_usd"), config.get("minutes")) != \
            (plan["program_sha256"], plan["mode"], plan["reserve_usd"], plan["minutes"]):
        raise SystemExit(f"LIVE_EXPERIMENT_NOT_PLANNED: {experiment}")
    csha = Store(V3 / "store").put_json(config)
    assert csha == sha256_hex(canonical(config))

    def mine(r: dict) -> bool:
        return r.get("kind") == "live_assignment" and r.get("plan") == plan_sha and r.get("day") == day

    def bound(rows: list[dict]) -> bool:                       # runs inside the registry lock
        have = [r for r in rows if mine(r)]
        if have and have[0]["experiment"] != experiment:
            raise SystemExit(f"LIVE_DAY_BOUND_TO_ANOTHER_EXPERIMENT: {day} {have[0]['experiment']}")
        return bool(have)
    _plans().append({"kind": "live_assignment", "plan": plan_sha, "experiment": experiment, "day": day,
                     "config_sha256": csha, "at": sn.fmt_ts(datetime.now(UTC))}, unless=bound)
    final = [r for r in _plans().rows() if mine(r)]
    if len(final) != 1 or final[0]["experiment"] != experiment or final[0].get("config_sha256") != csha:
        raise SystemExit(f"LIVE_DAY_BOUND_TO_ANOTHER_EXPERIMENT: {day}")
    return final[0]


def check_day_plans(day_plans: list[dict], plan_sha: str, registered_at: str, days: set[str]) -> None:
    """Every day plan of the report names the rehearsal plan and was registered (real clock) after it; historical
    day plans carry a simulated business time, which orders nothing here (confirmation C1)."""
    from product.arena_v3 import snapshot as sn
    t0 = sn.parse_ts(registered_at)
    for p in day_plans:
        if p["day"] not in days:
            continue
        if p.get("rehearsal_plan") != plan_sha or sn.parse_ts(p.get("registered_at_utc") or "") is None or \
                sn.parse_ts(p["registered_at_utc"]) <= t0:
            raise SystemExit(f"DAY_PLAN_NOT_UNDER_THE_PLAN: {p['day']}")


def _check_plan_run(plan: dict, *, mode: str, reserve: float, minutes: float) -> None:
    if (plan["mode"], plan["reserve_usd"], plan["minutes"], plan["program_sha256"]) != \
            (mode, reserve, minutes, code_digest()):
        raise SystemExit("PLAN_MISMATCH: mode, budget, time limit and program must be the registered ones")


def cmd_rehearsal_day(a) -> dict:
    from product.arena_v3.mission import rehearsal as rh
    mode, approved = _mode(a)
    row = registered_plan(a.plan)
    plan = row["plan"]
    _check_plan_run(plan, mode=mode, reserve=a.reserve, minutes=a.minutes)
    if a.experiment != plan["rehearsal_experiment"] or a.day not in plan["historical"]:
        raise SystemExit(f"NOT_IN_PLAN: {a.experiment} {a.day}")
    env = _rehearsal_env(a.experiment)
    if env["sec_urls"] != plan["rehearsal_sec_urls"]:
        raise SystemExit("SEC_MAP_NOT_THE_PLANNED_ONE")
    if not env["sec_urls"] and mode == "real":
        raise SystemExit("NO_SEC_COLLECTION: run sec-collect first")
    sub = env["root"] / ("rehearsal" if mode == "real" else "rehearsal-stand-in")
    out = rh.rehearse_day(store=env["store"], root=sub, anchors=env["anchors"], experiment=a.experiment,
                          versions=env["versions"], day=a.day, strategy=env["strategy"], cfg=env["cfg"],
                          decider_factory=env["decider_factory"], start=env["config"]["start"],
                          universe=env["universe_on"](a.day), sec_urls=env["sec_urls"], routes=list(rh.ROUTES), mode=mode,
                          approved=approved, reserve_usd=plan["reserve_usd"], minutes=plan["minutes"],
                          cap_usd=plan["cap_usd"], program_sha256=plan["program_sha256"], rehearsal_plan=a.plan,
                          isolation=_isolation(a.plan))
    return {"rows": out["rows"], "route_b": {k: (out["route_b"] or {}).get(k) for k in
                                             ("day", "decision_terminal", "queued", "mapping")}}


def cmd_rehearsal_report(a) -> dict:
    """The report over a registered plan and the rows protected in each experiment's host ledgers (r1 B14, r2 N4,
    confirmation C1, N4): the rehearsal experiment named by the plan and the live experiments bound to its live days
    by protected assignments (never chosen here); every row's route version must be the plan's, and every day plan
    must name the plan and be registered after it."""
    from product.arena_v3.mission import attempts as at, rehearsal as rh
    from product.arena_v3.status import Anchors
    from product.arena_v3.store import Store
    row = registered_plan(a.plan)
    plan = row["plan"]
    mode = plan["mode"]
    store, anchors = Store(V3 / "store"), Anchors(V3 / "anchors")
    sub = "rehearsal" if mode == "real" else "rehearsal-stand-in"
    hosts = [(plan["rehearsal_experiment"], _experiment_root(plan["rehearsal_experiment"]) / sub / "mission",
              "rehearsal", set(plan["historical"]))]
    bound: dict[str, set[str]] = {}
    configs: dict[str, set[str]] = {}
    for r in _plans().rows():
        if r.get("kind") == "live_assignment" and r["plan"] == a.plan:
            bound.setdefault(r["experiment"], set()).add(r["day"])
            configs.setdefault(r["experiment"], set()).add(r.get("config_sha256"))
    for e, days in sorted(bound.items()):
        # the bound configuration object, never a file of the experiment directory (confirmation-2 D3)
        if len(configs[e]) != 1 or None in configs[e]:
            raise SystemExit(f"LIVE_EXPERIMENT_CONFIG: {e}")
        cfg = store.get_json(next(iter(configs[e])))
        if live_experiment_name(cfg) != e or \
                (cfg.get("program_sha256"), cfg.get("mode"), cfg.get("reserve_usd"), cfg.get("minutes")) != \
                (plan["program_sha256"], mode, plan["reserve_usd"], plan["minutes"]):
            raise SystemExit(f"LIVE_EXPERIMENT_NOT_PLANNED: {e}")
        hosts.append((e, V3 / "live" / e / "routes" / "mission", "live", days))
    want = {k: rh.route_versions(rh.ROUTES, model=plan["model"], reserve_usd=plan["reserve_usd"],
                                 minutes=plan["minutes"], program_sha256=plan["program_sha256"], mode=mode, purpose=k)
            for k in ("rehearsal", "live")}
    rows = []
    for e, root, purpose, days in hosts:
        host = at.Host(root, store, anchors, e, mode=mode)
        host.ensure()
        check_day_plans(host.plans(), a.plan, row["registered_at"], days)
        for r in host.report_rows():
            if r["day"] not in days:
                continue                                       # a day of this experiment the plan did not bind
            if r.get("route_version") != want[purpose][r["route"]]:
                raise SystemExit(f"ROUTE_VERSION_NOT_PLANNED: {e} {r['day']} {r['route']}")
            rows.append(r)
    out = rh.report(rows, plan=plan)
    out["plan_sha256"] = a.plan
    out["live_experiments"] = {e: sorted(d) for e, d in bound.items()}
    return out


def cmd_cli_probe(a) -> dict:
    """The isolation probe of the real CLI (experiment card step 1; needs --approved): a locked route-C session over
    the plan's first historical version, killed at its init event; the recorded result is the evidence every real
    release requires (implementation audit r2 B9)."""
    from product.arena_v3.mission import attempts as at, launcher as ln, rehearsal as rh
    mode, approved = _mode(a)
    plan = registered_plan(a.plan)["plan"]
    env = _rehearsal_env(plan["rehearsal_experiment"])
    sub = env["root"] / ("rehearsal" if mode == "real" else "rehearsal-stand-in")
    day = plan["historical"][0]
    version = next(v["version"] for v in env["versions"] if v["decision_day"] == day)
    p = rh.probe_plan(store=env["store"], root=sub, experiment=plan["rehearsal_experiment"], version=version, day=day,
                      universe=env["universe_on"](day), sec_urls=env["sec_urls"], mode=mode, approved=approved,
                      model=plan["model"])
    p.isolation = _isolation(a.plan)
    return ln.probe(p, plan_sha256=a.plan)


# ---------------------------------------------------------------- V3-1: live days (design harness-v3-mission.md §2,
# §9, §11): live-collect before the cutoff, live-run between the cutoff and the next open, live-settle after the open

NODE_FILE = "evals/forward/node-watch/nodes-v2.jsonl"
REGISTERED_POOL_SIZE = 611                 # the full development pool (design harness-v3.md §3.3, corrected)
LIVE_CAP_USD = 3 * 3 * 5.0                 # 3 live days x 3 routes x the per-route reserve (experiment card)


def live_baseline(cfg: dict, start: str, base_experiment: str, *, drop) -> tuple[list[str], dict]:
    """The first live day's trusted readiness names: the session before `start` from an accepted, anchor-checked
    version of another V3 experiment (registered difference: the first day's panel history is the receipt's own),
    without the registered names without prices before it is bound (design §9.1; design audit r1 B3)."""
    from product.arena_v3 import unavailable as ua
    from product.arena import readiness
    from product.arena_v3 import snapshot as sn
    from product.arena_v3.status import Anchors, ChainLedger
    from product.arena_v3.store import Store
    from product.daily_v2.official import prev_session
    root = _experiment_root(base_experiment)
    led = {k: ChainLedger(root / f"{k}.jsonl") for k in ("versions", "days-A", "status")}
    Anchors(V3 / "anchors").check(base_experiment, led)
    anchored = (Anchors(V3 / "anchors").read(base_experiment) or {}).get("ledgers", {}).get("versions", {}).get("n", 0)
    prev = prev_session(start)
    rec = next((v for v in led["versions"].records()[:anchored] if v["decision_day"] == prev), None)
    if rec is None:
        raise SystemExit(f"NO_BASELINE_VERSION: {base_experiment} has no anchored version for {prev}")
    panel = sn.SnapshotView(Store(V3 / "store"), rec["version"]).panel()
    names = ua.without(readiness.snapshot(panel, panel.index[prev]), drop)
    return names, {"experiment": base_experiment, "version": rec["version"], "decision_day": prev}


def live_identity(a) -> dict:
    """Everything that decides a live experiment: route A's registration, the V3 code, the trusted baseline, the
    model, budget, time limit and mode (implementation audit r1 B8); a stand-in run is another experiment."""
    from product.arena_v3.delisted import gone_by
    from product.arena_v3.store import canonical, sha256_hex
    from product.daily_v2.official import required_etfs
    g1, g2 = v2()
    cfg = g2.load_config()
    strategies = forward_strategies()
    a6 = strategies["T0006"]
    route_version = sha256_hex(canonical({"spec": a6.spec_sha256, "plugin": a6.plugin_sha256,
                                          "table": a6.provenance["params_table_sha256"], "impl": g2.impl_sha(),
                                          "v3": code_digest()}))[:16]
    pool = g1.dev_pool()
    if len(pool) != REGISTERED_POOL_SIZE:
        raise SystemExit(f"POOL_SIZE: {len(pool)} != {REGISTERED_POOL_SIZE}")
    un = registered_unavailable(cfg, strategies=strategies, pool=pool)   # design §9.1: the objects used below
    de = registered_delisted(cfg, strategies=strategies, pool=pool, unavailable=un)                     # design §9.2
    baseline, source = live_baseline(cfg, a.start, a.baseline_experiment,
                                     drop=set(un["names"]) | gone_by(de["names"], a.start))
    config = {"route_version": route_version, "start": a.start, "purpose": "live", "availability": "contemporaneous",
              "panel": panel_source("provider", de),                                                      # design §9.4
              "unavailable": {"names": un["names"], "registry_sha256": un["registry_sha256"]},
              "delisted": {"names": de["names"], "registry_sha256": de["registry_sha256"]},
              "baseline_sha256": sha256_hex(canonical(baseline)), "baseline_source": source,
              "first_day_history": "the receipt's own panel; the baseline supplies only the readiness names",
              "strategies": {k: {"spec": v.spec_sha256, "plugin": v.plugin_sha256, "params": v.params,
                                 "schedule": v.schedule, "selection": v.provenance["selection"],
                                 "table": v.provenance["params_table_sha256"]} for k, v in strategies.items()},
              "pool_sha256": sha256_hex(canonical(sorted(pool.items()))), "pool_size": len(pool),
              "cfg_sha256": sha256_hex(canonical({k: cfg[k] for k in ("costs", "limits", "etf_menu", "initial_equity",
                                                                      "data_start", "sec_start", "gate_version")})),
              "required_etfs": required_etfs(cfg), "cutoff_rule": "22:00 America/New_York",
              "program_sha256": code_digest(), "model": "claude-opus-5-5", "reserve_usd": a.reserve,
              "minutes": a.minutes, "cap_usd": LIVE_CAP_USD, "mode": "stand_in" if a.stand_in else "real"}
    config_sha = sha256_hex(canonical(config))
    experiment = live_experiment_name(config)
    return {"cfg": cfg, "strategies": strategies, "route_version": route_version, "pool": pool,
            "baseline": baseline, "config": config, "config_sha": config_sha, "experiment": experiment,
            "root": V3 / "live" / experiment, "mode": config["mode"], "unavailable": un,
            "delisted": de, "effective_pool": ua_effective(pool, un)}


def _live_issuer(ident: dict):
    from product.arena_v3 import live
    from product.arena_v3.mission.issuance import Issuer
    from product.arena_v3.status import Anchors
    from product.arena_v3.store import Store
    return Issuer(ident["root"], Store(V3 / "store"), Anchors(V3 / "anchors"), ident["experiment"],
                  config_sha256=ident["config_sha"], program_sha256=ident["config"]["program_sha256"],
                  required_categories=live.CATEGORIES)


def _live_host(ident: dict, now=None):
    from datetime import UTC
    from product.arena_v3.mission import attempts as at
    from product.arena_v3.status import Anchors
    from product.arena_v3.store import Store
    return at.Host(ident["root"] / "routes" / "mission", Store(V3 / "store"), Anchors(V3 / "anchors"),
                   ident["experiment"], mode=ident["mode"], now=now or (lambda: datetime.now(UTC)))


def cmd_live_collect(a) -> dict:
    """Before the cutoff: the night's panel, macro rows, node file, archives and SEC map, bound by one receipt."""
    from product.arena_v3 import snapshot as sn
    from product.arena_v3.store import Store
    ident = live_identity(a)
    root, d = ident["root"], a.day
    cutoff = sn.cutoff_utc(d)
    started = datetime.now(UTC)
    if not started < sn.parse_ts(cutoff):
        raise SystemExit(f"AFTER_THE_CUTOFF: {d}")
    root.mkdir(parents=True, exist_ok=True)
    (root / "config.json").write_text(json.dumps(ident["config"], indent=1, default=str) + "\n")
    store = Store(V3 / "store")
    attempt = {"kind": "collect_attempt", "experiment": ident["experiment"], "day": d, "trigger": a.trigger,
               "started_at": sn.fmt_ts(started)}
    try:
        rec = _live_collect(a, ident, store, d, cutoff, started)
    except BaseException as exc:            # every attempt is recorded, a failed one too (design §9)
        _collect_attempt(root, attempt | {"finished_at": sn.fmt_ts(datetime.now(UTC)), "outcome": "failed",
                                          "reason": f"{type(exc).__name__}: {exc}"[:300]})
        raise
    _collect_attempt(root, attempt | {"finished_at": rec["finished_at"], "outcome": "receipt",
                                      "receipt": rec["receipt"], "proven_before_cutoff": rec["proven_before_cutoff"],
                                      "sec_ready": rec["sec"]["ready"]})
    return rec


def _collect_attempt(root: Path, row: dict) -> None:
    """Diagnostic attempts ledger of the live experiment (not anchored; the receipts are in the issuance chain)."""
    from product.arena_v3.status import ChainLedger
    ChainLedger(root / "collect-attempts.jsonl").append(row)


def _live_collect(a, ident: dict, store, d: str, cutoff: str, started: datetime) -> dict:
    import math
    from product.arena_v2 import regime
    from product.arena_v3 import live, snapshot as sn
    from product.arena_v3.sec import collect as col
    from product.daily_v2.official import prev_session, required_etfs
    from product.mcp import data_tools, settings
    from product.mcp.live.cache import SnapshotCache
    root = ident["root"]
    with installed_run_cache():             # prices and macro rows: this run's own downloads only
        late = [e for e in required_etfs(ident["cfg"])
                if d not in {r[0] for r in data_tools.get_price_history(e, start=prev_session(d), end=d)["rows"]}]
        if late:                            # checked before the panel build (about half an hour for 611 names)
            raise SystemExit(f"DAY_BARS_MISSING: {d}: required ETFs {late[:5]} have no bar yet")
        fetch = warmup_fetcher(ident["cfg"], d, pool=ident["effective_pool"], unavailable=ident["unavailable"],
                               delisted=ident["delisted"])
        panel = fetch(d)
        rows = regime.rows_through(d, root / "regime")
    if panel.calendar[-1] != d:
        raise SystemExit(f"PANEL_NOT_THROUGH_DAY: {panel.calendar[-1]}")
    k = panel.index[d]

    def bar(tk):
        a_ = panel.data.get(tk)
        return a_ is not None and all(math.isfinite(float(a_[f][k])) and float(a_[f][k]) > 0 for f in ("o", "c"))
    missing = [e for e in required_etfs(ident["cfg"]) if not bar(e)]
    if missing:
        stocks = [t for t in panel.tickers() if t not in panel.etfs]
        raise SystemExit(f"DAY_BARS_MISSING: {d}: required ETFs {missing[:5]}; stocks with the bar "
                         f"{sum(bar(t) for t in stocks)}/{len(stocks)}")
    if not regime.complete(rows.get(d)):
        raise SystemExit(f"REGIME_ROW_NOT_READY: {d}")
    cache_dir = Path(a.sec_cache_dir).resolve()
    if not _registered_sec_cache(cache_dir):
        raise SystemExit("CACHE_DIR_NOT_REGISTERED: a V3 collection cache or the measured SEC cache only")
    cache, ua = SnapshotCache(cache_dir), settings.sec_user_agent()
    pool = sorted(ident["pool"])
    sec = col.collect(store, pool, cutoff_utc=cutoff, workers=a.workers, expected_count=REGISTERED_POOL_SIZE,
                      structural=col.load_structural(),
                      make_client=lambda rec: col.RecordingSecClient(cache, user_agent=ua, request_budget=100_000,
                                                                     recorder=rec))
    report = {k: sec[k] for k in ("ready", "temporary", "by_source", "conflicts", "funds", "failures", "tickers",
                                  "structural", "started_at", "finished_at", "verdict", "expected_count")}
    cats = live.capture(store, panel=panel, regime_rows=rows, node_path=REPO / NODE_FILE, node_name=NODE_FILE,
                        archive_root=sn.HISTORY, sec_urls=sec["urls"], sec_report=report)
    finished = datetime.now(UTC)
    row, proof = _live_issuer(ident).receipt(decision_day=d, cutoff_utc=cutoff, started_at=sn.fmt_ts(started),
                                             finished_at=sn.fmt_ts(finished), categories=cats)
    rec = {"day": d, "receipt": row["sha256"], "persisted_at": proof["persisted_at"], "cutoff_utc": cutoff,
           "proven_before_cutoff": sn.parse_ts(proof["persisted_at"]) < sn.parse_ts(cutoff),
           "sec": {k: sec[k] for k in ("ready", "temporary", "by_source", "conflicts", "funds")},
           "basis_shifted": fetch.shifted, "sec_urls": len(sec["urls"]), "seconds": round((finished - started).total_seconds(), 1),
           "finished_at": sn.fmt_ts(finished), "trigger": a.trigger, "experiment": ident["experiment"]}
    (root / "receipts").mkdir(exist_ok=True)
    (root / "receipts" / f"{d}.json").write_text(json.dumps(rec, indent=1) + "\n")
    return rec


def _b_names(ident: dict):
    """Route B's names to check on a live day (holdings need high and low too): from B's last settled day
    (implementation audit r1 B6)."""
    from product.arena_v3.store import Store
    store = Store(V3 / "store")

    def names(_d: str):
        days = _live_host(ident).b_days()
        if not days:
            return set(), set()
        obj = store.get_json(days[-1]["object"])
        held = {p["ticker"] for p in obj["state"]["positions"]}
        must = {o["ticker"] for o in obj["state"]["pending"]} | {q["ticker"] for q in obj["queued"]}
        return must, held
    return names


def _live_rvs(ident: dict) -> dict:
    from product.arena_v3.mission import rehearsal as rh
    c = ident["config"]
    return rh.route_versions(rh.ROUTES, model=c["model"], reserve_usd=c["reserve_usd"], minutes=c["minutes"],
                             program_sha256=c["program_sha256"], mode=c["mode"], purpose="live")


def cmd_live_run(a) -> dict:
    """Between the cutoff and the next open: freeze from the receipt, issue, then launch B, C, D on the real clock.
    One recovered ledger view first; every earlier planned day must be settled before route A freezes this one
    (r2 N3). Failure branches: no receipt or a stopped cycle (no version: a protected plan without a version, every
    route DATA_NOT_READY, the live experiment ends), research not ready or issuance refused (route A runs; B, C, D
    DATA_NOT_READY; B's day settles with an empty queue)."""
    from product.arena.clock import sessions
    from product.arena_v3 import daily, live, snapshot as sn
    from product.arena_v3.mission import issuance as iz, rehearsal as rh
    from product.arena_v3.sec import collect as col
    from product.arena_v3.status import Anchors
    from product.arena_v3.store import Store
    from product.daily_v2.official import prev_session, required_etfs
    from product.harness_v2.runner import decider_factory
    mode, approved = _mode(a) if a.sessions else ("stand_in" if a.stand_in else "real", False)
    ident = live_identity(a)
    root, d, exp = ident["root"], a.day, ident["experiment"]
    if _planned_live_day(d) and not (a.sessions and a.plan):
        raise SystemExit(f"PLANNED_LIVE_DAY: {d}: run it with --sessions --plan")
    if a.sessions:
        plan = registered_plan(a.plan)["plan"]
        _check_plan_run(plan, mode=mode, reserve=a.reserve, minutes=a.minutes)
        if d not in plan["live"]:
            raise SystemExit(f"NOT_IN_PLAN: {d}")
    store, anchors, iss = Store(V3 / "store"), Anchors(V3 / "anchors"), _live_issuer(ident)
    cutoff, nopen = sn.cutoff_utc(d), iz.next_open_utc(d)
    if not sn.parse_ts(cutoff) <= datetime.now(UTC) < sn.parse_ts(nopen):
        raise SystemExit(f"OUTSIDE_THE_NIGHT: {d}")         # refused before any binding (confirmation-2 D3)
    host = _live_host(ident)
    host.ensure()
    unsettled = sorted(p["day"] for p in host.plans() if p.get("version") is not None and p["day"] < d
                       and p["day"] not in {r["day"] for r in host.b_days()})
    if unsettled:
        raise SystemExit(f"PRIOR_LIVE_DAY_UNSETTLED: {unsettled}: run live-settle first")
    rvs = _live_rvs(ident)
    unl = dict(store=store, root=root / "routes", anchors=anchors, experiment=exp, day=d, mode=ident["mode"],
               route_versions_=rvs, now=lambda: datetime.now(UTC), rehearsal_plan=a.plan if a.sessions else None)
    receipts = iss.proven_receipts(d, cutoff)
    rinp = {}

    def receipt_inputs(day: str):
        if day not in rinp:
            rinp[day] = live.ReceiptInputs(store, iss, receipts[-1], day)
        return rinp[day]
    ctx = daily.Context(experiment=exp, purpose="live", availability="contemporaneous", start=a.start,
                        strategies=ident["strategies"], route_a="T0006", route_version=ident["route_version"],
                        config_sha256=ident["config_sha"], cfg=ident["cfg"], pool=sorted(ident["effective_pool"]),
                        delisted=ident["delisted"]["names"],
                        required_etfs=required_etfs(ident["cfg"]), decider_factory=decider_factory(True),
                        store=store, root=root, anchors=anchors, now=lambda: datetime.now(UTC),
                        baseline_snapshot=ident["baseline"], issuer=iss,
                        receipt_inputs=receipt_inputs if receipts else None, other_names=_b_names(ident))
    accepted = [v["decision_day"] for v in daily.accepted_versions(ctx)]
    prior = [x for x in sessions(a.start, prev_session(d))[0]] if d != a.start else []
    if [x for x in accepted if x != d] != prior:
        raise SystemExit(f"LIVE_GAP: accepted {accepted[-3:]} but the live days before {d} are {prior[-3:]}; "
                         "a missed live day ends this live experiment (start a new one)")
    if a.sessions:
        assign_live(a.plan, exp, d, config=ident["config"])   # before anything of this night is written
    if not receipts:
        daily.record_not_ready(ctx, d, "NO_PROVEN_RECEIPT")
        rh.register_unlaunched(reason="NO_PROVEN_RECEIPT", **unl)
        return {"day": d, "experiment": exp, "state": "DATA_NOT_READY", "reason": "NO_PROVEN_RECEIPT",
                "note": "no version: the live experiment ends after this day"}
    out = daily.run(ctx, prior + [d])
    res = {"day": d, "experiment": exp, "receipt": receipts[-1],
           "daily": {k: out.get(k) for k in ("stopped", "issued", "not_issued")}}
    versions = daily.accepted_versions(ctx)
    if d not in [v["decision_day"] for v in versions]:
        rh.register_unlaunched(reason=f"A_STOPPED: {out.get('stopped')}"[:300], **unl)
        return res | {"state": "DATA_NOT_READY", "note": "no version: the live experiment ends after this day"}
    not_ready = None
    try:
        res["version"] = daily.issue_accepted(ctx, d)["version"]
    except Exception as exc:  # noqa: BLE001 - recorded: the version stays route A's only
        not_ready = f"ISSUANCE: {type(exc).__name__}: {exc}"[:300]
    readiness = receipt_inputs(d).research_readiness(pool=sorted(ident["pool"]), expected_count=REGISTERED_POOL_SIZE,
                                                     required_etfs=required_etfs(ident["cfg"]),
                                                     structural=col.load_structural())
    res["research_readiness"] = readiness
    if not_ready is None and not readiness["ready"]:
        not_ready = f"RESEARCH_NOT_READY: {readiness['problems'][:5]}"[:300]
    if not a.sessions and not_ready is None:
        return res
    g1, g2 = v2()
    launch = rh.launch_day(store=store, root=root / "routes", anchors=anchors, experiment=exp, versions=versions,
                           day=d, strategy=ident["strategies"]["T0006"], cfg=ident["cfg"],
                           decider_factory=decider_factory(True), start=a.start,
                           universe=mission_universe(ident, d), sec_urls=None, mode=mode, approved=approved, reserve_usd=a.reserve, minutes=a.minutes,
                           cap_usd=LIVE_CAP_USD, program_sha256=ident["config"]["program_sha256"],
                           formal={"issuance_root": str(root), "anchors_root": str(V3 / "anchors"),
                                   "config_sha256": ident["config_sha"], "purpose": "live"},
                           issuer=iss, host_now=lambda: datetime.now(UTC), not_ready=not_ready,
                           rehearsal_plan=a.plan if a.sessions else None,
                           isolation=_isolation(a.plan) if a.sessions else None)
    return res | {"not_ready": not_ready, "launch": launch["results"]}


def cmd_live_settle(a) -> dict:
    """After the open: from the protected plan, every route-day's terminal, route B's queue and the rows; a day
    live-run never reached gets a plan without a version and settles as MISSED under the same route identities,
    never on a simulated clock (r2 N3)."""
    from product.arena_v3 import daily
    from product.arena_v3.mission import rehearsal as rh
    from product.arena_v3.status import Anchors
    from product.arena_v3.store import Store
    from product.daily_v2.official import required_etfs
    from product.harness_v2.runner import decider_factory
    ident = live_identity(a)
    root, d, exp = ident["root"], a.day, ident["experiment"]
    store, anchors = Store(V3 / "store"), Anchors(V3 / "anchors")
    from product.arena_v3 import snapshot as sn
    from product.arena_v3.mission import issuance as iz
    if datetime.now(UTC) < sn.parse_ts(iz.next_open_utc(d)):
        raise SystemExit(f"BEFORE_THE_OPEN: {d}")                # nothing is written before the open (C3)
    if _planned_live_day(d) and not a.plan:
        raise SystemExit(f"PLANNED_LIVE_DAY: {d}: settle it with --plan")
    host = _live_host(ident)
    host.ensure()
    have = host.plan(d)
    if have is not None and have.get("rehearsal_plan") != a.plan:
        raise SystemExit(f"PLAN_OF_ANOTHER_REHEARSAL: {d}: settle with the plan the day ran under")
    if a.plan:
        plan = registered_plan(a.plan)["plan"]
        _check_plan_run(plan, mode=ident["mode"], reserve=a.reserve, minutes=a.minutes)
        if d not in plan["live"]:
            raise SystemExit(f"NOT_IN_PLAN: {d}")
        assign_live(a.plan, exp, d, config=ident["config"])   # this experiment owns the day, or the call stops
    if have is None:
        rh.register_unlaunched(store=store, root=root / "routes", anchors=anchors, experiment=exp, day=d,
                               mode=ident["mode"], route_versions_=_live_rvs(ident), reason="NOT_RUN",
                               now=lambda: datetime.now(UTC), data_failure=False, rehearsal_plan=a.plan)
    ctx = daily.Context(experiment=exp, purpose="live", availability="contemporaneous", start=a.start,
                        strategies=ident["strategies"], route_a="T0006", route_version=ident["route_version"],
                        config_sha256=ident["config_sha"], cfg=ident["cfg"], pool=sorted(ident["effective_pool"]),
                        delisted=ident["delisted"]["names"],
                        required_etfs=required_etfs(ident["cfg"]), decider_factory=decider_factory(True),
                        store=store, root=root, anchors=anchors, now=lambda: datetime.now(UTC),
                        baseline_snapshot=ident["baseline"], issuer=_live_issuer(ident))
    out = rh.settle_day(store=store, root=root / "routes", anchors=anchors, experiment=exp,
                        versions=daily.accepted_versions(ctx), strategy=ident["strategies"]["T0006"],
                        cfg=ident["cfg"], decider_factory=decider_factory(True), start=a.start, day=d,
                        mode=ident["mode"], opener_now=lambda: datetime.now(UTC), kind="live")
    return {"day": d, "rows": out["rows"]}


SHARED_SOURCES = ("product/arena", "product/arena_v2")


def code_digest() -> str:
    """V3 implementation digest: every arena_v3 source (subpackages included), the prompts and method sources, the
    Mission server and this script (V3-1 widened it from the top-level modules); and the shared day-cycle modules it
    calls - calendar, readiness, tape continuation, engine, accounts, regime, forward fetch - which no frozen
    registration covers (design §9.4; audit r1 A3)."""
    h = hashlib.sha256()
    root = REPO / "product" / "arena_v3"
    files = sorted(p for p in root.rglob("*") if p.is_file() and p.suffix in (".py", ".md", ".json")
                   and "__pycache__" not in p.parts)
    files += [p for d in SHARED_SOURCES for p in sorted((REPO / d).glob("*.py"))]
    for p in files + [REPO / "product" / "mcp" / "mission_server.py", Path(__file__).resolve()]:
        h.update(p.relative_to(REPO).as_posix().encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="harness-v3")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("diff")
    p.add_argument("--trial", action="append", default=None)
    p.add_argument("--no-sandbox", action="store_true")
    p = sub.add_parser("measure")
    p.add_argument("--no-sandbox", action="store_true")
    p = sub.add_parser("warmup")
    p.add_argument("--start", default="2026-12-01")
    p.add_argument("--target")
    p = sub.add_parser("rehearsal-prepare")
    p.add_argument("--start", default="2026-10-20")
    p.add_argument("--target", default="2026-11-30")
    p = sub.add_parser("sec-collect")
    p.add_argument("--experiment", required=True)
    p.add_argument("--since", default=None, help="text window start (default: TEXT_DAYS before the first cutoff)")
    p.add_argument("--workers", type=int, default=4)
    p.add_argument("--cache-dir", help="a V3 collection cache to continue (stable documents are not read again)")
    p = sub.add_parser("rehearsal-plan")
    p.add_argument("--experiment", required=True)
    p.add_argument("--live-days", required=True, help="three XNYS sessions, comma separated")
    p.add_argument("--reserve", type=float, default=5.0)
    p.add_argument("--minutes", type=float, default=90.0)
    p.add_argument("--stand-in", action="store_true")
    p = sub.add_parser("cli-probe")
    p.add_argument("--plan", required=True)
    p.add_argument("--stand-in", action="store_true")
    p.add_argument("--approved", action="store_true")
    p = sub.add_parser("rehearsal-day")
    p.add_argument("--plan", required=True, help="the registered plan's digest")
    p.add_argument("--experiment", required=True)
    p.add_argument("--day", required=True)
    p.add_argument("--reserve", type=float, default=5.0)
    p.add_argument("--minutes", type=float, default=90.0)
    p.add_argument("--stand-in", action="store_true", help="the repository stand-in CLI (no model)")
    p.add_argument("--approved", action="store_true")
    p = sub.add_parser("rehearsal-report")
    p.add_argument("--plan", required=True, help="the registered plan's digest")
    for name in ("live-collect", "live-run", "live-settle"):
        p = sub.add_parser(name)
        p.add_argument("--start", required=True, help="the live experiment's first day")
        p.add_argument("--baseline-experiment", required=True, help="V3 experiment holding the session before start")
        p.add_argument("--day", required=True)
        p.add_argument("--reserve", type=float, default=5.0, help="per route-day budget (part of the identity)")
        p.add_argument("--minutes", type=float, default=90.0, help="session time limit (part of the identity)")
        p.add_argument("--stand-in", action="store_true", help="a stand-in experiment (another identity)")
        if name == "live-collect":
            p.add_argument("--sec-cache-dir", default=".local/runs/harness-v3-sec-measure/cache")
            p.add_argument("--workers", type=int, default=4)
            p.add_argument("--trigger", default="manual", help="manual | scheduled (recorded with the receipt)")
        if name == "live-run":
            p.add_argument("--sessions", action="store_true", help="launch B, C, D after the version is issued")
            p.add_argument("--approved", action="store_true")
        if name in ("live-run", "live-settle"):
            p.add_argument("--plan", help="the registered plan's digest (required with --sessions)")
    a = ap.parse_args(argv)
    if a.cmd == "diff":
        a.trial = a.trial or ["T0006", "T0005"]
        out = cmd_diff(a)
    elif a.cmd == "measure":
        out = cmd_measure(a)
    elif a.cmd == "warmup":
        out = cmd_warmup(a)
    elif a.cmd == "rehearsal-prepare":
        out = route_a_experiment(a.start, a.target, "rehearsal")
    elif a.cmd == "sec-collect":
        out = cmd_sec_collect(a)
    elif a.cmd == "rehearsal-plan":
        out = cmd_rehearsal_plan(a)
    elif a.cmd == "cli-probe":
        out = cmd_cli_probe(a)
    elif a.cmd == "rehearsal-day":
        out = cmd_rehearsal_day(a)
    elif a.cmd == "live-collect":
        out = cmd_live_collect(a)
    elif a.cmd == "live-run":
        out = cmd_live_run(a)
    elif a.cmd == "live-settle":
        out = cmd_live_settle(a)
    else:
        out = cmd_rehearsal_report(a)
    print(json.dumps(out, ensure_ascii=False, indent=1, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())

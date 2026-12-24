"""Mission days: launch, settle, route B's replay and the rehearsal report (design harness-v3-mission.md §8, §9, §11;
implementation audit r1 B6, B7, B8, B11, B14).

A day is two steps, both through the host's protected ledgers (never a loose file):
- `launch_day` (after the cutoff): the version (formal for live days), the public input, route B's pre-queue state
  replayed from settled days, B's own execution check (names B holds or has queued need the day's bars), one budget
  reservation for all routes, one preregistration per route (route version = digest of everything that defines the
  route), the day plan, then B, C and D in parallel; `launch.json` is only a diagnostic copy.
- `settle_day` (at or after the next open from the XNYS calendar): terminals on the open cross-section, B's queue
  from the attempt the OK terminal names, the three queue simulations, B's settled day and the report rows, each
  exactly once.
`replay_b` rebuilds B's account from the start: a planned day must have been settled (never silently empty); a day
without a plan queues nothing for B by rule (held positions and orders run as usual).
`report` takes the registered plan (10 historical days, 3 live days, routes B, C, D: 39 keys) and the protected rows;
duplicates, unknown keys and rows of another mode are refused, a missing key counts as a failed route-day.
"""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from product.arena_v2 import regime
from product.arena_v3 import snapshot as sn
from product.arena_v3.mission import visible
from product.arena_v3.mission.route_b import RankedEngine
from product.arena_v3.store import Store, canonical, sha256_hex
from product.harness_v2.data import day_payload2, market_states
from product.arena_v2.accounts import day_record2
from product.harness_v2.engine import Costs2, Policy2
from product.harness_v2.evaluate import make_elig, state_elig

PLANNED_DAYS, ROUTES = 13, ("B", "C", "D")
MODEL = "claude-opus-5-5"


class DayError(RuntimeError):
    pass


def replay_b(store: Store, versions: Sequence[Mapping[str, Any]], *, strategy: Any, cfg: Mapping[str, Any],
             decider_factory: Callable[..., Any], start: str, b_days: Mapping[str, Sequence[Mapping[str, Any]]],
             planned: set[str], until: str) -> tuple[RankedEngine, list[dict], Any]:
    """The engine stopped at `until`'s decision boundary, the day records before it, and the open plugin host
    (the caller closes it). `b_days`: day -> B's settled queue input; `planned`: days with a launch plan."""
    last = sn.SnapshotView(store, versions[-1]["version"])
    panel = last.panel()
    states = market_states(panel, state_elig(panel), regime.snapshot(last.regime(), panel.calendar))
    tape = {v["decision_day"]: sn.SnapshotView(store, v["version"]).tape("T0006")["signals"] for v in versions}
    elig = make_elig(panel, strategy.spec, cfg)
    dec = decider_factory(strategy.source, panel.sector, sorted(panel.etfs), panel.T)
    eng = RankedEngine(panel, elig, Policy2.from_spec(strategy.spec, cfg), Costs2.from_config(cfg, 1.0), dec,
                       strategy_id=strategy.spec["strategy_id"], version=int(strategy.spec["version"]),
                       params_by_version=strategy.params, schedule=strategy.schedule,
                       initial_equity=float(cfg["initial_equity"]), mode="forward",
                       payload_fn=lambda k: day_payload2(panel, elig, k, states), tape=tape)
    recs = []
    s, u = panel.index[start], panel.index[until]
    for k in range(0, s):
        eng.feed(k)
    for k in range(s, u):
        d = panel.calendar[k]
        if d in planned and d not in b_days:
            dec.close()
            raise DayError(f"UNSETTLED_PRIOR_DAY: {d}")         # never a silent empty queue (B11)
        n0 = len(eng.order_log)
        eng.step_until_queue(k)
        eng.finish_queue(k, b_days.get(d, []))
        recs.append(day_record2(eng, k, eng.order_log[n0:]))
    eng.step_until_queue(u)
    return eng, json.loads(canonical(recs)), dec


def account_from(state: Mapping[str, Any]) -> dict:
    """Route B's private account from the engine's pre-queue state (positions carry ids the validator knows), as a
    model may see it (`visible.account`); the state and its digest keep the engine's own values."""
    return visible.account(state)


class SimClock:
    """The rehearsal's host clock: 30 minutes after the cutoff plus the real time elapsed since the start."""

    def __init__(self, cutoff_utc: str):
        import time as _t
        from datetime import timedelta
        self._t, self.base = _t, sn.parse_ts(cutoff_utc) + timedelta(minutes=30)
        self.t0 = _t.monotonic()

    def __call__(self):
        from datetime import timedelta
        return self.base + timedelta(seconds=self._t.monotonic() - self.t0)


def route_version(route: str, **parts: Any) -> str:
    """Everything that defines a route: model, prompt registration, server implementation (which fixes the tool
    schemas), budget, time limit, program, mode and purpose (implementation audit r1 B8)."""
    return f"{route}-{sha256_hex(canonical(dict(parts, route=route)))[:16]}"


def route_versions(routes: Sequence[str], *, model: str, reserve_usd: float, minutes: float, program_sha256: str,
                   mode: str, purpose: str) -> dict[str, str]:
    """The route versions of an experiment, computable without a day or a version: launched, not launched and
    missed route-days of the same route share one acceptance identity (implementation audit r2 N3)."""
    from product.arena_v3.mission import prompts
    from product.mcp import mission_server as ms
    impl = ms.impl_digest()
    return {r: route_version(r, model=model, prompt=prompts.render(r)["registration"]["sha256"], impl=impl,
                             reserve_usd=reserve_usd, minutes=minutes, program=program_sha256, mode=mode,
                             purpose=purpose) for r in routes}


def b_execution_problems(panel: Any, day: str, state: Mapping[str, Any]) -> list[str]:
    """Names route B holds or has queued need the day's open and close (held ones also high and low) in the version
    (implementation audit r1 B6)."""
    import math
    k = panel.index[day]
    held = {p["ticker"] for p in state.get("positions", [])}
    names = held | {o["ticker"] for o in state.get("pending", [])}
    out = []
    for tk in sorted(names):
        a = panel.data.get(tk)
        need = ("o", "h", "l", "c") if tk in held else ("o", "c")
        if a is None or any(not (math.isfinite(float(a[f][k])) and float(a[f][k]) > 0) for f in need):
            out.append(tk)
    return out


@contextmanager
def day_run_lock(root, day: str):
    """One live run of a historical day's entry at a time (implementation audit confirmation-2 D5): an OS file lock
    held from the plan check through the launch and the settling; a second entry while the first still runs is
    refused (never settles early on the simulated open), and the lock goes away with the process that held it, so a
    stopped run is resumed from the same entry. Yields the lock's descriptor: every admitted route keeps a duplicate
    of it until it ends, so the day stays locked while any route can still run, even when the entry itself was
    interrupted out of its cleanup (R1 confirmation)."""
    d = Path(root) / "mission" / "running"
    d.mkdir(parents=True, exist_ok=True)
    fh = open(d / f"{day}.lock", "a")
    try:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DayError(f"DAY_IN_PROGRESS: {day}") from None
        yield fh.fileno()
    finally:
        fh.close()                                     # no LOCK_UN: a route's duplicate keeps the lock alive


def rehearse_day(**kw: Any) -> dict[str, Any]:
    """One historical rehearsal day: launch on the simulated clock, then settle at the (simulated) open. Resumable
    from this same entry (confirmation N2): when the day's plan already exists (an earlier run stopped after the
    launch), nothing is reserved or launched again - the day goes straight to settling from its protected records,
    and an attempt left without a closeout settles as failed on the open cross-section. The whole entry holds the
    day's run lock (confirmation-2 D5)."""
    with day_run_lock(kw["root"], kw["day"]) as fd:
        return _rehearse_day(day_lock_fd=fd, **kw)


def _rehearse_day(**kw: Any) -> dict[str, Any]:
    from product.arena_v3.mission import attempts as at
    host = at.Host(Path(kw["root"]) / "mission", kw["store"], kw["anchors"], kw["experiment"],
                   mode=kw.get("mode", "stand_in"))
    host.ensure()
    plan = host.plan(kw["day"])
    if plan is None:
        launch_day(**kw)
    elif plan.get("rehearsal_plan") != kw.get("rehearsal_plan"):
        raise DayError(f"PLAN_OF_ANOTHER_REHEARSAL: {kw['day']}")
    keep = ("store", "root", "anchors", "experiment", "versions", "strategy", "cfg", "decider_factory", "start",
            "day", "mode")
    return settle_day(opener_now=None, kind="historical", **{k: kw[k] for k in keep if k in kw})


def launch_day(*, store: Store, root, anchors, experiment: str, versions: Sequence[Mapping[str, Any]], day: str,
               strategy: Any, cfg: Mapping[str, Any], decider_factory: Callable[..., Any], start: str,
               universe: Mapping[str, Sequence[str]], sec_urls: str | None, routes: Sequence[str] = ROUTES,
               mode: str = "stand_in", approved: bool = False, model: str = MODEL, reserve_usd: float = 5.0,
               minutes: float = 90.0, cap_usd: float = PLANNED_DAYS * len(ROUTES) * 5.0,
               program_sha256: str = "", formal: Mapping[str, Any] | None = None, issuer: Any = None,
               host_now: Callable[[], Any] | None = None, not_ready: str | None = None,
               rehearsal_plan: str | None = None, isolation: Mapping[str, Any] | None = None,
               day_lock_fd: int | None = None) -> dict[str, Any]:
    """Launch one day's routes (see the module docstring). Historical days: the host on the simulated clock; live
    days (`formal`): the version read formally through `issuer`, its SEC map taken from the issued receipts, the
    host on the real clock. `not_ready` (the night's research data or the issuance failed): no session starts, every
    route records DATA_NOT_READY, and the plan is still registered so route B's day settles with an empty queue
    (design §9; implementation audit r1 B6)."""
    import threading
    import time as _t
    from datetime import UTC, datetime, timedelta
    from product.arena.clock import next_session, sessions
    from product.arena_v3.mission import attempts as at, inputs, issuance as iz, launcher as ln, prompts
    from product.mcp import mission_server as ms
    import math
    root = Path(root)
    routes = list(routes)
    if not routes or len(set(routes)) != len(routes) or not set(routes) <= set(ROUTES):
        raise DayError(f"ROUTES_INVALID: {routes}")
    for name, x in (("reserve_usd", reserve_usd), ("minutes", minutes), ("cap_usd", cap_usd)):
        if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0:
            raise DayError(f"LIMIT_INVALID: {name}")
    if mode == "real" and sorted(routes) != sorted(ROUTES):
        raise DayError("ROUTES_FIXED: a real day runs exactly B, C and D (subsets only in stand-in mode)")
    vmap = {v["decision_day"]: v for v in versions}
    if day not in vmap:
        raise DayError(f"NO_VERSION: {day}")
    version = vmap[day]["version"]
    if formal is not None and not_ready is None:
        if issuer is None:
            raise DayError("FORMAL_NEEDS_ISSUER")
        view = sn.SnapshotView(store, version, formal=True, issuer=issuer,
                               expected=formal_expected(formal, experiment, day))
        issued_sec = issuer.receipt_categories(version).get("sec")
        if sec_urls not in (None, issued_sec):
            raise DayError("SEC_MAP_NOT_ISSUED: a formal session reads the SEC map of its issued receipts only")
        sec_urls = issued_sec
    else:
        view = sn.SnapshotView(store, version)            # not ready: read for B's mechanics only, never a model
        if formal is not None:
            sec_urls = None
    nxt = next_session(day)
    next_open = iz.next_open_utc(day)
    public = inputs.public(view, experiment=experiment, next_open_utc=next_open, exec_day=nxt)
    pub_sha = store.put_json(public)
    clock = SimClock(view.manifest["cutoff_utc"]) if host_now is None else host_now
    host = at.Host(root / "mission", store, anchors, experiment, mode=mode, now=clock)
    host.ensure()                                                  # one recovered ledger view first (r2 N3)
    if host.plan(day) is not None:
        raise DayError(f"DAY_ALREADY_LAUNCHED: {day}")
    eng, _recs, dec = replay_b(store, [v for v in versions if v["decision_day"] <= day], strategy=strategy, cfg=cfg,
                               decider_factory=decider_factory, start=start,
                               b_days={r["day"]: r["queued"] for r in host.b_days()},
                               planned={p["day"] for p in host.plans() if p.get("version") is not None}, until=day)
    try:
        b_state, b_sha = eng.pre_queue_state(), eng.state_digest()
    finally:
        dec.close()
    after = [d for d in sessions(nxt, (datetime.fromisoformat(nxt) + timedelta(days=40)).date().isoformat())[0]][:12]
    privs = {r: store.put_json(inputs.private(r, account=account_from(b_state) if r == "B"
                                              else inputs.empty_account(), budget={"usd": reserve_usd},
                                              experiment=experiment, version=version, decision_day=day,
                                              b_state_sha256=b_sha))
             for r in routes}
    # route versions first: they name the acceptance keys of launched and not launched routes alike
    rendered = {r: prompts.render(r) for r in routes}
    probe_dir = root / "runs" / day / "probe"
    probe_dir.mkdir(parents=True, exist_ok=True)
    b_state_obj = store.put_json(b_state)
    probe_cfg = {"schema": "mission_config/v1", "experiment": experiment, "route": routes[0], "route_version": "probe",
                 "decision_day": day, "cutoff_utc": view.manifest["cutoff_utc"], "next_open_utc": next_open,
                 "attempt_id": "probe", "version": version, "input": {"public": pub_sha, "private": privs[routes[0]]},
                 "universe": {k: sorted(v) for k, v in universe.items()}, "sessions_after": after,
                 "sec_urls": sec_urls, "b_state": b_state_obj, "b_state_sha256": b_sha,
                 **({"formal": dict(formal)} if formal is not None else {})}
    schemas = ms.tool_schemas(ms.build(ms.Mission(store, probe_dir, store.put_json(probe_cfg)))) \
        if not_ready is None else []
    impl = ms.impl_digest()
    rvs = route_versions(routes, model=model, reserve_usd=reserve_usd, minutes=minutes, program_sha256=program_sha256,
                         mode=mode, purpose=(formal or {}).get("purpose", "rehearsal"))
    run = list(routes)
    if not_ready is not None:
        host.event("data_not_ready", route="*", decision_day=day, reason=not_ready)
        run = []
    # the whole day's budget for every registered route first, then route-level data checks: a missing name for B
    # never lets C and D start on a budget that could not have held all three (implementation audit r2 B8)
    if run and host.reserve(day=day, routes=run, per_route_usd=reserve_usd, cap_usd=cap_usd) is None:
        run = []                                                   # budget paused for every route of the day
    problems = b_execution_problems(view.panel(), day, b_state) if "B" in run else []
    if problems:
        host.event("data_not_ready", route="B", decision_day=day, reason=f"B_EXECUTION_DATA: {problems[:5]}")
        run.remove("B")
    plans: dict[str, Any] = {}
    for r in run:
        aid = host.new_attempt_id()
        rundir = root / "runs" / day / f"{r}-{aid}"
        rundir.mkdir(parents=True)
        mcfg = dict(probe_cfg, route=r, route_version=rvs[r], attempt_id=aid,
                    input={"public": pub_sha, "private": privs[r]})
        sha = store.put_json(mcfg)
        row = host.preregister(attempt_id=aid, route=r, route_version=rvs[r], decision_day=day, version=version,
                               mission_config=sha, input_public=pub_sha, input_private=privs[r],
                               prompt_sha256=rendered[r]["registration"]["sha256"], tools_sha256=sha256_of(schemas),
                               model=model, reserve_usd=reserve_usd, rundir=str(rundir), impl_sha256=impl)
        plans[r] = ln.Plan(attempt=row, store_root=store.root, rundir=rundir, prompt=rendered[r]["text"],
                           message=f"Decision day {day}. Begin with get_mission_input.", model=model,
                           reserve_usd=reserve_usd, tools=[s["name"] for s in schemas],
                           schema_sha256=sha256_of(schemas), next_open_utc=next_open,
                           deadline_utc=datetime.now(UTC) + timedelta(minutes=minutes), mode=mode, approved=approved,
                           impl_sha256=impl, isolation=dict(isolation) if isolation else None)
    plan_row = host.register_plan({
        "day": day, "version": version, "public": pub_sha, "next_open_utc": next_open,
        "b_state": b_state, "b_state_sha256": b_sha, "routes_all": routes, "route_versions": rvs,
        "routes": {r: {"attempt_id": p.attempt["attempt_id"], "rundir": str(p.rundir),
                       "mission_config": p.attempt["mission_config"]} for r, p in plans.items()},
        "registrations": {r: store.put_json(rendered[r]["registration"]) for r in routes},
        "formal": dict(formal) if formal is not None else None, "program_sha256": program_sha256,
        "rehearsal_plan": rehearsal_plan})
    results: dict[str, dict] = {}
    # a route runs only once this thread has admitted it, after its start returned; an interrupt anywhere (even
    # inside a start) leaves every unadmitted route unable to run, and every admitted one is waited for, so the
    # entry and the day's run lock outlive every route that can run (implementation audit confirmation-3 AD1,
    # minimal check R1)
    admitted = {r: False for r in plans}
    woken = {r: threading.Event() for r in plans}
    held: dict[str, int] = {}

    def go(r: str) -> None:
        woken[r].wait()
        try:
            if not admitted[r]:
                return
            t0 = _t.monotonic()
            try:
                results[r] = ln.run(host, plans[r])
            except Exception as exc:  # noqa: BLE001 - recorded; the route-day settles as failed
                results[r] = {"error": f"{type(exc).__name__}: {exc}", "seconds": _t.monotonic() - t0}
        finally:
            fd = held.pop(r, None)
            if fd is not None:
                os.close(fd)                          # this route no longer keeps the day locked
    threads = {r: threading.Thread(target=go, args=(r,)) for r in plans}
    try:
        for r, t in threads.items():
            t.start()
            if day_lock_fd is not None:
                held[r] = os.dup(day_lock_fd)         # handed over before the admission (R1 confirmation)
            admitted[r] = True
            woken[r].set()
        for t in threads.values():
            t.join()
    finally:
        while True:                                   # a further interrupt here restarts the cleanup, never skips it
            try:
                for r in threads:
                    woken[r].set()                    # unadmitted routes wake and return without running
                for r, t in threads.items():
                    if admitted[r]:
                        t.join()
                break
            except BaseException:  # noqa: BLE001
                continue
    launch = {"schema": "route_day_launch/v1", "plan_row": plan_row["sha256"], "day": day,
              "results": json.loads(canonical(results))}
    (root / "runs" / day / "launch.json").write_text(json.dumps(launch, indent=1, sort_keys=True) + "\n")
    return launch


def probe_plan(*, store: Store, root, experiment: str, version: str, day: str,
               universe: Mapping[str, Sequence[str]], sec_urls: str | None, mode: str, approved: bool,
               model: str = MODEL, setting_sources: str = "") -> Any:
    """A locked route-C session over a stored version for the isolation probe: the server starts and lists its
    tools, no release is ever written, the launcher kills the session at its init event."""
    from datetime import UTC, datetime
    from product.arena.clock import next_session
    from product.arena_v3.mission import inputs, issuance as iz, launcher as ln, prompts
    from product.mcp import mission_server as ms
    view = sn.SnapshotView(store, version)
    rundir = Path(root) / "probes" / datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    rundir.mkdir(parents=True)
    pub = store.put_json(inputs.public(view, experiment=experiment, next_open_utc=iz.next_open_utc(day),
                                       exec_day=next_session(day)))
    priv = store.put_json(inputs.private("C", account=inputs.empty_account(), budget={"usd": 0.5},
                                         experiment=experiment, version=version, decision_day=day))
    cfg = {"schema": "mission_config/v1", "experiment": experiment, "route": "C", "route_version": "probe",
           "decision_day": day, "cutoff_utc": view.manifest["cutoff_utc"], "next_open_utc": iz.next_open_utc(day),
           "attempt_id": "probe", "version": version, "input": {"public": pub, "private": priv},
           "universe": {k: sorted(v) for k, v in universe.items()}, "sessions_after": [], "sec_urls": sec_urls}
    sha = store.put_json(cfg)
    (rundir / "schema").mkdir()
    server = ms.build(ms.Mission(store, rundir / "schema", sha))
    schemas = ms.tool_schemas(server)
    return ln.Plan(attempt={"attempt_id": "probe", "mission_config": sha}, store_root=store.root, rundir=rundir,
                   prompt=prompts.render("C")["text"], message="Isolation probe.", model=model, reserve_usd=0.5,
                   tools=[x["name"] for x in schemas], schema_sha256=sha256_of(schemas),
                   next_open_utc=iz.next_open_utc(day), deadline_utc=datetime.now(UTC), mode=mode, approved=approved,
                   impl_sha256=ms.impl_digest(), setting_sources=setting_sources, tool_texts=ms.tool_texts(server))


def formal_expected(formal: Mapping[str, Any], experiment: str, day: str) -> dict:
    return {"experiment": experiment, "config_sha256": formal["config_sha256"], "decision_day": day,
            "cutoff_utc": sn.cutoff_utc(day), "purpose": formal["purpose"]}


def register_unlaunched(*, store: Store, root, anchors, experiment: str, day: str, mode: str,
                        route_versions_: Mapping[str, str], reason: str, now: Callable[[], Any],
                        data_failure: bool = True, rehearsal_plan: str | None = None) -> dict:
    """A day with no version (no proven receipt, a stopped cycle, a day never run): a protected plan without a
    version, so it settles through the same path and the same route identities as every other day."""
    from product.arena_v3.mission import attempts as at, issuance as iz
    host = at.Host(Path(root) / "mission", store, anchors, experiment, mode=mode, now=now)
    host.ensure()
    have = host.plan(day)
    if have is not None:
        return have
    body = {"day": day, "version": None, "public": None, "next_open_utc": iz.next_open_utc(day), "b_state": None,
            "b_state_sha256": None, "routes_all": sorted(route_versions_), "route_versions": dict(route_versions_),
            "routes": {}, "reason": reason, "rehearsal_plan": rehearsal_plan}
    if not data_failure:
        # a day never run is recorded only at or after its open, checked inside the host lock (confirmation C3)
        return host.register_plan(body, not_before=iz.next_open_utc(day))
    host.event("data_not_ready", route="*", decision_day=day, reason=reason)
    return host.register_plan(body)


def settle_day(*, store: Store, root, anchors, experiment: str, versions: Sequence[Mapping[str, Any]],
               strategy: Any, cfg: Mapping[str, Any], decider_factory: Callable[..., Any], start: str, day: str,
               mode: str = "stand_in", opener_now: Callable[[], Any] | None, kind: str) -> dict[str, Any]:
    """Settle one day from the protected plan (see the module docstring); `opener_now` None means the simulated open
    (historical days), otherwise the real clock, refused before the open. Stage by stage and resumable
    (implementation audit r2 N2): terminals are idempotent; route B's day is executed once and, when already
    recorded, checked against the terminals instead of executed again; missing report rows are rebuilt from the
    protected closeouts. Settling again returns the recorded result."""
    from product.arena_v3 import tape as tp
    from product.arena_v3.mission import attempts as at, issuance as iz
    from product.arena_v3.mission import route_b as rb
    root = Path(root)
    next_open = iz.next_open_utc(day)
    host = at.Host(root / "mission", store, anchors, experiment, mode=mode,
                   now=opener_now or (lambda: sn.parse_ts(next_open)))
    host.ensure()
    plan = host.plan(day)
    if plan is None:
        raise DayError(f"NO_PLAN: {day}")
    if plan["next_open_utc"] != next_open:
        raise DayError("PLAN_NEXT_OPEN")
    if host.now() < sn.parse_ts(next_open):
        raise DayError(f"BEFORE_THE_OPEN: {day}")
    routes = list(plan["routes_all"])
    terms = {r: host.settle(route=r, route_version=plan["route_versions"][r], decision_day=day,
                            next_open_utc=next_open) for r in routes}
    public = store.get_json(plan["public"]) if plan.get("public") else None
    b_obj = None
    if plan.get("version") is not None:
        done = next((r for r in host.b_days() if r["day"] == day), None)
        want_attempt = terms["B"]["detail"]["attempt_id"] if "B" in routes and terms["B"]["state"] == "OK" else None
        if done is not None:
            b_obj = store.get_json(done["object"])
            if (b_obj.get("decision_terminal"), b_obj.get("decision_attempt")) != \
                    (terms.get("B", {}).get("state"), want_attempt) or b_obj["state_sha256"] != plan["b_state_sha256"]:
                raise DayError(f"B_DAY_INCONSISTENT: {day}")
        else:
            b_obj = _settle_b(store, host, plan, terms, public, routes, experiment, versions, strategy, cfg,
                              decider_factory, start, day, want_attempt, tp, rb)
    rec = next((r for r in host.report_rows_of(day)), None)
    if rec is None:
        rows = [_row(store, host, plan, terms, public, r, day, kind) for r in routes]
        host.record_rows(day, rows)
    else:
        rows = rec["rows"]
    return {"rows": rows, "route_b": b_obj}


def _settle_b(store, host, plan, terms, public, routes, experiment, versions, strategy, cfg, decider_factory, start,
              day, want_attempt, tp, rb) -> dict:
    eng, _recs, dec = replay_b(store, [v for v in versions if v["decision_day"] <= day], strategy=strategy, cfg=cfg,
                               decider_factory=decider_factory, start=start,
                               b_days={r["day"]: r["queued"] for r in host.b_days()},
                               planned={p["day"] for p in host.plans() if p.get("version") is not None}, until=day)
    try:
        if eng.state_digest() != plan["b_state_sha256"]:
            raise DayError(f"B_STATE_CHANGED: {day}")
        t = eng.p.index[day]
        sigs = eng.tape[day]
        cids = tp.day_cand_ids(experiment, day, "T0006", sigs)
        sims = {"mechanical": eng.simulate(sigs)}
        mapping, queued_today = [], []
        if want_attempt is not None:
            sub = host.submission(want_attempt)
            if sub is None or sub["sha256"] != terms["B"]["detail"]["submission_row_sha256"]:
                raise DayError("B_DECISION_ROW")
            decision = store.get_json(sub["object"])["decision"]
            qmap = {q["question_id"]: q["ticker"] for q in public["questions"]}
            scores = {qmap[s["question_id"]]: s["p"] for s in decision["scores"]}
            take = {x["cand_id"]: x["take"] for x in decision.get("take", [])}
            ranked_all, _ = rb.rank(sigs, cids, scores, {c: True for c in cids})
            queued_today, mapping = rb.rank(sigs, cids, scores, take)
            sims["ranked_all"] = eng.simulate(ranked_all)
            sims["agent"] = eng.simulate(queued_today)
            mapping = rb.bind_results(mapping, sims["agent"]["queue"])
        eng.finish_queue(t, queued_today)
        b_obj = {"schema": "route_b_day/v1", "day": day, "state_sha256": plan["b_state_sha256"],
                 "state": plan["b_state"], "queued": queued_today, "mapping": mapping,
                 "sims": {k: store.put_json(v) for k, v in sims.items()},
                 "decision_terminal": terms.get("B", {}).get("state"), "decision_attempt": want_attempt}
        host.settle_b(day, {"queued": queued_today, "object": store.put_json(b_obj)})
        return b_obj
    finally:
        dec.close()


def _row(store, host, plan, terms, public, r, day, kind) -> dict:
    """One report row from protected records only: the plan, the terminal, the accepted submission and the
    closeout's own session statistics (fixed at the closeout; implementation audit r2 N4, A5)."""
    a = plan["routes"].get(r)
    close = host.closeout_row(a["attempt_id"]) if a else None
    sub = host.submission(a["attempt_id"]) if a else None
    sess = (close or {}).get("session") or {}
    dec_obj = store.get_json(sub["object"])["decision"] if sub else None
    known = close is not None
    return {"day": day, "route": r, "kind": kind, "route_version": plan["route_versions"][r],
            "launched": bool(sess.get("process_started")) if known else (None if a else False),
            "released": sess.get("released") if known else None,
            "final_requests": sess.get("final_requests") if known else (None if a else False),
            "final_format_ok": sess.get("final_format_ok") if known else (None if a else False),
            "first_final_ok": sess.get("first_final_ok") if known else None,
            "accepted": sub is not None, "eligible": terms[r]["state"] == "OK", "terminal": terms[r]["state"],
            "terminal_detail": terms[r].get("detail"),
            "questions": len(public["questions"]) if public else None,
            "covered": len(dec_obj["scores"]) if dec_obj else 0,
            "cost_usd": close.get("cost_usd") if close else None,
            "cost_known": bool(close) and isinstance(close.get("cost_usd"), (int, float)),
            "seconds": close.get("seconds") if close else None, "exit": close.get("exit") if close else None}


def report(rows: Sequence[Mapping[str, Any]], *, plan: Mapping[str, Any]) -> dict[str, Any]:
    """The fixed-denominator report over the registered plan (`plan`: historical days, live days, routes, mode):
    39 keys; a duplicate or unknown key, or a row of another mode, is refused; a missing key is a failed route-day
    with undetermined questions (implementation audit r1 B14)."""
    hist, live = list(plan["historical"]), list(plan["live"])
    routes = list(plan.get("routes", ROUTES))
    want_mode = plan.get("mode", "real")
    keys = {(d, r): ("historical" if d in hist else "live") for d in hist + live for r in routes}
    if (len(set(hist)), len(set(live)), sorted(routes)) != (10, 3, sorted(ROUTES)) or len(set(hist) | set(live)) != 13 \
            or len(keys) != PLANNED_DAYS * len(ROUTES):
        raise DayError(f"PLAN_SIZE: {len(set(hist))} historical, {len(set(live))} live, routes {routes}")
    got: dict[tuple, dict] = {}
    for r in rows:
        k = (r["day"], r["route"])
        if r.get("mode", "real") != want_mode:
            raise DayError(f"ROW_MODE: {k} is {r.get('mode')}")
        if k not in keys:
            raise DayError(f"ROW_NOT_PLANNED: {k}")
        if k in got:
            raise DayError(f"ROW_DUPLICATE: {k}")
        if r.get("kind") != keys[k]:
            raise DayError(f"ROW_KIND: {k}")
        got[k] = dict(r)
    full = [got.get(k) or {"day": k[0], "route": k[1], "kind": keys[k], "launched": False, "final_requests": False,
                           "final_format_ok": False, "first_final_ok": None, "accepted": False, "eligible": False,
                           "terminal": "NO_ROW", "questions": None, "covered": 0, "cost_usd": None, "seconds": None}
            for k in sorted(keys)]

    def block(sel: Callable[[Mapping[str, Any]], bool]) -> dict:
        part = [r for r in full if sel(r)]
        return {"route_days": len(part), "rows": sum(1 for r in part if (r["day"], r["route"]) in got),
                "launched": sum(1 for r in part if r.get("launched")),
                "final_requests": sum(1 for r in part if r.get("final_requests")),
                "final_format_ok": sum(1 for r in part if r.get("final_format_ok")),
                "first_final_ok": sum(1 for r in part if r.get("first_final_ok") is True),
                "accepted": sum(1 for r in part if r.get("accepted")),
                "eligible": sum(1 for r in part if r.get("eligible")),
                "questions_known": sum(int(r["questions"]) for r in part if r.get("questions") is not None),
                "questions_undetermined": sum(1 for r in part if r.get("questions") is None),
                "questions_covered": sum(int(r.get("covered") or 0) for r in part),
                "cost_usd": round(sum(float(r.get("cost_usd") or 0) for r in part), 4),
                "cost_unknown": sum(1 for r in part if r.get("launched") is not False and not r.get("cost_known")
                                    and r.get("terminal") not in ("NO_ROW", "DATA_NOT_READY", "BUDGET_PAUSED",
                                                                  "MISSED")),
                "launched_unknown": sum(1 for r in part if r.get("launched") is None),
                "seconds": round(sum(float(r.get("seconds") or 0) for r in part), 1)}
    out = {"planned": len(full), **block(lambda r: True), "final_format_threshold": len(full) - 1,
           "accepted_full_coverage": all(r.get("covered") == r.get("questions") for r in full if r.get("accepted")),
           "by_route": {x: block(lambda r, x=x: r["route"] == x) for x in routes},
           "by_kind": {x: block(lambda r, x=x: r["kind"] == x) for x in ("historical", "live")},
           "by_route_kind": {f"{x}/{y}": block(lambda r, x=x, y=y: r["route"] == x and r["kind"] == y)
                             for x in routes for y in ("historical", "live")}}
    out["final_format_pass"] = out["final_format_ok"] >= out["final_format_threshold"]
    return out


def sha256_of(obj: Any) -> str:
    return sha256_hex(canonical(obj))

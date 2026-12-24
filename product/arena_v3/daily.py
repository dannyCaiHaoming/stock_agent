"""Daily cycle of Harness V3 route A (design harness-v3.md 3.3, 4.2, 5.5; V3-1a warm-up, reused by V3-3).

One experiment = three hash-chained ledgers in one directory (versions, days-A, status), an anchor and, during a
write, a pending intent. Everything runs under one experiment-level lock. Per decision day d, strictly in order:
  1. readiness: fetch failures; on the first day every pool name present or flagged; the tape continuation
     (append_day) with the must names (required ETFs, route A's holdings, queued orders and hedge orders); the v1
     readiness rule against the previous accepted snapshot; each must name's own bar (open and close; high and low
     for a holding); the tape being the previous version plus one session; the macro row. A problem is committed as
     a DATA_NOT_READY event (the day stays open) and the cycle stops;
  2. freeze one retroactive data version (snapshot.freeze_day): panel stored as the previous version's plus one
     session (never re-based), macro rows continued, the T0006 / T0005 tapes, on-time nodes, questions, archives;
  3. replay route A (TapeEngine) from the start over every frozen version's own T0006 tape; every recorded day's
     record and queue must reproduce (else a REPLAY_MISMATCH event, stop);
  4. commit: the pending intent (the exact rows), the appends (version, day record, OK terminal), the anchor, then
     the intent is removed.
Start-up (reconcile): a new, empty experiment gets a genesis anchor; records without an anchor stop; the anchored
prefix is checked for identities and continuity; rows beyond the anchor are accepted only as the exact prefix of
the pending intent (re-checked by replay for a day) and completed from it; anything else stops, writing nothing.
"""

from __future__ import annotations

import fcntl
import json
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

import numpy as np

from product.arena import readiness
from product.arena_v2 import regime
from product.arena_v2.accounts import day_record2
from product.arena_v2.daily import fetch_problems
from product.arena_v2.tape import append_day
from product.arena_v3 import snapshot as sn
from product.arena_v3 import tape as tp
from product.arena_v3.delisted import gone_by
from product.arena_v3.ranked import TapeEngine
from product.arena_v3.status import GENESIS, Anchors, ChainLedger, StatusBook
from product.arena_v3.store import Store, canonical, sha256_hex
from product.harness.data import Panel
from product.harness_v2.data import day_payload2, market_states
from product.harness_v2.engine import Costs2, Policy2
from product.harness_v2.evaluate import make_elig, state_elig


class CycleError(RuntimeError):
    pass


@dataclass
class Strategy:
    trial: str
    spec: Mapping[str, Any]
    source: str
    spec_sha256: str
    plugin_sha256: str
    params: Mapping[int, Mapping[str, Any]]
    schedule: Sequence[tuple[int, int]]
    provenance: Mapping[str, Any] = field(default_factory=dict)   # selection, registry seq, table digest, V3 code


@dataclass
class Context:
    experiment: str
    purpose: str                                   # warmup, rehearsal, live (V3-1) | formal (V3-3)
    availability: str                              # retroactive | contemporaneous
    start: str
    strategies: Mapping[str, Strategy]             # route A's strategy and every tape source
    route_a: str
    route_version: str
    config_sha256: str                             # every input that decides the experiment (astra impl r2 A12)
    cfg: Mapping[str, Any]
    pool: Sequence[str]
    required_etfs: Sequence[str]
    decider_factory: Callable
    store: Store
    root: Path
    anchors: Anchors
    now: Callable[[], datetime]
    baseline_snapshot: Sequence[str] | None = None  # trusted names with a bar on the session before the start (K5)
    log: list = field(default_factory=list)
    # retroactive versions: the caller's fetch (warm-up, rehearsal)
    fresh_for: Callable[[str], Panel] | None = None                         # a freshly fetched panel through the day
    regime_for: Callable[[str], Mapping[str, Mapping[str, Any]]] | None = None  # fresh macro rows through the day
    nodes_for: Callable[[], tuple[list[dict], dict]] | None = None          # (nodes held now, receipt)
    archives_for: Callable[[], Mapping[str, list]] | None = None
    # contemporaneous versions (design harness-v3-mission.md §2; implementation audit r1 B2): the host issuer and,
    # per day, the inputs of one proven receipt (`live.ReceiptInputs`) - the only source of a live day's inputs
    issuer: Any = None
    receipt_inputs: Callable[[str], Any] | None = None
    # names other routes need checked on the day (route B's holdings and orders; implementation audit r1 B6):
    # day -> (must have an open and a close, held: also a high and a low)
    other_names: Callable[[str], tuple[set[str], set[str]]] | None = None
    # registered names delisted after the frozen inputs end: name -> last session (design §9.2). From the next
    # decision day on they leave the questions and the missing-share denominator; must and held names never do
    delisted: Mapping[str, str] = field(default_factory=dict)

    def ledgers(self) -> dict[str, ChainLedger]:
        return {"versions": ChainLedger(self.root / "versions.jsonl"),
                "days-A": ChainLedger(self.root / "days-A.jsonl"),
                "status": ChainLedger(self.root / "status.jsonl")}


def _now(ctx: Context) -> str:
    return sn.fmt_ts(ctx.now())


@contextmanager
def experiment_lock(root: Path) -> Iterator[None]:
    root.mkdir(parents=True, exist_ok=True)
    with open(root / ".lock", "a") as fh:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise CycleError("EXPERIMENT_LOCKED: another run holds this experiment") from exc
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


# ---------------------------------------------------------------- route A replay over frozen versions

def replay_a(ctx: Context, versions: Sequence[Mapping[str, Any]]) -> tuple[list[dict], dict[str, list]]:
    """Route A from the start through the last version, from stored objects only: the last version's panel and
    macro rows (each earlier version's are prefixes of them), every version's own T0006 tape."""
    st = ctx.strategies[ctx.route_a]
    last = sn.SnapshotView(ctx.store, versions[-1]["version"])
    panel = last.panel()
    states = market_states(panel, state_elig(panel), regime.snapshot(last.regime(), panel.calendar))
    tape = {v["decision_day"]: sn.SnapshotView(ctx.store, v["version"]).tape(ctx.route_a)["signals"]
            for v in versions}
    elig = make_elig(panel, st.spec, ctx.cfg)
    dec = ctx.decider_factory(st.source, panel.sector, sorted(panel.etfs), panel.T)
    eng = TapeEngine(panel, elig, Policy2.from_spec(st.spec, ctx.cfg), Costs2.from_config(ctx.cfg, 1.0), dec,
                     strategy_id=st.spec["strategy_id"], version=int(st.spec["version"]), params_by_version=st.params,
                     schedule=st.schedule, initial_equity=float(ctx.cfg["initial_equity"]), mode="forward",
                     payload_fn=lambda k: day_payload2(panel, elig, k, states), tape=tape)
    recs, queue = [], {}
    try:
        s = panel.index[ctx.start]
        for k in range(0, s):
            eng.feed(k)
        for k in range(s, panel.T):
            n0 = len(eng.order_log)
            eng.step(k)
            recs.append(day_record2(eng, k, eng.order_log[n0:]))
    finally:
        dec.close()
    for r in eng.queue_log:
        queue.setdefault(r["day"], []).append(r)
    norm = lambda x: json.loads(canonical(x))          # noqa: E731 - compare in the form the ledger stores
    return norm(recs), norm(queue)


# ---------------------------------------------------------------- the accepted prefix and the transaction tail

LEDGERS = ("versions", "days-A", "status")
EVENTS = ("DATA_NOT_READY", "REPLAY_MISMATCH")


def must_names(required_etfs: Sequence[str], last_record: Mapping[str, Any]) -> set[str]:
    """Names whose missing bar makes a session not ready: the required ETFs and everything route A holds (positions,
    hedge legs) or has queued for the next open (entry orders, pre-open hedge orders), as of the last recorded day."""
    return set(required_etfs) | {p["ticker"] for p in last_record.get("positions", [])} | \
        {o["ticker"] for o in last_record.get("pending", [])} | set((last_record.get("hedges") or {}).keys()) | \
        {str(o[0]) for o in last_record.get("preopen_orders") or []}


def day_body(ctx: Context, day: str, version: str, record: Mapping[str, Any], queue: Sequence[Mapping]) -> dict:
    return {"schema": "day_record/v1", "experiment_version": ctx.experiment, "config_sha256": ctx.config_sha256,
            "route": "A", "route_version": ctx.route_version, "decision_day": day, "version": version,
            "record": record, "queue": list(queue)}


def expected_lines(n: int, head: str, bodies: Sequence[Mapping[str, Any]]) -> list[bytes]:
    """The exact lines `bodies` become when appended after a ledger of n lines ending in `head` (quick check K3:
    rows are compared as canonical bytes, so `1` and `true`, `0` and `false`, `1` and `1.0` never pass for each
    other)."""
    out, prev = [], head
    for i, b in enumerate(bodies):
        line = canonical({**b, "seq": n + i + 1, "prev_sha256": prev})
        out.append(line)
        prev = sha256_hex(line)
    return out


def verify_objects(ctx: Context, version: str, seen: dict[str, set[str]] | None = None) -> dict:
    """Every object a version references exists with its digest (quick check K2; the closure itself lives in
    `snapshot.object_closure`, which a formal read also runs)."""
    try:
        return sn.object_closure(ctx.store, version, strategies=ctx.strategies, seen=seen)
    except sn.SnapshotError as exc:
        raise CycleError(str(exc)) from None


def check_prefix(ctx: Context, V: Sequence[dict], A: Sequence[dict], S: Sequence[dict]) -> None:
    """Identities, objects and continuity of the accepted days (astra impl r2 N2, N6, A12; quick check K2, K3, K6):
    every row names this experiment, its configuration and route version; day i has exactly one version row, one day
    record and one OK terminal that all name the same version; the record is that day's; every object each version
    references exists with its digest; the manifests are this experiment's versions of those days; each panel spec
    continues the previous one and every stored delta is a lawful next-session continuation; each macro history keeps
    the previous rows; other status rows are known attempt events for a day not yet accepted."""
    terminals = [r for r in S if r.get("kind") == "terminal"]
    if not (len(V) == len(A) == len(terminals)):
        raise CycleError(f"LEDGER_INCONSISTENT: versions {len(V)}, days-A {len(A)}, terminals {len(terminals)}")
    if V and V[0]["decision_day"] != ctx.start:
        raise CycleError(f"START_CHANGED: the experiment starts {V[0]['decision_day']}, not {ctx.start}")
    ident = {"experiment_version": ctx.experiment, "config_sha256": ctx.config_sha256}
    prev_spec, prev_rows, prev_day = None, None, ""
    seen: dict[str, set[str]] = {"objects": set(), "indexes": set()}
    for v, a, t in zip(V, A, terminals):
        d = v["decision_day"]
        ok = (all(v.get(k) == x for k, x in ident.items()) and all(a.get(k) == x for k, x in ident.items())
              and a.get("route") == "A" and a.get("route_version") == ctx.route_version
              and a["decision_day"] == d and a["version"] == v["version"] and a["record"].get("day") == d
              and t.get("experiment_version") == ctx.experiment and t.get("route") == "A"
              and t.get("route_version") == ctx.route_version and t.get("decision_day") == d
              and t.get("state") == "OK" and (t.get("detail") or {}).get("version") == v["version"] and d > prev_day)
        if not ok:
            raise CycleError(f"LEDGER_IDENTITY: {d}")
        m = verify_objects(ctx, v["version"], seen)
        if (m.get("decision_day") != d or m.get("availability") != ctx.availability or m.get("purpose") != ctx.purpose
                or (m.get("meta") or {}).get("experiment") != ctx.experiment or m["panel"].get("last_session") != d):
            raise CycleError(f"VERSION_IDENTITY: {d}")
        rows = ctx.store.get_json(m["regime"]["sha256"])
        if prev_spec is not None and (not sn.continues(prev_spec, m["panel"])
                                      or any(rows.get(k) != r for k, r in prev_rows.items())):
            raise CycleError(f"HISTORY_CHANGED: {d}")
        prev_spec, prev_rows, prev_day = m["panel"], rows, d
    if prev_spec is not None:
        try:
            sn.verify_chain(ctx.store, prev_spec, [v["decision_day"] for v in V[1:]])
        except sn.SnapshotError as exc:
            raise CycleError(f"HISTORY_CHANGED: {exc}") from exc
    accepted = ""
    for r in S:
        if r.get("kind") == "terminal":
            accepted = r.get("decision_day", accepted)
            continue
        if not (r.get("kind") == "event" and r.get("event") in EVENTS and r.get("experiment_version") == ctx.experiment
                and r.get("route") == "A" and r.get("route_version") == ctx.route_version
                and sn.valid_date(r.get("decision_day")) and r["decision_day"] > accepted):
            raise CycleError(f"STATUS_ROW: {r.get('kind')} {r.get('event')} {r.get('decision_day')}")


def reconcile(ctx: Context) -> dict[str, Any]:
    """Before anything else: a new experiment gets a genesis anchor (so a first-day failure is recoverable); an
    existing one must have its anchor; the anchored prefix must pass check_prefix; rows beyond the anchor are accepted
    only as the exact canonical-byte prefix of the pending intent the host wrote before appending them (one day:
    versions -> days-A -> status, whose objects must be complete and whose every record and queue must reproduce by
    replay; or one attempt event for a day not yet accepted). They are completed from the intent, the disk must then
    hold exactly the intended lines, and only then the anchor moves. Anything else stops before any write (astra impl
    r2 N2, N3; quick check K2, K3)."""
    L = ctx.ledgers()
    anchor = ctx.anchors.read(ctx.experiment)
    if anchor is None:
        if any(led.head()[0] for led in L.values()) or ctx.anchors.get_pending(ctx.experiment):
            raise CycleError("ANCHOR_MISSING: the experiment has records but no anchor")
        ctx.anchors.write(ctx.experiment, L, at=_now(ctx))                  # genesis: three empty heads
        return {"recovered": [], "genesis": True}
    ctx.anchors.check(ctx.experiment, L)                                     # a fork or a shortened ledger raises
    n = {k: int(anchor["ledgers"].get(k, {}).get("n", 0)) for k in LEDGERS}
    heads = {k: anchor["ledgers"].get(k, {}).get("head", GENESIS) for k in LEDGERS}
    rows = {k: L[k].records() for k in LEDGERS}
    acc = {k: rows[k][:n[k]] for k in LEDGERS}
    tail = {k: L[k].lines()[n[k]:] for k in LEDGERS}
    check_prefix(ctx, acc["versions"], acc["days-A"], acc["status"])
    pending = ctx.anchors.get_pending(ctx.experiment)
    if not any(tail.values()):
        if pending is not None:                                             # stopped before its first append
            ctx.anchors.clear_pending(ctx.experiment)
        return {"recovered": []}
    if pending is None:
        raise CycleError("UNANCHORED_TAIL: rows beyond the anchor without a pending intent")
    if pending.get("experiment") != ctx.experiment or pending.get("config_sha256") != ctx.config_sha256:
        raise CycleError("PENDING_IDENTITY")
    want = {k: list(pending["rows"].get(k, [])) for k in LEDGERS}
    shape = [1, 1, 1] if pending["kind"] == "day" else [0, 0, 1]
    if pending["kind"] not in ("day", "event") or [len(want[k]) for k in LEDGERS] != shape:
        raise CycleError("PENDING_SHAPE")
    exp = {k: expected_lines(n[k], heads[k], want[k]) for k in LEDGERS}
    for k in LEDGERS:
        if tail[k] != exp[k][:len(tail[k])]:
            raise CycleError(f"TAIL_NOT_PENDING: {k}")
    order = [len(tail[k]) for k in LEDGERS]
    if order not in ([[1, 0, 0], [1, 1, 0], [1, 1, 1]] if pending["kind"] == "day" else [[0, 0, 1]]):
        raise CycleError(f"TAIL_SHAPE: {order}")
    last = acc["versions"][-1]["decision_day"] if acc["versions"] else ""
    if pending["kind"] == "day":
        vrow, drow, trow = want["versions"][0], want["days-A"][0], want["status"][0]
        check_prefix(ctx, acc["versions"] + [vrow], acc["days-A"] + [drow], acc["status"] + [trow])
        if vrow["decision_day"] != pending["day"] or not pending["day"] > last:
            raise CycleError("PENDING_ROWS_INCONSISTENT")
        V_all = acc["versions"] + [vrow]
        recs, queue = replay_a(ctx, V_all)                                 # every day's record and queue reproduce
        hist = acc["days-A"] + [drow]
        if len(recs) != len(V_all) or any(recs[i] != a["record"] or queue.get(a["decision_day"], []) != a["queue"]
                                          for i, a in enumerate(hist)):
            raise CycleError("RECOVERY_REPLAY_MISMATCH")
    else:
        ev = want["status"][0]
        if not (ev.get("kind") == "event" and ev.get("event") in EVENTS and ev.get("decision_day") == pending["day"]
                and pending["day"] > last):
            raise CycleError("PENDING_EVENT_INCONSISTENT")
        check_prefix(ctx, acc["versions"], acc["days-A"], acc["status"] + [ev])
    recovered = []
    for k in LEDGERS:
        for body in want[k][len(tail[k]):]:
            if k == "status" and body.get("kind") == "terminal":
                StatusBook(ctx.root / "status.jsonl").append_terminal_row(body)
            else:
                L[k].append(body)
            recovered.append((k, pending["day"]))
    for k in LEDGERS:                                                       # the disk now holds exactly the intent
        if L[k].lines()[n[k]:] != exp[k]:
            raise CycleError(f"RECOVERY_RESULT: {k}")
    ctx.anchors.write(ctx.experiment, L, at=_now(ctx))
    ctx.anchors.clear_pending(ctx.experiment)
    return {"recovered": recovered}


def commit(ctx: Context, kind: str, day: str, rows: Mapping[str, list]) -> None:
    """One transaction: the intent first, then the appends in ledger order, then - only if every ledger now ends in
    exactly the intended lines - the anchor, then the intent goes."""
    L = ctx.ledgers()
    heads = {k: L[k].head() for k in LEDGERS}
    exp = {k: expected_lines(heads[k][0], heads[k][1], rows.get(k, [])) for k in LEDGERS}
    ctx.anchors.set_pending(ctx.experiment, {"kind": kind, "day": day, "experiment": ctx.experiment,
                                             "config_sha256": ctx.config_sha256, "rows": dict(rows)})
    for k in LEDGERS:
        for body in rows.get(k, []):
            if k == "status" and body.get("kind") == "terminal":
                StatusBook(ctx.root / "status.jsonl").append_terminal_row(body)
            else:
                L[k].append(body)
    for k in LEDGERS:
        if L[k].lines()[heads[k][0]:] != exp[k]:
            raise CycleError(f"COMMIT_RESULT: {k}")
    ctx.anchors.write(ctx.experiment, L, at=_now(ctx))
    ctx.anchors.clear_pending(ctx.experiment)


def pool_problems(pool: Sequence[str], fresh: Panel) -> list[str]:
    """First day (no accepted snapshot yet): every pool name must be in the fetch or flagged as a failed fetch, so a
    name silently left out cannot also drop out of the missing-share denominator (astra impl r2 N4)."""
    absent = sorted(set(pool) - set(fresh.data) - set((fresh.meta or {}).get("missing_prices") or {}))
    no_filings = sorted(t for t in pool if t in fresh.data and t not in fresh.etfs and t not in fresh.filings
                        and t not in ((fresh.meta or {}).get("missing_filings") or {}))
    return ([f"POOL_NAMES_ABSENT: {len(absent)} ({', '.join(absent[:5])})"] if absent else []) + \
        ([f"FILINGS_SOURCE_ABSENT: {len(no_filings)} ({', '.join(no_filings[:5])})"] if no_filings else [])


def bar_problems(panel: Panel, day: str, names: set[str], held: set[str]) -> list[str]:
    """Every must name needs the session's own open and close; a held position also its high and low (stops). No
    halt evidence exists, so an empty bar is never taken for a halt (astra impl r2 N4)."""
    i = len(panel.calendar) - 1
    out = []
    for t in sorted(names):
        a = panel.data.get(t)
        need = ("o", "h", "l", "c") if t in held else ("o", "c")
        if a is None or any(not (np.isfinite(float(a[f][i])) and float(a[f][i]) > 0) for f in need):
            out.append(f"MUST_NAME_BAR_MISSING: {t}")
    return out


def run(ctx: Context, days: Sequence[str]) -> dict[str, Any]:
    with experiment_lock(ctx.root):
        rec = reconcile(ctx)
        L = ctx.ledgers()
        status = StatusBook(ctx.root / "status.jsonl")
        V = L["versions"].records()
        done = [v["decision_day"] for v in V]
        if days and days[0] != ctx.start and not done:
            raise CycleError(f"START: the first day must be {ctx.start}")
        todo = [d for d in days if d not in done and (not done or d > done[-1])]
        out: dict[str, Any] = {"experiment": ctx.experiment, "recovered": rec["recovered"], "appended": [],
                               "stopped": None}
        if not todo:
            return out
        feed = _inputs(ctx)
        if V:
            prev = sn.SnapshotView(ctx.store, V[-1]["version"])
            tape_panel, regime_prev = prev.panel(), dict(prev.regime())
            prev_snapshot = prev.manifest["meta"]["readiness_snapshot"]
            prev_spec = prev.manifest["panel"]
        else:
            prev_spec = None
            first = feed.fresh_for(todo[0])
            tape_panel = first.truncated(first.index[todo[0]] - 1)
            regime_prev = {k: v for k, v in feed.regime_for(todo[0]).items() if k < todo[0]}
            # the first missing-share denominator comes from a trusted baseline, never from this fetch (K5)
            prev_snapshot = list(ctx.baseline_snapshot) if ctx.baseline_snapshot is not None else None
        last_a = L["days-A"].records()[-1]["record"] if V else {"positions": [], "pending": []}
        for d in todo:
            now_s = _now(ctx)
            gone = gone_by(ctx.delisted, d)
            pool_d = [t for t in ctx.pool if t not in gone]
            if prev_snapshot is not None:
                prev_snapshot = [t for t in prev_snapshot if t not in gone]
            fresh = feed.fresh_for(d)
            must = must_names(ctx.required_etfs, last_a)
            held = {p["ticker"] for p in last_a.get("positions", [])}
            if ctx.other_names is not None:
                o_must, o_held = ctx.other_names(d)
                must, held = must | set(o_must) | set(o_held), held | set(o_held)
            problems = fetch_problems(fresh)
            if not V:
                problems += pool_problems(ctx.pool, fresh)
                if prev_snapshot is None:
                    problems.append("NO_TRUSTED_BASELINE: the first day needs a trusted snapshot of the session before")
            try:
                tape_d, notes = append_day(tape_panel, fresh, d, must=must)
            except Exception as exc:                          # noqa: BLE001 - a calendar or continuation failure
                tape_d, notes = None, {"problems": [f"TAPE: {type(exc).__name__}: {str(exc)[:120]}"]}
            problems += list(notes["problems"])
            if tape_d is not None and prev_snapshot is not None:
                problems += readiness.check(tape_d, d, prev_snapshot, ctx.required_etfs)
            if tape_d is not None:
                problems += bar_problems(tape_d, d, must, held)
                if V and sn.panel_delta(tape_panel, tape_d) is None:
                    problems.append("HISTORY_CHANGED: the tape is not the previous version plus one session")
            row = feed.regime_for(d).get(d)
            if not regime.complete(row) or (isinstance(row, Mapping) and row.get("date") not in (None, d)):
                problems.append(f"REGIME_NOT_READY: {d}")
            if problems:                    # an attempt, not a terminal state: the day stays open, the anchor moves
                commit(ctx, "event", d, {"status": [status.event_row(
                    ctx.experiment, "A", ctx.route_version, d, "DATA_NOT_READY", at=now_s,
                    detail={"problems": problems[:20]})]})
                out["stopped"] = f"DATA_NOT_READY: {d}: {problems[:3]}"
                break
            t = tape_d.T - 1
            regime_rows = {**regime_prev, d: dict(row)}
            states = market_states(tape_d, state_elig(tape_d), regime.snapshot(regime_rows, tape_d.calendar))
            tapes, rows_t = {}, {}
            for trial, st in sorted(ctx.strategies.items()):
                got = tp.signal_tape(tape_d, st.spec, st.source, ctx.cfg, params_by_version=st.params,
                                     schedule=st.schedule, states=states, decider_factory=ctx.decider_factory,
                                     start=t, end=t)
                tapes[trial] = got[d] | {"spec_sha256": st.spec_sha256, "plugin_sha256": st.plugin_sha256,
                                         "provenance": dict(st.provenance)}
                rows_t[trial] = tp.tape_rows(ctx.experiment, trial, {d: got[d]})
            cutoff = sn.cutoff_utc(d)
            # a name without the day's own bar is no question, whatever names it: candidate, node or probe (mission
            # design §9.4; audit r1 B2). It stays in the panel, the missing share and the must checks.
            universe = {tk for tk in set(pool_d) | set(ctx.required_etfs) if tk in tape_d.data and tape_d.valid[tk][t]}
            nodes, receipt = feed.nodes_for(d)
            kept, skipped = tp.on_time_nodes(nodes, d, cutoff, universe)
            # the previous 20 XNYS sessions by calendar position (design §9, N6); an experiment's versions are
            # consecutive sessions, so a session before the start simply has no questions
            window = set(tape_d.calendar[max(0, t - 20):t])
            recent = [{q["ticker"] for q in sn.SnapshotView(ctx.store, v["version"]).questions()}
                      for v in V if v["decision_day"] in window]
            qs = tp.questions_for_day(ctx.experiment, tape_d, t, tapes=rows_t, nodes=kept, pool=pool_d,
                                      recent=recent, universe=universe)
            snapshot_now = readiness.snapshot(tape_d, t)
            version, manifest, report = sn.freeze_day(
                ctx.store, decision_day=d, panel=tape_d, regime_rows=regime_rows, tapes=tapes,
                nodes={"kept": kept, "receipt": receipt}, questions=qs, archives=feed.archives_for(d),
                meta={"experiment": ctx.experiment, "config_sha256": ctx.config_sha256,
                      "readiness_snapshot": snapshot_now,
                      "tape_notes": {k: notes.get(k) for k in ("revised_bars", "late_filings", "dropped")}},
                availability=ctx.availability, purpose=ctx.purpose,
                prev_panel_spec=prev_spec, prev_panel=tape_panel,
                issuer=ctx.issuer if ctx.availability == "contemporaneous" else None, receipts=feed.receipts(d))
            if prev_spec is not None and not sn.continues(prev_spec, manifest["panel"]):
                raise CycleError(f"HISTORY_CHANGED: {d}: the version re-based the panel")
            verify_objects(ctx, version)                        # the version about to be accepted is complete
            vrec = {"schema": "v3_version/v1", "experiment_version": ctx.experiment,
                    "config_sha256": ctx.config_sha256, "purpose": ctx.purpose, "availability": ctx.availability,
                    "decision_day": d, "cutoff_utc": cutoff, "version": version, "built_at": now_s,
                    "freeze_report": report, "nodes_skipped": skipped, "questions": len(qs)}
            recs, queue = replay_a(ctx, V + [vrec])
            A_old = L["days-A"].records()
            bad = [a["decision_day"] for i, a in enumerate(A_old)
                   if recs[i] != a["record"] or queue.get(a["decision_day"], []) != a["queue"]]
            if bad or len(recs) != len(V) + 1:
                commit(ctx, "event", d, {"status": [status.event_row(
                    ctx.experiment, "A", ctx.route_version, d, "REPLAY_MISMATCH", at=now_s,
                    detail={"days": bad[:20]})]})
                out["stopped"] = f"REPLAY_MISMATCH: {bad[:5]}"
                break
            commit(ctx, "day", d, {"versions": [vrec],
                                   "days-A": [day_body(ctx, d, version, recs[-1], queue.get(d, []))],
                                   "status": [status.terminal_row(ctx.experiment, "A", ctx.route_version, d, "OK",
                                                                  at=now_s, detail={"version": version})]})
            V.append(vrec)
            if ctx.availability == "contemporaneous":
                # accepted for route A; formal only once the issuer accepts it inside [cutoff, next open). A refusal
                # leaves the version usable by route A but never formal (the mission routes see DATA_NOT_READY).
                try:
                    _issue(ctx, d, version, manifest)
                    out.setdefault("issued", []).append(d)
                except Exception as exc:  # noqa: BLE001
                    out.setdefault("not_issued", []).append({"day": d, "error": str(exc)[:200]})
            tape_panel, regime_prev, prev_snapshot, last_a = tape_d, regime_rows, snapshot_now, recs[-1]
            prev_spec = manifest["panel"]
            src = Counter(s for q in qs for s in q["sources"])
            out["appended"].append({"day": d, "version": version[:16], "questions": len(qs), "sources": dict(src),
                                    "duplicates": sum(q["duplicate"] for q in qs), "nodes_kept": len(kept),
                                    "nodes_late": skipped["late"],
                                    "tapes": {k: len(v["signals"]) for k, v in tapes.items()},
                                    "equity": recs[-1]["equity"]})
            ctx.log.append(out["appended"][-1])
        return out


def _issue(ctx: "Context", d: str, version: str, manifest: Mapping[str, Any]) -> None:
    """Ask the host issuer to accept a contemporaneous version; the issuer derives every binding (receipts, program,
    derived objects and their raw inputs, next open) itself."""
    ctx.issuer.issue(version=version)


def expected_identity(ctx: "Context", d: str) -> dict:
    return {"experiment": ctx.experiment, "config_sha256": ctx.config_sha256, "purpose": ctx.purpose,
            "decision_day": d, "cutoff_utc": sn.cutoff_utc(d)}


def issue_accepted(ctx: "Context", d: str) -> dict:
    """Issue (idempotently) an already accepted contemporaneous day: under the experiment lock, after the ledgers are
    reconciled and only for a version row inside the anchored prefix; the issuer refuses outside [cutoff, next open)
    and binds the manifest's own receipts (implementation audit r1 B3)."""
    with experiment_lock(ctx.root):
        reconcile(ctx)
        L = ctx.ledgers()
        n = ((ctx.anchors.read(ctx.experiment) or {}).get("ledgers", {}).get("versions", {}) or {}).get("n", 0)
        rec = next((v for v in L["versions"].records()[:n] if v["decision_day"] == d), None)
        if rec is None or rec.get("availability") != "contemporaneous":
            raise CycleError(f"NOT_ACCEPTED_CONTEMPORANEOUS: {d}")
        ctx.issuer.issue(version=rec["version"])
        return ctx.issuer.verify(rec["version"], expected=expected_identity(ctx, d))


def accepted_versions(ctx: "Context") -> list[dict]:
    """The accepted version rows, after reconciliation and inside the anchored prefix (r2 N3)."""
    with experiment_lock(ctx.root):
        reconcile(ctx)
        n = ((ctx.anchors.read(ctx.experiment) or {}).get("ledgers", {}).get("versions", {}) or {}).get("n", 0)
        return ctx.ledgers()["versions"].records()[:n]


def record_not_ready(ctx: "Context", d: str, reason: str) -> None:
    """Route A's attempt event for a day that cannot be frozen (no proven receipt, a stopped cycle), through the same
    transaction as every other row; a missed live day ends the live experiment (implementation audit r1 B6)."""
    with experiment_lock(ctx.root):
        reconcile(ctx)
        status = StatusBook(ctx.root / "status.jsonl")
        commit(ctx, "event", d, {"status": [status.event_row(ctx.experiment, "A", ctx.route_version, d,
                                                              "DATA_NOT_READY", at=_now(ctx),
                                                              detail={"problems": [reason[:300]]})]})


class _Sources:
    """Where a run's daily inputs come from: the caller's fetch for retroactive versions; for contemporaneous ones
    only the proven receipt of each day (the caller's fetch functions must be absent)."""

    def __init__(self, ctx: "Context"):
        self.ctx = ctx
        caller = (ctx.fresh_for, ctx.regime_for, ctx.nodes_for, ctx.archives_for)
        self.live = ctx.availability == "contemporaneous"
        if self.live:
            if ctx.issuer is None or ctx.receipt_inputs is None:
                raise CycleError("CONTEMPORANEOUS_NEEDS_RECEIPTS: the issuer and the receipt inputs")
            if any(f is not None for f in caller):
                raise CycleError("CONTEMPORANEOUS_CALLER_INPUTS: a live day's inputs come only from its receipt")
        elif any(f is None for f in caller):
            raise CycleError("RETROACTIVE_INPUTS_MISSING")
        self._inp: dict[str, Any] = {}

    def inp(self, d: str) -> Any:
        if d not in self._inp:
            from product.arena_v3 import live
            x = self.ctx.receipt_inputs(d)
            if not isinstance(x, live.ReceiptInputs) or x.day != d:
                raise CycleError(f"RECEIPT_INPUTS: {d}")
            # the issuer of this experiment must hold the same proven receipt row (content-addressed)
            if self.ctx.issuer.check_receipt(x.receipt_sha, d, sn.cutoff_utc(d)) != x.rec:
                raise CycleError(f"RECEIPT_INPUTS_FOREIGN: {d}")
            self._inp[d] = x
        return self._inp[d]

    def fresh_for(self, d: str) -> Panel:
        return self.inp(d).fresh_for(d) if self.live else self.ctx.fresh_for(d)

    def regime_for(self, d: str) -> Mapping[str, Any]:
        return self.inp(d).regime_for(d) if self.live else self.ctx.regime_for(d)

    def nodes_for(self, d: str) -> tuple[list[dict], dict]:
        return self.inp(d).nodes_for() if self.live else self.ctx.nodes_for()

    def archives_for(self, d: str) -> Mapping[str, list]:
        return self.inp(d).archives_for() if self.live else self.ctx.archives_for()

    def receipts(self, d: str) -> tuple[str, ...]:
        return (self.inp(d).receipt_sha,) if self.live else ()


def _inputs(ctx: "Context") -> _Sources:
    return _Sources(ctx)

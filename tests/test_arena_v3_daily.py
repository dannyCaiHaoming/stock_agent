"""Harness V3 daily cycle of route A (product/arena_v3/daily.py; astra impl r1 B4, B6 and r2 N2, N3, N4, N6, A12):
idempotent appends; a transaction interrupted after any of its appends is completed only from the pending intent and a
reproducing replay; rows beyond the anchor that no intent explains, a forged terminal, a double gap, a wrong record
day, an edited queue or a missing version object all stop without writing; genesis anchor and first-day retries;
experiment lock; forks; route version, configuration and start changes; readiness (required ETF, fetch failure,
first-day pool, a real holding or queued order without a bar, too many stocks missing, macro row, re-based history).
Synthetic panel, in-process plugin host, simulated clock; no network, no private directory."""

from __future__ import annotations

import copy
import fcntl
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import numpy as np

from product.arena import readiness
from product.arena_v3 import daily, snapshot as sn, status as st
from product.arena_v3.store import Store
from tests.harness_v2_helpers import CFG2, SCRIPT2
from tests.test_arena_v3_tape import PANEL, factory, t6_spec

REPO = Path(__file__).resolve().parents[1]
START = 330
DAYS = PANEL.calendar[START:START + 4]
ETFS = ["BIL", "SPY"]


def rows_for(panel):
    return {d: {"date": d, "vix": 20.0, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.001} for d in panel.calendar}


def scripted(day_ticker: list[tuple[str, str]]):
    """Route A strategy that buys the given (day, ticker) pairs: a real holding / queued order for N4."""
    spec, _, params = t6_spec(long_slots=5, max_per_sector_long=5, risk_per_trade=0.01)
    script = []
    for d, tk in day_ticker:
        ref = float(PANEL.data[tk]["c"][PANEL.index[d]])
        script.append({"day": d, "ticker": tk, "side": "long", "stop": round(ref * 0.85, 4), "priority": 1.0})
    return spec, SCRIPT2, {**params, "script": script}


# no registered names without prices (design harness-v3-mission.md §9.1): the fetch is unchanged
NO_UNAVAILABLE = {"names": [], "reasons": {}, "registry_sha256": "0" * 64}
NO_DELISTED = {"names": {}, "registry_sha256": "0" * 64, "pinned": {}, "frozen": None, "frozen_fingerprint": "f" * 64}              # nor delisted ones (§9.2)


class Base(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.full = PANEL
        self.rows = rows_for(PANEL)

    def tearDown(self):
        for p in self.tmp.rglob("*"):
            if p.is_file():
                p.chmod(0o644)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def ctx(self, name="exp1", route_version="rv1", config="c" * 64, strategy=None, **kw):
        spec, source, params = strategy or t6_spec(long_slots=3, max_per_sector_long=1, risk_per_trade=0.02)
        strat = {k: daily.Strategy(k, spec, source, "s" * 64, "p" * 64, {0: params}, [(0, 0)]) for k in ("T0006", "T0005")}
        args = dict(experiment=name, purpose="warmup", availability="retroactive", start=DAYS[0], strategies=strat,
                    route_a="T0006", route_version=route_version, config_sha256=config, cfg=CFG2,
                    fresh_for=lambda d: self.full.truncated(self.full.index[d]),
                    regime_for=lambda d: {k: v for k, v in self.rows.items() if k <= d},
                    nodes_for=lambda: ([], {"mode": "detected_at_only"}), archives_for=lambda: {},
                    pool=PANEL.tickers(), required_etfs=ETFS, decider_factory=factory,
                    store=Store(self.tmp / "store"), root=self.tmp / name, anchors=st.Anchors(self.tmp / "anchors"),
                    now=lambda: datetime(2026, 12, 14, tzinfo=UTC),
                    baseline_snapshot=readiness.snapshot(PANEL, PANEL.index[DAYS[0]] - 1))
        args.update(kw)
        return daily.Context(**args)

    def ledgers(self, ctx):
        return {k: v.records() for k, v in ctx.ledgers().items()}

    def snapshot_bytes(self, ctx):
        files = sorted(p for p in list(ctx.root.glob("*.jsonl")) + list(ctx.anchors.root.glob(f"{ctx.experiment}*"))
                       if p.is_file())
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}

    def assert_refused_untouched(self, ctx, days, err=daily.CycleError):
        before = self.snapshot_bytes(ctx)
        with self.assertRaises(err):
            daily.run(self.ctx(name=ctx.experiment, root=ctx.root, anchors=ctx.anchors,
                               route_version=ctx.route_version, config=ctx.config_sha256), days)
        self.assertEqual(self.snapshot_bytes(ctx), before)

    def crash_after(self, ledger_name: str, on_day: str):
        """Fail the append to `ledger_name` once, on the given day's transaction (after its earlier appends)."""
        real = st.ChainLedger.append_with
        state = {"done": False}

        def flaky(led, decide):
            if not state["done"] and led.path.name == ledger_name and not any(
                    r.get("decision_day") == on_day for r in led.records()):
                body = decide(led.records())
                if body is not None and body.get("decision_day") == on_day:
                    state["done"] = True
                    raise RuntimeError("simulated crash")
            return real(led, decide)
        return mock.patch.object(st.ChainLedger, "append_with", flaky)


class Cycle(Base):
    def test_append_then_idempotent_rerun(self):
        c = self.ctx()
        out = daily.run(c, DAYS[:3])
        self.assertEqual([a["day"] for a in out["appended"]], DAYS[:3])
        before = self.snapshot_bytes(c)
        self.assertEqual(daily.run(self.ctx(), DAYS[:3])["appended"], [])
        self.assertEqual(self.snapshot_bytes(c), before)
        self.assertIsNone(c.anchors.get_pending("exp1"))
        daily.run(self.ctx(), DAYS)
        self.assertEqual(len(self.ledgers(c)["days-A"]), 4)

    def test_recovery_after_each_interruption_point(self):
        clean = self.ctx(name="clean")
        daily.run(clean, DAYS[:3])
        ref = [a["record"] for a in self.ledgers(clean)["days-A"]]
        for name in ("versions.jsonl", "days-A.jsonl", "status.jsonl"):
            with self.subTest(interrupted_at=name):
                c = self.ctx(name=f"r-{name[:-6]}")
                with self.crash_after(name, DAYS[1]), self.assertRaises(RuntimeError):
                    daily.run(c, DAYS[:3])
                self.assertIsNotNone(c.anchors.get_pending(c.experiment))
                out = daily.run(self.ctx(name=c.experiment), DAYS[:3])
                L = self.ledgers(c)
                self.assertEqual([a["record"] for a in L["days-A"]], ref)
                self.assertEqual([r["decision_day"] for r in L["status"] if r["kind"] == "terminal"], DAYS[:3])
                self.assertIsNone(c.anchors.get_pending(c.experiment))
                self.assertEqual(out["recovered"] != [], name != "versions.jsonl")

    def test_crash_before_the_anchor_moves(self):
        c = self.ctx()
        daily.run(c, DAYS[:1])
        real = st.Anchors.write
        calls = {"n": 0}

        def once(self_, *a, **k):
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("crash before the anchor")
            return real(self_, *a, **k)
        with mock.patch.object(st.Anchors, "write", once), self.assertRaises(RuntimeError):
            daily.run(self.ctx(), DAYS[:2])
        out = daily.run(self.ctx(), DAYS[:3])
        self.assertEqual([a["day"] for a in out["appended"]], [DAYS[2]])
        self.assertEqual(len(self.ledgers(c)["days-A"]), 3)

    def test_second_process_is_locked_out(self):
        c = self.ctx()
        c.root.mkdir(parents=True, exist_ok=True)
        with open(c.root / ".lock", "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            with self.assertRaises(daily.CycleError) as e:
                daily.run(self.ctx(), DAYS[:1])
            self.assertIn("EXPERIMENT_LOCKED", str(e.exception))
        self.assertFalse((c.root / "versions.jsonl").exists())

    def test_tail_deleted_or_rewritten_is_a_fork(self):
        for how in ("delete", "rewrite"):
            with self.subTest(how=how):
                c = self.ctx(name=f"f-{how}")
                daily.run(c, DAYS[:2])
                path = c.root / "days-A.jsonl"
                lines = path.read_bytes().splitlines(keepends=True)
                if how == "delete":
                    path.write_bytes(b"".join(lines[:-1]))
                else:
                    rec = json.loads(lines[-1])
                    rec["record"]["equity"] = 1.0
                    path.write_bytes(b"".join(lines[:-1]) + json.dumps(rec, sort_keys=True, separators=(",", ":")).encode() + b"\n")
                self.assert_refused_untouched(c, DAYS[:3], err=(st.AnchorError, daily.CycleError))

    def test_identity_changes_stop(self):
        daily.run(self.ctx(), DAYS[:1])
        for kw, code in ((dict(route_version="rv2"), "LEDGER_IDENTITY"), (dict(config="d" * 64), "LEDGER_IDENTITY"),
                         (dict(start=DAYS[1]), "START_CHANGED")):
            with self.subTest(**{k: str(v)[:6] for k, v in kw.items()}):
                with self.assertRaises(daily.CycleError) as e:
                    daily.run(self.ctx(**kw), DAYS[:2])
                self.assertIn(code, str(e.exception))


class UnprovableTails(Base):
    """astra impl r2 N2: rows beyond the anchor that are not the exact prefix of a pending intent never get anchored."""

    def interrupted_after_days_a(self):
        c = self.ctx()
        daily.run(c, DAYS[:1])
        with self.crash_after("status.jsonl", DAYS[1]), self.assertRaises(RuntimeError):
            daily.run(self.ctx(), DAYS[:2])
        return c

    def edit_last(self, path: Path, fn):
        lines = path.read_bytes().splitlines(keepends=True)
        rec = json.loads(lines[-1])
        fn(rec)
        path.write_bytes(b"".join(lines[:-1]) + json.dumps(rec, sort_keys=True, separators=(",", ":")).encode() + b"\n")

    def test_edited_unanchored_record(self):
        c = self.interrupted_after_days_a()
        self.edit_last(c.root / "days-A.jsonl", lambda r: r["record"].__setitem__("equity", 1.0))
        self.assert_refused_untouched(c, DAYS[:2])

    def test_wrong_record_day_and_edited_queue(self):
        for fn in (lambda r: r["record"].__setitem__("day", DAYS[0]),
                   lambda r: r.__setitem__("queue", r["queue"] + [{"ticker": "SAA", "result": "queued"}])):
            with self.subTest():
                self.tearDown()
                self.setUp()
                c = self.interrupted_after_days_a()
                self.edit_last(c.root / "days-A.jsonl", fn)
                self.assert_refused_untouched(c, DAYS[:2])

    def test_terminal_naming_another_version(self):
        c = self.ctx()
        daily.run(c, DAYS[:1])
        with mock.patch.object(st.Anchors, "clear_pending", side_effect=RuntimeError("crash")):
            with self.assertRaises(RuntimeError):
                daily.run(self.ctx(), DAYS[:2])
        # the day was anchored; now forge the anchored terminal's version: the anchor itself catches the rewrite
        v0 = self.ledgers(c)["versions"][0]["version"]
        self.edit_last(c.root / "status.jsonl", lambda r: r["detail"].__setitem__("version", v0))
        self.assert_refused_untouched(c, DAYS[:3], err=(st.AnchorError, daily.CycleError))

    def test_unanchored_rows_without_intent(self):
        c = self.interrupted_after_days_a()
        c.anchors.clear_pending(c.experiment)                     # an otherwise self-consistent tail, no intent
        self.assert_refused_untouched(c, DAYS[:2])

    def test_double_gap(self):
        c = self.ctx()
        daily.run(c, DAYS[:1])
        with self.crash_after("status.jsonl", DAYS[1]), self.assertRaises(RuntimeError):
            daily.run(self.ctx(), DAYS[:2])
        intent = c.anchors.get_pending(c.experiment)
        L = c.ledgers()                                           # a third day's version appears beyond the anchor
        extra = dict(intent["rows"]["versions"][0], decision_day=DAYS[2])
        L["versions"].append(extra)
        self.assert_refused_untouched(c, DAYS[:3])

    def test_type_only_edit_of_an_unanchored_row(self):
        """quick check K3: `false` -> `0` (and `true` -> `1`) leave a Python dict equal but change the canonical
        bytes; the unanchored row no longer is the intent's row and recovery stops."""
        for field, value in (("unsettled", 0), ("hedge_invariant", 0)):
            with self.subTest(field):
                self.tearDown()
                self.setUp()
                c = self.interrupted_after_days_a()
                path = c.root / "days-A.jsonl"
                lines = path.read_bytes().splitlines(keepends=True)
                original = json.loads(lines[-1])
                self.assertIs(original["record"][field], False)
                edited = json.loads(lines[-1])
                edited["record"][field] = value
                self.assertEqual(edited, original)                       # equal for Python ...
                line = json.dumps(edited, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
                self.assertNotEqual(line, lines[-1].rstrip(b"\n"))      # ... not as bytes
                path.write_bytes(b"".join(lines[:-1]) + line + b"\n")
                self.assert_refused_untouched(c, DAYS[:2])

    def test_incomplete_pending_version_objects(self):
        """quick check K2: the pending version's questions or second tape missing stops the recovery."""
        for field in ("questions", "T0005"):
            with self.subTest(field):
                self.tearDown()
                self.setUp()
                c = self.interrupted_after_days_a()
                v = c.anchors.get_pending(c.experiment)["rows"]["versions"][0]["version"]
                m = c.store.get_json(v)
                sha = m["questions"]["sha256"] if field == "questions" else m["tapes"]["T0005"]["sha256"]
                p = c.store.path(sha)
                p.chmod(0o644)
                p.unlink()
                before = self.snapshot_bytes(c)
                with self.assertRaises(Exception):
                    daily.run(self.ctx(), DAYS[:2])
                self.assertEqual(self.snapshot_bytes(c), before)

    def test_forged_delta_in_a_pending_version(self):
        """quick check K6: a pending version whose spec continues by prefix but whose new delta names the wrong day."""
        c = self.ctx()
        daily.run(c, DAYS[:1])
        with self.crash_after("days-A.jsonl", DAYS[1]), self.assertRaises(RuntimeError):
            daily.run(self.ctx(), DAYS[:2])
        intent = c.anchors.get_pending(c.experiment)
        vrow = intent["rows"]["versions"][0]
        m = c.store.get_json(vrow["version"])
        d = c.store.get_json(m["panel"]["deltas"][-1])
        d["day"] = DAYS[2]
        spec = dict(m["panel"], deltas=list(m["panel"]["deltas"][:-1]) + [c.store.put_json(d)])
        forged = c.store.put_json(dict(m, panel=spec))
        intent["rows"]["versions"][0] = dict(vrow, version=forged)
        intent["rows"]["days-A"][0] = dict(intent["rows"]["days-A"][0], version=forged)
        intent["rows"]["status"][0] = dict(intent["rows"]["status"][0], detail={"version": forged})
        c.anchors.set_pending(c.experiment, intent)
        path = c.root / "versions.jsonl"
        lines = path.read_bytes().splitlines(keepends=True)
        n, head = len(lines) - 1, json.loads(lines[-1])["prev_sha256"]
        line = daily.expected_lines(n, head, [intent["rows"]["versions"][0]])[0]
        path.write_bytes(b"".join(lines[:-1]) + line + b"\n")
        self.assert_refused_untouched(c, DAYS[:2])

    def test_missing_version_object(self):
        c = self.interrupted_after_days_a()
        v = c.anchors.get_pending(c.experiment)["rows"]["versions"][0]["version"]
        p = c.store.path(v)
        p.chmod(0o644)
        p.unlink()
        before = self.snapshot_bytes(c)
        with self.assertRaises(Exception):
            daily.run(self.ctx(), DAYS[:2])
        self.assertEqual(self.snapshot_bytes(c), before)


class PendingEvents(Base):
    def test_event_for_an_accepted_day_is_refused(self):
        c = self.ctx()
        daily.run(c, DAYS[:1])
        book = st.StatusBook(c.root / "status.jsonl")
        ev = book.event_row("exp1", "A", "rv1", DAYS[0], "DATA_NOT_READY", at="2026-12-14T00:00:00Z", detail={})
        c.anchors.set_pending("exp1", {"kind": "event", "day": DAYS[0], "experiment": "exp1",
                                       "config_sha256": c.config_sha256, "rows": {"status": [ev]}})
        book.ledger.append(ev)
        self.assert_refused_untouched(c, DAYS[:2])


class FirstDayAndRetries(Base):
    """astra impl r2 N3: a genesis anchor makes a first-day failure an ordinary, recoverable attempt."""

    def test_first_day_failures_then_success(self):
        i = PANEL.index[DAYS[0]]
        broken = copy.deepcopy(PANEL)
        for f in ("o", "h", "l", "c", "adj", "v"):
            broken.data["BIL"][f][i] = np.nan
        broken._derive()
        self.full = broken
        c = self.ctx()
        for _ in range(2):
            self.assertIn("ETF_BAR_MISSING", daily.run(self.ctx(), DAYS[:1])["stopped"])
        self.rows.pop(DAYS[0])
        self.full = PANEL
        self.assertIn("REGIME_NOT_READY", daily.run(self.ctx(), DAYS[:1])["stopped"])
        self.rows = rows_for(PANEL)
        out = daily.run(self.ctx(), DAYS[:2])
        self.assertEqual([a["day"] for a in out["appended"]], DAYS[:2])
        S = self.ledgers(c)["status"]
        self.assertEqual([r["event"] for r in S if r["kind"] == "event"], ["DATA_NOT_READY"] * 3)
        self.assertEqual([r["state"] for r in S if r["kind"] == "terminal"], ["OK", "OK"])
        cov = st.StatusBook(c.root / "status.jsonl").coverage(DAYS[:2], "exp1", "A", "rv1")
        self.assertEqual((cov["expected"], cov["missing"]), (2, []))

    def test_records_without_any_anchor_still_stop(self):
        c = self.ctx()
        daily.run(c, DAYS[:1])
        (c.anchors.root / "exp1.json").unlink()
        self.assert_refused_untouched(c, DAYS[:2])


class Readiness(Base):
    def assert_not_ready(self, code, c=None, days=DAYS[:2], appended=1):
        c = c or self.ctx()
        out = daily.run(c, days)
        self.assertIn(code, out["stopped"])
        L = self.ledgers(c)
        self.assertEqual(len(L["versions"]), appended)
        self.assertEqual([r["kind"] for r in L["status"]][-1], "event")

    def broken(self, mutate):
        full = copy.deepcopy(PANEL)
        mutate(full)
        full._derive()
        return full

    def test_required_etf_bar_missing(self):
        i = PANEL.index[DAYS[1]]

        def m(p):
            for f in ("o", "h", "l", "c", "adj", "v"):
                p.data["BIL"][f][i] = np.nan
        self.full = self.broken(m)
        self.assert_not_ready("ETF_BAR_MISSING")

    def test_fetch_failure_of_a_pool_name(self):
        def fresh(d):
            p = PANEL.truncated(PANEL.index[d])
            if d == DAYS[1]:
                p.meta = dict(p.meta, missing_prices={"SAB": "HTTPError"})
            return p
        self.assert_not_ready("PRICES_FETCH_FAILED", c=self.ctx(fresh_for=fresh))

    def test_first_day_pool_name_absent_without_a_flag(self):
        def fresh(d):
            p = copy.deepcopy(PANEL.truncated(PANEL.index[d]))
            del p.data["SAC"], p.sector["SAC"]
            p._derive()
            return p
        self.assert_not_ready("POOL_NAMES_ABSENT", c=self.ctx(fresh_for=fresh), days=DAYS[:1], appended=0)

    def test_first_day_filings_source_absent(self):
        def fresh(d):
            p = copy.deepcopy(PANEL.truncated(PANEL.index[d]))
            del p.filings["SAC"]
            p._derive()
            return p
        self.assert_not_ready("FILINGS_SOURCE_ABSENT", c=self.ctx(fresh_for=fresh), days=DAYS[:1], appended=0)

    def test_first_day_needs_a_trusted_baseline(self):
        self.assert_not_ready("NO_TRUSTED_BASELINE", c=self.ctx(baseline_snapshot=None), days=DAYS[:1], appended=0)

    def test_first_day_names_silently_missing_both_sessions(self):
        """quick check K5: names without bars on the session before and on the first day are measured against the
        trusted baseline, not against this fetch."""
        i = PANEL.index[DAYS[0]]

        def m(p):
            for tk in p.tickers()[:3]:
                for f in ("o", "c"):
                    p.data[tk][f][i - 1] = np.nan
                    p.data[tk][f][i] = np.nan
        self.full = self.broken(m)
        self.assert_not_ready("STOCK_BARS_MISSING", days=DAYS[:1], appended=0)

    def test_middle_day_failure_then_success(self):
        """Second confirmation check K4 (daily level): a middle day stops on a missing ETF bar, a later run with the
        corrected bar accepts it; the failed attempt stays as an event and every day has exactly one OK."""
        c = self.ctx()
        daily.run(c, DAYS[:1])
        i = PANEL.index[DAYS[1]]

        def m(p):
            for f in ("o", "h", "l", "c", "adj", "v"):
                p.data["BIL"][f][i] = np.nan
        self.full = self.broken(m)
        self.assertIn("ETF_BAR_MISSING", daily.run(self.ctx(), DAYS[:3])["stopped"])
        self.full = PANEL
        out = daily.run(self.ctx(), DAYS[:3])
        self.assertIsNone(out["stopped"])
        self.assertEqual([a["day"] for a in out["appended"]], DAYS[1:3])
        S = self.ledgers(c)["status"]
        self.assertEqual([(r["decision_day"], r["event"]) for r in S if r["kind"] == "event"], [(DAYS[1], "DATA_NOT_READY")])
        self.assertEqual([(r["decision_day"], r["state"]) for r in S if r["kind"] == "terminal"], [(d, "OK") for d in DAYS[:3]])

    def test_too_many_stock_bars_missing(self):
        i = PANEL.index[DAYS[1]]

        def m(p):
            for tk in p.tickers()[:3]:
                for f in ("o", "c"):
                    p.data[tk][f][i] = np.nan
        self.full = self.broken(m)
        self.assert_not_ready("STOCK_BARS_MISSING")

    def test_a_name_without_the_days_bar_is_never_a_question(self):
        """Mission design §9.4 (audit r1 B2): 1 of 101 stocks has no bar - the day is accepted, and neither a
        candidate nor an on-time node nor a probe makes that name a question; its history stays in the version."""
        i, tk = PANEL.index[DAYS[1]], "SAB"
        full = copy.deepcopy(PANEL)
        for k in range(61):
            name = f"X{k:02d}"
            full.data[name], full.sector[name], full.filings[name] = full.data["SAC"], full.sector["SAC"], []
        full.data[tk] = {f: a.copy() for f, a in full.data[tk].items()}
        for f in ("o", "h", "l", "c", "adj", "v"):
            full.data[tk][f][i:] = np.nan
        full._derive()
        self.assertEqual(len(full.tickers()), 101)
        self.full = full
        node = {"date": DAYS[1], "strategy": "S2", "type": "test", "detected_at": f"{DAYS[1]}T21:00:00Z"}
        c = self.ctx(strategy=scripted([(DAYS[1], tk), (DAYS[1], "SAD")]), pool=full.tickers(),
                     baseline_snapshot=readiness.snapshot(full, i - 2),
                     nodes_for=lambda: ([dict(node, ticker=tk), dict(node, ticker="SAC")], {"mode": "detected_at_only"}))
        out = daily.run(c, DAYS[:2])
        self.assertIsNone(out["stopped"])
        view = sn.SnapshotView(c.store, self.ledgers(c)["versions"][-1]["version"])
        qs = {q["ticker"]: q["sources"] for q in view.questions()}
        self.assertIn("node:S2:test", qs["SAC"])
        self.assertIn("SAD", qs)                                             # the other candidate is asked about
        self.assertNotIn(tk, qs)
        self.assertEqual(self.ledgers(c)["versions"][-1]["nodes_skipped"]["outside_universe"], 1)
        np.testing.assert_array_equal(view.panel().data[tk]["c"][:i], PANEL.data[tk]["c"][:i])

    def test_real_holding_and_real_queued_order_without_a_bar(self):
        """One name alone missing (overall missing share far below 1%): the day still stops (astra impl r2 N4)."""
        tk = "SAB"
        for case, buy_day, gap_day, appended in (("holding", DAYS[0], DAYS[2], 2), ("queued", DAYS[1], DAYS[2], 2)):
            with self.subTest(case=case):
                self.tearDown()
                self.setUp()
                c = self.ctx(strategy=scripted([(buy_day, tk)]))
                daily.run(c, DAYS[:2])
                rec = self.ledgers(c)["days-A"][-1]["record"]
                names = {p["ticker"] for p in rec["positions"]} | {o["ticker"] for o in rec["pending"]}
                self.assertIn(tk, names, case)
                i = PANEL.index[gap_day]
                self.full = self.broken(lambda p: [p.data[tk][f].__setitem__(i, np.nan) for f in ("o", "c")])
                self.assert_not_ready(f"MUST_NAME_BAR_MISSING: {tk}", c=self.ctx(strategy=scripted([(buy_day, tk)])),
                                      days=DAYS[:3], appended=appended)

    def test_another_routes_names_are_checked_too(self):
        """Route B holds a name route A never touched; its missing high on the day stops the day (implementation
        audit r1 B6)."""
        tk = "SAB"
        i = PANEL.index[DAYS[1]]
        self.full = self.broken(lambda p: p.data[tk]["h"].__setitem__(i, np.nan))
        self.assert_not_ready(f"MUST_NAME_BAR_MISSING: {tk}",
                              c=self.ctx(other_names=lambda d: (set(), {tk})), days=DAYS[:2], appended=1)
        self.tearDown()
        self.setUp()
        self.full = self.broken(lambda p: p.data[tk]["h"].__setitem__(i, np.nan))
        out = daily.run(self.ctx(other_names=lambda d: ({tk}, set())), DAYS[:2])   # queued only: o and c suffice
        self.assertIsNone(out["stopped"])

    def test_must_names_cover_holdings_queue_and_hedges(self):
        rec = {"positions": [{"ticker": "SAB"}], "pending": [{"ticker": "SAC"}], "hedges": {"XLK": {}},
               "preopen_orders": [["XLF", -1, 10]]}
        self.assertEqual(daily.must_names(ETFS, rec), {"BIL", "SPY", "SAB", "SAC", "XLK", "XLF"})

    def test_regime_row_missing_or_inconsistent(self):
        self.rows.pop(DAYS[1])
        self.assert_not_ready("REGIME_NOT_READY")
        self.tearDown()
        self.setUp()
        self.rows[DAYS[1]] = dict(self.rows[DAYS[1]], date=DAYS[2])
        self.assert_not_ready("REGIME_NOT_READY")

    def test_a_revised_bar_in_the_fresh_fetch_never_enters_the_versions(self):
        """append_day keeps the tape's own history; the next version continues the previous one by one session and
        still holds the bar as first accepted (astra impl r2 N6)."""
        c = self.ctx()
        daily.run(c, DAYS[:1])
        i0 = PANEL.index[DAYS[0]]
        self.full = self.broken(lambda p: p.data["SAD"]["l"].__setitem__(i0, float(p.data["SAD"]["l"][i0]) * 0.99))
        self.assertIsNone(daily.run(self.ctx(), DAYS[:2])["stopped"])
        V = self.ledgers(c)["versions"]
        m0, m1 = (c.store.get_json(v["version"]) for v in V)
        self.assertTrue(daily.sn.continues(m0["panel"], m1["panel"]))
        p2 = daily.sn.SnapshotView(c.store, V[-1]["version"]).panel()
        self.assertEqual(float(p2.data["SAD"]["l"][i0]), float(PANEL.data["SAD"]["l"][i0]))

    def test_history_check_on_the_continuation(self):
        """Whatever the tape builder returns, a continuation that is not the previous panel plus one session stops."""
        c = self.ctx()
        daily.run(c, DAYS[:1])
        with mock.patch.object(daily.sn, "panel_delta", lambda prev, new: None):
            self.assert_not_ready("HISTORY_CHANGED", c=self.ctx())

class ConfirmationFixes(Base):
    """Confirmation check K2, K4, K5, K6 and A2."""

    def test_an_index_read_as_a_record_is_still_expanded(self):
        """K2: the same bytes as a record of one source and as the index of another; the index's records must still
        be verified when it is reached as an index."""
        from product.arena_v3 import snapshot as sn
        c = self.ctx()
        d = DAYS[0]
        panel = PANEL.truncated(PANEL.index[d])
        line = {"key": "SAA:l", "available_at": d + "T23:00:00Z", "first_observed_at": d + "T23:00:00Z",
                "content": {"ticker": "SAA", "retrieved_at": d + "T23:00:00Z",
                            "items": [{"news_id": "1", "title_clean": "BODY-B", "publish_time": {"utc": d + "T20:00:00Z"}}]}}
        scratch = Store(self.tmp / "scratch")
        idx_entry, _ = sn.freeze_records(scratch, "news", [line], d, sn.cutoff_utc(d))
        index_json = scratch.get_json(idx_entry["sha256"])
        est = {"key": "SAA:e", "available_at": d + "T23:00:00Z", "first_observed_at": d + "T23:00:00Z",
               "content": index_json}                                     # a record whose bytes are the news index
        tapes = {k: {"version": 0, "signals": []} for k in ("T0005", "T0006")}
        version, m, _ = sn.freeze_day(c.store, decision_day=d, panel=panel, regime_rows={}, tapes=tapes,
                                      nodes={"kept": []}, questions=[], archives={"estimates": [est], "news": [line]},
                                      meta={"experiment": "exp1"})
        self.assertEqual(c.store.get_json(m["archives"]["news"]["sha256"]), index_json)
        body = index_json["records"][0]["record_version"]
        p = c.store.path(body)
        p.chmod(0o644)
        p.unlink()
        from product.arena_v3.store import StoreError
        with self.assertRaises(StoreError) as e:
            daily.verify_objects(c, version)
        self.assertIn(f"STORE_MISSING: {body}", str(e.exception))

    def test_full_panel_digest_is_required(self):
        """K6: a spec without its full-bytes digest is refused by both the object check and the loader."""
        from product.arena_v3 import snapshot as sn
        c = self.ctx()
        d = DAYS[0]
        tapes = {k: {"version": 0, "signals": []} for k in ("T0005", "T0006")}
        version, m, _ = sn.freeze_day(c.store, decision_day=d, panel=PANEL.truncated(PANEL.index[d]), regime_rows={},
                                      tapes=tapes, nodes={"kept": []}, questions=[], archives={}, meta={})
        spec = {k: v for k, v in m["panel"].items() if k != "bytes_sha256"}
        stripped = c.store.put_json(dict(m, panel=spec))
        with self.assertRaises(daily.CycleError):
            daily.verify_objects(c, stripped)
        with self.assertRaises(sn.SnapshotError):
            sn.load_panel(c.store, spec)
        daily.verify_objects(c, version)

    def test_forged_terminal_in_a_complete_unanchored_tail(self):
        """A2: all three rows appended, the anchor not yet moved, the terminal then rewritten to name day 1's version."""
        c = self.ctx()
        daily.run(c, DAYS[:1])
        with mock.patch.object(st.Anchors, "write", side_effect=RuntimeError("crash before the anchor")):
            with self.assertRaises(RuntimeError):
                daily.run(self.ctx(), DAYS[:2])
        v0 = self.ledgers(c)["versions"][0]["version"]
        path = c.root / "status.jsonl"
        lines = path.read_bytes().splitlines(keepends=True)
        rec = json.loads(lines[-1])
        rec["detail"]["version"] = v0
        path.write_bytes(b"".join(lines[:-1]) + json.dumps(rec, sort_keys=True, separators=(",", ":")).encode() + b"\n")
        before = self.snapshot_bytes(c)
        with self.assertRaises(daily.CycleError) as e:
            daily.run(self.ctx(), DAYS[:2])
        self.assertIn("TAIL_NOT_PENDING: status", str(e.exception))
        self.assertEqual(self.snapshot_bytes(c), before)



class Contemporaneous(Base):
    """A live day (implementation audit r1 B2, B3): the inputs come only from a receipt proven before the cutoff
    (`live.ReceiptInputs`); the host issuer accepts the version inside [cutoff, next open) and a formal read
    verifies it; a refused issuance leaves route A's day but no formal version, and `issue_accepted` retries it
    inside the window only; caller-supplied inputs for a live day are refused."""

    def live(self, clock, day=None):
        from datetime import timedelta
        from product.arena_v3 import live, snapshot as sn
        from product.arena_v3.mission import issuance as iz
        store = Store(self.tmp / "store")
        iss = iz.Issuer(self.tmp / "exp1", store, st.Anchors(self.tmp / "anchors"), "exp1", config_sha256="c" * 64,
                        program_sha256="p" * 64, required_categories=live.CATEGORIES, now=lambda: clock[0])
        d = day or DAYS[0]
        cut = sn.parse_ts(sn.cutoff_utc(d))
        clock[0] = cut - timedelta(hours=1)
        nodes = self.tmp / "nodes.jsonl"
        nodes.write_text("")
        arch = self.tmp / "history"
        for k in live.ARCHIVE_KINDS:
            (arch / k).mkdir(parents=True, exist_ok=True)
        cats = live.capture(store, panel=self.full.truncated(self.full.index[d]), regime_rows=self.rows,
                            node_path=nodes, node_name="nodes.jsonl", archive_root=arch,
                            sec_urls={"u": {"sha256": store.put_bytes(b"x")}}, sec_report={"failures": {}})
        row, _ = iss.receipt(decision_day=d, cutoff_utc=sn.cutoff_utc(d), started_at="a", finished_at="b",
                             categories=cats)
        inputs = {}

        def receipt_inputs(day):
            if day not in inputs:
                inputs[day] = live.ReceiptInputs(store, iss, row["sha256"], day)
            return inputs[day]
        ctx = self.ctx(availability="contemporaneous", purpose="formal", store=store, issuer=iss,
                       receipt_inputs=receipt_inputs, fresh_for=None, regime_for=None, nodes_for=None,
                       archives_for=None)
        return ctx, iss, cut

    def expected(self, d):
        from product.arena_v3 import snapshot as sn
        return {"experiment": "exp1", "config_sha256": "c" * 64, "purpose": "formal", "decision_day": d,
                "cutoff_utc": sn.cutoff_utc(d)}

    def test_issued_inside_the_window(self):
        from datetime import timedelta
        from product.arena_v3 import snapshot as sn
        clock = [None]
        ctx, iss, cut = self.live(clock)
        clock[0] = cut + timedelta(minutes=20)
        out = daily.run(ctx, DAYS[:1])
        self.assertEqual(out.get("issued"), DAYS[:1])
        v = self.ledgers(ctx)["versions"][0]["version"]
        row = iss.verify(v, expected=self.expected(DAYS[0]))
        self.assertEqual(set(row["derived"]), {"panel", "regime", "nodes", "questions", "tape:T0006", "tape:T0005",
                                               "archive:community", "archive:estimates", "archive:news"})
        self.assertTrue(all(d["inputs"] for k, d in row["derived"].items()))    # each bound to its raw inputs
        sn.SnapshotView(ctx.store, v, formal=True, issuer=iss, expected=self.expected(DAYS[0]))

    def test_caller_inputs_are_refused_for_a_live_day(self):
        """B2: a live day's inputs cannot come from the caller's own fetch."""
        from datetime import timedelta
        clock = [None]
        ctx, iss, cut = self.live(clock)
        clock[0] = cut + timedelta(minutes=20)
        bad = self.ctx(availability="contemporaneous", purpose="formal", store=ctx.store, issuer=iss,
                       receipt_inputs=ctx.receipt_inputs)               # fresh_for etc. from the caller as well
        with self.assertRaisesRegex(daily.CycleError, "CONTEMPORANEOUS_CALLER_INPUTS"):
            daily.run(bad, DAYS[:1])
        self.assertEqual(self.ledgers(bad)["versions"], [])

    def test_refused_then_retried_only_inside_the_window(self):
        from datetime import timedelta
        from product.arena_v3.mission import issuance as iz
        clock = [None]
        ctx, iss, cut = self.live(clock)
        clock[0] = cut + timedelta(minutes=20)
        with mock.patch.object(iz.Issuer, "issue", side_effect=RuntimeError("crash before the version row")):
            out = daily.run(ctx, DAYS[:1])
        self.assertEqual(len(out["not_issued"]), 1)
        self.assertEqual(len(self.ledgers(ctx)["days-A"]), 1)                  # route A keeps the day
        v = self.ledgers(ctx)["versions"][0]["version"]
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_NOT_ISSUED"):
            iss.verify(v, expected=self.expected(DAYS[0]))
        clock[0] = cut + timedelta(days=3)                                      # past the next open (Monday)
        with self.assertRaisesRegex(iz.IssuanceError, "FREEZE_OUTSIDE_WINDOW"):
            daily.issue_accepted(ctx, DAYS[0])
        clock[0] = cut + timedelta(hours=1)
        self.assertEqual(daily.issue_accepted(ctx, DAYS[0])["version"], v)
        self.assertEqual(daily.issue_accepted(ctx, DAYS[0])["version"], v)     # idempotent

    def test_late_receipt_is_refused_before_any_write(self):
        from datetime import timedelta
        from product.arena_v3 import live
        from product.arena_v3.mission import issuance as iz
        clock = [None]
        ctx, iss, cut = self.live(clock)
        clock[0] = cut + timedelta(minutes=20)
        bad = self.ctx(availability="contemporaneous", purpose="formal", store=ctx.store, issuer=iss,
                       receipt_inputs=lambda day: live.ReceiptInputs(ctx.store, iss, "f" * 64, day),
                       fresh_for=None, regime_for=None, nodes_for=None, archives_for=None)
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_MISSING"):
            daily.run(bad, DAYS[:1])
        self.assertEqual(self.ledgers(bad)["days-A"], [])
        self.assertEqual(self.ledgers(bad)["versions"], [])

    def test_mission_server_starts_only_on_the_issued_version(self):
        from datetime import timedelta
        from product.arena_v3 import snapshot as sn
        from product.mcp import mission_server as ms
        clock = [None]
        ctx, iss, cut = self.live(clock)
        clock[0] = cut + timedelta(minutes=20)
        daily.run(ctx, DAYS[:1])
        v = self.ledgers(ctx)["versions"][0]["version"]
        formal = {"issuance_root": str(self.tmp / "exp1"), "anchors_root": str(self.tmp / "anchors"),
                  "config_sha256": "c" * 64, "purpose": "formal"}
        sec = iss.receipt_categories(v)["sec"]

        from product.arena.clock import next_session
        from product.arena_v3.mission import inputs, issuance as iz

        def mission(version, sec_urls=sec, with_formal=True, public=None, **kw):
            ident = {"experiment_version": "exp1", "data_version": version, "decision_day": DAYS[0]}
            pub = public or inputs.public(sn.SnapshotView(ctx.store, version), experiment="exp1",
                                          next_open_utc=iz.next_open_utc(DAYS[0]), exec_day=next_session(DAYS[0]))
            inp = {"public": ctx.store.put_json(pub),
                   "private": ctx.store.put_json({"schema": "mission_input_private/v1", "route": "C", **ident})}
            cfg = {"schema": "mission_config/v1", "experiment": "exp1", "route": "C", "route_version": "rv",
                   "decision_day": DAYS[0], "cutoff_utc": sn.cutoff_utc(DAYS[0]), "next_open_utc": "x",
                   "attempt_id": "a", "version": version, "sessions_after": [], "sec_urls": sec_urls,
                   "universe": {"stocks": [], "menu": [], "extra": []}, "input": inp}
            if with_formal:
                cfg["formal"] = dict(formal, **kw)
            rundir = self.tmp / "runs" / str(len(list((self.tmp / "runs").glob("*"))) if (self.tmp / "runs").exists() else 0)
            rundir.mkdir(parents=True)
            return ms.Mission(ctx.store, rundir, ctx.store.put_json(cfg))
        self.assertEqual(mission(v).view.decision_day, DAYS[0])
        for bad in ({"purpose": "warmup"}, {"config_sha256": "d" * 64}):
            with self.assertRaises(sn.SnapshotError):
                mission(v, **bad)
        with self.assertRaisesRegex(sn.SnapshotError, "FORMAL_REQUIRED"):
            mission(v, with_formal=False)                                       # never an informal live read (B3)
        good = inputs.public(sn.SnapshotView(ctx.store, v), experiment="exp1",
                             next_open_utc=iz.next_open_utc(DAYS[0]), exec_day=next_session(DAYS[0]))
        with self.assertRaisesRegex(RuntimeError, "public input is not the issued version's"):
            mission(v, public=dict(good, questions=[]))                         # confirmation B3: content swapped
        with self.assertRaisesRegex(sn.SnapshotError, "SEC_MAP_NOT_ISSUED"):
            mission(v, sec_urls=ctx.store.put_json({"https://late": {"sha256": ctx.store.put_bytes(b"late")}}))
        other = self.ctx(name="exp2", store=ctx.store, root=self.tmp / "exp2")
        daily.run(other, DAYS[:1])                                              # retroactive, never issued
        with self.assertRaises(sn.SnapshotError):
            mission(self.ledgers(other)["versions"][0]["version"])


class ScriptAdapters(unittest.TestCase):
    """K4 and K5 at the command-line layer (scripts/harness-v3.py), with the data layer replaced."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hv3_cli", REPO / "scripts" / "harness-v3.py")
        cls.hv3 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.hv3)

    def test_every_run_fetches_again(self):
        calls = []

        def build(*a, **k):
            calls.append(k.get("end"))
            return PANEL
        with mock.patch("product.arena_v2.forward.build", build):
            for _ in range(2):                                  # two runs (each makes its own fetcher)
                f = self.hv3.warmup_fetcher(CFG2, DAYS[1], pool={}, unavailable=NO_UNAVAILABLE, delisted=NO_DELISTED)
                f(DAYS[0])
                f(DAYS[1])                                       # within one run: one fetch
        self.assertEqual(calls, [DAYS[1], DAYS[1]])

    def test_failed_names_are_tried_again_within_the_run(self):
        """Throttling during the full re-download: a second pass in the same run; never across runs."""
        import copy as cp
        calls = []
        broken = cp.deepcopy(PANEL)
        broken.meta = dict(broken.meta, missing_prices={"SAB": "HTTPError 429"})

        def build(*a, **k):
            calls.append(k.get("end"))
            return broken if len(calls) == 1 else PANEL
        with mock.patch("product.arena_v2.forward.build", build), mock.patch.object(self.hv3, "RETRY_PAUSE", 0.0):
            f = self.hv3.warmup_fetcher(CFG2, DAYS[1], pool={}, unavailable=NO_UNAVAILABLE, delisted=NO_DELISTED)
            p = f(DAYS[1])
        self.assertEqual(len(calls), 2)
        self.assertEqual(p.meta.get("missing_prices") or {}, {})
        self.assertEqual(p.meta["fetch_passes"], 2)
        calls.clear()

        def always(*a, **k):
            calls.append(1)
            return broken
        with mock.patch("product.arena_v2.forward.build", always), mock.patch.object(self.hv3, "RETRY_PAUSE", 0.0):
            p = self.hv3.warmup_fetcher(CFG2, DAYS[1], pool={}, unavailable=NO_UNAVAILABLE, delisted=NO_DELISTED)(DAYS[1])
        self.assertEqual(len(calls), self.hv3.FETCH_PASSES)               # bounded; the failure is then reported
        self.assertEqual(p.meta["missing_prices"], {"SAB": "HTTPError 429"})

    def test_trusted_baseline_needs_the_registered_fingerprint(self):
        prev = PANEL.calendar[PANEL.index[DAYS[0]] - 1]
        dev = PANEL.truncated(PANEL.index[prev])
        with mock.patch.object(self.hv3, "dev_inputs_readonly", lambda cfg, *, pool: (dev, {}, "f" * 64)):
            self.assertIsNotNone(self.hv3.trusted_baseline(CFG2, DAYS[0], "f" * 64, pool={}))
            self.assertIsNone(self.hv3.trusted_baseline(CFG2, DAYS[0], "e" * 64, pool={}))      # changed content
            self.assertIsNone(self.hv3.trusted_baseline(CFG2, DAYS[0], None, pool={}))          # no single registration
            self.assertIsNone(self.hv3.trusted_baseline(CFG2, DAYS[1], "f" * 64, pool={}))      # wrong session


class DataLayerRetry(unittest.TestCase):
    """Second confirmation check K4: with the real forward.build and get_price_history and only the download replaced,
    a run that saw a middle day's missing bar downloads again on the next run and gets the corrected bar."""

    @classmethod
    def setUpClass(cls):
        import importlib.util
        spec = importlib.util.spec_from_file_location("hv3_cli_retry", REPO / "scripts" / "harness-v3.py")
        cls.hv3 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.hv3)

    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        import os
        from product.mcp import settings
        self.env = os.environ.get("STOCK_AGENT_CACHE_DIR")
        os.environ["STOCK_AGENT_CACHE_DIR"] = str(self.tmp / "shared")       # a stand-in for the shared cache
        settings.cache.cache_clear()
        self._pause = mock.patch.object(self.hv3, "RETRY_PAUSE", 0.0)
        self._pause.start()
        self.addCleanup(self._pause.stop)

    def tearDown(self):
        import os
        from product.mcp import settings
        settings.cache.cache_clear()                                         # also undoes run_scoped_cache()
        if self.env is None:
            os.environ.pop("STOCK_AGENT_CACHE_DIR", None)
        else:
            os.environ["STOCK_AGENT_CACHE_DIR"] = self.env
        settings.cache.cache_clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_layers(self):
        """Third confirmation check K4: SEC may be read from the shared cache, prices never; nothing is written there."""
        from product.mcp import settings
        shared = settings.cache()
        sec_key = {"provider": "sec", "url": "https://data.sec.gov/submissions/CIK0000000001.json"}
        px_key = {"provider": "yahoo-chart", "ticker": "BIL", "interval": "1d"}
        shared.store(sec_key, b'{"a":1}', retrieved_at="2026-12-01T00:00:00Z")
        shared.store(px_key, b'{"b":1}', retrieved_at="2026-12-01T00:00:00Z")
        before = sorted(p.name for p in (self.tmp / "shared").rglob("*") if p.is_file())
        self.hv3.run_scoped_cache(self.tmp / "collect")
        c = settings.cache()
        rec = c.lookup(sec_key)
        self.assertEqual(c.read(rec), b'{"a":1}')
        self.assertIsNone(c.lookup(px_key))
        c.store(px_key, b'{"b":2}', retrieved_at="2026-12-02T00:00:00Z")
        c.store(sec_key, b'{"a":2}', retrieved_at="2026-12-02T00:00:00Z")
        self.assertEqual(sorted(p.name for p in (self.tmp / "shared").rglob("*") if p.is_file()), before)
        self.hv3.run_scoped_cache(self.tmp / "collect")                    # the next run sees no earlier price
        self.assertIsNone(settings.cache().lookup(px_key))

    def test_second_run_downloads_the_corrected_middle_day(self):
        from datetime import datetime as dt, time as dtime
        from zoneinfo import ZoneInfo
        from product.harness import gatekeeper as g1
        ny = ZoneInfo("America/New_York")
        days = ["2024-12-09", "2024-12-10", "2024-12-11"]
        stamps = [int(dt.combine(datetime.fromisoformat(d).date(), dtime(9, 30), ny).timestamp()) for d in days]
        downloads = {"daily": 0}

        def chart(closes):
            q = {"open": [1.0, 1.0, 1.0], "high": [1.0, 1.0, 1.0], "low": [1.0, 1.0, 1.0], "close": closes,
                 "volume": [1e9, 1e9, 1e9]}
            return json.dumps({"chart": {"result": [{"meta": {}, "timestamp": stamps, "events": {},
                                                     "indicators": {"quote": [q], "adjclose": [{"adjclose": closes}]}}]}}).encode()

        def fake_get(url, params, *, crumb=False):
            if params.get("interval") == "1d":
                downloads["daily"] += 1
                return chart([1.0, None, 1.0] if downloads["daily"] == 1 else [1.0, 1.0, 1.0])
            return chart([1.0, 1.0, 1.0])                         # the later-splits lookup: no events
        cfg = dict(CFG2, data_start="2024-12-09")
        closes = []
        with mock.patch("product.mcp.data_tools._yahoo_get", fake_get), \
                mock.patch.object(g1, "bench_etfs", lambda c: ["BIL"]):
            for _ in range(2):                                   # two runs, each with its own response cache
                self.hv3.run_scoped_cache(self.tmp / "collect")
                p = self.hv3.warmup_fetcher(cfg, days[-1], pool={}, unavailable=NO_UNAVAILABLE, delisted=NO_DELISTED)(days[-1])
                closes.append([float(x) for x in p.data["BIL"]["c"]])
        self.assertEqual(downloads["daily"], 2)
        self.assertTrue(np.isnan(closes[0][1]))
        self.assertEqual(closes[1], [1.0, 1.0, 1.0])

    def test_a_failed_download_never_falls_back_to_an_earlier_response(self):
        """A run whose download fails sees the failure, not the response an earlier run stored."""
        from datetime import datetime as dt, time as dtime
        from zoneinfo import ZoneInfo
        from product.harness import gatekeeper as g1
        ny = ZoneInfo("America/New_York")
        days = ["2024-12-09", "2024-12-10", "2024-12-11"]
        stamps = [int(dt.combine(datetime.fromisoformat(d).date(), dtime(9, 30), ny).timestamp()) for d in days]
        state = {"fail": False}

        def fake_get(url, params, *, crumb=False):
            if state["fail"]:
                raise OSError("download failed")
            q = {k: [1.0, 1.0, 1.0] for k in ("open", "high", "low", "close")}
            q["volume"] = [1e9] * 3
            return json.dumps({"chart": {"result": [{"meta": {}, "timestamp": stamps, "events": {},
                                                     "indicators": {"quote": [q], "adjclose": [{"adjclose": [1.0] * 3}]}}]}}).encode()
        cfg = dict(CFG2, data_start="2024-12-09")
        with mock.patch("product.mcp.data_tools._yahoo_get", fake_get), \
                mock.patch.object(g1, "bench_etfs", lambda c: ["BIL"]):
            self.hv3.run_scoped_cache(self.tmp / "collect")
            ok = self.hv3.warmup_fetcher(cfg, days[-1], pool={}, unavailable=NO_UNAVAILABLE, delisted=NO_DELISTED)(days[-1])
            self.assertEqual([float(x) for x in ok.data["BIL"]["c"]], [1.0, 1.0, 1.0])
            state["fail"] = True
            self.hv3.run_scoped_cache(self.tmp / "collect")
            bad = self.hv3.warmup_fetcher(cfg, days[-1], pool={}, unavailable=NO_UNAVAILABLE, delisted=NO_DELISTED)(days[-1])
        self.assertNotIn("BIL", bad.data)                         # no stored response stands in for the failure
        self.assertIn("download failed", bad.meta["missing_prices"]["BIL"])


if __name__ == "__main__":
    unittest.main()

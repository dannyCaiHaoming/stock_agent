"""Mission days end to end with the stand-in CLI (design harness-v3-mission.md §8, §11, §13 item 7 offline part;
implementation audit r1 B6, B8, B11, B14).
Historical: B, C and D run in parallel over the real server processes on the simulated clock and settle at the open
from the protected day plan (no launch file needed); route B's queue is finished with the decision of the attempt
the OK terminal names and the three simulations are stored; the next day replays B through the settled day and an
unsettled planned day stops it; settling is done once. Live: a contemporaneous version, every server in formal mode,
settling refused before the open. Report: the registered 39 keys; duplicates, unknown keys and stand-in rows refused.
No model, no network."""

from __future__ import annotations

import os
from pathlib import Path

from product.arena_v3 import daily
from product.arena_v3.mission import rehearsal as rh
from tests.harness_v2_helpers import CFG2
from tests.test_arena_v3_daily import DAYS, PANEL, Base
from tests.test_arena_v3_tape import factory

REPO = Path(__file__).resolve().parents[1]
UNIVERSE = {"stocks": PANEL.tickers(), "menu": ["SPY"], "extra": ["BIL"]}


class Fixture(Base):
    def setUp(self):
        super().setUp()
        self.c = self.ctx()
        daily.run(self.c, DAYS[:3])
        self.versions = self.ledgers(self.c)["versions"]
        self.mode = os.environ.get("FAKE_CLAUDE_MODE")
        os.environ["FAKE_CLAUDE_MODE"] = "normal"

    def tearDown(self):
        os.environ.pop("FAKE_CLAUDE_MODE", None) if self.mode is None else os.environ.__setitem__("FAKE_CLAUDE_MODE", self.mode)
        super().tearDown()

    def common(self, root=None, **kw):
        return dict(dict(store=self.c.store, root=root or self.tmp / "reh", anchors=self.c.anchors, experiment="exp1",
                         versions=self.versions, strategy=self.c.strategies["T0006"], cfg=CFG2,
                         decider_factory=factory, start=DAYS[0], mode="stand_in"), **kw)

    def launch(self, day, **kw):
        return rh.launch_day(day=day, universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3,
                             program_sha256="p" * 64, **self.common(**kw))

    def settle(self, day, **kw):
        return rh.settle_day(day=day, opener_now=None, kind="historical", **self.common(**kw))


class Day(Fixture):
    def test_two_days_in_order(self):
        self.launch(DAYS[1])
        (self.tmp / "reh" / "runs" / DAYS[1] / "launch.json").unlink()   # the plan in the ledger is enough
        out1 = self.settle(DAYS[1])
        rows = out1["rows"]
        self.assertEqual([r["route"] for r in rows], ["B", "C", "D"])
        for r in rows:
            self.assertTrue(r["accepted"] and r["eligible"], r)
            self.assertEqual(r["covered"], r["questions"])
            self.assertTrue(r["first_final_ok"] and r["final_format_ok"])
        b = out1["route_b"]
        self.assertEqual(b["decision_terminal"], "OK")
        self.assertEqual(set(b["sims"]), {"mechanical", "ranked_all", "agent"})
        again = self.settle(DAYS[1])                                    # resumable and idempotent (r2 N2)
        self.assertEqual(again["rows"], rows)
        with self.assertRaisesRegex(rh.DayError, "DAY_ALREADY_LAUNCHED"):
            self.launch(DAYS[1])
        rh.rehearse_day(day=DAYS[2], universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3,
                        program_sha256="p" * 64, **self.common())
        from product.arena_v3.mission import attempts as at
        host = at.Host(self.tmp / "reh" / "mission", self.c.store, self.c.anchors, "exp1", mode="stand_in")
        self.assertEqual([r["day"] for r in host.b_days()], [DAYS[1], DAYS[2]])
        self.assertEqual(len(host.report_rows()), 6)

    def test_settling_resumes_after_b_was_recorded_and_rows_were_not(self):
        """r2 N2: the process stops between route B's day and the report rows; settling again completes the rows
        from the protected records, without executing B's queue twice."""
        from unittest import mock
        from product.arena_v3.mission import attempts as at
        self.launch(DAYS[1])
        with mock.patch.object(at.Host, "record_rows", side_effect=KeyboardInterrupt("crash before the rows")):
            with self.assertRaises(KeyboardInterrupt):
                self.settle(DAYS[1])
        host = at.Host(self.tmp / "reh" / "mission", self.c.store, self.c.anchors, "exp1", mode="stand_in")
        self.assertEqual([r["day"] for r in host.b_days()], [DAYS[1]])
        self.assertEqual(host.report_rows(), [])
        with mock.patch.object(rh, "_settle_b", side_effect=AssertionError("B executed twice")):
            out = self.settle(DAYS[1])
        self.assertEqual([(r["route"], r["terminal"], r["final_format_ok"]) for r in out["rows"]],
                         [("B", "OK", True), ("C", "OK", True), ("D", "OK", True)])
        self.assertEqual(len(host.report_rows()), 3)

    def test_a_day_without_a_version_settles_through_its_plan(self):
        """r2 N3: a day that could not be frozen gets a protected plan without a version; its route-days settle as
        DATA_NOT_READY under the experiment's own route identities, once."""
        from product.arena_v3 import snapshot as sn
        rvs = rh.route_versions(rh.ROUTES, model=rh.MODEL, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                                mode="stand_in", purpose="rehearsal")
        rh.register_unlaunched(store=self.c.store, root=self.tmp / "reh", anchors=self.c.anchors, experiment="exp1",
                               day=DAYS[1], mode="stand_in", route_versions_=rvs, reason="NO_PROVEN_RECEIPT",
                               now=lambda: sn.parse_ts(sn.cutoff_utc(DAYS[1])))
        out = self.settle(DAYS[1])
        self.assertEqual([(r["terminal"], r["route_version"], r["questions"]) for r in out["rows"]],
                         [("DATA_NOT_READY", rvs[r], None) for r in "BCD"])
        self.assertEqual(self.settle(DAYS[1])["rows"], out["rows"])

    def test_not_ready_starts_no_process_and_b_settles_empty(self):
        """r2 A1: with the night's research data not ready no session process starts at all; every route records
        DATA_NOT_READY and route B's day settles with an empty queue."""
        from unittest import mock
        from product.arena_v3.mission import launcher as ln
        with mock.patch.object(ln, "run", side_effect=AssertionError("a session started")), \
                mock.patch.object(ln.subprocess, "Popen", side_effect=AssertionError("a process started")):
            self.launch(DAYS[1], not_ready="RESEARCH_NOT_READY: test")
        out = self.settle(DAYS[1])
        self.assertEqual([r["terminal"] for r in out["rows"]], ["DATA_NOT_READY"] * 3)
        self.assertEqual((out["route_b"]["queued"], out["route_b"]["decision_terminal"]), ([], "DATA_NOT_READY"))

    def test_report_stats_are_the_closeouts_not_the_log_files(self):
        """r2 N4: after the closeout the call logs are gone (or rewritten); the rows keep the final-format
        statistics fixed at the closeout."""
        self.launch(DAYS[1])
        for p in (self.tmp / "reh" / "runs" / DAYS[1]).glob("*/calls.jsonl"):
            p.unlink()
        out = self.settle(DAYS[1])
        self.assertEqual([(r["final_requests"], r["final_format_ok"], r["first_final_ok"]) for r in out["rows"]],
                         [(True, True, True)] * 3)

    def test_the_rehearsal_entry_resumes_without_launching_again(self):
        """Confirmation N2: the original entry (`rehearse_day`) is run again after a stop between B's day and the
        rows; no reservation or launch happens again, B's queue is written once, the rows are completed."""
        from unittest import mock
        from product.arena_v3.mission import attempts as at, launcher as ln
        kw = dict(day=DAYS[1], universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                  rehearsal_plan="P", **self.common())
        with mock.patch.object(at.Host, "record_rows", side_effect=KeyboardInterrupt("crash before the rows")):
            with self.assertRaises(KeyboardInterrupt):
                rh.rehearse_day(**kw)
        with mock.patch.object(ln, "run", side_effect=AssertionError("launched again")), \
                mock.patch.object(at.Host, "reserve", side_effect=AssertionError("reserved again")):
            out = rh.rehearse_day(**kw)
        self.assertEqual([r["terminal"] for r in out["rows"]], ["OK"] * 3)
        host = at.Host(self.tmp / "reh" / "mission", self.c.store, self.c.anchors, "exp1", mode="stand_in")
        self.assertEqual(len(host.b_days()), 1)
        plan = host.plan(DAYS[1])
        self.assertEqual(plan["rehearsal_plan"], "P")
        self.assertGreater(plan["registered_at_utc"], plan["at"])        # real time vs the simulated business time
        with self.assertRaisesRegex(rh.DayError, "PLAN_OF_ANOTHER_REHEARSAL"):
            rh.rehearse_day(**dict(kw, rehearsal_plan="Q"))

    def test_a_second_entry_while_the_first_runs_is_refused(self):
        """Confirmation-2 D5: while the first entry still runs (its plan registered, not yet settled) a second entry
        is refused and writes nothing - it never settles the day early on the simulated open; after the first ends,
        entering again returns the same rows without launching."""
        import threading
        from unittest import mock
        from product.arena_v3.mission import attempts as at, launcher as ln
        kw = dict(day=DAYS[1], universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                  rehearsal_plan="P", **self.common())
        real_launch, started, release, out = rh.launch_day, threading.Event(), threading.Event(), {}

        def slow_launch(**k):
            res = real_launch(**k)                       # the plan exists from here on
            started.set()
            release.wait(30)
            return res

        def first():
            out["first"] = rh.rehearse_day(**kw)
        with mock.patch.object(rh, "launch_day", slow_launch):
            t = threading.Thread(target=first)
            t.start()
            try:
                self.assertTrue(started.wait(60))
                host = at.Host(self.tmp / "reh" / "mission", self.c.store, self.c.anchors, "exp1", mode="stand_in")
                self.assertIsNotNone(host.plan(DAYS[1]))
                with self.assertRaisesRegex(rh.DayError, "DAY_IN_PROGRESS"):
                    rh.rehearse_day(**kw)
                self.assertEqual((host.report_rows(), host.b_days()), ([], []))   # nothing settled early
            finally:
                release.set()
                t.join(120)
        self.assertEqual([r["terminal"] for r in out["first"]["rows"]], ["OK"] * 3)
        with mock.patch.object(ln, "run", side_effect=AssertionError("launched again")):
            self.assertEqual(rh.rehearse_day(**kw)["rows"], out["first"]["rows"])

    def test_an_interrupted_entry_keeps_the_day_until_its_routes_end(self):
        """Confirmation-3 AD1: a SIGINT to the entry's thread while it waits for its route threads does not free the
        day: the entry keeps waiting for the routes (then re-raises), and a second entry in that window is refused."""
        import signal
        import threading
        import time
        from unittest import mock
        from product.arena_v3.mission import launcher as ln
        kw = dict(day=DAYS[1], universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                  rehearsal_plan="P", **self.common())
        running, release, seen, started, done = threading.Event(), threading.Event(), {}, [], []

        def route(host, plan, **k):
            started.append(plan.attempt["route"])
            running.set()
            release.wait(30)
            done.append(plan.attempt["route"])
            return {"released": False}

        def other():
            running.wait(30)
            signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
            time.sleep(1.0)                                       # the entry has taken the interrupt by now
            try:
                rh.rehearse_day(**kw)
                seen["second"] = "admitted"
            except rh.DayError as exc:
                seen["second"] = str(exc)
            finally:
                release.set()
        h = threading.Thread(target=other)
        with mock.patch.object(ln, "run", route):
            h.start()
            with self.assertRaises(KeyboardInterrupt):
                rh.rehearse_day(**kw)
            self.assertEqual(sorted(done), sorted(started))       # re-raised only after its routes ended
        h.join(60)
        self.assertIn("DAY_IN_PROGRESS", seen.get("second", ""))

    def test_an_interrupt_while_a_route_starts_leaves_no_route_to_run(self):
        """Minimal check R1: a SIGINT lands while a route thread is still starting (its start not yet returned, no
        ident); once the entry has left, that route never begins - it was never admitted."""
        import signal
        import threading
        import time
        from unittest import mock
        from product.arena_v3.mission import launcher as ln
        kw = dict(day=DAYS[1], universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                  rehearsal_plan="P", **self.common())
        gate, booting, ran = threading.Event(), threading.Event(), threading.Event()
        real_thread = threading.Thread

        slow, gone = [], []

        class Slow(real_thread):
            def _bootstrap_inner(self):
                slow.append(self)
                booting.set()
                gate.wait(10)                                     # the start cannot return before the gate opens
                try:
                    super()._bootstrap_inner()
                finally:
                    gone.append(self)                             # the thread body has really ended

        def route(host, plan, **k):
            ran.set()
            return {"released": False}

        def send():
            booting.wait(30)
            time.sleep(0.05)
            signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
        s = real_thread(target=send)
        s.start()
        with mock.patch.object(ln, "run", route):                # still the stand-in when a late route would run
            try:
                with mock.patch.object(threading, "Thread", Slow):
                    with self.assertRaises(KeyboardInterrupt):
                        rh.rehearse_day(**kw)
            finally:
                gate.set()
                s.join(30)
            deadline = time.monotonic() + 30
            while len(gone) < len(slow) and time.monotonic() < deadline:
                time.sleep(0.01)                                  # the late route threads have really finished
            self.assertTrue(slow and len(gone) == len(slow), (slow, gone))
            self.assertFalse(ran.is_set())                        # no route began after the entry left

    def test_the_day_stays_locked_while_an_admitted_route_lives_after_the_entry_escaped(self):
        """R1 confirmation: interrupts land on the routes' join, on the cleanup's join and on the cleanup's retry line,
        so the entry escapes while its admitted routes still run; every admitted route holds a duplicate of the day
        lock, so a second entry is refused until the routes end, after which the same entry resumes without a
        launch."""
        import inspect
        import sys
        import threading
        from unittest import mock
        from product.arena_v3.mission import launcher as ln
        kw = dict(day=DAYS[1], universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                  rehearsal_plan="P", **self.common())
        gate, calls, workers = threading.Event(), [], []
        real_thread = threading.Thread
        interrupts = [2]                                   # the routes' join, then the cleanup's join

        inside = threading.Semaphore(0)

        class J(real_thread):
            def join(self, timeout=None):
                if interrupts[0] > 0:
                    if interrupts[0] == 2:                        # first: only once all three routes are running
                        for _ in range(3):
                            inside.acquire(timeout=30)
                    interrupts[0] -= 1
                    raise KeyboardInterrupt
                return super().join(timeout)

        def route(host, plan, **k):
            calls.append(plan.attempt["route"])
            workers.append(threading.current_thread())
            inside.release()
            gate.wait(60)
            return {"released": False}
        src = inspect.getsource(rh).splitlines()                # offsets of the cleanup's retry line in launch_day
        start = next(i for i, x in enumerate(src) if x.startswith("def launch_day("))
        retry = next(i for i in range(start, len(src)) if src[i].strip() == "continue"
                     and "except BaseException" in src[i - 1]) - start
        fired = []

        def trace(frame, event, arg):
            if frame.f_code.co_name != "launch_day":
                return None

            def local(frame, event, arg):
                if event == "line" and frame.f_lineno - frame.f_code.co_firstlineno == retry and not fired:
                    fired.append(frame.f_lineno)
                    raise KeyboardInterrupt                   # the third interrupt, on the retry itself
                return local
            return local
        with mock.patch.object(ln, "run", route):
            try:
                with mock.patch.object(threading, "Thread", J):
                    sys.settrace(trace)
                    try:
                        with self.assertRaises(KeyboardInterrupt):
                            rh.rehearse_day(**kw)
                    finally:
                        sys.settrace(None)
                self.assertTrue(fired)                            # the entry escaped through the retry line
                self.assertTrue(any(w.is_alive() for w in workers))
                with self.assertRaisesRegex(rh.DayError, "DAY_IN_PROGRESS"):
                    rh.rehearse_day(**kw)                         # an admitted route still keeps the day locked
            finally:
                gate.set()
                for w in workers:
                    w.join(30)
            launched = len(calls)
            rh.rehearse_day(**kw)                                 # free again: resumes from the plan
            self.assertEqual(len(calls), launched)

    def test_a_never_run_plan_is_refused_before_the_open_and_writes_nothing(self):
        """Confirmation C3: recording a day as never run before its open is refused inside the host lock and
        leaves no plan; the night can still launch normally."""
        from product.arena_v3 import snapshot as sn
        from product.arena_v3.mission import attempts as at
        rvs = rh.route_versions(rh.ROUTES, model=rh.MODEL, reserve_usd=2.0, minutes=3, program_sha256="p" * 64,
                                mode="stand_in", purpose="rehearsal")
        with self.assertRaisesRegex(at.HostError, "BEFORE_THE_OPEN"):
            rh.register_unlaunched(store=self.c.store, root=self.tmp / "reh", anchors=self.c.anchors,
                                   experiment="exp1", day=DAYS[1], mode="stand_in", route_versions_=rvs,
                                   reason="NOT_RUN", now=lambda: sn.parse_ts(sn.cutoff_utc(DAYS[1])),
                                   data_failure=False)
        host = at.Host(self.tmp / "reh" / "mission", self.c.store, self.c.anchors, "exp1", mode="stand_in")
        self.assertIsNone(host.plan(DAYS[1]))
        self.launch(DAYS[1])
        self.assertIsNotNone(host.plan(DAYS[1]))

    def test_unsettled_planned_day_stops_the_next_launch(self):
        """B11: a planned day whose B queue was never settled is not replayed as an empty queue."""
        self.launch(DAYS[1])
        with self.assertRaisesRegex(rh.DayError, "UNSETTLED_PRIOR_DAY"):
            self.launch(DAYS[2])

    def test_real_mode_runs_all_three_routes_or_none(self):
        """B8: a real day cannot launch a chosen subset of routes."""
        with self.assertRaisesRegex(rh.DayError, "ROUTES_FIXED"):
            rh.launch_day(day=DAYS[1], universe=UNIVERSE, sec_urls=None, routes=["C"], **self.common(mode="real"))
        with self.assertRaisesRegex(rh.DayError, "ROUTES_INVALID"):
            rh.launch_day(day=DAYS[1], universe=UNIVERSE, sec_urls=None, routes=["C", "C"], **self.common())

    def test_budget_is_judged_for_all_routes_before_b_is_dropped(self):
        """r2 B8: a budget that holds two routes but not three pauses the whole day, even when B would have been
        dropped for missing data."""
        from unittest import mock
        from product.arena_v3.mission import attempts as at
        with mock.patch.object(rh, "b_execution_problems", return_value=["XYZ"]):
            self.launch(DAYS[1], cap_usd=4.0)                          # 3 x 2.0 > 4.0
        host = at.Host(self.tmp / "reh" / "mission", self.c.store, self.c.anchors, "exp1", mode="stand_in")
        paused = sorted(r["route"] for r in host.attempts.records() if r["kind"] == "budget_paused")
        self.assertEqual(paused, ["B", "C", "D"])
        self.assertEqual(host.plan(DAYS[1])["routes"], {})
        with self.assertRaisesRegex(rh.DayError, "LIMIT_INVALID: reserve_usd"):
            rh.launch_day(day=DAYS[2], universe=UNIVERSE, sec_urls=None, reserve_usd=float("inf"), **self.common())

    def test_formal_launch_refuses_an_unissued_version(self):
        from product.arena_v3.mission import issuance as iz
        with self.assertRaises(Exception) as e:
            rh.launch_day(day=DAYS[1], universe={"stocks": [], "menu": [], "extra": []}, sec_urls=None,
                          formal={"issuance_root": str(self.tmp / "none"), "anchors_root": str(self.tmp / "anchors"),
                                  "config_sha256": "c" * 64, "purpose": "live"},
                          issuer=iz.Issuer(self.tmp / "none", self.c.store, self.c.anchors, "exp1",
                                           config_sha256="c" * 64), **self.common(root=self.tmp / "x"))
        self.assertIn("FORMAL", str(e.exception))
        self.assertFalse((self.tmp / "x" / "runs").exists())          # nothing launched


class Report(Base):
    PLAN = {"historical": [f"2026-10-{d:02d}" for d in range(1, 11)], "live": ["2026-12-15", "2026-12-16",
                                                                             "2026-12-17"], "mode": "real"}

    def row(self, day, route, kind="historical", **kw):
        return dict({"day": day, "route": route, "kind": kind, "mode": "real", "launched": True,
                     "final_requests": True, "final_format_ok": True, "first_final_ok": True, "accepted": True,
                     "eligible": True, "questions": 5, "covered": 5, "cost_usd": 1.0, "seconds": 60}, **kw)

    def test_fixed_keys(self):
        rows = [self.row(d, r) for d in self.PLAN["historical"] for r in "BCD"]
        rep = rh.report(rows, plan=self.PLAN)
        self.assertEqual((rep["planned"], rep["rows"], rep["final_format_ok"]), (39, 30, 30))
        self.assertFalse(rep["final_format_pass"])                       # the 9 live route-days count as failed
        self.assertEqual(rep["by_kind"]["live"]["questions_undetermined"], 9)
        with self.assertRaisesRegex(rh.DayError, "ROW_DUPLICATE"):
            rh.report([self.row("2026-10-01", "B")] * 38, plan=self.PLAN)   # 38 copies of one success
        with self.assertRaisesRegex(rh.DayError, "ROW_NOT_PLANNED"):
            rh.report([self.row("2026-11-11", "B")], plan=self.PLAN)
        with self.assertRaisesRegex(rh.DayError, "ROW_MODE"):
            rh.report([self.row("2026-10-01", "B", mode="stand_in")], plan=self.PLAN)
        with self.assertRaisesRegex(rh.DayError, "ROW_KIND"):
            rh.report([self.row("2026-12-15", "B", kind="historical")], plan=self.PLAN)
        nine_four = dict(self.PLAN, historical=self.PLAN["historical"][:9],
                         live=self.PLAN["live"] + [self.PLAN["historical"][9]])
        with self.assertRaisesRegex(rh.DayError, "PLAN_SIZE"):                 # r2 N4: 9 + 4 is not the plan
            rh.report([], plan=nine_four)
        full = rows + [self.row(d, r, kind="live") for d in self.PLAN["live"] for r in "BCD"]
        full[0] = dict(full[0], final_format_ok=False, accepted=False, eligible=False, first_final_ok=False)
        rep = rh.report(full, plan=self.PLAN)
        self.assertEqual((rep["final_format_ok"], rep["final_format_pass"], rep["accepted"]), (38, True, 38))


class LiveDay(Base):
    """A contemporaneous day: the version issued from a proven receipt, every server process started in formal mode
    over the issuer, the host on a clock inside the night; settling refuses before the open."""

    def setUp(self):
        super().setUp()
        self.mode = os.environ.get("FAKE_CLAUDE_MODE")
        os.environ["FAKE_CLAUDE_MODE"] = "normal"

    def tearDown(self):
        os.environ.pop("FAKE_CLAUDE_MODE", None) if self.mode is None else os.environ.__setitem__("FAKE_CLAUDE_MODE", self.mode)
        super().tearDown()

    def test_formal_servers_and_settle_after_the_open(self):
        from datetime import timedelta
        from product.arena.clock import next_session, open_utc
        from product.arena_v3 import snapshot as sn
        from tests.test_arena_v3_daily import Contemporaneous
        d = DAYS[0]
        nopen = open_utc(next_session(d))
        clock = [None]
        ctx, iss, cut = Contemporaneous.live(self, clock)
        clock[0] = cut + timedelta(minutes=15)
        self.assertEqual(daily.run(ctx, [d]).get("issued"), [d])
        versions = self.ledgers(ctx)["versions"]
        formal = {"issuance_root": str(self.tmp / "exp1"), "anchors_root": str(self.tmp / "anchors"),
                  "config_sha256": "c" * 64, "purpose": "formal"}
        common = dict(store=ctx.store, root=self.tmp / "exp1" / "routes", anchors=ctx.anchors, experiment="exp1",
                      versions=versions, strategy=ctx.strategies["T0006"], cfg=CFG2, decider_factory=factory,
                      start=d, mode="stand_in")
        rh.launch_day(day=d, universe=UNIVERSE, sec_urls=None, reserve_usd=2.0, minutes=3, formal=formal, issuer=iss,
                      host_now=rh.SimClock(sn.cutoff_utc(d)), program_sha256="p" * 64, **common)
        with self.assertRaisesRegex(rh.DayError, "BEFORE_THE_OPEN"):
            rh.settle_day(day=d, opener_now=lambda: nopen - timedelta(seconds=1), kind="live", **common)
        out = rh.settle_day(day=d, opener_now=lambda: nopen, kind="live", **common)
        self.assertEqual([(r["kind"], r["terminal"]) for r in out["rows"]], [("live", "OK")] * 3)


if __name__ == "__main__":
    import unittest
    unittest.main()

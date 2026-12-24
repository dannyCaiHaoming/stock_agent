"""The rehearsal plan registry of scripts/harness-v3.py (implementation audit r2 N4, confirmation C1, C4, N4): a plan
is registered once in a protected, anchored ledger before any run; only the fixed 10 historical days and three
distinct XNYS live days are accepted; a run with another mode, budget, time limit or program is refused; an
unregistered digest is refused; an interrupted registration is never anchored by a later different one; a live day
is bound to one experiment; day plans are ordered against the plan by their real registration time. The rehearsal
experiment check is stubbed (it needs the registered v2 inputs); no network, no model."""

from __future__ import annotations

import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

REPO = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("hv3_plan_test", REPO / "scripts" / "harness-v3.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Plans(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.m = load()
        self.pool: dict = {}
        self.patches = [mock.patch.object(self.m, "V3", self.tmp / "v3"),
                        mock.patch.object(self.m, "_rehearsal_env",
                                          lambda e: {"root": self.tmp / "v3" / "rehearsal" / e, "pool": self.pool})]
        for p in self.patches:
            p.start()
        (self.tmp / "v3" / "rehearsal" / "v3-rehearsal-x").mkdir(parents=True)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def args(self, **kw):
        return SimpleNamespace(**dict(dict(experiment="v3-rehearsal-x", live_days="2026-12-16,2026-12-17,2026-12-18",
                                           reserve=5.0, minutes=90.0, stand_in=True), **kw))

    def test_register_once_and_check_runs(self):
        out = self.m.cmd_rehearsal_plan(self.args())
        sha = out["plan_sha256"]
        self.assertEqual(self.m.cmd_rehearsal_plan(self.args())["note"], "already registered")
        plan = self.m.registered_plan(sha)["plan"]
        self.assertEqual(plan["historical"], list(self.m.REHEARSAL_DAYS))
        self.m._check_plan_run(plan, mode="stand_in", reserve=5.0, minutes=90.0)
        for bad in (dict(mode="real", reserve=5.0, minutes=90.0), dict(mode="stand_in", reserve=6.0, minutes=90.0),
                    dict(mode="stand_in", reserve=5.0, minutes=30.0)):
            with self.assertRaisesRegex(SystemExit, "PLAN_MISMATCH"):
                self.m._check_plan_run(plan, **bad)
        with mock.patch.object(self.m, "code_digest", return_value="0" * 64):
            with self.assertRaisesRegex(SystemExit, "PLAN_MISMATCH"):
                self.m._check_plan_run(plan, mode="stand_in", reserve=5.0, minutes=90.0)
        with self.assertRaisesRegex(SystemExit, "PLAN_NOT_REGISTERED"):
            self.m.registered_plan("f" * 64)

    def test_live_days_and_real_sec_readiness(self):
        for days in ("2026-12-16,2026-12-17", "2026-12-16,2026-12-16,2026-12-17", "2026-12-16,2026-12-19,2026-12-21"):
            with self.assertRaisesRegex(SystemExit, "PLAN_LIVE_DAYS"):
                self.m.cmd_rehearsal_plan(self.args(live_days=days))     # too few, repeated, a Saturday
        with self.assertRaisesRegex(SystemExit, "PLAN_SEC_NOT_READY"):
            self.m.cmd_rehearsal_plan(self.args(stand_in=False))         # no ready SEC collection for a real plan


    def test_an_interrupted_registration_is_never_anchored_by_another(self):
        """Confirmation C4: P1's row is appended, its anchor never moves; registering P2 afterwards does not make
        P1 a registered plan - the unexplained tail stops the registry."""
        from product.arena_v3.status import AnchorError, Anchors
        self.m.cmd_rehearsal_plan(self.args())                           # P0, anchored
        real = Anchors.write

        def write(anc, name, ledgers, *, at):
            if name == self.m.PLANS_ANCHOR:
                raise KeyboardInterrupt("crash after the row, before the anchor")
            return real(anc, name, ledgers, at=at)
        with mock.patch.object(Anchors, "write", write), self.assertRaises(KeyboardInterrupt):
            self.m.cmd_rehearsal_plan(self.args(reserve=6.0))           # P1 interrupted
        p1 = [r for r in self.m._plans().ledger.records() if r["plan"]["reserve_usd"] == 6.0][0]["plan_sha256"]
        self.m.registered_plan(p1)                                     # recovery completes exactly the pending row
        (self.tmp / "v3" / "anchors" / f"{self.m.PLANS_ANCHOR}.pending.json").unlink(missing_ok=True)
        self.m._plans().ledger.append({"kind": "rehearsal_plan", "plan": {"x": 1}, "plan_sha256": "f" * 64})
        with self.assertRaises(AnchorError):                            # an unexplained tail: nothing proceeds
            self.m.cmd_rehearsal_plan(self.args(reserve=7.0))
        with self.assertRaises(AnchorError):
            self.m.registered_plan("f" * 64)

    def test_a_tail_equal_only_as_python_objects_is_not_the_pending_row(self):
        """Confirmation-2 A2: recovery completes a pending row only on equal canonical bytes - a tail holding `1`
        where the intent holds `true` stops the registry (the same rule serves the issuer and the host)."""
        from product.arena_v3.status import AnchorError, Anchors, ProtectedLedger, same_rows
        anc = Anchors(self.tmp / "anc")
        led = ProtectedLedger(self.tmp / "reg" / "rows.jsonl", anc, "reg")
        led.append({"kind": "isolation_probe", "ok": False, "at": "t1"})
        anc.set_pending("reg", {"row": {"kind": "isolation_probe", "ok": True, "at": "t2"}})
        led.ledger.append({"kind": "isolation_probe", "ok": 1, "at": "t2"})
        with self.assertRaises(AnchorError):
            led.rows()
        self.assertFalse(same_rows([{"ok": True}], [{"ok": 1}]))
        self.assertTrue(same_rows([{"a": 1, "b": [True]}], [{"b": [True], "a": 1}]))

    def live_cfg(self, tag="a", **over):
        cfg = dict({"mode": "stand_in", "program_sha256": self.m.code_digest(), "reserve_usd": 5.0, "minutes": 90.0,
                    "model": "claude-opus-5-5", "tag": tag}, **over)
        return cfg, self.m.live_experiment_name(cfg)

    def bindings(self):
        return [r for r in self.m._plans().rows() if r.get("kind") == "live_assignment"]

    def test_live_days_bind_one_experiment_and_day_plans_follow_the_plan(self):
        sha = self.m.cmd_rehearsal_plan(self.args())["plan_sha256"]
        (ca, ea), (cb, eb) = self.live_cfg("a"), self.live_cfg("b")
        self.m.assign_live(sha, ea, "2026-12-16", config=ca)
        self.m.assign_live(sha, ea, "2026-12-16", config=ca)             # idempotent
        with self.assertRaisesRegex(SystemExit, "LIVE_DAY_BOUND_TO_ANOTHER_EXPERIMENT"):
            self.m.assign_live(sha, eb, "2026-12-16", config=cb)
        with self.assertRaisesRegex(SystemExit, "NOT_IN_PLAN"):
            self.m.assign_live(sha, ea, "2026-12-21", config=ca)
        with self.assertRaisesRegex(SystemExit, "LIVE_CONFIG_NOT_THE_EXPERIMENT"):
            self.m.assign_live(sha, ea, "2026-12-17", config=cb)
        cc, ec = self.live_cfg("c", reserve_usd=9.0)
        with self.assertRaisesRegex(SystemExit, "LIVE_EXPERIMENT_NOT_PLANNED"):
            self.m.assign_live(sha, ec, "2026-12-17", config=cc)
        reg = self.m.registered_plan(sha)["registered_at"]
        later = "2999-01-01T00:00:00.000000Z"
        ok = [{"day": "2026-10-23", "rehearsal_plan": sha, "registered_at_utc": later, "at": "2026-10-24T02:30:00Z"}]
        self.m.check_day_plans(ok, sha, reg, {"2026-10-23"})          # simulated business time orders nothing
        for bad in ({"rehearsal_plan": None}, {"rehearsal_plan": "0" * 64}, {"registered_at_utc": "2000-01-01T00:00:00Z"}):
            with self.assertRaisesRegex(SystemExit, "DAY_PLAN_NOT_UNDER_THE_PLAN"):
                self.m.check_day_plans([dict(ok[0], **bad)], sha, reg, {"2026-10-23"})

    def test_concurrent_first_bindings_let_exactly_one_experiment_on(self):
        """Confirmation-2 D2: two experiments reach the registry for the same live day before either writes; the
        check runs inside the registry lock, so exactly one is bound and the other stops."""
        import threading
        from product.arena_v3.status import ProtectedLedger
        sha = self.m.cmd_rehearsal_plan(self.args())["plan_sha256"]
        both = [self.live_cfg("a"), self.live_cfg("b")]
        gate, real, out = threading.Barrier(2, timeout=20), ProtectedLedger.append, {}

        def append(led, body, *, unless=None):
            if body.get("kind") == "live_assignment":
                gate.wait()                                          # both past every read, neither written
            return real(led, body, unless=unless)

        def bind(cfg, exp):
            try:
                self.m.assign_live(sha, exp, "2026-12-16", config=cfg)
                out[exp] = "ok"
            except SystemExit as exc:
                out[exp] = str(exc)
        with mock.patch.object(ProtectedLedger, "append", append):
            ts = [threading.Thread(target=bind, args=x) for x in both]
            for t in ts:
                t.start()
            for t in ts:
                t.join(60)
        self.assertEqual(sorted(v == "ok" for v in out.values()), [False, True], out)
        self.assertIn("LIVE_DAY_BOUND_TO_ANOTHER_EXPERIMENT", next(v for v in out.values() if v != "ok"))
        winner = next(e for e, v in out.items() if v == "ok")
        self.assertEqual([r["experiment"] for r in self.bindings()], [winner])

    def test_live_days_never_collected_or_never_run_reach_the_report(self):
        """Confirmation-2 D3, from the entries to the report: a call outside the night binds nothing; a night with
        no collection at all (no receipt, no experiment file) is bound, recorded without a version and settled as
        DATA_NOT_READY; a day a replacement experiment never ran is bound by live-settle after the open and settles
        as MISSED; the report finds both experiments from the bindings and counts their six rows."""
        from datetime import timedelta
        from product.arena_v3 import snapshot as sn
        from product.arena_v3.mission import attempts as at, issuance as iz
        from product.arena_v3.status import Anchors
        from product.arena_v3.store import Store, canonical, sha256_hex
        from tests.harness_v2_helpers import CFG2
        sha = self.m.cmd_rehearsal_plan(self.args())["plan_sha256"]
        (self.tmp / "v3" / "rehearsal" / "v3-rehearsal-x" / "versions.jsonl").touch()
        d1, d2 = "2026-12-16", "2026-12-17"
        clock, real_dt = [None], self.m.datetime

        class Clock(real_dt):
            @classmethod
            def now(cls, tz=None):
                return clock[0]

        def ident(tag, start):
            cfg, exp = self.live_cfg(tag, start=start)
            return {"cfg": CFG2, "strategies": {"T0006": None}, "route_version": "rv-a",
                    "pool": {"AAA": "x", "TECH": "y"}, "effective_pool": {"AAA": "x"},
                    "unavailable": {"names": ["TECH"], "reasons": {"TECH": "r"}, "registry_sha256": "r" * 64},
                    "delisted": {"names": {"GONE": "2026-12-01"}, "registry_sha256": "d" * 64, "pinned": {}},
                    "baseline": None, "config": cfg, "config_sha": sha256_hex(canonical(cfg)), "experiment": exp,
                    "root": self.tmp / "v3" / "live" / exp, "mode": "stand_in"}
        idents = {d1: ident("a", d1), d2: ident("b", d2)}

        def args(day):
            return SimpleNamespace(day=day, start=day, plan=sha, sessions=True, stand_in=True, approved=False,
                                   reserve=5.0, minutes=90.0, baseline_experiment=None, trigger="test")
        from product.arena_v3 import daily as dl
        real_ctx, pools, gone = dl.Context, [], []

        def context(**kw):
            pools.append(kw["pool"])
            gone.append(kw["delisted"])
            return real_ctx(**kw)
        with mock.patch.object(self.m, "datetime", Clock), \
                mock.patch.object(self.m, "live_identity", lambda a: idents[a.start]), \
                mock.patch.object(dl, "Context", context):
            clock[0] = sn.parse_ts(sn.cutoff_utc(d1)) - timedelta(minutes=5)
            with self.assertRaisesRegex(SystemExit, "OUTSIDE_THE_NIGHT"):
                self.m.cmd_live_run(args(d1))
            self.assertEqual(self.bindings(), [])                       # nothing bound outside the night
            # confirmation-3 AD3: a planned live day is never run or settled without its plan
            clock[0] = sn.parse_ts(sn.cutoff_utc(d1)) + timedelta(minutes=30)
            for bad in (dict(sessions=False), dict(plan=None)):
                with self.assertRaisesRegex(SystemExit, "PLANNED_LIVE_DAY"):
                    self.m.cmd_live_run(SimpleNamespace(**dict(vars(args(d1)), **bad)))
            clock[0] = sn.parse_ts(iz.next_open_utc(d2)) + timedelta(minutes=1)
            with self.assertRaisesRegex(SystemExit, "PLANNED_LIVE_DAY"):
                self.m.cmd_live_settle(SimpleNamespace(**dict(vars(args(d2)), plan=None)))
            self.assertFalse((idents[d1]["root"] / "routes").exists() or (idents[d2]["root"] / "routes").exists())
            clock[0] = sn.parse_ts(sn.cutoff_utc(d1)) + timedelta(minutes=30)
            self.assertEqual(self.m.cmd_live_run(args(d1))["reason"], "NO_PROVEN_RECEIPT")
            self.assertFalse((idents[d1]["root"] / "config.json").exists())
            clock[0] = sn.parse_ts(iz.next_open_utc(d1)) + timedelta(minutes=1)
            self.m.cmd_live_settle(args(d1))
            clock[0] = sn.parse_ts(iz.next_open_utc(d2)) + timedelta(minutes=1)
            self.m.cmd_live_settle(args(d2))                             # never run: bound, then MISSED
        self.assertTrue(pools and all(x == ["AAA"] for x in pools), pools)  # live cycles run on P - U (§9.1)
        self.assertTrue(all(x == {"GONE": "2026-12-01"} for x in gone), gone)   # and know who left (§9.2)
        rep = self.m.cmd_rehearsal_report(SimpleNamespace(plan=sha))
        self.assertEqual(rep["live_experiments"], {idents[d1]["experiment"]: [d1], idents[d2]["experiment"]: [d2]})
        self.assertEqual((rep["by_kind"]["live"]["rows"], rep["by_kind"]["live"]["launched"]), (6, 0))
        store, anchors = Store(self.tmp / "v3" / "store"), Anchors(self.tmp / "v3" / "anchors")
        for d, want in ((d1, "DATA_NOT_READY"), (d2, "MISSED")):
            host = at.Host(idents[d]["root"] / "routes" / "mission", store, anchors, idents[d]["experiment"],
                           mode="stand_in")
            self.assertEqual([r["terminal"] for r in host.report_rows()], [want] * 3, d)

    def test_a_real_plan_needs_a_complete_sec_collection(self):
        """Confirmation-2 D4: a real plan's SEC readiness is recomputed from one read of the report and the URL map's
        own objects: an empty map, an incomplete report, names missing from the ticker map or without their
        submissions are never ready; a complete collection registers its report digest and the rule."""
        import json
        from product.arena_v3.sec import collect as col
        from product.arena_v3.store import Store, sha256_hex
        store = Store(self.tmp / "v3" / "store")
        pool = [f"T{i:03d}" for i in range(self.m.REGISTERED_POOL_SIZE)]
        root = self.tmp / "v3" / "rehearsal" / "v3-rehearsal-x"

        def tmap(names):
            body = {"fields": ["cik", "name", "ticker", "exchange"],
                    "data": [[i + 1, t, t, "NYSE"] for i, t in enumerate(pool) if t in names]}
            return {col.TICKER_MAP: {"sha256": store.put_bytes(json.dumps(body).encode())}}
        subs = {f"https://data.sec.gov/submissions/CIK{i + 1:010d}.json": {"sha256": store.put_bytes(b"{}")}
                for i in range(len(pool))}
        facts = {f"https://data.sec.gov/api/xbrl/companyfacts/CIK{i + 1:010d}.json": {"sha256": store.put_bytes(b"{}")}
                 for i in range(len(pool))}
        full = tmap(set(pool)) | subs | facts
        short = tmap(set(pool[7:])) | subs | facts                             # 7 names > 1% of 611
        thin = tmap(set(pool)) | dict(list(subs.items())[3:]) | facts          # 3 names without submissions
        bare = tmap(set(pool)) | subs                                          # no companyfacts (confirmation-3 AD2)

        def write(urls, **rep):
            body = {"url_map": store.put_json(urls), "failures": {}, "funds": {}, "conflicts": []}
            body.update(rep)
            (root / "sec.json").write_text(json.dumps({k: v for k, v in body.items() if v != "DROP"}))
        self.pool = {t: "x" for t in pool}
        with mock.patch.object(self.m, "v2", side_effect=AssertionError("the pool is the experiment's own")):
            for urls, rep in (({}, {"funds": "DROP", "conflicts": "DROP"}), (full, {"funds": "DROP"}),
                              (short, {}), (thin, {}), (bare, {}), ({}, {})):
                write(urls, **rep)
                with self.assertRaisesRegex(SystemExit, "PLAN_SEC_NOT_READY"):
                    self.m.cmd_rehearsal_plan(self.args(stand_in=False))
            write(full)
            plan = self.m.cmd_rehearsal_plan(self.args(stand_in=False))["plan"]
        self.assertEqual(plan["rehearsal_sec_report_sha256"], sha256_hex((root / "sec.json").read_bytes()))
        self.assertEqual((plan["sec_rule"], plan["sec_ready"], plan["mode"]), (col.RULE, True, "real"))
        self.assertEqual(plan["rehearsal_sec_urls"], json.loads((root / "sec.json").read_text())["url_map"])


if __name__ == "__main__":
    unittest.main()

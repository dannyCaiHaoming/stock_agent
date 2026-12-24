"""Registered names without prices (design harness-v3-mission.md §9.1; design audit r1 B1-B3, A1-A7): eligibility
by machine conditions only (one registered fingerprint equal to the frozen inputs', the name in the pool and absent
from the frozen panel); the shared fetch entry never requests a registered name and records it in the panel
metadata; the first day's completeness check runs on P - U and still catches a silently missing name; the live
baseline taken from another experiment drops U before it is bound; the Mission universe of the rehearsal leaves it
out; SEC exempts exactly the registered identity failure. No network, no model."""

from __future__ import annotations

import importlib.util
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from product.arena_v3 import daily, unavailable as ua
from product.arena_v3.sec import collect as col
from product.arena_v3.store import Store

REPO = Path(__file__).resolve().parents[1]
REG = {"names": {"TECH": {"reason": "acquired, delisted"}}, "sha256": "r" * 64}
FPS = {"T0006": "f" * 64, "T0005": "f" * 64}


def load_script():
    spec = importlib.util.spec_from_file_location("hv3_unavailable_test", REPO / "scripts" / "harness-v3.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Registry(unittest.TestCase):
    def test_eligibility_is_decided_by_the_frozen_inputs(self):
        pool = {"AAA": "XLK", "TECH": "XLV"}
        out = ua.verify(REG, pool=pool, frozen_names={"AAA", "SPY"}, frozen_fingerprint="f" * 64,
                        registered_fingerprints=FPS)
        self.assertEqual((out["names"], out["registry_sha256"]), (["TECH"], "r" * 64))
        for kw, code in ((dict(frozen_names={"AAA", "TECH"}), "UNAVAILABLE_NOT_ABSENT_IN_FROZEN_PANEL"),
                         (dict(frozen_fingerprint="0" * 64), "UNAVAILABLE_FINGERPRINT"),
                         (dict(registered_fingerprints={"T0006": "f" * 64, "T0005": "e" * 64}), "UNAVAILABLE_FINGERPRINT"),
                         (dict(registered_fingerprints={}), "UNAVAILABLE_FINGERPRINT"),
                         (dict(pool={"AAA": "XLK"}), "UNAVAILABLE_NOT_IN_POOL")):
            args = dict(pool=pool, frozen_names={"AAA"}, frozen_fingerprint="f" * 64, registered_fingerprints=FPS)
            args.update(kw)
            with self.assertRaisesRegex(ua.UnavailableError, code):
                ua.verify(REG, **args)

    def test_the_registry_file(self):
        reg = ua.load()
        self.assertEqual(sorted(reg["names"]), ["TECH"])
        self.assertTrue(all(v["reason"] for v in reg["names"].values()))
        base = Path(tempfile.mkdtemp(dir=REPO / ".local" / "runs" / "harness-tests")) if \
            (REPO / ".local" / "runs" / "harness-tests").exists() else None
        if base is not None:
            try:
                bad = base / "u.json"
                bad.write_text(json.dumps({"schema": "v3_unavailable/v1", "names": {"X": {"reason": ""}}}))
                with self.assertRaisesRegex(ua.UnavailableError, "UNAVAILABLE_REASON_MISSING"):
                    ua.load(bad)
            finally:
                shutil.rmtree(base, ignore_errors=True)
        self.assertEqual(ua.effective_pool({"AAA": "XLK", "TECH": "XLV"}, ["tech"]), {"AAA": "XLK"})
        self.assertEqual(ua.without(["AAA", "TECH", "BBB"], ["TECH"]), ["AAA", "BBB"])


class Paths(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.m = load_script()
        self.un = {"names": ["TECH"], "reasons": {"TECH": "acquired, delisted"}, "registry_sha256": "r" * 64}
        self.de = {"names": {}, "registry_sha256": "d" * 64, "pinned": {}, "frozen": None, "frozen_fingerprint": "f" * 64}      # §9.2 has its own tests
        p = mock.patch("product.arena_v3.delisted.load", return_value={"names": {}, "sha256": "d" * 64})
        p.start()
        self.addCleanup(p.stop)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_the_fetch_entry_never_requests_a_registered_name(self):
        """B2, A1: TECH is never handed to the builder, whatever the provider would answer; the panel metadata names
        it; an unregistered failure still triggers the in-run refetch and stays a failure."""
        asked, calls = [], []

        def build(names, etfs, **kw):
            asked.append(set(names))
            calls.append(1)
            missing = {"BBB": "NO_PRICE_ROWS"} if len(calls) < 99 else {}
            return SimpleNamespace(meta={"missing_prices": missing}, index={}, calendar=[], data={})
        g1 = SimpleNamespace(bench_etfs=lambda cfg: ["SPY"])
        with mock.patch.object(self.m, "v2", return_value=(g1, None)), \
                mock.patch("product.arena_v2.forward.build", build), \
                mock.patch.object(self.m, "RETRY_PAUSE", 0.0):
            p = self.m.warmup_fetcher({"data_start": "2018-06-01", "sec_start": "2018-01-01"}, "2026-11-30",
                                      pool={"AAA": "XLK", "BBB": "XLI", "TECH": "XLV"}, unavailable=self.un,
                                      delisted=self.de)("2026-11-30")
        self.assertTrue(asked and all("TECH" not in a and {"AAA", "BBB"} <= a for a in asked))
        self.assertEqual(len(calls), self.m.FETCH_PASSES)               # BBB's failure is refetched in-run
        self.assertEqual(p.meta["missing_prices"], {"BBB": "NO_PRICE_ROWS"})
        self.assertEqual((p.meta["registered_unavailable"], p.meta["unavailable_registry_sha256"]),
                         ({"TECH": "acquired, delisted"}, "r" * 64))

    def test_the_first_day_check_runs_on_the_effective_pool(self):
        """B1: without TECH and with every other name fetched the check passes; a silently missing unregistered name
        still fails it."""
        pool = {"AAA": "XLK", "BBB": "XLI", "TECH": "XLV"}
        eff = self.m.ua_effective(pool, self.un)
        fresh = SimpleNamespace(data={"AAA": 1, "BBB": 1, "SPY": 1}, etfs={"SPY"}, filings={"AAA": [], "BBB": []},
                                meta={"missing_prices": {}})
        self.assertEqual(daily.pool_problems(sorted(eff), fresh), [])
        self.assertTrue(daily.pool_problems(sorted(pool), fresh))       # the full pool would flag TECH
        fresh.data.pop("BBB")
        self.assertEqual(daily.pool_problems(sorted(eff), fresh), ["POOL_NAMES_ABSENT: 1 (BBB)"])

    def test_a_live_baseline_from_another_experiment_drops_the_registered_names(self):
        """B3: an older experiment saved a TECH bar (the zero-volume 12-02 bar); its readiness list loses TECH before
        it is bound, so the missing share is counted over the same names as the new panel's."""
        root = self.tmp / "base"
        root.mkdir()
        from product.arena_v3.status import ChainLedger
        ChainLedger(root / "versions.jsonl").append({"decision_day": "2026-12-15", "version": "v"})
        panel = SimpleNamespace(index={"2026-12-15": 0})
        with mock.patch.object(self.m, "_experiment_root", return_value=root), \
                mock.patch("product.arena_v3.status.Anchors.check"), \
                mock.patch("product.arena_v3.status.Anchors.read",
                           return_value={"ledgers": {"versions": {"n": 1}}}), \
                mock.patch("product.arena_v3.snapshot.SnapshotView",
                           return_value=SimpleNamespace(panel=lambda: panel)), \
                mock.patch("product.arena.readiness.snapshot", return_value=["AAA", "TECH", "BBB"]):
            names, src = self.m.live_baseline({}, "2026-12-16", "v3-warmup-x", drop=["TECH"])
        self.assertEqual(names, ["AAA", "BBB"])
        self.assertEqual(src["decision_day"], "2026-12-15")

    def test_route_a_runs_on_the_effective_pool_with_the_verified_names(self):
        """B1, A1: warmup and rehearsal hand route A the effective pool and the verified names (the fetch entry and
        the first-day check both read them)."""
        import contextlib
        ident = {"cfg": {}, "strategies": {}, "route_version": "rv", "pool": {"AAA": "XLK", "TECH": "XLV"},
                 "effective_pool": {"AAA": "XLK"}, "unavailable": self.un, "delisted": self.de, "baseline": None, "config": {},
                 "config_sha": "c" * 64, "experiment": "v3-rehearsal-x"}
        seen = {}

        def run(*args, **kw):
            seen["pool"], seen["unavailable"] = args[8], kw.get("unavailable")
            return {}
        with mock.patch.object(self.m, "route_a_identity", return_value=ident), \
                mock.patch.object(self.m, "_route_a_run", run), \
                mock.patch.object(self.m, "installed_run_cache", contextlib.nullcontext):
            self.m.route_a_experiment("2026-10-20", "2026-11-30", "rehearsal")
        self.assertEqual((seen["pool"], seen["unavailable"]), ({"AAA": "XLK"}, self.un))

    def identity_inputs(self):
        from copy import deepcopy
        from tests.harness_v2_helpers import CFG2

        def strat(fp):
            return SimpleNamespace(spec_sha256="s", plugin_sha256="p", params={}, schedule={},
                                   provenance={"panel_fingerprint": fp, "params_table_sha256": "t", "selection": {}})
        good = {"T0006": strat("f" * 64), "T0005": strat("f" * 64)}
        bad = deepcopy(good)
        bad["T0005"].provenance["panel_fingerprint"] = "0" * 64
        g1 = SimpleNamespace(dev_pool=lambda: {"AAA": "XLK", "TECH": "XLV"})
        g2 = SimpleNamespace(load_config=lambda: CFG2, impl_sha=lambda: "i")
        frozen = (SimpleNamespace(data={"AAA": 1, "SPY": 1}, calendar=["2026-11-30"], meta={}), None, "f" * 64)
        return good, bad, g1, g2, frozen

    def test_an_identity_is_verified_on_the_strategies_it_runs(self):
        """Implementation audit r1 B1: the identity reads the registered strategies once and the registry check uses
        that very object; a registry whose second read would look right cannot vouch for a first read that is wrong.
        Refused before any baseline is read; on the right strategies the identity carries U."""
        good, bad, g1, g2, frozen = self.identity_inputs()
        live_args = SimpleNamespace(start="2026-12-16", baseline_experiment="x", reserve=5.0, minutes=90.0,
                                    stand_in=True)
        for entry, baseline_fn, call in (
                ("route_a_identity", "trusted_baseline", lambda: self.m.route_a_identity("2026-10-20", "rehearsal")),
                ("live_identity", "live_baseline", lambda: self.m.live_identity(live_args))):
            with mock.patch.object(self.m, "v2", return_value=(g1, g2)), \
                    mock.patch.object(self.m, "dev_inputs_readonly", return_value=frozen), \
                    mock.patch.object(self.m, "REGISTERED_POOL_SIZE", 2), \
                    mock.patch.object(self.m, "forward_strategies", side_effect=[bad, good]) as reads, \
                    mock.patch.object(self.m, baseline_fn, side_effect=AssertionError("baseline read")):
                with self.assertRaisesRegex(SystemExit, "UNAVAILABLE_FINGERPRINT"):
                    call()
                self.assertEqual(reads.call_count, 1, entry)
            ret = None if baseline_fn == "trusted_baseline" else (["AAA"], {"experiment": "x"})
            with mock.patch.object(self.m, "v2", return_value=(g1, g2)), \
                    mock.patch.object(self.m, "dev_inputs_readonly", return_value=frozen), \
                    mock.patch.object(self.m, "REGISTERED_POOL_SIZE", 2), \
                    mock.patch.object(self.m, "forward_strategies", side_effect=[good, bad]) as reads, \
                    mock.patch.object(self.m, baseline_fn, return_value=ret):
                ident = call()
            self.assertEqual(reads.call_count, 1, entry)
            self.assertEqual((ident["unavailable"]["names"], ident["effective_pool"]), (["TECH"], {"AAA": "XLK"}))
            self.assertEqual(ident["config"]["unavailable"]["names"], ["TECH"])
        self.assertEqual(self.m.mission_universe({"effective_pool": {"AAA": "XLK"}, "delisted": self.de}, "2026-12-16")["stocks"], ["AAA"])

    def test_the_pool_of_the_identity_is_the_pool_fetched(self):
        """Implementation audit r2 (B1, pool side): the pool files are read once per identity; the frozen panel is
        addressed by, and the builder receives, that very mapping - names and sectors. The auditor's case keeps every
        name and changes one sector on the second read, which no check on names can see. Real call chains from both
        entries down to `forward.build`."""
        import contextlib
        from datetime import UTC, datetime
        good, _, _, g2, _ = self.identity_inputs()
        first = {"AAA": "XLK", "BBB": "XLI", "TECH": "XLV"}
        later = dict(first, AAA="XLE")
        frozen = (SimpleNamespace(data={"AAA": 1, "BBB": 1, "SPY": 1}, index={}, calendar=["2026-11-30"], meta={}), None, "f" * 64)

        class Built(Exception):
            pass

        def live():
            a = SimpleNamespace(start="2026-12-16", day="2026-12-16", baseline_experiment="x", reserve=5.0,
                                minutes=90.0, stand_in=True)
            ident = self.m.live_identity(a)
            idents.append(ident)
            self.m._live_collect(a, ident, None, a.day, "2026-12-17T03:00:00Z", datetime.now(UTC))

        def route_a():
            real = self.m.route_a_identity

            def keep(*args):
                idents.append(real(*args))
                return idents[-1]
            with mock.patch.object(self.m, "route_a_identity", keep):
                self.m.route_a_experiment("2026-12-01", "2026-12-01", "warmup")

        def build(names, etfs, **kw):
            built.append(names)
            raise Built
        for label, entry in (("route A", route_a), ("live", live)):
            idents, built, addressed = [], [], []
            reads = mock.Mock(side_effect=[first] + [later] * 9)
            g1 = SimpleNamespace(dev_pool=reads, bench_etfs=lambda cfg: ["SPY"])

            def inputs(cfg, *, pool):
                addressed.append(pool)
                return frozen
            with mock.patch.object(self.m, "v2", return_value=(g1, g2)), \
                    mock.patch.object(self.m, "V3", self.tmp / "v3"), mock.patch.object(self.m, "RUNS", self.tmp), \
                    mock.patch.object(self.m, "dev_inputs_readonly", inputs), \
                    mock.patch.object(self.m, "REGISTERED_POOL_SIZE", 3), \
                    mock.patch.object(self.m, "forward_strategies", return_value=good), \
                    mock.patch.object(self.m, "live_baseline", return_value=(["AAA"], {"experiment": "x"})), \
                    mock.patch.object(self.m, "installed_run_cache", contextlib.nullcontext), \
                    mock.patch("product.mcp.data_tools.get_price_history",
                               return_value={"rows": [["2026-12-16"]]}), \
                    mock.patch("product.arena_v3.daily.run", lambda ctx, days: ctx.fresh_for(days[0])), \
                    mock.patch("product.arena_v2.forward.build", build):
                with self.assertRaises(Built):
                    entry()
            self.assertEqual(reads.call_count, 1, label)
            self.assertEqual(built, [{"AAA": "XLK", "BBB": "XLI"}], label)          # sectors too, not only names
            self.assertEqual(built[0], idents[0]["effective_pool"], label)
            self.assertTrue(addressed and all(p is idents[0]["pool"] for p in addressed), label)

    def test_the_rehearsal_mission_universe_leaves_it_out(self):
        """A4: the rehearsal environment's Mission stock set is P - U."""
        root = self.tmp / "rehearsal" / "v3-rehearsal-x"
        root.mkdir(parents=True)
        (root / "config.json").write_text(json.dumps({"start": "2026-10-20"}))
        ident = {"experiment": "v3-rehearsal-x", "strategies": {"T0006": None}, "cfg": {"own": 1}, "delisted": self.de,
                 "pool": {"AAA": "XLK", "BBB": "XLI", "TECH": "XLV"}, "effective_pool": {"AAA": "XLK", "BBB": "XLI"}}
        with mock.patch.object(self.m, "_experiment_root", return_value=root), \
                mock.patch.object(self.m, "route_a_identity", return_value=ident), \
                mock.patch.object(self.m, "v2", side_effect=AssertionError("read again after the identity")), \
                mock.patch("product.arena_v3.status.Anchors.check"), \
                mock.patch("product.arena_v3.status.Anchors.read", return_value=None):
            env = self.m._rehearsal_env("v3-rehearsal-x")
        self.assertEqual(sorted(env["universe_on"]("2026-11-04")["stocks"]), ["AAA", "BBB"])
        self.assertIs(env["cfg"], ident["cfg"])                         # the verified objects, never a second read
        self.assertIs(env["pool"], ident["pool"])


class Sec(unittest.TestCase):
    def test_only_the_registered_identity_failure_is_exempt(self):
        """A5: TECH missing from the ticker map is exempt; another name's identity failure counts; a TECH failure of
        another source is not exempt."""
        structural = col.load_structural()
        self.assertEqual(structural["TECH"], {"identity": structural["TECH"]["identity"]})
        pool = ["TECH"] + [f"T{i:03d}" for i in range(610)]
        ok = col.readiness({"TECH": {"identity": "identity: not in the collected ticker map"}}, {}, [],
                           tickers=pool, expected_count=611, structural=structural)
        self.assertEqual((ok["ready"], ok["unready"], ok["exempt_failures"]), (True, [], 1))
        other = col.readiness({"T001": {"identity": "identity: not in the collected ticker map"}}, {}, [],
                              tickers=pool, expected_count=611, structural=structural)
        self.assertEqual(other["unready"], ["T001"])
        src = col.readiness({"TECH": {"submissions": "temporary: x"}}, {}, [], tickers=pool, expected_count=611,
                            structural=structural)
        self.assertEqual(src["unready"], ["TECH"])


if __name__ == "__main__":
    unittest.main()

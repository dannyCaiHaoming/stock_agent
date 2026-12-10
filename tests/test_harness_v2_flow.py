"""Synthetic Gatekeeper v2 flow (no real holdout is touched): budget and relabel at registration; the one-time
holdout transfer and the v2 slices; zero overlap with a deliberate positive; one sealing event for A2 and B2; one
reveal; a v1 holdout record invalidates the reveal; promotion then demotion. Design: harness-v2-core.md 3.8-3.10."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from product.harness import holdout as ho
from product.harness.registry import Registry
from product.harness_v2 import gate as gate2
from product.harness_v2 import gatekeeper as gk
from tests.harness_fixtures import synthetic_panel

REPO = Path(__file__).resolve().parents[1]
CFG = gk.load_config()
GV = CFG["gate_version"]


class Budget(unittest.TestCase):
    def test_per_sleeve_and_total(self):
        rows = [{"kind": "hypothesis", "gate_version": GV, "sleeve": "A", "trial_digests": [f"a{i}" for i in range(14)]}]
        gk.budget_check(rows, "A", ["new1"], CFG)                         # 15th digest: allowed
        with self.assertRaises(gk.GateError) as cm:
            gk.budget_check(rows, "A", ["new1", "new2"], CFG)              # 16th
        self.assertIn("BUDGET_EXHAUSTED", str(cm.exception))
        gk.budget_check(rows, "A", ["a3", "a4"], CFG)                      # same digests do not count twice
        rows += [{"kind": "hypothesis", "gate_version": GV, "sleeve": s, "trial_digests": [f"{s}{i}" for i in range(15)]}
                 for s in ("B", "C")]
        with self.assertRaises(gk.GateError):
            gk.budget_check(rows, "A", ["x1", "x2"], CFG)


class FlowBase(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.hdir = self.root / "holdout"
        self.secret = ho.Secret.create(self.hdir)
        (self.hdir / "panel-v1.bin").write_bytes(b"encrypted panel stand-in")
        self.reg2 = self.root / "registry-v2.jsonl"
        self.reg1 = self.root / "registry-v1.jsonl"
        Registry(self.reg1).append("note", "harness-gate-v1", {"text": "v1 history"})
        self.anchor = gk.Anchor2(self.secret, self.hdir)
        self.anchor.initialise([])
        self.panel = synthetic_panel(n_stocks=12, seed=31)
        stocks = self.panel.tickers()
        self.h_rows = [{"ticker": t, "cik": 7000 + i, "stratum": "X" if i < 6 else "Y", "alias": f"HALIAS{i:04d}",
                        "slice": "A" if i % 2 else "B", "sector_etf": self.panel.sector[t]} for i, t in enumerate(stocks)]
        self.commit1 = self.root / "holdout-v1.commit.json"
        self.commit1.write_text(json.dumps({"holdout_sha256": ho.list_sha(self.h_rows), "quality": {"passed": True},
                                            "secret_sha256": self.secret.commitment()}))
        self.strats = self.root / "strategies-v2"
        (self.strats / "batches").mkdir(parents=True)
        self.review = base / f"{self.root.name}-review.md"
        self.reviews = []

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        for r in self.reviews:
            r.unlink(missing_ok=True)

    def registry(self):
        return Registry(self.reg2, anchor=self.anchor)

    @staticmethod
    def read_strategy(d):
        sb, pb = (Path(d) / "spec.json").read_bytes(), (Path(d) / "plugin.py").read_bytes()
        return {}, "", hashlib.sha256(sb).hexdigest(), hashlib.sha256(pb).hexdigest()

    def patches(self):
        return [mock.patch.object(gk, "REGISTRY", self.reg2), mock.patch.object(gk, "V1_REGISTRY", self.reg1),
                mock.patch.object(gk, "COMMIT2", self.root / "holdout-v2.commit.json"),
                mock.patch.object(gk, "TRANSFER", self.root / "holdout-v2.transfer.json"),
                mock.patch.object(gk, "STRATEGIES", self.strats), mock.patch.object(gk, "registry_for", self.registry),
                mock.patch.object(gk, "anchor2", lambda: self.anchor),
                mock.patch.object(gk, "v1_commit_sha", lambda: hashlib.sha256(self.commit1.read_bytes()).hexdigest()),
                mock.patch.object(ho, "COMMIT_PATH", self.commit1), mock.patch.object(ho, "HOLDOUT_DIR", self.hdir),
                mock.patch.object(ho.Secret, "load", classmethod(lambda cls, d=None: self.secret)),
                mock.patch.object(gk.g1, "load_holdout", lambda s: (self.h_rows, [], self.panel)),
                mock.patch.object(gk.g1, "dev_ciks", lambda: {9001, 9002}),
                mock.patch.object(gk, "require_rules_frozen", lambda: None),
                mock.patch.object(gk, "require_frozen_for_gatekeeping", lambda: None),
                mock.patch.object(gk, "require_frozen_inputs", lambda cfg: None),
                mock.patch.object(gk, "v1_registry", lambda: Registry(self.reg1)),
                mock.patch.object(gk, "read_strategy", self.read_strategy),
                mock.patch.object(gk, "dev_inputs", lambda cfg: (self.panel, {"rows": {}, "sha256": "s"}, "fp")),
                mock.patch.object(gk, "impl_sha", lambda: "impl")]

    def start(self):
        ps = self.patches()
        for p in ps:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in ps])

    def candidate(self, tid, name):
        d = self.strats / name
        d.mkdir()
        (d / "spec.json").write_text("{}")
        (d / "plugin.py").write_text(f"# {name}\n")
        ssha = hashlib.sha256((d / "spec.json").read_bytes()).hexdigest()
        psha = hashlib.sha256((d / "plugin.py").read_bytes()).hexdigest()
        reg = self.registry()
        rel = str(d.relative_to(REPO))
        reg.append("hypothesis", GV, {"trial_id": tid, "strategy_id": name, "version": 1, "family": "f", "sleeve": "A",
                                      "strategy_dir": rel, "spec_sha256": ssha, "plugin_sha256": psha,
                                      "mechanism_class": "earnings_repricing", "change_reason": "synthetic flow",
                                      "trial_digests": [tid], "panel_fingerprint": "fp"})
        reg.append("dev_eval", GV, {"trial_id": tid, "impl_sha256": "impl", "panel_fingerprint": "fp",
                                    "params_table": {"2020": 0}, "params_table_sha256": "t", "run_id": "r",
                                    "tier": "dev_qualified", "metrics": {"r_stock": {"mean_R": 0.3}},
                                    "gate": {"passed": True, "tier": "dev_qualified"}})
        review = self.review.with_name(f"{self.review.stem}-{tid}.md")
        self.reviews.append(review)
        review.write_text(f"# astra 机制审查 {tid}\n结论：APPROVE\n")
        reg.append("mechanism_review", GV, {"trial_id": tid, "reviewer": "gpt-6.2-astra", "verdict": "APPROVE",
                                            "report": str(review.relative_to(REPO)),
                                            "report_sha256": hashlib.sha256(review.read_bytes()).hexdigest()})
        return {"trial_id": tid, "strategy_dir": rel, "spec_sha256": ssha, "plugin_sha256": psha,
                "params_table_sha256": "t"}

    def batch(self, a, b):
        f = self.strats / "batches" / "b.json"
        f.write_text(json.dumps({"A2": a, "B2": b}))
        return str(f.relative_to(REPO))

class Flow(FlowBase):
    def test_transfer_slices_and_overlap(self):
        self.start()
        out = gk.transfer_holdout(CFG)
        self.assertEqual(out["total"], 12)
        self.assertEqual(out["A2"] + out["B2"], 12)
        self.assertTrue(gk.transfer_ok()["ok"])
        with self.assertRaises(gk.GateError):
            gk.transfer_holdout(CFG)                                         # once
        c2 = json.loads((self.root / "holdout-v2.commit.json").read_text())
        members = set(c2["member_hmacs_A2"]) | set(c2["member_hmacs_B2"])
        self.assertFalse({gk.member_mac(self.secret, c) for c in (9001, 9002)} & members)
        self.assertTrue({gk.member_mac(self.secret, 7003)} & members)          # a deliberate overlap is visible
        # v1 halves and v2 halves are different orders (v2 uses its own MAC text)
        v2 = gk.v2_slices(self.h_rows, self.secret)
        self.assertEqual(sorted(r["cik"] for r in v2["A2"] + v2["B2"]), sorted(r["cik"] for r in self.h_rows))
        Registry(self.reg1).append("batch_seal", "harness-gate-v1", {"batch_no": 1, "slice": "A", "candidates": [],
                                                                    "inputs_sha256": "x"})
        st = gk.transfer_ok()
        self.assertFalse(st["ok"])
        self.assertIn("HOLDOUT_REUSED", " ".join(st["problems"]))

    def test_seal_once_reveal_once_promote_demote(self):
        self.start()
        gk.transfer_holdout(CFG)
        c1, c2 = self.candidate("T0001", "a1"), self.candidate("T0002", "b1")
        c3, c4 = self.candidate("T0003", "a3"), self.candidate("T0004", "a4")
        with self.assertRaises(gk.GateError):
            gk.seal(self.batch([c1, c1, c1, c1], []), CFG)                    # A2 holds at most 3
        with self.assertRaises(gk.GateError) as cm:                           # the deterministic allocation only
            gk.seal(self.batch([c1], [c2]), CFG)
        self.assertIn("BATCH_NOT_SELECTION", str(cm.exception))
        out = gk.seal(self.batch([c1, c2, c3], [c4]), CFG)
        self.assertEqual((out["A2"], out["B2"]), (3, 1))
        with self.assertRaises(gk.GateError) as cm:
            gk.seal(self.batch([c1], []), CFG)                               # no second sealing event
        self.assertIn("SEALED", str(cm.exception))

        def fake_eval(spec, source, panel, cfg, **kw):
            n = 80 if len(kw.get("stock_only") or ()) >= 6 else 10
            return {"strategy_id": "x", "version": 1, "trades": [], "metrics": {"mean_excess_spy": 0.05,
                    "years_beating_spy": 5, "n_years": 6, "max_drawdown": 0.2}, "r": {"n": n, "mean_R": 0.3,
                    "payoff": 2.0, "beyond_minus2R": 0.0}, "control": {"p": 0.001, "coverage": 1.0, "mean_diff": 0.3,
                    "active_months": 40}, "unsettled": False, "corporate_action_unparsed": [], "hedge_invariant": False}
        with mock.patch.object(gk.ev2, "evaluate", fake_eval), \
                mock.patch.object(gk.isolation, "public_aggregate", lambda h, g, **k: {"passed": g["passed"]}):
            res = gk.gate(1, CFG, out=lambda s: None)
            again = gk.gate(1, CFG, out=lambda s: None)                      # one reveal: a rerun only resumes
        self.assertTrue(again["resumed"])
        self.assertEqual(again["completed_promotions"], 0)
        self.assertFalse(res["invalidated"])
        entries = self.registry().entries()
        self.assertEqual(sum(e["kind"] == "holdout_reservation" for e in entries), 1)
        promoted = [e["trial_id"] for e in gate2.promoted_now(entries, GV)]
        self.assertEqual(promoted, [r["trial_id"] for r in res["results"] if r["passed"]])
        self.assertTrue(promoted, res["results"])                          # the fixture makes at least one pass
        if promoted:
            gk.demote(promoted[0], "drawdown above the pre-registered limit", CFG)
            self.assertNotIn(promoted[0], [e["trial_id"] for e in gate2.promoted_now(self.registry().entries(), GV)])
            with self.assertRaises(gk.GateError):
                gk.demote(promoted[0], "second demotion of the same trial", CFG)

    def test_v1_holdout_record_invalidates_the_reveal(self):
        self.start()
        gk.transfer_holdout(CFG)
        c1 = self.candidate("T0001", "a1")
        gk.seal(self.batch([c1], []), CFG)
        Registry(self.reg1).append("holdout_reservation", "harness-gate-v1", {"batch_no": 1, "slice": "A",
                                                                             "inputs_sha256": "x"})
        with self.assertRaises(gk.GateError) as cm:
            gk.gate(1, CFG, out=lambda s: None)
        self.assertIn("HOLDOUT_REUSED", str(cm.exception))

    def test_candidate_must_be_dev_qualified_and_current(self):
        self.start()
        gk.transfer_holdout(CFG)
        c1 = self.candidate("T0001", "a1")
        self.registry().append("dev_eval", GV, {"trial_id": "T0001", "impl_sha256": "old", "panel_fingerprint": "fp",
                                                "params_table": {"2020": 0}, "params_table_sha256": "t", "run_id": "r",
                                                "tier": "dev_qualified", "metrics": {"r_stock": {"mean_R": 0.3}},
                                                "gate": {"passed": True}})
        with self.assertRaises(gk.GateError) as cm:
            gk.seal(self.batch([c1], []), CFG)
        self.assertIn("CANDIDATE_STALE", str(cm.exception))


class FlowInterleavings(FlowBase):
    def fake_eval(self, spec, source, panel, cfg, **kw):
        return {"strategy_id": "x", "version": 1, "trades": [], "metrics": {"mean_excess_spy": 0.05,
                "years_beating_spy": 5, "n_years": 6, "max_drawdown": 0.2}, "r": {"n": 80, "mean_R": 0.3,
                "payoff": 2.0, "beyond_minus2R": 0.0}, "control": {"p": 0.001, "coverage": 1.0, "mean_diff": 0.3,
                "active_months": 40}, "unsettled": False, "corporate_action_unparsed": [], "hedge_invariant": False}

    def test_interrupted_after_the_result_completes_promotions(self):
        self.start()
        gk.transfer_holdout(CFG)
        c1, c2 = self.candidate("T0001", "a1"), self.candidate("T0002", "b1")
        gk.seal(self.batch([c1, c2], []), CFG)
        real = gk._complete_promotions
        with mock.patch.object(gk.ev2, "evaluate", self.fake_eval), \
                mock.patch.object(gk.isolation, "public_aggregate", lambda h, g, **k: {"passed": g["passed"]}), \
                mock.patch.object(gk, "_complete_promotions", side_effect=RuntimeError("power cut")):
            with self.assertRaises(RuntimeError):
                gk.gate(1, CFG, out=lambda s: None)
        entries = self.registry().entries()
        self.assertEqual(sum(e["kind"] == "holdout_result" for e in entries), 1)
        self.assertEqual(gate2.promoted_now(entries, GV), [])
        res = gk.gate(1, CFG, out=lambda s: None)                    # no holdout read, no re-evaluation
        self.assertTrue(res["resumed"])
        self.assertEqual(res["completed_promotions"], 2)
        self.assertEqual(sorted(e["trial_id"] for e in gate2.promoted_now(self.registry().entries(), GV)),
                         ["T0001", "T0002"])
        self.assertEqual(gk.gate(1, CFG, out=lambda s: None)["completed_promotions"], 0)
        self.assertIs(real, gk._complete_promotions)

    def test_v1_record_after_the_reservation_invalidates(self):
        self.start()
        gk.transfer_holdout(CFG)
        gk.seal(self.batch([self.candidate("T0001", "a1")], []), CFG)

        def eval_then_v1_seal(*a, **k):
            Registry(self.reg1).append("batch_seal", "harness-gate-v1", {"batch_no": 1, "slice": "A",
                                                                        "candidates": [], "inputs_sha256": "x"})
            return self.fake_eval(*a, **k)
        with mock.patch.object(gk.ev2, "evaluate", eval_then_v1_seal), \
                mock.patch.object(gk.isolation, "public_aggregate", lambda h, g, **k: {"passed": g["passed"]}):
            res = gk.gate(1, CFG, out=lambda s: None)
        self.assertTrue(res["invalidated"])
        self.assertEqual(gate2.promoted_now(self.registry().entries(), GV), [])


class AnchorAndShow(FlowBase):
    def test_truncated_v2_registry_is_caught_before_the_holdout_read(self):
        self.start()
        gk.transfer_holdout(CFG)
        gk.seal(self.batch([self.candidate("T0001", "a1")], []), CFG)
        reg = self.registry()
        reg.append("note", GV, {"text": "a later line that will be cut"})
        raw = self.reg2.read_bytes().splitlines(keepends=True)
        self.reg2.write_bytes(b"".join(raw[:-1]))                      # tail deleted
        reads = []
        with mock.patch.object(gk.g1, "load_holdout", lambda s: reads.append(1) or (self.h_rows, [], self.panel)):
            with self.assertRaises(ho.HoldoutError):
                gk.gate(1, CFG, out=lambda s: None)
        self.assertEqual(reads, [])

    def test_show_hides_the_report_year(self):
        self.start()
        c = self.candidate("T0001", "a1")
        run_id = f"harness-tests-{self.root.name}-show"
        run = REPO / ".local" / "runs" / run_id
        run.mkdir(parents=True, exist_ok=True)
        self.addCleanup(lambda: shutil.rmtree(run, ignore_errors=True))
        (run / "metrics.json").write_text(json.dumps({"report": {"per_year": {"2026": {"return": 0.2}}},
                                                       "ablation": {"per_year": {"2025": {"diff": 0.01},
                                                                                 "2026": {"diff": 0.5}},
                                                                    "report_per_year": {"2026": {"diff": 0.5}}}}))
        self.registry().append("dev_eval", GV, {"trial_id": "T0001", "impl_sha256": "impl", "panel_fingerprint": "fp",
                                                "params_table": {}, "params_table_sha256": "t", "run_id": run_id,
                                                "tier": "dev", "metrics": json.loads((run / "metrics.json").read_text()),
                                                "gate": {"passed": False}})
        out = gk.show("T0001")
        self.assertNotIn('"2026":', out)
        self.assertNotIn("report_per_year", out)
        self.assertIn('"2025":', out)


class V1Untouched(unittest.TestCase):
    def test_v1_manifest_files_unchanged(self):
        man = json.loads((REPO / "evals/harness/manifests/impl-v1.json").read_text())
        changed = [f for f, h in man["files"].items()
                   if hashlib.sha256((REPO / f).read_bytes()).hexdigest() != h]
        self.assertEqual(changed, [])
        rules = json.loads((REPO / "evals/harness/manifests/rules-v1.json").read_text())
        self.assertEqual([f for f, h in rules["files"].items()
                          if hashlib.sha256((REPO / f).read_bytes()).hexdigest() != h], [])
        self.assertFalse(any(p.name.startswith("harness_v2") for p in (REPO / "product" / "harness").iterdir()))


if __name__ == "__main__":
    unittest.main()

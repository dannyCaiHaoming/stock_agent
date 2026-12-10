"""Harness v2 hardening, frozen layer (implementation v2.1; design harness-v2-hardening.md H1-H5): Researcher read
whitelist and development-only `show`; Sleeve C ablation cut at the last gate day; C launch condition, cap, economic
conditions and the one candidate selection; strict registry anchor with a signed write intent and `verify` bound to
the bytes it checked; the implementation version chain."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from product.daily_v2 import binding as bd
from product.harness import holdout as ho
from product.harness.data import FIELDS, Panel
from product.harness.registry import Registry, RegistryError
from product.harness_v2 import evaluate as ev2
from product.harness_v2 import gatekeeper as gk
from product.harness_v2.runner import decider_factory
from tests.harness_fixtures import synthetic_panel

REPO = Path(__file__).resolve().parents[1]
CFG = gk.load_config()
GV = CFG["gate_version"]


def tmpdir() -> Path:
    base = REPO / ".local" / "runs" / "harness-tests"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=base))


class ResearcherIsolation(unittest.TestCase):
    def test_read_whitelist(self):
        perm = json.loads((REPO / "evals/harness/v2/researcher-permissions.json").read_text())
        reads = sorted(x for x in perm["allow"] if x.startswith("Read("))
        self.assertNotIn("Read(./evals/harness/**)", reads)
        self.assertEqual([x for x in reads if "evals/harness" in x],
                         ["Read(./evals/harness/gate-v2.json)", "Read(./evals/harness/strategies-v2/**)",
                          "Read(./evals/harness/strategies/**)"])
        for d in ("rules", "audits", "manifests", "universes"):
            self.assertIn(f"Read(./evals/harness/{d}/**)", perm["deny"])

    def test_show_is_development_only(self):
        root = tmpdir()
        try:
            reg = root / "registry-v2.jsonl"
            runs = root / "runs"
            (runs / "r1").mkdir(parents=True)
            metrics = {"per_year": {"2025": {"return": 0.1}}, "report": {"per_year": {"2026": {"return": 0.3}}},
                       "ablation": {"status": "ok", "per_year": {"2025": {}}, "hedge_residual_marks": 1,
                                    "report": {"per_year": {"2026": {}}, "flags": ["x"]}}}
            (runs / "r1" / "metrics.json").write_text(json.dumps(metrics))
            r = Registry(reg)
            r.append("hypothesis", GV, {"trial_id": "T0001", "strategy_id": "s", "version": 1, "family": "f",
                                        "spec_sha256": "a", "plugin_sha256": "b", "mechanism_class": "m",
                                        "change_reason": "x" * 12, "trial_digests": ["d"]})
            r.append("dev_eval", GV, {"trial_id": "T0001", "impl_sha256": "i", "panel_fingerprint": "f",
                                      "metrics": {}, "gate": {"passed": True}, "run_id": "r1",
                                      "params_table_sha256": "t", "tier": "dev_qualified"})
            r.append("mechanism_review", GV, {"trial_id": "T0001", "reviewer": "gpt-6.2-astra", "verdict": "APPROVE",
                                              "report": "x", "report_sha256": "y"})
            r.append("promotion", GV, {"trial_id": "T0001", "batch_no": 1, "spec_sha256": "a", "plugin_sha256": "b",
                                       "params_table_sha256": "t"})
            r.append("demotion", GV, {"trial_id": "T0001", "reason": "holdout drawdown limit"})
            with mock.patch.object(gk, "REGISTRY", reg), mock.patch.object(gk, "RUNS", runs):
                out = gk.show("T0001")
            for word in ("promotion", "demotion", "mechanism_review", '"2026"', "0.3", "holdout", "report"):
                self.assertNotIn(word, out, word)
            self.assertIn("dev_eval", out)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class AblationCut(unittest.TestCase):
    def test_report_year_data_cannot_change_the_development_ablation(self):
        from tests.test_harness_v2_ablation import HEDGE, specs
        from tests.test_harness_v2_spec_host import v2_source
        panel = synthetic_panel(n_stocks=12, seed=9, start="2019-06-03", end="2022-06-30")
        cfg = dict(CFG, gate_years=[2020, 2021], report_years=[2022], gate_cut="2021-12-31")
        cut = max(i for i, d in enumerate(panel.calendar) if d <= "2021-12-31")
        rng = np.random.default_rng(3)
        data = {}
        for t, a in panel.data.items():
            b = {f: a[f].copy() for f in FIELDS}
            k = rng.uniform(0.5, 1.5, size=panel.T - cut - 1)
            for f in ("o", "h", "l", "c", "adj"):
                b[f][cut + 1:] = b[f][cut + 1:] * k
            data[t] = b
        other = Panel(panel.calendar, data, dict(panel.sector), set(panel.etfs), dict(panel.filings),
                      set(panel.early_closes), panel.role, dict(panel.meta))
        base, c = specs()
        table = {"2020": 0, "2021": 0}
        outs = [ev2.shadow_ablation(c, v2_source() + HEDGE, base, v2_source(), p, cfg, table=table,
                                    report_table=dict(table, **{"2022": 0}), decider_factory=decider_factory(False),
                                    snap=None) for p in (panel, other)]
        dev = [{k: v for k, v in o.items() if k != "report"} for o in outs]
        self.assertEqual(json.dumps(dev[0], sort_keys=True, default=str), json.dumps(dev[1], sort_keys=True, default=str))
        self.assertEqual(dev[0]["dev_end"], panel.calendar[cut])
        self.assertIn("report", outs[0])
        self.assertNotEqual(outs[0]["report"]["per_year"], outs[1]["report"]["per_year"])


def ev(tid, tier, p, *, calmar=0.5, ablation=None, passed=None):
    return {"kind": "dev_eval", "gate_version": GV, "trial_id": tid, "tier": tier,
            "gate": {"passed": tier == "dev_qualified" if passed is None else passed},
            "metrics": {"control": {"p": p}, "calmar": {"strategy": calmar}, "ablation": ablation}}


def hyp(tid, sleeve, digest, base=None):
    return {"kind": "hypothesis", "gate_version": GV, "trial_id": tid, "sleeve": sleeve, "entry_digest": digest,
            "base_trial": base, "strategy_dir": f"x/{tid}"}


GOOD_AB = {"status": "ok", "hedge_invariant": False, "bear_years": ["2022"], "mean_diff_other": 0.0,
           "hedge_days_share": 0.1, "per_year": {"2022": {"dd_base": 0.20, "dd_overlay": 0.15}}}


class SleeveC(unittest.TestCase):
    def test_ablation_pass_is_the_preregistered_condition(self):
        self.assertTrue(gk.ablation_pass(GOOD_AB))
        # v2 T0013 shape: bear-year drawdown down (passes) although the whole-period one rose
        t13 = dict(GOOD_AB, max_dd_base=0.3115, max_dd_overlay=0.3134,
                   per_year={"2022": {"dd_base": 0.16619, "dd_overlay": 0.16119}})
        self.assertTrue(gk.ablation_pass(t13))
        for bad in (dict(GOOD_AB, per_year={"2022": {"dd_base": 0.16619, "dd_overlay": 0.16631}}),   # T0015 shape
                    dict(GOOD_AB, hedge_days_share=0.0),                                            # T0012 shape
                    dict(GOOD_AB, status="ABLATION_CONFOUNDED"), dict(GOOD_AB, hedge_invariant=True),
                    dict(GOOD_AB, mean_diff_other=-0.011), dict(GOOD_AB, bear_years=[]), None):
            self.assertFalse(gk.ablation_pass(bad), bad)

    def test_c_budget_cap_six(self):
        rows = [{"kind": "hypothesis", "gate_version": GV, "sleeve": "C", "trial_digests": [f"c{i}" for i in range(5)]}]
        gk.budget_check(rows, "C", ["n1"], CFG)
        with self.assertRaises(gk.GateError) as cm:
            gk.budget_check(rows, "C", ["n1", "n2"], CFG)
        self.assertIn("operational cap 6", str(cm.exception))

    def test_c_base_conditions(self):
        entries = [hyp("T0001", "A", "e1"), ev("T0001", "dev", 0.001),
                   hyp("T0002", "A", "e2"), ev("T0002", "arena_candidate", 0.02),
                   hyp("T0003", "B", "e3"), ev("T0003", "arena_candidate", 0.01),
                   hyp("T0004", "B", "e4"), ev("T0004", "dev_qualified", 0.04)]
        direction = {"T0001": "long", "T0002": "long", "T0003": "long", "T0004": "both"}
        with mock.patch.object(gk, "_direction", lambda h: direction[h["trial_id"]]):
            self.assertIn("C_BASE_TIER", gk.c_base_problem(entries, "T0001", GV))
            self.assertIn("C_BASE_DIRECTION", gk.c_base_problem(entries, "T0004", GV))
            self.assertIn("C_BASE_NOT_BEST", gk.c_base_problem(entries, "T0002", GV))
            self.assertEqual(gk.c_base_problem(entries, "T0003", GV), "")
            direction["T0004"] = "long"                           # dev_qualified beats a smaller p
            self.assertIn("C_BASE_NOT_BEST", gk.c_base_problem(entries, "T0003", GV))
            self.assertEqual(gk.c_base_problem(entries, "T0004", GV), "")
        self.assertIn("C_BASE_MISMATCH", gk.c_base_problem(entries, "T0099", GV))

    def test_existing_c_trials_would_be_refused_now(self):
        entries = Registry(REPO / "evals/harness/registry-v2.jsonl").entries()
        self.assertIn("C_BASE_TIER", gk.c_base_problem(entries, "T0008", GV))
        self.assertEqual(gk.research_candidates(entries, GV), {})
        self.assertEqual(gk.select_candidates(entries, GV), [])


class Selection(unittest.TestCase):
    def entries(self):
        return [hyp("T0001", "A", "e1"), ev("T0001", "dev_qualified", 0.003),
                hyp("T0002", "A", "e1"), ev("T0002", "dev_qualified", 0.001),           # same entry logic, smaller p
                hyp("T0003", "C", "e1", "T0002"), ev("T0003", "dev_qualified", 0.002, calmar=0.9, ablation=GOOD_AB),
                hyp("T0004", "B", "e4"), ev("T0004", "dev_qualified", 0.0005),
                hyp("T0005", "C", "e5", "T0009"), ev("T0005", "dev_qualified", 0.002, ablation=GOOD_AB),   # C alone
                hyp("T0006", "C", "e4", "T0004"), ev("T0006", "dev_qualified", 0.0001, calmar=0.1,
                                                      ablation=dict(GOOD_AB, status="ABLATION_CAPACITY")),
                hyp("T0007", "B", "e7"), ev("T0007", "arena_candidate", 0.0001)]

    def test_dedup_and_order(self):
        # e1: base representative T0002 (p 0.001) replaced by C T0003 (higher calmar); e4: T0004 (C T0006 fails its
        # ablation); e5: C T0005 alone; T0007 is not dev_qualified
        self.assertEqual(gk.select_candidates(self.entries(), GV), ["T0004", "T0003", "T0005"])

    def test_allocation_walks_reviews_in_order(self):
        e = self.entries()
        review = lambda tid, v: {"kind": "mechanism_review", "gate_version": GV, "trial_id": tid,  # noqa: E731
                                 "verdict": v, "report": "r", "report_sha256": "s"}
        with mock.patch.object(gk, "review_state", lambda en, tid, gv: next(
                ("approved" if x["verdict"] == "APPROVE" else "rejected" for x in reversed(en)
                 if x["kind"] == "mechanism_review" and x["trial_id"] == tid), "pending")):
            self.assertEqual(gk.allocation(e, GV, CFG), {"A2": [], "B2": [], "complete": False})   # T0004 pending
            e2 = e + [review("T0004", "REVISE"), review("T0003", "APPROVE")]
            self.assertEqual(gk.allocation(e2, GV, CFG), {"A2": ["T0003"], "B2": [], "complete": False})  # T0005
            e3 = e2 + [review("T0005", "APPROVE")]
            self.assertEqual(gk.allocation(e3, GV, CFG), {"A2": ["T0003", "T0005"], "B2": [], "complete": True})

    def test_research_candidates(self):
        self.assertEqual(gk.research_candidates(self.entries(), GV), {"A": "T0002", "B": "T0007", "C": "T0003"})


class AnchorStrict(unittest.TestCase):
    def setUp(self):
        self.root = tmpdir()
        self.secret = ho.Secret.create(self.root / "h")
        self.anchor = gk.Anchor2(self.secret, self.root / "h")
        self.anchor.initialise([])
        self.path = self.root / "registry-v2.jsonl"

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def reg(self):
        return gk.Registry2(self.path, anchor=self.anchor)

    def note(self, text):
        return self.reg().append("note", GV, {"text": text})

    def foreign(self, kind, body):
        """A line appended without the Gatekeeper (no secret): a valid chain, no signed intent."""
        lines = Registry(self.path).lines()
        row = {"seq": len(lines) + 1, "ts": "2026-12-10T00:00:00Z", "kind": kind, "gate_version": GV,
               "prev_sha256": hashlib.sha256(lines[-1]).hexdigest(), **body}
        with open(self.path, "ab") as fh:
            fh.write(json.dumps(row, separators=(",", ":")).encode() + b"\n")

    def report(self):
        with mock.patch.object(gk, "REGISTRY", self.path), mock.patch.object(gk, "registry_for", self.reg):
            return gk.registry_report()

    def test_appends_and_report_bind_the_bytes(self):
        self.note("one")
        self.note("two")
        rep = self.report()
        self.assertTrue(rep["ok"], rep)
        self.assertEqual((rep["lines"], rep["anchor_seq"]), (2, 2))
        self.assertEqual(rep["sha256"], hashlib.sha256(self.path.read_bytes()).hexdigest())

    def test_forged_promotion_tail_is_refused_everywhere(self):
        self.note("one")
        self.note("two")
        for kind, body in (("dev_eval", {"trial_id": "T0001", "impl_sha256": "i", "panel_fingerprint": "f",
                                         "metrics": {}, "gate": {"passed": True}, "run_id": "r",
                                         "params_table_sha256": "t", "tier": "dev_qualified"}),
                           ("batch_seal", {"batch_no": 1, "slice": "A2+B2", "candidates": [], "inputs_sha256": "x"}),
                           ("holdout_result", {"batch_no": 1, "slice": "A2", "inputs_sha256": "x", "results": []}),
                           ("promotion", {"trial_id": "T0001", "batch_no": 1, "spec_sha256": "a",
                                          "plugin_sha256": "b", "params_table_sha256": "t"})):
            self.foreign(kind, body)
        rep = self.report()
        self.assertFalse(rep["ok"])
        self.assertIn("ANCHOR_UNANCHORED_TAIL", rep["error"])
        with self.assertRaises(ho.HoldoutError):                    # no later write can anchor the forged tail
            self.note("three")
        with self.assertRaises(ho.HoldoutError):
            with self.reg().locked():
                pass
        self.assertEqual(self.anchor.read()[0], 2)

    def test_interrupted_append_recovers_only_the_signed_line(self):
        self.note("one")
        reg = self.reg()
        lines = reg.lines()
        row = {"seq": 2, "ts": "2026-12-10T00:00:00Z", "kind": "note", "gate_version": GV,
               "prev_sha256": hashlib.sha256(lines[-1]).hexdigest(), "text": "two"}
        raw = json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode()
        self.anchor.set_pending(2, hashlib.sha256(raw).hexdigest())
        with open(self.path, "ab") as fh:                         # written, then the process died before update()
            fh.write(raw + b"\n")
        rep = self.report()
        self.assertTrue(rep["ok"], rep)
        self.assertEqual(rep["anchor_seq"], 2)
        self.note("three")                                        # catch-up moves the anchor, then appends
        self.assertEqual(self.anchor.read()[0], 3)
        self.assertIsNone(self.anchor.pending())

    def test_pending_signature_is_checked(self):
        self.note("one")
        d = json.loads(self.anchor.path.read_text())
        d["pending"] = {"seq": 2, "sha256": "0" * 64, "mac": "0" * 64}
        self.anchor.path.write_text(json.dumps(d))
        with self.assertRaises(ho.HoldoutError):
            self.anchor.pending()


class DailyByteBinding(unittest.TestCase):
    def test_parent_a_child_b_parent_a_is_refused(self):
        root = tmpdir()
        try:
            reg = root / "registry-v2.jsonl"
            a = b'{"seq":1}\n'
            reg.write_bytes(a)

            def verify_b():                                        # the child saw other bytes of the same length
                b = b'{"seq":2}\n'
                return {"ok": True, "registry": {"ok": True, "lines": 1, "anchored": True, "anchor_seq": 1,
                                                 "sha256": hashlib.sha256(b).hexdigest()}}
            with self.assertRaises(bd.Untrusted) as cm:
                bd.trusted_snapshot(reg, verify_b)
            self.assertIn("VERIFIED_BYTES_DIFFER", str(cm.exception))
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_daily_reads_the_current_implementation_manifest(self):
        self.assertEqual(bd.IMPL_VERSION, gk.IMPL_VERSION)
        self.assertEqual(bd.IMPL_MANIFEST.name, f"{gk.IMPL_VERSION}.json")


class ImplChain(unittest.TestCase):
    def setUp(self):
        self.root = tmpdir()
        (self.root / "m").mkdir()
        (self.root / "a").mkdir()
        self.ps = [mock.patch.object(gk, "MANIFESTS", self.root / "m"), mock.patch.object(gk, "AUDITS", self.root / "a")]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in self.ps:
            p.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    def old_pair(self):
        man = self.root / "m" / "impl-v2.json"
        man.write_text(json.dumps({"version": "impl-v2", "files": {"x": "0"}}))
        (self.root / "a" / "impl-v2.json").write_text(json.dumps(
            {"manifest_sha256": hashlib.sha256(man.read_bytes()).hexdigest(), "verdict": "APPROVE"}))

    def test_unfrozen_successor_blocks_research_commands(self):
        with self.assertRaises(gk.GateError) as cm:               # the superseded records must be present
            gk.require_impl_consistent()
        self.assertIn("IMPL_HISTORY", str(cm.exception))
        self.assertFalse(gk.impl_history()["ok"])
        self.old_pair()
        with self.assertRaises(gk.GateError) as cm:
            gk.require_impl_consistent()
        self.assertIn("IMPL_NOT_FROZEN", str(cm.exception))

    def test_history_is_checked_against_the_supersedes_record(self):
        self.old_pair()
        self.assertTrue(gk.impl_history()["ok"])
        cur = self.root / "m" / f"{gk.IMPL_VERSION}.json"
        good = {"version": gk.IMPL_VERSION, "supersedes": [
            {"version": "impl-v2", "manifest_sha256": hashlib.sha256((self.root / "m/impl-v2.json").read_bytes()).hexdigest(),
             "audit_sha256": hashlib.sha256((self.root / "a/impl-v2.json").read_bytes()).hexdigest()}]}
        cur.write_text(json.dumps(good))
        self.assertTrue(gk.impl_history()["ok"])
        (self.root / "m" / "impl-v2.json").write_text(json.dumps({"version": "impl-v2", "files": {"x": "1"}}))
        h = gk.impl_history()
        self.assertFalse(h["ok"])
        self.assertTrue(any("audit record" in x for x in h["problems"]))

    def test_freeze_writes_the_new_version_once(self):
        report = REPO / ".local" / "runs" / "harness-tests" / f"{self.root.name}-audit.md"
        report.write_text("结论：APPROVE\n")
        try:
            rec = gk._write_freeze("impl", {"f": "0"}, {"supersedes": []}, str(report.relative_to(REPO)))
            self.assertTrue((self.root / "m" / f"{gk.IMPL_VERSION}.json").exists())
            self.assertEqual(json.loads((self.root / "m" / f"{gk.IMPL_VERSION}.json").read_text())["version"],
                             gk.IMPL_VERSION)
            self.assertEqual(rec["approved_by"], "auditor")
            with self.assertRaises(gk.GateError) as cm:
                gk._write_freeze("impl", {"f": "0"}, {}, str(report.relative_to(REPO)))
            self.assertIn("ALREADY_FROZEN", str(cm.exception))
        finally:
            report.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()


class Round2Frozen(unittest.TestCase):
    """astra hardening review r1, frozen layer: #1 #2 #3 #4 #5."""

    def setUp(self):
        self.root = tmpdir()

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_impl_v2_ablation_status_is_hidden_and_report_errors_never_surface(self):
        reg = self.root / "registry-v2.jsonl"
        r = Registry(reg)
        old_ab = {"status": "ABLATION_CONFOUNDED", "confounded": True, "per_year": {"2025": {"diff": 0.0}},
                  "report_per_year": {}}
        r.append("dev_eval", GV, {"trial_id": "T0001", "impl_sha256": "i", "panel_fingerprint": "f",
                                  "metrics": {"ablation": old_ab}, "gate": {"passed": False}, "run_id": "r",
                                  "params_table_sha256": "t", "tier": "dev"})
        with mock.patch.object(gk, "REGISTRY", reg):
            out = gk.show("T0001")
        self.assertNotIn("CONFOUNDED", out)
        self.assertNotIn('"confounded"', out)
        self.assertIn("not separable", out)
        # a plugin that fails only in the report year: the development result stands, the report is an opaque error
        from tests.test_harness_v2_spec_host import v2_source, v2_spec
        panel = synthetic_panel(n_stocks=8, seed=4, start="2019-06-03", end="2022-03-31")
        cfg = dict(CFG, gate_years=[2020, 2021], report_years=[2022], gate_cut="2021-12-31")
        src = v2_source().replace("def candidates(ctx):", "def candidates(ctx):\n    if ctx.day >= '2022':\n"
                                                         "        raise ValueError('report year only')", 1)
        res = ev2.evaluate(v2_spec(), src, panel, cfg, decider_factory=decider_factory(False), snap=None)
        self.assertEqual(res["report"], {"error": "REPORT_RUN_FAILED"})
        self.assertIn("2021", res["metrics"]["per_year"])

    def test_researcher_files_name_no_report_year_date(self):
        text = (REPO / "product/skills/strategy-researcher-v2/SKILL.md").read_text()
        self.assertNotRegex(text, r"2026-\d\d-\d\d")

    def test_dev_panel_with_undated_corporate_action_flags_is_refused(self):
        panel = synthetic_panel(n_stocks=4, seed=2, start="2019-06-03", end="2020-12-31")
        flagged = Panel(panel.calendar, panel.data, dict(panel.sector), set(panel.etfs), dict(panel.filings),
                        set(panel.early_closes), panel.role, dict(panel.meta, corporate_action_unparsed=["SAA"]))
        reg = mock.MagicMock()
        with mock.patch.object(gk, "require_rules_frozen", lambda: None), \
                mock.patch.object(gk, "require_impl_consistent", lambda: None), \
                mock.patch.object(gk, "strategy_dir", lambda a: self.root), \
                mock.patch.object(gk, "read_strategy", lambda d: ({"sleeve": "A"}, "", "s", "p")), \
                mock.patch.object(gk, "registry_for", lambda: reg), \
                mock.patch.object(gk, "_hypothesis_for", lambda *a: {"panel_fingerprint": "fp", "seq": 1}), \
                mock.patch.object(gk, "dev_inputs", lambda cfg: (flagged, {}, "fp")), \
                mock.patch.object(gk.ev2, "evaluate", side_effect=AssertionError("must not evaluate")):
            with self.assertRaises(gk.GateError) as cm:
                gk.dev_eval("x", CFG)
        self.assertIn("DEV_PANEL_UNPARSED", str(cm.exception))

    def test_writes_are_bound_to_the_pinned_bytes(self):
        secret = ho.Secret.create(self.root / "h")
        anchor = gk.Anchor2(secret, self.root / "h")
        anchor.initialise([])
        path = self.root / "registry-v2.jsonl"
        reg = gk.Registry2(path, anchor=anchor)
        reg.append("note", GV, {"text": "one"})
        with self.assertRaises(RegistryError) as cm:
            with reg.locked():
                entries = reg.entries()                           # the decision reads the pinned bytes
                path.write_bytes(path.read_bytes())               # same content: still fine
                path.write_bytes(path.read_bytes().replace(b"one", b"0ne"))   # a writer ignoring the lock
                reg._append_unlocked("note", GV, {"text": f"after {len(entries)}"})
        self.assertIn("REGISTRY_CHANGED_UNDER_LOCK", str(cm.exception))
        self.assertEqual(len(path.read_bytes().splitlines()), 1)                # nothing was appended
        with self.assertRaises(ho.HoldoutError):
            gk.Anchor2(secret, self.root / "h2").initialise([b'{"seq":1}'])

    def test_freeze_needs_the_audited_bytes_and_zero_promotions(self):
        run = REPO / ".local" / "runs" / "harness-tests" / f"{self.root.name}-freeze"
        run.mkdir(parents=True)
        self.addCleanup(lambda: shutil.rmtree(run, ignore_errors=True))
        (run / "audit.md").write_text("结论：APPROVE\n")
        rel = lambda p: str(p.relative_to(REPO))                   # noqa: E731
        entries = []
        reg = mock.MagicMock()
        reg.entries.side_effect = lambda: list(entries)
        patches = [mock.patch.object(gk, "require_rules_frozen", lambda: None),
                   mock.patch.object(gk, "require_transfer", lambda: None),
                   mock.patch.object(gk, "registry_for", lambda: reg),
                   mock.patch.object(gk, "dev_inputs", lambda cfg: (synthetic_panel(n_stocks=2, seed=1), {"sha256": "s"}, "fp")),
                   mock.patch.object(gk, "digest_files", lambda files: {"a.py": "1", "b.py": "2"}),
                   mock.patch.object(gk, "impl_history", lambda: {"ok": True, "superseded": [], "problems": []}),
                   mock.patch.object(gk, "_write_freeze", lambda kind, files, extra, report: {"ok": True, **extra})]
        for p in patches:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in patches])
        with self.assertRaises(gk.GateError):
            gk.freeze_impl(rel(run / "audit.md"), CFG)                       # no audited version
        av = run / "audited-version.json"
        av.write_text(json.dumps({"files": {"a.py": "1", "b.py": "OLD"}}))
        with self.assertRaises(gk.GateError) as cm:                         # the report does not name this map
            gk.freeze_impl(rel(run / "audit.md"), CFG, rel(av))
        self.assertIn("does not name the SHA-256", str(cm.exception))
        name = lambda: (run / "audit.md").write_text(                       # noqa: E731
            f"结论：APPROVE\naudited_version_sha256: {hashlib.sha256(av.read_bytes()).hexdigest()}\n")
        name()
        with self.assertRaises(gk.GateError) as cm:
            gk.freeze_impl(rel(run / "audit.md"), CFG, rel(av))
        self.assertIn("differ from the audited version", str(cm.exception))
        av.write_text(json.dumps({"files": {"a.py": "1", "b.py": "2"}}))
        name()
        reg.anchor = None
        with self.assertRaises(gk.GateError) as cm:                         # no anchor: no zero-promotion proof
            gk.freeze_impl(rel(run / "audit.md"), CFG, rel(av))
        self.assertIn("ANCHOR_MISSING", str(cm.exception))
        reg.anchor = object()
        entries.append({"kind": "promotion", "gate_version": GV, "trial_id": "T0001", "seq": 9})
        with self.assertRaises(gk.GateError) as cm:
            gk.freeze_impl(rel(run / "audit.md"), CFG, rel(av))
        self.assertIn("IMPL_UPGRADE_WITH_PROMOTIONS", str(cm.exception))
        entries.clear()
        self.assertTrue(gk.freeze_impl(rel(run / "audit.md"), CFG, rel(av))["audited_version_sha256"])

    def test_c_keeps_the_base_spec_and_plugin(self):
        from tests.test_harness_v2_ablation import HEDGE, specs
        from tests.test_harness_v2_spec_host import v2_source
        base, c = specs()
        self.assertEqual(gk.c_spec_problem(base, c), "")
        bad = copy.deepcopy(c)
        bad["exit_and_stop_geometry"]["max_hold_sessions"] = 121
        self.assertIn("exit_and_stop_geometry", gk.c_spec_problem(base, bad))
        bad = copy.deepcopy(c)
        bad["position_and_hedge_policy"]["long_slots"] = 99
        self.assertIn("long_slots", gk.c_spec_problem(base, bad))
        self.assertEqual(gk.c_plugin_problem(v2_source(), v2_source() + HEDGE), "")
        changed = v2_source() + HEDGE + "\n\ndef manage(ctx, pos):\n    return None\n"
        self.assertIn("beyond adding hedge", gk.c_plugin_problem(v2_source(), changed))
        self.assertIn("exactly one", gk.c_plugin_problem(v2_source(), v2_source()))

    def test_reviews_must_be_valid_and_complete_before_the_seal(self):
        e = [hyp("T0001", "A", "e1"), ev("T0001", "dev_qualified", 0.001),
             {"kind": "mechanism_review", "gate_version": GV, "trial_id": "T0001", "verdict": "REVISE",
              "report": ".local/runs/harness-tests/no-such-report.md", "report_sha256": "0"}]
        self.assertEqual(gk.review_state(e, "T0001", GV), "broken")          # missing report: not a rejection
        self.assertEqual(gk.allocation(e, GV, CFG)["complete"], False)

    def test_base_evidence_errors_are_not_ineligibility(self):
        h = {"trial_id": "T0002", "strategy_dir": "evals/harness/strategies-v2/does-not-exist",
             "spec_sha256": "a", "plugin_sha256": "b"}
        with self.assertRaises(gk.GateError) as cm:
            gk._direction(h)
        self.assertIn("C_BASE_EVIDENCE", str(cm.exception))

    def test_dev_eval_rechecks_the_c_base_inside_the_lock(self):
        secret = ho.Secret.create(self.root / "h")
        anchor = gk.Anchor2(secret, self.root / "h")
        anchor.initialise([])
        path = self.root / "registry-v2.jsonl"
        reg = gk.Registry2(path, anchor=anchor)
        common = {"strategy_id": "s", "version": 1, "family": "f", "mechanism_class": "m",
                  "change_reason": "x" * 12, "trial_digests": ["d"], "panel_fingerprint": "fp"}
        reg.append("hypothesis", GV, {"trial_id": "T0001", "sleeve": "A", "strategy_dir": "b", "spec_sha256": "bs",
                                      "plugin_sha256": "bp", **common})
        reg.append("hypothesis", GV, {"trial_id": "T0002", "sleeve": "C", "base_trial": "T0001", "strategy_dir": "c",
                                      "spec_sha256": "cs", "plugin_sha256": "cp", **common})
        real = path.read_bytes()
        rows = [json.loads(x) for x in real.split(b"\n") if x]
        rows[0]["strategy_dir"] = "evil"                           # a re-chained file: valid chain, not anchored
        out, prev = [], "0" * 64
        for r in rows:
            r["prev_sha256"] = prev
            raw = json.dumps(r, ensure_ascii=False, separators=(",", ":")).encode()
            out.append(raw)
            prev = hashlib.sha256(raw).hexdigest()
        evil = b"\n".join(out) + b"\n"
        calls = {"evaluate": 0, "base_dirs": []}

        def read(d):
            calls["base_dirs"].append(str(d))
            if str(d).endswith("/b") or str(d).endswith("/evil"):
                return {"sleeve": "A"}, "BASE", "bs", "bp"
            return {"sleeve": "C", "base_trial": "T0001"}, "C", "cs", "cp"

        def evaluate(*a, **k):                                    # the swap is undone while evaluating
            calls["evaluate"] += 1
            path.write_bytes(real)
            return {"params_table": {}, "report": {}}
        path.write_bytes(evil)
        with mock.patch.object(gk, "require_rules_frozen", lambda: None), \
                mock.patch.object(gk, "require_impl_consistent", lambda: None), \
                mock.patch.object(gk, "strategy_dir", lambda a: self.root / "c"), \
                mock.patch.object(gk, "read_strategy", read), \
                mock.patch.object(gk, "registry_for", lambda: gk.Registry2(path, anchor=anchor)), \
                mock.patch.object(gk, "dev_inputs", lambda cfg: (synthetic_panel(n_stocks=2, seed=1), {}, "fp")), \
                mock.patch.object(gk, "impl_sha", lambda: "i"), \
                mock.patch.object(gk.ev2, "evaluate", evaluate), \
                mock.patch.object(gk, "run_probe", lambda *a: {}), \
                mock.patch.object(gk, "summarize", lambda *a: {}), \
                mock.patch.object(gk, "write_run", lambda *a: None), \
                mock.patch.object(gk, "render_report", lambda *a: ""), \
                mock.patch.object(gk.gate2, "dev_gate", lambda *a, **k: {"tier": "dev", "passed": False}), \
                mock.patch.object(gk.ev2, "shadow_ablation", lambda *a, **k: {"status": "ok"}):
            with self.assertRaises((gk.GateError, RegistryError, ho.HoldoutError)):
                gk.dev_eval("c", CFG)
        self.assertEqual(calls["evaluate"], 0)                    # the unanchored base was never evaluated
        self.assertFalse(any(x.endswith("/evil") for x in calls["base_dirs"]))
        self.assertEqual(len([x for x in path.read_bytes().split(b"\n") if x]), 2)    # nothing recorded


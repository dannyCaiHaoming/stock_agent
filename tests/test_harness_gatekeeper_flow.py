"""Synthetic Gatekeeper flow: seal -> reserve -> interruption -> resume -> one reveal; candidates cannot change after
sealing; only the public aggregate leaves. Design: harness-core.md sections 3.9-3.10 (no real holdout is touched)."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from product.harness import gatekeeper as gk
from product.harness import harness_eval as he
from product.harness import holdout as ho
from product.harness.registry import Registry
from product.harness.runner import InProcessDecider
from tests.harness_fixtures import synthetic_panel

REPO = Path(__file__).resolve().parents[1]
CFG = he.load_config()


class Flow(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.strategies = self.root / "strategies"
        shutil.copytree(REPO / "evals/harness/strategies/s1a_earnings_follow", self.strategies / "s1a")
        (self.strategies / "batches").mkdir()
        self.hdir = self.root / "holdout"
        self.secret = ho.Secret.create(self.hdir)
        self.reg_path = self.root / "registry.jsonl"
        self.anchor = ho.FileAnchor(self.secret, self.hdir)
        self.anchor.initialise([])
        self.dev_panel = synthetic_panel(n_stocks=12, seed=21)
        hold_panel = synthetic_panel(n_stocks=14, seed=22, role="holdout-real")
        stocks = hold_panel.tickers()
        self.h_rows = [{"ticker": t, "cik": 5000 + i, "sector_etf": hold_panel.sector[t], "stratum": "X",
                        "slice": "A" if i % 2 == 0 else "B", "alias": f"HALIAS{i:04d}"} for i, t in enumerate(stocks)]
        self.hold_panel = hold_panel
        (self.root / "commit.json").write_text(json.dumps({"quality": {"passed": True},
                                                          "holdout_sha256": ho.list_sha(self.h_rows)}))
        rel = (self.strategies / "s1a").relative_to(REPO)
        self.ssha = gk.sha_file(f"{rel}/spec.json")
        self.psha = gk.sha_file(f"{rel}/plugin.py")
        reg = self.registry()
        reg.append("hypothesis", CFG["gate_version"], {
            "trial_id": "T0001", "strategy_id": "s1a_earnings_follow", "version": 1, "family": "f",
            "strategy_dir": str(rel), "spec_sha256": self.ssha, "plugin_sha256": self.psha,
            "mechanism_class": "earnings_repricing", "change_reason": "synthetic flow test", "trial_digests": ["d1"],
            "panel_fingerprint": self.dev_panel.fingerprint()})
        reg.append("dev_eval", CFG["gate_version"], {
            "trial_id": "T0001", "impl_sha256": gk.impl_sha(), "panel_fingerprint": self.dev_panel.fingerprint(),
            "params_table": {"2020": 0},
            "params_table_sha256": "t", "run_id": "r", "metrics": {"r": {"mean_R": 0.05}, "r_stock": {"mean_R": 0.05}}, "gate": {"passed": True}})
        report = REPO / ".local" / "runs" / "harness-tests" / f"{self.root.name}-review.md"
        report.write_text("# astra 机制审查 T0001\n结论：APPROVE\n")
        self.report = report
        reg.append("mechanism_review", CFG["gate_version"], {
            "trial_id": "T0001", "reviewer": "gpt-6.2-astra", "verdict": "APPROVE",
            "report": str(report.relative_to(REPO)), "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()})
        self.item = {"trial_id": "T0001", "strategy_dir": str(rel), "spec_sha256": self.ssha,
                     "plugin_sha256": self.psha, "params_table_sha256": "t"}
        (self.strategies / "batches" / "b.json").write_text(json.dumps({"slice": "A", "candidates": [self.item]}))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)
        self.report.unlink(missing_ok=True)

    def registry(self) -> Registry:
        return Registry(self.reg_path, anchor=self.anchor)

    def patches(self, evaluate=None):
        p = [mock.patch.object(gk, "STRATEGIES", self.strategies),
             mock.patch.object(gk, "registry_for", self.registry),
             mock.patch.object(gk, "dev_panel", lambda cfg: self.dev_panel),
             mock.patch.object(gk, "require_rules_frozen", lambda: None),
             mock.patch.object(gk, "require_impl_consistent", lambda: None),
             mock.patch.object(gk, "load_holdout", lambda secret: (self.h_rows, [], self.hold_panel)),
             mock.patch.object(gk, "_decider", lambda sandbox=True: InProcessDecider),
             mock.patch.object(ho, "HOLDOUT_DIR", self.hdir),
             mock.patch.object(ho, "COMMIT_PATH", self.root / "commit.json")]
        if evaluate is not None:
            p.append(mock.patch.object(gk.he, "evaluate", evaluate))
        return p

    def run_with(self, patches, fn, *a, **kw):
        for p in patches:
            p.start()
        try:
            return fn(*a, **kw)
        finally:
            for p in reversed(patches):
                p.stop()

    def test_seal_interrupt_resume_reveal(self):
        sealed = self.run_with(self.patches(), gk.seal, str((self.strategies / "batches" / "b.json").relative_to(REPO)), CFG)
        self.assertEqual(sealed["batch_no"], 1)
        # a second batch on the same slice is refused
        with self.assertRaises(gk.GateError):
            self.run_with(self.patches(), gk.seal, str((self.strategies / "batches" / "b.json").relative_to(REPO)), CFG)

        def boom(*a, **kw):
            raise RuntimeError("interrupted")
        with self.assertRaises(RuntimeError):
            self.run_with(self.patches(evaluate=boom), gk.gate, 1, CFG, out=lambda s: None)
        reg = Registry(self.reg_path)
        self.assertEqual(len(reg.find("holdout_reservation")), 1)
        self.assertEqual(reg.find("holdout_result"), [])
        printed = []
        out = self.run_with(self.patches(), gk.gate, 1, CFG, out=printed.append)
        self.assertEqual(len(Registry(self.reg_path).find("holdout_reservation")), 1)    # resumed, not re-reserved
        self.assertEqual(len(out["results"]), 1)
        pub = out["results"][0]["public"]
        self.assertTrue(set(pub) <= {"strategy_id", "version", "n_trades", "issuers_ok", "mean_R", "payoff",
                                     "beyond_minus2R", "max_drawdown", "mean_excess_spy", "years_beating_spy",
                                     "control_t", "control_p", "control_coverage", "per_year", "gate"})
        text = "\n".join(printed)
        for row in self.h_rows:
            self.assertNotIn(row["ticker"], text)
            self.assertNotIn(row["alias"], text)
        with self.assertRaises(gk.GateError):
            self.run_with(self.patches(), gk.gate, 1, CFG, out=lambda s: None)            # revealed once only
        self.anchor.check(Registry(self.reg_path).lines())

    def test_concurrent_gate_reveals_once(self):
        # process 2 resumes the same reservation while process 1 is still evaluating; process 1 writes first
        self.run_with(self.patches(), gk.seal, str((self.strategies / "batches" / "b.json").relative_to(REPO)), CFG)
        real = he.evaluate
        first_printed = []

        def evaluate_while_other_finishes(*a, **kw):
            res = real(*a, **kw)
            if not first_printed:
                first_printed.append("started")
                self.run_with(self.patches(), gk.gate, 1, CFG, out=first_printed.append)   # the other process
            return res
        printed = []
        with self.assertRaises(gk.GateError) as ctx:
            self.run_with(self.patches(evaluate=evaluate_while_other_finishes), gk.gate, 1, CFG, out=printed.append)
        self.assertIn("BATCH_REVEALED", str(ctx.exception))
        self.assertEqual(printed, [])
        reg = Registry(self.reg_path)
        self.assertEqual(len(reg.find("holdout_result")), 1)
        self.assertEqual(len(reg.find("holdout_reservation")), 1)

    def test_seal_checks_expected_hashes_duplicates_and_staleness(self):
        # Gemini implementation audit B, B4
        batch = self.strategies / "batches" / "b.json"
        rel = str(batch.relative_to(REPO))
        cases = [("CANDIDATE_EXPECTED_HASH", [{**self.item, "plugin_sha256": "WRONG"}]),
                 ("CANDIDATE_EXPECTED_HASH", [{**self.item, "params_table_sha256": "WRONG"}]),
                 ("BATCH_DUPLICATE", [self.item, self.item])]
        for code, items in cases:
            with self.subTest(code=code):
                batch.write_text(json.dumps({"slice": "A", "candidates": items}))
                with self.assertRaises(gk.GateError) as ctx:
                    self.run_with(self.patches(), gk.seal, rel, CFG)
                self.assertIn(code, str(ctx.exception))
        batch.write_text(json.dumps({"slice": "A", "candidates": [self.item]}))
        with mock.patch.object(gk, "impl_sha", lambda: "another-implementation"):
            with self.assertRaises(gk.GateError) as ctx:
                self.run_with(self.patches(), gk.seal, rel, CFG)
        self.assertIn("CANDIDATE_STALE", str(ctx.exception))
        self.assertEqual(Registry(self.reg_path).find("batch_seal"), [])

    def test_candidate_change_after_seal_is_refused(self):
        self.run_with(self.patches(), gk.seal, str((self.strategies / "batches" / "b.json").relative_to(REPO)), CFG)
        plugin = self.strategies / "s1a" / "plugin.py"
        plugin.write_text(plugin.read_text() + "\n# changed\n")
        with self.assertRaises(gk.GateError) as ctx:
            self.run_with(self.patches(), gk.gate, 1, CFG, out=lambda s: None)
        self.assertIn("RESERVATION_MISMATCH", str(ctx.exception))
        self.assertEqual(Registry(self.reg_path).find("holdout_reservation"), [])


MIXED_PLUGIN_TAIL = '''

def sector_follow(ctx, signals):
    """Test-only addition: the sector ETF of each strong reaction is bought as well (an ETF trade)."""
    tradable = set(ctx.universe())
    out = list(signals)
    for s in signals:
        etf = ctx.sector_of(s.ticker)
        if etf not in tradable:
            continue
        bars = ctx.etf_bars(etf, 2)
        sigma = ctx.sigma(etf, int(ctx.params["sigma_window"]))
        if len(bars) < 2 or sigma is None:
            continue
        stop = StopClipOpen(raw=float(bars.low[-1]), sigma=sigma, lo=ctx.params["stop_lo_sigma"],
                            hi=ctx.params["stop_hi_sigma"])
        out.append(Signal(ticker=etf, side="long", stop=stop, priority=s.priority * 0.5, tag="sector_follow"))
    return out
'''


class MixedAccountEndToEnd(unittest.TestCase):
    """MVP 1 section 12 check point, done before MVP 2's first real seal: an account with stock trades, ETF trades
    and positions still open (marked) at the cut goes through the real register -> dev-eval -> seal -> gate, and
    H2's development base is the stock-issuer trades only at every hand-off."""

    setUp, tearDown, registry, run_with = Flow.setUp, Flow.tearDown, Flow.registry, Flow.run_with

    def patches(self, **kw):
        from product.harness import promotion_gate as pg
        real_dev_gate = pg.dev_gate

        def dev_gate_passing(*a, **k):        # the gate verdict is not under test here, the base hand-off is
            g = real_dev_gate(*a, **k)
            g["passed"] = True
            return g
        # the leak probe re-reads raw prices from Yahoo by design (independent implementation), which synthetic
        # tickers do not have; it is covered by test_harness_visibility
        probe = {"checked": 1, "mismatches": 0}
        return Flow.patches(self, **kw) + [mock.patch.object(gk, "RUNS", self.root / "runs"),
                                           mock.patch.object(gk.promotion_gate, "dev_gate", dev_gate_passing),
                                           mock.patch.object(gk, "run_leak_probe", lambda *a, **k: probe)]

    def make_mixed(self) -> Path:
        d = self.strategies / "mixed"
        shutil.copytree(self.strategies / "s1a", d)
        spec = json.loads((d / "spec.json").read_text())
        spec["strategy_id"] = "mixed_e2e"
        spec["universe_scope"]["etf_trades"] = ["XLK", "XLF", "XLV", "XLE"]
        (d / "spec.json").write_text(json.dumps(spec, indent=1))
        src = (d / "plugin.py").read_text()
        src = src.replace("    return out\n", "    return sector_follow(ctx, out)\n") + MIXED_PLUGIN_TAIL
        (d / "plugin.py").write_text(src)
        return d

    def test_h2_base_is_stock_only_from_dev_eval_to_gate(self):
        d = self.make_mixed()
        rel = str(d.relative_to(REPO))
        reg_out = self.run_with(self.patches(), gk.register, rel, "synthetic end-to-end check", None, None, CFG)
        tid = reg_out["trial_id"]
        self.run_with(self.patches(), gk.dev_eval, rel, CFG, sandbox=False, out=lambda s: None)
        ev = [e for e in Registry(self.reg_path).find("dev_eval") if e["trial_id"] == tid][-1]
        r, r_stock = ev["metrics"]["r"], ev["metrics"]["r_stock"]
        self.assertGreater(r["n"], r_stock["n"])                  # ETF trades are in the account ...
        self.assertGreater(r_stock["n"], 0)
        self.assertGreater(r["marked"], 0)                         # ... and positions are still open at the cut
        self.assertNotAlmostEqual(r["mean_R"], r_stock["mean_R"])
        report = REPO / ".local" / "runs" / "harness-tests" / f"{self.root.name}-review-mixed.md"
        report.write_text(f"# astra 机制审查 {tid}\n结论：APPROVE\n")
        try:
            self.registry().append("mechanism_review", CFG["gate_version"], {
                "trial_id": tid, "reviewer": "gpt-6.2-astra", "verdict": "APPROVE",
                "report": str(report.relative_to(REPO)),
                "report_sha256": hashlib.sha256(report.read_bytes()).hexdigest()})
            item = {"trial_id": tid, "strategy_dir": rel, "spec_sha256": gk.sha_file(f"{rel}/spec.json"),
                    "plugin_sha256": gk.sha_file(f"{rel}/plugin.py"),
                    "params_table_sha256": ev["params_table_sha256"]}
            batch = self.strategies / "batches" / "mixed.json"
            batch.write_text(json.dumps({"slice": "A", "candidates": [item]}))
            self.run_with(self.patches(), gk.seal, str(batch.relative_to(REPO)), CFG)
            sealed = Registry(self.reg_path).find("batch_seal")[-1]["candidates"][0]
            self.assertEqual(sealed["dev_mean_R"], r_stock["mean_R"])
            seen = []
            real_holdout_gate = gk.promotion_gate.holdout_gate

            def spy(h, dev, cfg):
                seen.append((h, dev))
                return real_holdout_gate(h, dev, cfg)
            with mock.patch.object(gk.promotion_gate, "holdout_gate", spy):
                self.run_with(self.patches(), gk.gate, 1, CFG, out=lambda s: None)
            (h, dev), = seen
            self.assertEqual(dev["r"]["mean_R"], r_stock["mean_R"])
            self.assertEqual(h["r"]["n"], h["r_stock"]["n"])          # the holdout side counts stock issuers only
            self.assertEqual(Registry(self.reg_path).find("holdout_result")[-1]["results"][0]["trial_id"], tid)
        finally:
            report.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()

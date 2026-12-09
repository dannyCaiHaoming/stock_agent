"""Mechanical guards of the Harness (design: fucxxx-codex-spec/designs/harness-core.md sections 3.1, 3.9, 3.10, 4).

Frozen manifests, registry chain and anchor, register-before-evaluate, trial counting, pool overlaps, the holdout hook,
Researcher permissions, the public aggregate whitelist, plugin leak access and the plugin host sandbox.
"""

from __future__ import annotations

import json
import multiprocessing as mp
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from product.harness import gatekeeper as gk
from product.harness import holdout as ho
from product.harness import isolation
from product.harness.registry import Registry, RegistryError, trial_digest
from product.harness.runner import HostDecider, InProcessDecider, RunnerError, sandbox_available
from tests.harness_helpers import days, flat, make_panel

REPO = Path(__file__).resolve().parents[1]
HOOK = REPO / ".claude" / "hooks" / "holdout_guard.py"


def _tmpdir() -> Path:
    base = REPO / ".local" / "runs" / "harness-tests"
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=base))


class FrozenFiles(unittest.TestCase):
    def test_manifests_match_their_audit_when_frozen(self):
        for kind in ("rules", "impl"):
            st = gk.manifest_status(kind)
            with self.subTest(kind=kind):
                if not st["frozen"]:
                    self.skipTest(f"{kind} not frozen yet (manifest or audit record missing)")
                self.assertEqual(st["problems"], [])

    def test_frozen_dev_eval_refuses_without_rules_freeze(self):
        if gk.manifest_status("rules")["ok"]:
            self.skipTest("rules are frozen on this checkout")
        with self.assertRaises(gk.GateError):
            gk.require_rules_frozen()


class RegistryRules(unittest.TestCase):
    def test_repository_registry_chain(self):
        reg = Registry()
        if not reg.path.exists():
            self.skipTest("no registry yet")
        reg.entries()
        anchor = ho.registry_anchor()
        if anchor is not None:
            anchor.check(reg.lines())

    def test_trial_digests_counted_at_registration_and_deduplicated(self):
        reg = Registry(_tmpdir() / "r.jsonl")
        base = {"strategy_id": "s", "version": 1, "family": "f", "spec_sha256": "a", "plugin_sha256": "b",
                "mechanism_class": "event_drift", "change_reason": "test"}
        reg.append("hypothesis", "g1", {**base, "trial_id": "T0001", "trial_digests": ["d1", "d2"]})
        reg.append("hypothesis", "g1", {**base, "trial_id": "T0002", "trial_digests": ["d2", "d3"]})
        reg.append("hypothesis", "g2", {**base, "trial_id": "T0003", "trial_digests": ["d9"]})
        self.assertEqual(reg.trials("g1"), 3)
        self.assertEqual(reg.trials("g2"), 1)
        self.assertNotEqual(trial_digest("a", "b", {"x": 1}, "p", "g"), trial_digest("a", "b", {"x": 2}, "p", "g"))

    def test_evaluation_needs_a_matching_hypothesis(self):
        reg = Registry(_tmpdir() / "r.jsonl")
        with self.assertRaises(gk.GateError):
            gk._hypothesis_for(reg, "spec", "plugin", "g1")
        reg.append("hypothesis", "g1", {"trial_id": "T0001", "strategy_id": "s", "version": 1, "family": "f",
                                        "spec_sha256": "spec", "plugin_sha256": "plugin", "mechanism_class": "x",
                                        "change_reason": "test", "trial_digests": ["d"]})
        self.assertEqual(gk._hypothesis_for(reg, "spec", "plugin", "g1")["trial_id"], "T0001")
        with self.assertRaises(gk.GateError):
            gk._hypothesis_for(reg, "spec", "other-plugin", "g1")

    def test_chain_and_anchor_detect_tail_loss_and_survive_interrupted_append(self):
        d = _tmpdir()
        secret = ho.Secret.create(d / "holdout")
        anchor = ho.FileAnchor(secret, d / "holdout")
        reg = Registry(d / "r.jsonl", anchor=anchor)
        anchor.initialise([])
        for k in range(3):
            reg.append("note", "g1", {"text": f"n{k}"})
        lines = reg.lines()
        # interrupted append: a valid line written without moving the anchor -> next append still works
        raw = (d / "r.jsonl").read_bytes()
        plain = Registry(d / "r.jsonl")
        plain.append("note", "g1", {"text": "written without anchor"})
        with reg.locked():              # resuming without a new append still moves the anchor up (Gemini audit B)
            pass
        self.assertEqual(anchor.read()[0], 4)
        reg.append("note", "g1", {"text": "after"})
        self.assertEqual(anchor.read()[0], 5)
        # tail deleted -> anchor mismatch
        (d / "r.jsonl").write_bytes(raw)
        with self.assertRaises(ho.HoldoutError):
            reg.append("note", "g1", {"text": "x"})
        # rewritten line -> chain broken
        bad = lines[0].replace(b'"n0"', b'"nX"')
        (d / "r.jsonl").write_bytes(b"\n".join([bad, *lines[1:]]) + b"\n")
        with self.assertRaises(RegistryError):
            Registry(d / "r.jsonl").entries()


def _reserve(path: str, batch: int, inputs: str, q) -> None:
    reg = Registry(path)
    try:
        with reg.locked():
            q.put(gk.reserve_slice(reg, batch, "A", inputs, "g1"))
    except gk.GateError as exc:
        q.put(str(exc)[:20])


class Reservations(unittest.TestCase):
    def test_one_reservation_per_slice_under_concurrency(self):
        path = str(_tmpdir() / "r.jsonl")
        ctx = mp.get_context("spawn")
        q = ctx.Queue()
        procs = [ctx.Process(target=_reserve, args=(path, b, f"inputs-{b}", q)) for b in (1, 2, 3)]
        for p in procs:
            p.start()
        for p in procs:
            p.join(60)
        results = [q.get(timeout=5) for _ in procs]
        self.assertEqual(results.count(True), 1)
        self.assertEqual(sum(1 for r in results if isinstance(r, str) and r.startswith("RESERVATION")), 2)
        reg = Registry(path)
        winner = reg.find("holdout_reservation")[0]
        with reg.locked():   # resuming with the same inputs is allowed and writes nothing
            self.assertFalse(gk.reserve_slice(reg, winner["batch_no"], "A", winner["inputs_sha256"], "g1"))
        self.assertEqual(len(reg.find("holdout_reservation")), 1)


class Pools(unittest.TestCase):
    def test_frame_has_no_initial_dev_issuer(self):
        if not gk.FRAME_CSV.exists():
            self.skipTest("frame-v1.csv not built yet")
        rep = gk.verify(gk.he.load_config())
        self.assertEqual(rep["frame_vs_initial_dev"], 0)

    def test_zero_overlap_when_secret_present(self):
        if not ho.secret_present():
            self.skipTest("no holdout secret on this machine (clean checkout)")
        rep = gk.verify(gk.he.load_config())
        self.assertEqual(rep["holdout"]["zero_overlap_violations"], 0)
        self.assertTrue(rep["holdout"]["commit_matches"])

    def test_dev_pool_issuer_in_holdout_is_detected(self):
        secret = ho.Secret(b"k" * 32)
        frame = [{"ticker": f"T{i}", "cik": 1000 + i, "stratum": "XLK-S", "sector_etf": "XLK"} for i in range(20)]
        parts = ho.sample(frame, secret, 0.30)
        commit = ho.commit_record(secret, parts, "f", "2026-11-30", {})
        held = parts["holdout"][0]["cik"]
        self.assertEqual(len(ho.zero_overlap([held, 99999], commit, secret)), 1)
        self.assertEqual(len(parts["holdout"]), 6)
        self.assertEqual({r["slice"] for r in parts["holdout"]}, {"A", "B"})


class HoldoutHook(unittest.TestCase):
    def run_hook(self, tool: str, tool_input: dict) -> int:
        event = json.dumps({"tool_name": tool, "tool_input": tool_input})
        return subprocess.run([sys.executable, "-I", str(HOOK)], input=event, text=True, capture_output=True).returncode

    def test_wired(self):
        settings = json.loads((REPO / ".claude" / "settings.json").read_text())
        wired = [e for e in settings["hooks"]["PreToolUse"] if any("holdout_guard.py" in h["command"] for h in e["hooks"])]
        self.assertTrue(wired)
        for tool in ("Bash", "Read", "Grep", "Glob", "Write", "Edit"):
            self.assertRegex(tool, wired[0]["matcher"])

    def test_blocks_and_allows(self):
        blocked = [("Read", {"file_path": "/repo/.local/harness/holdout/holdout-v1.bin"}),
                   ("Bash", {"command": "cat .local/harness/holdout/secret.key"}),
                   ("Grep", {"pattern": "x", "path": ".local/harness/holdout"}),
                   ("Bash", {"command": ".venv/bin/python -I scripts/harness.py gate 1; cat .local/harness/holdout/x"}),
                   ("Bash", {"command": "python -c \"open('secret.key')\""}),
                   # Gemini implementation audit A: newline, letter case, ./ segments, wildcards, directory-level search
                   ("Bash", {"command": ".venv/bin/python -I scripts/harness.py verify\ncat .local/harness/holdout/x"}),
                   ("Read", {"file_path": "/repo/.local/HARNESS/holdout/anchor.json"}),
                   ("Bash", {"command": "cat .local/Harness/Holdout/SECRET.KEY"}),
                   ("Read", {"file_path": "/repo/.local/harness/./holdout/anchor.json"}),
                   ("Glob", {"path": ".local/harness", "pattern": "**/*"}),
                   ("Glob", {"path": ".local", "pattern": "**/*.bin"}),
                   ("Glob", {"pattern": "**/holdout/**"}),
                   ("Bash", {"command": "cat .local/harness/h*/s*"}),
                   # Gemini confirmation advisory 3: traversal out of an allowed subdirectory
                   ("Bash", {"command": "cat .local/harness/panels/../holdout/anchor.json"}),
                   ("Bash", {"command": "cat '.local/harness/locks/../../harness/holdout/x'"}),
                   ("Read", {"file_path": "/repo/.local/harness/panels/../holdout/anchor.json"}),
                   ("Bash", {"command": "cd .local && cat harness//holdout/*"})]
        allowed = [("Bash", {"command": ".venv/bin/python -I scripts/harness.py gate 1"}),
                   ("Bash", {"command": ".venv/bin/python -I scripts/harness.py verify"}),
                   ("Read", {"file_path": "/repo/evals/harness/gate-v1.json"}),
                   ("Bash", {"command": "ls .local/harness/panels"}),
                   ("Bash", {"command": "ls .local/harness/frame-source/"}),
                   ("Grep", {"pattern": "holdout", "path": "product/harness"}),
                   ("Read", {"file_path": "/repo/product/harness/holdout.py"})]
        for tool, ti in blocked:
            with self.subTest(blocked=ti):
                self.assertEqual(self.run_hook(tool, ti), 2)
        for tool, ti in allowed:
            with self.subTest(allowed=ti):
                self.assertEqual(self.run_hook(tool, ti), 0)


class ResearcherPermissions(unittest.TestCase):
    def test_permission_file(self):
        perm = json.loads((REPO / "evals" / "harness" / "researcher-permissions.json").read_text())
        self.assertFalse(perm["settings"]["autoMemoryEnabled"])
        self.assertIn("**/AGENTS.md", perm["settings"]["claudeMdExcludes"])
        for rule in ("Read(./.local/**)", "Grep", "Glob", "Edit(./evals/harness/registry.jsonl)",
                     "Write(./evals/harness/manifests/**)", "WebFetch", "Agent"):
            self.assertIn(rule, perm["deny"])
        bash = [r for r in perm["allow"] if r.startswith("Bash(")]
        self.assertTrue(all(r.startswith("Bash(.venv/bin/python -I scripts/harness.py ") for r in bash))
        for cmd in ("build-holdout", "seal", "gate", "allocate-dev", "record-review", "verify"):
            self.assertFalse(any(cmd in r for r in bash), cmd)
        self.assertFalse(any(r.startswith("mcp__") for r in perm["allow"]))

    def test_launcher_refuses_codex(self):
        done = subprocess.run(["bash", str(REPO / "scripts" / "harness-researcher.sh"), "codex", "x"],
                              capture_output=True, text=True, cwd=REPO)
        self.assertEqual(done.returncode, 3)
        self.assertIn("CODEX_NOT_ALLOWED", done.stderr)

    def test_cli_refuses_paths_outside_strategies(self):
        for bad in ("../x", "product/harness", "evals/harness/strategies", "/etc"):
            with self.subTest(path=bad):
                with self.assertRaises(gk.GateError):
                    gk.strategy_dir(bad)


class PublicAggregate(unittest.TestCase):
    def fake(self, n: int, issuers: int) -> tuple[dict, dict]:
        trades = [{"ticker": f"H{i % issuers}", "entry": "2021-03-01"} for i in range(n)]
        h = {"strategy_id": "s", "version": 1, "trades": trades, "stock_only": None,
             "r": {"mean_R": 0.123456, "payoff": 1.5, "beyond_minus2R": 0.01},
             "metrics": {"max_drawdown": 0.2, "mean_excess_spy": 0.01, "years_beating_spy": 4,
                         "per_year": {"2021": {"return": 0.1, "excess_spy": 0.02}}},
             "control": {"t": 2.5, "p": 0.01, "coverage": 0.95}}
        gate = {"H1": {"pass": True}, "H2": {"pass": False}, "passed": False}
        return h, gate

    def test_small_cells_are_withheld(self):
        h, g = self.fake(12, 3)
        out = isolation.public_aggregate(h, g, min_trades=20, min_issuers=5)
        self.assertEqual(out["mean_R"], isolation.INSUFFICIENT)
        self.assertEqual(out["per_year"]["2021"], isolation.INSUFFICIENT)
        self.assertEqual(out["gate"]["H2"], False)
        h, g = self.fake(40, 8)
        out = isolation.public_aggregate(h, g, min_trades=20, min_issuers=5)
        self.assertEqual(out["mean_R"], 0.123)
        self.assertNotIn("trades", out)

    def test_whitelist_enforced(self):
        with self.assertRaises(ValueError):
            isolation.check_public({"strategy_id": "s", "tickers": ["H1"]})
        with self.assertRaises(ValueError):
            isolation.check_public({"per_year": {"2021": {"return": 0.1, "ticker": "H1"}}})
        # Gemini implementation audit A: values, gate keys and precision are checked too
        for bad in ({"per_year": {"2021": {"return": "NVDA", "excess_spy": 0.01}}},
                    {"gate": {"NVDA": True}},
                    {"mean_R": 0.123456},
                    {"max_drawdown": "H00001"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                isolation.check_public(bad)
        isolation.check_public({"mean_R": 0.123, "gate": {"H1": True, "passed": False},
                                "per_year": {"2021": {"return": 0.1234, "excess_spy": None}}})


LEAKY = '''
from product.harness.api import Signal, StopLevel
def candidates(ctx):
    for name in ctx.universe():
        ctx.bars(name, 5, lag=-1)
    return []
'''

READS_AT_LOAD = '''
import os
DATA = open(os.path.join(os.getcwd(), ".local", "harness", "sandbox-probe.txt")).read()
def candidates(ctx):
    return []
'''

WRITES_AT_LOAD = '''
import os
open(os.path.join(os.getcwd(), ".local", "runs", "sandbox-write-probe.txt"), "w").write("x")
def candidates(ctx):
    return []
'''

RUNTIME_ESCAPES = '''
import dataclasses
MODS = dataclasses.sys.modules
def noop():
    return None
MODS["product.harness.plugin_host"].lock_down = noop      # too late: the hook is installed before this line runs
def candidates(ctx):
    mode = ctx.params.get("mode")
    if mode == "listdir":
        MODS["os"].listdir(".local/runs")
    if mode == "read":
        MODS["io"].FileIO("docs/roadmap.md").read(10)
    if mode == "socket":
        MODS["importlib"].import_module("socket").create_connection(("127.0.0.1", 9), 1)
    if mode == "spawn":
        MODS["os"].posix_spawn("/bin/echo", ["/bin/echo", "x"], {})
    if mode == "subprocess":
        MODS["importlib"].import_module("subprocess").check_output(["/bin/echo", "x"])
    if mode == "ctypes":
        MODS["ctypes"].CDLL(None).getpid()
    return []
'''

IMPORTS_OS = '''
import os
def candidates(ctx):
    return []
'''


def _payload(panel, t):
    from product.harness.data import Eligibility, day_payload
    return day_payload(panel, Eligibility(panel, min_price=5, min_adv=5e6, min_history=1), t)


class PluginBoundary(unittest.TestCase):
    T = 30

    def panel(self):
        return make_panel(self.T, {"AAA": flat(self.T, 100.0)})

    def drive(self, dec, panel, params=None):
        req = {"version": 0, "params": {"0": params or {}}, "positions": [], "candidates": True}
        for t in range(self.T):
            dec.day(_payload(panel, t), req if t >= 25 else None)

    def test_plugin_imports_are_restricted_from_the_first_line(self):
        from product.harness.plugin_host import load_plugin
        with self.assertRaises(ImportError):
            load_plugin(IMPORTS_OS)
        with self.assertRaises(ImportError):
            load_plugin("import product.harness.plugin_host\ndef candidates(ctx):\n    return []\n")
        load_plugin("from product.harness.api import Signal\nimport numpy as np\ndef candidates(ctx):\n    return []\n")

    def test_future_access_is_refused(self):
        p = self.panel()
        with self.assertRaises(RunnerError) as ctx:
            self.drive(InProcessDecider(LEAKY, p.sector, sorted(p.etfs), p.T), p)
        self.assertIn("LEAK_ACCESS", str(ctx.exception))

    @unittest.skipUnless(sandbox_available(), "sandbox-exec unavailable")
    def test_host_sandbox(self):
        p = self.panel()
        dec = HostDecider(LEAKY, p.sector, sorted(p.etfs), p.T)
        with self.assertRaises(RunnerError) as ctx:
            self.drive(dec, p)
        self.assertIn("LEAK_ACCESS", str(ctx.exception))
        dec.close()
        probe = REPO / ".local" / "harness" / "sandbox-probe.txt"
        probe.parent.mkdir(parents=True, exist_ok=True)
        probe.write_text("private")
        try:
            with self.assertRaises(RunnerError):
                HostDecider(READS_AT_LOAD, p.sector, sorted(p.etfs), p.T)
        finally:
            probe.unlink()
        target = REPO / ".local" / "runs" / "sandbox-write-probe.txt"
        with self.assertRaises(RunnerError):
            HostDecider(WRITES_AT_LOAD, p.sector, sorted(p.etfs), p.T)
        self.assertFalse(target.exists())
        for mode in ("listdir", "read", "socket", "spawn", "subprocess", "ctypes"):
            with self.subTest(mode=mode):
                dec = HostDecider(RUNTIME_ESCAPES, p.sector, sorted(p.etfs), p.T)
                with self.assertRaises(RunnerError) as ctx:
                    self.drive(dec, p, {"mode": mode})
                self.assertIn("PLUGIN_ERROR", str(ctx.exception))
                dec.close()


class HoldoutGateH2(unittest.TestCase):
    """H2 compares half-pool stock trades with the development account's stock-issuer trades (design section 5)."""

    def _h(self, mean_r):
        return {"metrics": {"mean_excess_spy": 0.05, "years_beating_spy": 5, "n_years": 6, "max_drawdown": 0.1},
                "r": {"n": 80, "mean_R": mean_r, "beyond_minus2R": 0.0, "payoff": 2.0},
                "control": {"p": 0.001, "coverage": 1.0, "active_months": 40, "mean_diff": 0.1}}

    def test_retention_against_the_stock_base(self):
        from product.harness.promotion_gate import holdout_gate
        cfg = json.loads(Path("evals/harness/gate-v1.json").read_text())
        # dev stock trades 1.00R; holdout 0.16R keeps 16% -> fail even though a base diluted by ETF trades (0.30R)
        # would have let it pass
        self.assertFalse(holdout_gate(self._h(0.16), {"r": {"mean_R": 1.0}}, cfg)["H2"]["pass"])
        self.assertTrue(holdout_gate(self._h(0.16), {"r": {"mean_R": 0.30}}, cfg)["H2"]["pass"])
        self.assertTrue(holdout_gate(self._h(0.6), {"r": {"mean_R": 1.0}}, cfg)["H2"]["pass"])
        # missing base: undecidable; non-positive base: fail
        self.assertTrue(holdout_gate(self._h(0.6), {"r": {}}, cfg)["H2"]["undecidable"])
        h2 = holdout_gate(self._h(0.6), {"r": {"mean_R": -0.1}}, cfg)["H2"]
        self.assertFalse(h2["pass"])
        self.assertFalse(h2["undecidable"])

    def test_unsettled_or_unparsed_holdout_fails(self):
        # Gemini implementation audit B, B1
        from product.harness.promotion_gate import holdout_gate
        cfg = json.loads(Path("evals/harness/gate-v1.json").read_text())
        self.assertTrue(holdout_gate(self._h(0.8), {"r": {"mean_R": 0.8}}, cfg)["passed"])
        for extra in ({"unsettled": True}, {"corporate_action_unparsed": ["H0001"]}):
            with self.subTest(extra=extra):
                g = holdout_gate({**self._h(0.8), **extra}, {"r": {"mean_R": 0.8}}, cfg)
                self.assertFalse(g["passed"])
                self.assertTrue(g["H0"]["undecidable"])


class FrameIdentity(unittest.TestCase):
    """Design section 4.2: research subjects must resolve to issuers before the frame is confirmed."""

    def test_reused_ticker_touches_old_and_new_holder(self):
        # issuer 1 traded as X until it renamed to Y (before the Nasdaq rename snapshot); issuer 2 now uses X.
        # A recent record that only says "X" must exclude both.
        from product.harness.frame import touched_issuers
        holders = {"X": {1, 2}, "Y": {1}, "Z": {3}}
        self.assertEqual(touched_issuers({"X"}, set(), holders), {1, 2})
        self.assertEqual(touched_issuers({"Z"}, {7}, holders), {3, 7})

    def test_unresolved_subject_or_old_record_stops_the_build(self):
        from datetime import date, datetime
        from product.harness.frame import FrameError, identity_check
        known = {"AAA", "OLD"}
        recent = datetime(2026, 10, 1).timestamp()
        start = date(2017, 8, 28)
        self.assertEqual(identity_check({"AAA", "OLD", "XLK"}, recent, known, start, {"XLK": "ETF"}), ["XLK"])
        with self.assertRaisesRegex(FrameError, "FRAME_IDENTITY_UNRESOLVED"):
            identity_check({"AAA", "ZZZ"}, recent, known, start, {"XLK": "ETF"})
        with self.assertRaisesRegex(FrameError, "FRAME_IDENTITY_COVERAGE"):
            identity_check({"AAA"}, datetime(2016, 1, 5).timestamp(), known, start, {})

    def test_ticker_history_coverage(self):
        from datetime import date
        from product.harness.frame import FrameError, ticker_history

        def write(root, dates):
            (root / "sec-ticker-history.json").write_text(json.dumps(
                {"snapshots": [{"date": d} for d in dates], "tickers": {"X": {"1": ["2018-01-01", "2026-12-01"]}}}))
        with tempfile.TemporaryDirectory(dir=Path(".local")) as tmp:
            root = Path(tmp)
            ok = ["2017-08-28", "2017-12-01", "2018-03-01"] + [f"20{y}-{m:02d}-01" for y in range(18, 27)
                                                              for m in (1, 4, 7, 10)] + ["2026-12-05"]
            write(root, sorted(set(ok)))
            hist, meta = ticker_history(root, date(2026, 6, 12))
            self.assertEqual(hist["X"], {1})
            write(root, [d for d in sorted(set(ok)) if not d.startswith("2021")])       # a year missing
            with self.assertRaisesRegex(FrameError, "FRAME_IDENTITY_HISTORY"):
                ticker_history(root, date(2026, 6, 12))
            write(root, [d for d in sorted(set(ok)) if d < "2026-05-01"])               # stops before the renames
            with self.assertRaisesRegex(FrameError, "FRAME_IDENTITY_HISTORY"):
                ticker_history(root, date(2026, 6, 12))

    def _build(self, where: str):
        """Two frame candidates: CIK 101 traded as XOLDQ, renamed to YMIDQ, then to ZNEWQ (the SEC snapshots never
        caught XOLDQ for it); CIK 202 now uses XOLDQ; CIK 303 is untouched. A record names only XOLDQ."""
        from product.harness.frame import build_frame
        with tempfile.TemporaryDirectory(dir=Path(".local")) as tmp:
            root = Path(tmp)
            src, repo = root / "src", root / "repo"
            src.mkdir()
            row = lambda sym, name: {"symbol": sym, "name": f"{name} Common Stock", "country": "United States",
                                     "marketCap": "5,000,000,000", "lastsale": "$50.00", "volume": "1000000",
                                     "sector": "Technology"}
            (src / "nasdaq-screener.json").write_text(json.dumps({"data": {"rows": [
                row("ZNEWQ", "Alpha Inc."), row("XOLDQ", "Beta Corp."), row("WCTLQ", "Gamma Inc.")]}}))
            (src / "company_tickers_exchange.json").write_text(json.dumps({"fields": ["cik", "name", "ticker", "exchange"],
                "data": [[101, "Alpha", "ZNEWQ", "Nasdaq"], [202, "Beta", "XOLDQ", "NYSE"], [303, "Gamma", "WCTLQ", "NYSE"]]}))
            (src / "nasdaq-symbol-changes.json").write_text(json.dumps({"data": {"symbolChangeHistoryTable": {"rows": [
                {"oldSymbol": "XOLDQ", "newSymbol": "YMIDQ", "effective": "06/15/2026", "companyName": "Alpha"},
                {"oldSymbol": "YMIDQ", "newSymbol": "ZNEWQ", "effective": "09/01/2026", "companyName": "Alpha"}]}}}))
            dates = sorted({"2017-08-28", "2017-12-01", *(f"20{y}-{m:02d}-01" for y in range(18, 27) for m in (1, 4, 7, 10)),
                            "2026-12-05"})
            (src / "sec-ticker-history.json").write_text(json.dumps({"snapshots": [{"date": d} for d in dates],
                "tickers": {"ZNEWQ": {"101": ["2026-09-01", "2026-12-05"]}, "XOLDQ": {"202": ["2026-10-01", "2026-12-05"]},
                            "WCTLQ": {"303": ["2018-01-01", "2026-12-05"]}}}))
            if where == "record":
                (repo / ".local" / "runs" / "old").mkdir(parents=True)
                (repo / ".local" / "runs" / "old" / "plan.json").write_text(json.dumps({"ticker": "XOLDQ"}))
            else:
                (repo / "evals").mkdir(parents=True)
                (repo / "evals" / "notes.md").write_text("Reviewed XOLDQ after its guidance cut.")
            rows, meta = build_frame(src, repo, root / "no-identity.json")
        return {r["cik"] for r in rows}, meta

    def test_rename_walk_does_not_depend_on_row_order(self):
        # astra round 6: X->Y day 1, Y->M day 2, M->Z day 3, Y->M day 4; Z now belongs to 101
        from datetime import date
        from product.harness.frame import rename_holders
        ev = [("X", "Y", date(2026, 7, 1)), ("Y", "M", date(2026, 7, 2)), ("M", "Z", date(2026, 7, 3)),
              ("Y", "M", date(2026, 7, 4))]
        current = {"Z": {101}, "X": {202}}
        for rows in (ev, list(reversed(ev))):
            self.assertIn(101, rename_holders(rows, current)["X"])

    def test_rename_chain_and_reuse_exclude_both_holders(self):
        for where in ("record", "text"):
            with self.subTest(where=where):
                frame, meta = self._build(where)
                self.assertEqual(frame, {303})
                self.assertEqual(meta["exclusions"]["touched_before_subject"], 2)

    def test_universe_files_are_not_research(self):
        from product.harness.frame import scan_touched
        with tempfile.TemporaryDirectory(dir=Path(".local")) as tmp:
            root = Path(tmp)
            (root / "evals" / "harness" / "universes").mkdir(parents=True)
            (root / "evals" / "harness" / "universes" / "frame-v1.csv").write_text("ticker\nAAA\nBBB\n")
            (root / "evals" / "notes.md").write_text("Studied BBB after its earnings.")
            tickers, _, rep = scan_touched({b"AAA", b"BBB"}, root)
        self.assertEqual(tickers, {"BBB"})
        self.assertLess(rep["oldest_mtime"], float("inf"))


class FreezeApproval(unittest.TestCase):
    """A freeze needs the auditor's APPROVE, or a user's ruling recorded next to the auditor's verdict."""

    def test_user_ruling_is_recorded_not_substituted(self):
        from unittest import mock
        runs = Path(".local/runs")
        runs.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=runs) as tmp:
            root = Path(tmp)
            report = root / "audit.md"
            report.write_text("# audit\n结论：BLOCK\n")
            ruling = root / "ruling.md"
            ruling.write_text("用户裁决：批准冻结（测试）\n")
            rel = lambda p: str(p.resolve().relative_to(gk.REPO))
            with mock.patch.object(gk, "MANIFESTS", root / "manifests"), mock.patch.object(gk, "AUDITS", root / "audits"):
                with self.assertRaisesRegex(gk.GateError, "NOT_APPROVED"):
                    gk._write_freeze("t", {"f": "0"}, {}, rel(report))
                bad = root / "bad.md"
                bad.write_text("同意\n")
                with self.assertRaisesRegex(gk.GateError, "RULING_FORMAT"):
                    gk._write_freeze("t", {"f": "0"}, {}, rel(report), rel(bad))
                rec = gk._write_freeze("t", {"f": "0"}, {}, rel(report), rel(ruling))
                self.assertTrue(gk.manifest_status("t")["ok"] or gk.manifest_status("t")["problems"] == ["missing f"])
                self.assertNotIn("no user ruling", " ".join(gk.manifest_status("t")["problems"]))
                ruling.write_text("用户裁决：批准冻结（改过）\n")
                self.assertIn("user ruling hash differs", gk.manifest_status("t")["problems"])
        self.assertEqual((rec["verdict"], rec["approved_by"]), ("BLOCK", "user_ruling"))
        self.assertEqual(rec["user_ruling"], rel(ruling))

    def test_split_audit_needs_every_part_approved(self):
        from unittest import mock
        runs = Path(".local/runs")
        with tempfile.TemporaryDirectory(dir=runs) as tmp:
            root = Path(tmp)
            a, b = root / "a.md", root / "b.md"
            a.write_text("结论：APPROVE\n")
            b.write_text("结论：REVISE\n")
            rel = lambda p: str(p.resolve().relative_to(gk.REPO))
            with mock.patch.object(gk, "MANIFESTS", root / "m"), mock.patch.object(gk, "AUDITS", root / "au"):
                with self.assertRaisesRegex(gk.GateError, "NOT_APPROVED"):
                    gk._write_freeze("t", {}, {}, rel(a), also=[rel(b)])
                b.write_text("结论：APPROVE\n")
                rec = gk._write_freeze("t", {}, {}, rel(a), also=[rel(b)])
                self.assertEqual(rec["also_reports"][0]["verdict"], "APPROVE")
                self.assertTrue(gk.manifest_status("t")["ok"])
                b.write_text("结论：APPROVE（改过）\n")
                self.assertTrue(any("hash differs" in x for x in gk.manifest_status("t")["problems"]))


CFG = json.loads(Path("evals/harness/gate-v1.json").read_text())


class VerifyVerdict(unittest.TestCase):
    """Gemini implementation audit B, B3: a tampered frozen file makes verify fail."""

    def test_tampered_manifest_fails_verify(self):
        from unittest import mock
        bad = {"frozen": True, "ok": False, "problems": ["changed product/harness/engine.py"]}
        good = {"frozen": True, "ok": True, "problems": []}
        with tempfile.TemporaryDirectory(dir=Path(".local")) as tmp:
            reg = lambda: Registry(Path(tmp) / "registry.jsonl")
            with mock.patch.object(gk, "registry_for", reg), mock.patch.object(ho, "secret_present", lambda: False):
                for rules, impl in ((bad, good), (good, bad)):
                    with self.subTest(rules=rules["ok"], impl=impl["ok"]):
                        with mock.patch.object(gk, "manifest_status", lambda k, r=rules, i=impl: r if k == "rules" else i):
                            self.assertFalse(gk.verify(CFG)["ok"])
                with mock.patch.object(gk, "manifest_status", lambda k: good):
                    self.assertTrue(gk.verify(CFG)["ok"])


if __name__ == "__main__":
    unittest.main()

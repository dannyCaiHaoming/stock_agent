"""Harness V3 isolation (design harness-v3.md 8 "正式清单的结果级隔离", 9 invariants 1-2).

1. Result level: the v2 daily list gives the same official actions, content_sha256, appendix digest, demotions and
   registry whether V3 ledgers (route A, and V3-1's issuance, attempts, submissions, requests, call logs, a budget
   pause, a failed init) are absent, present, corrupted, profitable or stopped; and it never opens a V3 path.
2. Code level: no v1/v2 module imports arena_v3; arena_v3 and scripts/harness-v3.py never call a v2 write entry
   point (register, dev_eval, seal, gate, demote, transfer, freeze, review, baseline, book creation, daily runs).
Synthetic daily-v2 environment from tests/test_daily_v2.py; no network, no private directory."""

from __future__ import annotations

import ast
import builtins
import io
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from product.arena_v3 import status as st
from product.arena_v3.store import Store
from product.daily_v2 import run as run2
from tests import test_daily_v2 as dv

REPO = Path(__file__).resolve().parents[1]
V3_CODE = sorted((REPO / "product" / "arena_v3").rglob("*.py")) + [REPO / "scripts" / "harness-v3.py",
                                                                    REPO / "product" / "mcp" / "mission_server.py"]
WRITE_ENTRY_POINTS = {"register", "dev_eval", "seal", "gate", "demote", "transfer_holdout", "freeze_rules",
                      "freeze_impl", "record_review", "baseline", "write_book", "build_research_record", "run_day",
                      "commit_v2", "write_run"}
FROZEN_PACKAGES = ["product/harness", "product/harness_v2", "product/arena", "product/arena_v2", "product/daily",
                   "product/daily_v2"]


def v3_state(root: Path, kind: str) -> None:
    v3 = root / "v3"
    if kind == "absent":
        return
    ledger = st.ChainLedger(v3 / "warmup" / "x" / "days-A.jsonl")
    book = st.StatusBook(v3 / "warmup" / "x" / "status.jsonl")
    Store(v3 / "store").put_json({"k": kind})
    eq = {"present": 1e6, "profitable": 2.5e6, "stopped": 9e5, "corrupted": 1e6}[kind]
    ledger.append({"route": "A", "decision_day": dv.CAL[dv.START], "record": {"equity": eq}})
    book.set_terminal("x", "A", "r", dv.CAL[dv.START], "OK", at="2021-01-01T00:00:00Z")
    if kind == "stopped":
        book.event("x", "A", "r", dv.CAL[dv.START + 1], "REPLAY_MISMATCH", at="2021-01-02T00:00:00Z")
    # V3-1 mission files (design harness-v3-mission.md §14): issuance receipts, attempts, submissions, a server's
    # request and call log, a budget pause and a failed init
    live = v3 / "live" / "y"
    st.ChainLedger(live / "issuance.jsonl").append({"kind": "receipt", "decision_day": dv.CAL[dv.START]})
    mission = live / "routes" / "mission"
    st.ChainLedger(mission / "attempts.jsonl").append({"kind": "preregistered", "route": "B"})
    st.ChainLedger(mission / "attempts.jsonl").append({"kind": "budget_paused", "route": "C"})
    st.ChainLedger(mission / "submissions.jsonl").append({"kind": "submission", "route": "B"})
    run = live / "routes" / "runs" / dv.CAL[dv.START] / "B-1"
    (run / "requests").mkdir(parents=True, exist_ok=True)
    (run / "requests" / "1.json").write_text(json.dumps({"decision": {"scores": [], "kind": kind}}))
    st.ChainLedger(run / "calls.jsonl").append({"tool": "get_mission_input", "ok": kind != "stopped"})
    (run / "host-log.jsonl").write_text(json.dumps({"event": "init_mismatch" if kind == "stopped" else "ok"}) + "\n")
    if kind == "corrupted":
        with open(v3 / "warmup" / "x" / "days-A.jsonl", "ab") as fh:
            fh.write(b"{not json")
        (v3 / "anchors").mkdir(parents=True, exist_ok=True)
        (v3 / "anchors" / "x.json").write_text("garbage")
        with open(live / "issuance.jsonl", "ab") as fh:
            fh.write(b"{torn")
        (v3 / "anchors" / "y-issuance.json").write_text("garbage")


class ResultLevel(dv.Base):
    def run_states(self, days: int = 2, mdd: float | None = None):
        out = {}
        for kind in ("absent", "present", "corrupted", "profitable", "stopped"):
            self.tearDown()
            self.setUp()
            if mdd is not None:
                self.entries = dv.registry(mdd=mdd)
            v3_state(self.root, kind)
            touched: list[str] = []
            real_open, real_scandir, real_listdir = builtins.open, os.scandir, os.listdir

            def rec(p):
                s_ = str(p)
                if "/v3/" in s_ or "arena_v3" in s_ or s_.endswith("/v3"):
                    touched.append(s_)

            def o(file, *a, **k):
                rec(file)
                return real_open(file, *a, **k)

            def sd(path=".", *a, **k):
                rec(path)
                return real_scandir(path, *a, **k)

            def ld(path=".", *a, **k):
                rec(path)
                return real_listdir(path, *a, **k)
            # io.open too: Path.read_text / read_bytes go through it, not through builtins.open (astra impl r1 A9)
            with mock.patch.object(builtins, "open", o), mock.patch.object(io, "open", o), \
                    mock.patch.object(os, "scandir", sd), mock.patch.object(os, "listdir", ld):
                docs = [self.day(dv.START + 1 + k) for k in range(days)]
            out[kind] = {"content": [d["content_sha256"] for d, _ in docs],
                         "actions": json.dumps([d["sleeves"] for d, _ in docs], sort_keys=True),
                         "excluded": json.dumps([d["excluded"] for d, _ in docs], sort_keys=True),
                         "appendix": [a.get("appendix_sha256") for _, a in docs],
                         "demoted": list(self.demoted), "entries": json.dumps(self.entries, sort_keys=True),
                         "touched": touched}
        return out

    def check(self, out):
        ref = out["absent"]
        self.assertTrue(ref["content"][0])
        for kind, got in out.items():
            self.assertEqual(got["touched"], [], kind)
            for k in ("content", "actions", "excluded", "appendix", "demoted", "entries"):
                self.assertEqual(got[k], ref[k], f"{kind}: {k}")
        return ref

    def test_five_v3_states_leave_the_daily_list_unchanged(self):
        self.check(self.run_states())

    def test_five_v3_states_leave_a_demotion_unchanged(self):
        ref = self.check(self.run_states(days=4, mdd=0.00001))      # any loss demotes (fixture of test_daily_v2)
        self.assertEqual(len(json.loads(json.dumps(ref["demoted"]))), 1)


def imports_of(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
            mods |= {f"{node.module}.{a.name}" for a in node.names}
    return mods


WRITE_TARGETS = {f"product.harness_v2.gatekeeper.{n}" for n in WRITE_ENTRY_POINTS} | \
    {f"product.harness.gatekeeper.{n}" for n in WRITE_ENTRY_POINTS} | \
    {"product.arena_v2.book.write_book", "product.arena_v2.book.build_research_record", "product.daily_v2.run.run_day",
     "product.arena_v2.daily.run", "product.arena.daily.run"}
REGISTRY_READS = {"entries", "lines", "find"}


def write_calls(src: str) -> set[str]:
    """Calls that resolve, through import aliases and module aliases, to a v2 write entry point; and any registry
    method other than a read (astra impl r1 A9: alias-aware, not by the last name only)."""
    tree = ast.parse(src)
    alias: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                alias[a.asname or a.name.split(".")[0]] = a.name if a.asname else a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and node.module:
            for a in node.names:
                alias[a.asname or a.name] = f"{node.module}.{a.name}"
    regs: set[str] = set()
    for node in ast.walk(tree):                    # x = Registry(...): x is a registry instance
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            f = node.value.func
            name = alias.get(getattr(f, "id", ""), getattr(f, "id", "")) if isinstance(f, ast.Name) else ""
            if name.endswith("registry.Registry"):
                regs |= {t.id for t in node.targets if isinstance(t, ast.Name)}

    def dotted(e: ast.AST) -> str:
        if isinstance(e, ast.Name):
            return alias.get(e.id, e.id)
        if isinstance(e, ast.Attribute):
            return f"{dotted(e.value)}.{e.attr}"
        if isinstance(e, ast.Call):
            return dotted(e.func) + "()"
        return "?"
    bad = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = dotted(node.func)
        if name in WRITE_TARGETS or any(name.endswith("." + w.rsplit(".", 1)[1]) and name.startswith(w.rsplit(".", 1)[0])
                                        for w in WRITE_TARGETS):
            bad.add(name)
        f = node.func
        if isinstance(f, ast.Attribute) and f.attr not in REGISTRY_READS:
            v = f.value
            if (isinstance(v, ast.Name) and v.id in regs) or (isinstance(v, ast.Call) and
                                                              dotted(v.func).endswith("registry.Registry")):
                bad.add(f"Registry.{f.attr}")
    return bad


def called_names(path: Path) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Call):
            f = node.func
            names.add(f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", ""))
    return names


class CodeLevel(unittest.TestCase):
    def test_frozen_layers_never_import_v3(self):
        for pkg in FROZEN_PACKAGES:
            for p in (REPO / pkg).glob("*.py"):
                self.assertFalse([m for m in imports_of(p) if "arena_v3" in m], p)
        for p in (REPO / "scripts").glob("*.py"):
            if p.name != "harness-v3.py":
                self.assertNotIn("arena_v3", p.read_text(), p)

    def test_v3_never_calls_a_v2_write_entry_point(self):
        for p in V3_CODE:
            bad = called_names(p) & WRITE_ENTRY_POINTS
            self.assertEqual(bad, set(), p)
            self.assertEqual(write_calls(p.read_text()), set(), p)
            mods = imports_of(p)
            self.assertFalse([m for m in mods if m.startswith(("product.daily_v2.run", "product.arena_v2.book"))], p)
            # from the v2 cycle module only its pure readiness helper may be used
            self.assertLessEqual({m for m in mods if m.startswith("product.arena_v2.daily")},
                                 {"product.arena_v2.daily", "product.arena_v2.daily.fetch_problems"}, p)

    def test_mission_process_refuses_connections(self):
        """The server's process-level line of defense (design harness-v3-mission.md 1.2); importing alone changes
        nothing, so other code in a test process keeps its network."""
        import subprocess
        import sys
        code = ("import socket, product.mcp.mission_server as m\n"
                "s = socket.socket(); s.settimeout(1)\n"
                "try:\n    s.connect(('127.0.0.1', 9))\nexcept OSError as e:\n    print('before', type(e).__name__)\n"
                "m.disable_network()\n"
                "try:\n    socket.create_connection(('127.0.0.1', 9), timeout=1)\nexcept OSError as e:\n    print('after', e)\n")
        out = subprocess.run([sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True, timeout=60)
        self.assertIn("after NETWORK_DISABLED_IN_MISSION", out.stdout, out.stderr)
        self.assertNotIn("before NETWORK_DISABLED", out.stdout)

    def test_the_static_check_catches_aliases(self):
        samples = {
            "from product.harness_v2.gatekeeper import demote as change_status\nchange_status('T1', 'x', {})\n":
                "product.harness_v2.gatekeeper.demote",
            "import product.harness_v2.gatekeeper as g\ng.seal('b', {})\n": "product.harness_v2.gatekeeper.seal",
            "from product.harness_v2 import gatekeeper as gk\ngk.register('d', 'r', None, None, {})\n":
                "product.harness_v2.gatekeeper.register",
            "from product.harness.registry import Registry\nr = Registry('p')\nr.append('k', 'v', {})\n": "Registry.append",
            "from product.harness.registry import Registry\nRegistry('p').append('k', 'v', {})\n": "Registry.append",
        }
        for src, want in samples.items():
            self.assertIn(want, write_calls(src), src)
        self.assertEqual(write_calls("from product.harness.registry import Registry\nRegistry('p').entries()\n"), set())

    def test_no_persistent_cache_of_an_unaccepted_fetch(self):
        """quick check K4: the warm-up never keeps its own copy of a fetched panel for a later attempt."""
        src = (REPO / "scripts" / "harness-v3.py").read_text()
        fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == "cmd_warmup")
        body = ast.get_source_segment(src, fn)
        for marker in ("fresh-{", "to_bytes", "write_bytes", ".npz"):
            self.assertNotIn(marker, body)

    def test_v3_paths_stay_under_local(self):
        """Until V3-3 (registration, user consent) nothing V3 writes lives under evals/: the only evals path the
        code names is the forward v2 node ledger it reads."""
        for p in V3_CODE:
            tree = ast.parse(p.read_text())
            doc = ast.get_docstring(tree, clean=False)
            consts = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
                      and "evals" in n.value and n.value != doc}
            self.assertLessEqual(consts, {"evals/forward/node-watch/nodes-v2.jsonl"}, p)


if __name__ == "__main__":
    unittest.main()

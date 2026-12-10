"""v2 Daily Action List (design harness-v2-daily.md section 3): synthetic v2 registry, synthetic XNYS panel, the real
Engine2, a fake demote process and a simulated clock; no network, no private directory."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from product.arena import clock
from product.daily import binding as v1bd
from product.daily_v2 import actions, appendix, binding as bd, official, run as run2
from product.harness_v2.runner import InProcessDecider2
from tests.harness_fixtures import synthetic_panel
from tests.harness_v2_helpers import CFG2

REPO = Path(__file__).resolve().parents[1]
FULL = synthetic_panel(n_stocks=6, seed=5, start="2021-01-04", end="2021-04-30")
CAL = FULL.calendar
START = 40
IMPL, FP, COMMIT = "i" * 64, "f" * 64, "c" * 64

PLUGIN = '''
from product.harness_v2.api import Signal, StopLevel
def candidates(ctx):
    out = []
    for item in ctx.params.get("script", []):
        if item["day"] == ctx.day:
            out.append(Signal(item["ticker"], item["side"], StopLevel(item["stop"]), 0.0))
    return out
'''


def c(tk, i):
    return float(FULL.data[tk]["c"][i])


SCRIPT = [{"day": CAL[START + 1], "ticker": "SAA", "side": "long", "stop": c("SAA", START + 1) * 0.7}]
GRID_SPEC = {"strategy_id": "daily_v2_test", "version": 1, "sleeve": "A", "base_trial": None,
             "mechanism_hypothesis": {"mechanism_class": "earnings_repricing"},
             "universe_scope": {"min_price": 5, "min_adv_usd": 5e6, "min_history": 1, "etf_trades": False},
             "position_and_hedge_policy": {"direction": "long", "risk_per_trade": 0.01, "long_slots": 2,
                                           "short_slots": 0, "max_per_sector_long": 2, "max_per_sector_short": 1,
                                           "max_position_weight": 0.25, "long_cap": 1.0, "short_cap": 0.0,
                                           "gross_cap": 1.0, "net_range": [0.0, 1.0], "hedge": None},
             "exit_and_stop_geometry": {"stop_mode": "close", "hard_stop_R": 2, "max_hold_sessions": 10, "manage": False},
             "entry_mechanism": {"max_gap_pct": None},
             "param_budget": {"fixed_params": {"script": {"value": SCRIPT}}, "free_params": {}}}
SSHA, PSHA = "s" * 64, "p" * 64
TABLE = {"2024": 0, "2025": 0}


def factory(source, sector, etfs, capacity, **_):
    return InProcessDecider2(source, sector, etfs, capacity)


def ts_after(i):
    _, early = clock.sessions(CAL[i], CAL[i])
    return (clock.close_utc(CAL[i], early) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")


def registry(*, promoted=True, demoted=False, tier="dev_qualified", invalidated=False, result_inputs=None,
             ev_impl=IMPL, hyp_sleeve="A", passed=True, mdd=0.2):
    tsha = v1bd.table_sha(TABLE)
    cand = {"trial_id": "T0001", "slice": "A2", "strategy_dir": "evals/harness/strategies-v2/x", "spec_sha256": SSHA,
            "plugin_sha256": PSHA, "params_table": TABLE, "params_table_sha256": tsha, "dev_mean_R": 0.1,
            "dev_eval_seq": 2}
    inputs = bd.seal_inputs_sha([cand], IMPL, FP, COMMIT)
    e = [{"seq": 1, "kind": "hypothesis", "gate_version": bd.GATE_VERSION, "trial_id": "T0001", "sleeve": hyp_sleeve,
          "base_trial": None, "spec_sha256": SSHA, "plugin_sha256": PSHA, "strategy_dir": cand["strategy_dir"]},
         {"seq": 2, "kind": "dev_eval", "gate_version": bd.GATE_VERSION, "trial_id": "T0001", "tier": tier,
          "gate": {"passed": tier == "dev_qualified"}, "params_table": TABLE, "params_table_sha256": tsha,
          "impl_sha256": ev_impl, "run_id": "r"}]
    if promoted:
        e += [{"seq": 3, "kind": "batch_seal", "gate_version": bd.GATE_VERSION, "batch_no": 1, "candidates": [cand],
               "inputs_sha256": inputs},
              {"seq": 4, "kind": "holdout_result", "gate_version": bd.GATE_VERSION, "batch_no": 1,
               "inputs_sha256": result_inputs or inputs, "invalidated": invalidated,
               "results": [{"trial_id": "T0001", "slice": "A2", "passed": passed, "public": {"max_drawdown": mdd}}]},
              {"seq": 5, "kind": "promotion", "gate_version": bd.GATE_VERSION, "trial_id": "T0001", "batch_no": 1,
               "spec_sha256": SSHA, "plugin_sha256": PSHA, "params_table_sha256": tsha, "ts": ts_after(START - 1)}]
    if demoted:
        e.append({"seq": 6, "kind": "demotion", "gate_version": bd.GATE_VERSION, "trial_id": "T0001",
                  "reason": "test", "promotion_seq": 5})
    return e


def reseal(path, rows):
    """Write rows as the official ledger writes them (chained and sealed), whatever their content."""
    path.unlink(missing_ok=True)
    for r in rows:
        official.append_row(path, {k: v for k, v in r.items() if k not in ("prev_sha256", "row_sha256")})


class Base(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.sim = {"now": None}
        self.rows = {d: {"date": d, "vix": 20.0, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.001} for d in CAL}
        self.entries = registry()
        self.demoted: list[tuple[str, str]] = []
        self.cfg = copy.deepcopy(CFG2)
        self.spec = copy.deepcopy(GRID_SPEC)
        self.untrusted = None

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def snapshot(self):
        if self.untrusted:
            raise bd.Untrusted(self.untrusted)
        return {"lines": len(self.entries), "sha256": "r" * 64, "entries": list(self.entries)}

    def demote(self, tid, reason):
        self.demoted.append((tid, reason))
        seq = len(self.entries) + 1
        self.entries.append({"seq": seq, "kind": "demotion", "gate_version": bd.GATE_VERSION, "trial_id": tid,
                             "reason": reason, "promotion_seq": 5})
        return seq

    def env(self, **kw):
        stocks = {k: k for k in FULL.data if k not in FULL.etfs}
        args = dict(cfg=self.cfg, now=lambda: self.sim["now"], snapshot=self.snapshot,
                    frozen_inputs=lambda: {"combined_fingerprint": FP, "holdout_commit": COMMIT},
                    impl_sha=lambda: IMPL, load_strategy=lambda d: (self.spec, PLUGIN, SSHA, PSHA), pool=stocks,
                    panel_for=lambda t, d: FULL.truncated(CAL.index(d)),
                    regime_for=lambda t, d: {k: dict(v) for k, v in self.rows.items() if k <= d},
                    decider_factory=factory, demote=self.demote, arena_dir=self.root / "arena",
                    out_dir=self.root / "out", code=lambda: {"code": "x"}, tape_root=self.root / "tapes",
                    lock_dir=self.root / "locks", list_code=lambda: {"list": "x"})
        args.update(kw)
        return run2.Env(**args)

    def receipt(self, doc):
        return json.loads((self.root / "out" / doc["decision_day"] / "receipt.json").read_text())

    def evening(self, i):
        _, early = clock.sessions(CAL[i], CAL[i])
        self.sim["now"] = clock.close_utc(CAL[i], early) + timedelta(hours=3)

    def day(self, i, **kw):
        self.evening(i)
        return run2.run_day(self.env(**kw), CAL[i])

    def days_to(self, i, **kw):
        """Each evening in turn; returns the day the breaker fired (else the last day)."""
        out = None
        for k in range(START, i + 1):
            out = self.day(k, **kw)
            if any("DEMOTED" in x["reasons"] for x in out[0]["excluded"]):
                return out
        return out

    def research_book(self, name="research-T0002", trial="T0002", diff=True):
        d = self.root / "arena" / name
        d.mkdir(parents=True, exist_ok=True)
        (d / "book.json").write_text(json.dumps({"trial_id": trial, "sleeve": "B", "kind": "research"}))
        rec = {"day": CAL[START], "official": {"equity": 1e6, "pending": [{"signal_id": "q1", "ticker": "SAC", "side": 1}]},
               "shadow": {"equity": 1.01e6}}
        (d / "days.jsonl").write_text(json.dumps(rec) + "\n")
        acts = [{"position_id": "p1", "ticker": "SAB", "decision_day": CAL[START], "status": "DECIDED",
                 "action": "EXIT" if diff else "HOLD", "default": "HOLD", "triggers": ["NEGATIVE_FILING"],
                 "input_sha256": "h" * 64}]
        (d / "actions.jsonl").write_text("".join(json.dumps(a) + "\n" for a in acts))
        return d


def no_research_keys(obj) -> bool:
    if isinstance(obj, dict):
        return all(not any(w in str(k).lower() for w in ("research", "appendix", "shadow")) and no_research_keys(v)
                   for k, v in obj.items())
    if isinstance(obj, list):
        return all(no_research_keys(v) for v in obj)
    return not (isinstance(obj, str) and appendix.LABEL in obj)


class EndToEnd(Base):
    def test_promoted_two_days_list_reconcile_and_hash(self):
        doc1, app1 = self.day(START + 1)
        s = doc1["sleeves"][0]
        self.assertEqual((s["trial_id"], s["sleeve"]), ("T0001", "A"))
        self.assertEqual([(a["action"], a["ticker"]) for a in s["actions"]], [("BUY", "SAA")])
        self.assertEqual(doc1["content_sha256"], actions.content_sha(doc1))
        self.assertTrue((self.root / "arena" / "official-T0001" / "book.json").exists())
        doc2, _ = self.day(START + 2)
        self.assertEqual([a["action"] for a in doc2["sleeves"][0]["actions"]], ["HOLD"])
        self.assertFalse([w for w in doc2["warnings"] if "reconcile" in w], doc2["warnings"])
        self.assertTrue(no_research_keys(doc2))
        md = (self.root / "out" / CAL[START + 2] / "action-list.md").read_text()
        self.assertLess(md.index("content_sha256"), md.index(appendix.LABEL))

    def test_same_day_rerun_replays_and_is_identical(self):
        d1, _ = self.day(START + 2)
        d2, _ = run2.run_day(self.env(), CAL[START + 2])
        self.assertEqual(d1["sleeves"], d2["sleeves"])


class ThreeInputsAndIsolation(Base):
    def test_only_research_candidate(self):
        self.entries = registry(promoted=False, tier="arena_candidate")
        self.research_book(trial="T0001")
        doc, app = self.day(START)
        self.assertEqual((doc["sleeves"], doc["promotions"]), ([], 0))
        self.assertEqual(len(app["books"]), 1)
        self.assertEqual(app["books"][0]["status"], "research (arena_candidate)")
        self.assertEqual([x["shadow_track"] for x in app["books"][0]["differences"]], ["EXIT"])
        md = (self.root / "out" / CAL[START] / "research-appendix.md").read_text().strip().splitlines()
        self.assertTrue(all(l.startswith(f"# {appendix.LABEL}") or l.startswith(appendix.LABEL) or not l.strip()
                            or l.startswith("appendix_sha256") for l in md))
        self.assertTrue(no_research_keys(doc))
        line = (self.root / "out" / CAL[START] / "action-list.md").read_text().splitlines()[-1]
        self.assertNotIn("SAB", line)

    def test_only_dev_qualified(self):
        self.entries = registry(promoted=False)
        doc, _ = self.day(START)
        self.assertEqual(doc["sleeves"], [])

    def test_promoted_then_demoted(self):
        self.entries = registry(demoted=True)
        self.research_book()
        doc, app = self.day(START + 1)
        self.assertEqual(doc["sleeves"], [])
        self.assertIn("DEMOTED", " ".join(doc["excluded"][0]["reasons"]))
        self.assertEqual(len(app["books"][0]["differences"]), 1)

    def test_appendix_changes_never_move_the_official_hash(self):
        self.research_book(diff=False)
        d1, a1 = self.day(START + 1)
        self.research_book(diff=True)
        (self.root / "arena" / "official-T0001" / "shadow").mkdir(parents=True, exist_ok=True)
        d2, a2 = run2.run_day(self.env(), CAL[START + 1])
        self.assertNotEqual(a1["appendix_sha256"], a2["appendix_sha256"])
        self.assertEqual(d1["content_sha256"], d2["content_sha256"])

    def test_renamed_research_book_is_not_loaded(self):
        self.entries = registry(promoted=False, tier="arena_candidate")
        d = self.research_book(name="official-T0002", trial="T0002")
        (d / "book.json").write_text(json.dumps({"trial_id": "T0002", "kind": "promoted"}))
        doc, _ = self.day(START)
        self.assertEqual(doc["sleeves"], [])

    def test_appendix_failure_does_not_block_the_list(self):
        d = self.research_book()
        (d / "book.json").write_text("{not json")
        doc, app = self.day(START + 1)
        self.assertIn("APPENDIX_FAILED", app["error"])
        self.assertEqual(len(doc["sleeves"]), 1)
        self.assertTrue((self.root / "out" / CAL[START + 1] / "action-list.json").exists())

    def test_untrusted_registry_labels_the_appendix(self):
        self.untrusted = "REGISTRY_NOT_ANCHORED"
        self.research_book()
        doc, app = self.day(START)
        self.assertIsNone(doc["promotions"])
        self.assertIn("REGISTRY_UNTRUSTED", doc["warnings"][0])
        self.assertEqual(app["books"][0]["status"], "UNTRUSTED_REGISTRY")


class TrustChain(unittest.TestCase):
    def bind(self, entries, **kw):
        args = dict(impl_sha=IMPL, combined_fp=FP, commit_sha=COMMIT,
                    load_strategy=lambda d: (GRID_SPEC, PLUGIN, SSHA, PSHA))
        args.update(kw)
        return bd.bindings(entries, **args)

    def reasons(self, entries, **kw):
        b, ex = self.bind(entries, **kw)
        self.assertEqual(b, [])
        return " ".join(" ".join(x["reasons"]) for x in ex)

    def test_valid_binding(self):
        b, ex = self.bind(registry())
        self.assertEqual((len(b), ex), (1, []))
        self.assertEqual((b[0]["params_year"], b[0]["holdout_max_drawdown"]), ("2025", 0.2))

    def test_each_broken_link(self):
        self.assertIn("HOLDOUT_INVALIDATED", self.reasons(registry(invalidated=True)))
        self.assertIn("RESULT_INPUTS_SHA", self.reasons(registry(result_inputs="z" * 64)))
        self.assertIn("FROZEN_MISMATCH: dev evaluation", self.reasons(registry(ev_impl="j" * 64)))
        self.assertIn("NOT_PASSED", self.reasons(registry(passed=False)))
        self.assertIn("FROZEN_MISMATCH: seal inputs", self.reasons(registry(), commit_sha="d" * 64))
        self.assertIn("HYPOTHESIS_SLEEVE", self.reasons(registry(hyp_sleeve="B")))
        bad = registry()
        bad[4]["params_table_sha256"] = "0" * 64
        self.assertIn("PARAMS_TABLE_HASH", self.reasons(bad))
        self.assertIn("STRATEGY_FILES_CHANGED", self.reasons(registry(), load_strategy=lambda d: (GRID_SPEC, PLUGIN,
                                                                                                    "x" * 64, PSHA)))

    def test_untrusted_snapshots(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(dir=base))
        try:
            reg = root / "registry-v2.jsonl"
            with self.assertRaises(bd.Untrusted):
                bd.trusted_snapshot(reg, lambda: {"ok": True})                       # missing
            reg.write_bytes(b"")
            ok = {"ok": True, "registry": {"ok": True, "lines": 0, "anchored": True, "anchor_seq": 0,
                                           "sha256": hashlib.sha256(b"").hexdigest()}}
            self.assertEqual(bd.trusted_snapshot(reg, lambda: ok)["lines"], 0)
            legacy = {"ok": True, "registry": {"ok": True, "lines": 0, "anchored": True}}   # no byte binding
            for rep in ({**ok, "ok": False}, {"ok": True, "registry": {**ok["registry"], "anchored": False}}, legacy):
                with self.assertRaises(bd.Untrusted):
                    bd.trusted_snapshot(reg, lambda r=rep: r)

            def swap():                                                                # changed during verify
                reg.write_bytes(b"x\n")
                return ok
            with self.assertRaises(bd.Untrusted):
                bd.trusted_snapshot(reg, swap)
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_daily_modules_never_name_the_private_directory(self):
        banned = [".local/" + "harness/", "HOLD" + "OUT_DIR", "Sec" + "ret("]
        for f in ("binding", "official", "actions", "run", "appendix"):
            text = (REPO / "product" / "daily_v2" / f"{f}.py").read_text()
            for b in banned:
                self.assertNotIn(b, text, f)


class Breaker(Base):
    def test_drawdown_demotes_once_and_rerun_is_idempotent(self):
        self.entries = registry(mdd=0.00001)                   # limit 1.5e-5: any loss demotes
        doc, _ = self.days_to(START + 4)
        self.assertEqual(len(self.demoted), 1)
        self.assertIn("DRAWDOWN", " ".join(doc["excluded"][-1]["reasons"]))
        self.assertTrue(doc["excluded"][-1]["demotion_written"])
        self.assertIn("demotion_seq", self.receipt(doc)["demotions"][-1])        # physical seq: receipt only
        self.assertNotIn("demotion_seq", json.dumps(doc))
        doc2, _ = run2.run_day(self.env(), doc["decision_day"])
        self.assertEqual(len(self.demoted), 1)                 # now excluded by the binding (DEMOTED)
        self.assertEqual(doc2["sleeves"], [])

    def test_concurrent_demotion_is_idempotent(self):
        self.entries = registry(mdd=0.00001)

        def already(tid, reason):
            self.demote(tid, reason)
            raise run2.DemoteError("NOT_PROMOTED: only a currently promoted trial can be demoted")
        doc, _ = self.days_to(START + 4, demote=already)
        self.assertFalse([w for w in doc["warnings"] if "DEMOTION_WRITE_FAILED" in w])
        self.assertEqual(self.receipt(doc)["demotions"][-1].get("note"), "already demoted")

    def test_write_failure_still_excludes(self):
        self.entries = registry(mdd=0.00001)

        def broken(tid, reason):
            raise run2.DemoteError("ANCHOR_MISSING")
        doc, _ = self.days_to(START + 4, demote=broken)
        self.assertEqual(doc["sleeves"], [])
        self.assertTrue([w for w in doc["warnings"] if "DEMOTION_WRITE_FAILED" in w])

    def test_stall_under_three_stops_three_demotes(self):
        for d in CAL[START:START + 6]:
            self.rows[d]["vix"] = None                          # market_state never ready
        doc, _ = self.day(START + 1)
        self.assertEqual(self.demoted, [])
        self.assertIn("DATA_NOT_READY", doc["sleeves"][0]["no_list"])
        doc, _ = self.day(START + 2)
        self.assertEqual(len(self.demoted), 1)
        self.assertIn("STALL_NOW", " ".join(doc["excluded"][-1]["reasons"]))

    def test_replay_mismatch_or_bad_lines_never_trigger_rule_d(self):
        self.entries = registry(mdd=10.0)
        self.days_to(START + 3)
        self.assertEqual(self.demoted, [])
        path = self.root / "arena" / "official-T0001" / "days.jsonl"
        rows = [json.loads(l) for l in path.read_text().splitlines()]
        rows[-1]["official"]["equity"] = 1.0                    # a corrupted equity that would demote under rule D,
        reseal(path, rows)                                      # re-sealed so only the replay can catch it
        doc, _ = run2.run_day(self.env(), CAL[START + 3])
        self.assertEqual(self.demoted, [])
        self.assertIn("REPLAY_MISMATCH", doc["sleeves"][0]["no_list"])
        path.write_text(path.read_text() + "{broken\n")
        doc, _ = run2.run_day(self.env(), CAL[START + 3])
        self.assertEqual(self.demoted, [])


class LedgerGuards(Base):
    def test_book_deleted_with_days_present_is_not_rebuilt(self):
        self.day(START + 1)
        (self.root / "arena" / "official-T0001" / "book.json").unlink()
        doc, _ = run2.run_day(self.env(), CAL[START + 1])
        self.assertIn("OFFICIAL_BOOK_MISSING", doc["sleeves"][0]["no_list"])
        self.assertFalse((self.root / "arena" / "official-T0001" / "book.json").exists())

    def test_baseline_not_ready_writes_no_book(self):
        pool = {k: k for k in FULL.data if k not in FULL.etfs} | {f"ZZ{i}": "x" for i in range(10)}
        doc, _ = self.day(START, pool=pool)
        self.assertIn("BASELINE_NOT_READY", doc["sleeves"][0]["no_list"])
        self.assertFalse((self.root / "arena" / "official-T0001" / "book.json").exists())

    def test_changed_code_or_params_stop_the_sleeve(self):
        self.day(START + 1)
        doc, _ = run2.run_day(self.env(code=lambda: {"code": "y"}), CAL[START + 1])
        self.assertIn("OFFICIAL_CODE_CHANGED", doc["sleeves"][0]["no_list"])
        doc, _ = run2.run_day(self.env(impl_sha=lambda: "j" * 64), CAL[START + 1])
        self.assertTrue(doc["excluded"] and "FROZEN_MISMATCH" in " ".join(doc["excluded"][0]["reasons"]))

    def test_prefix_reader(self):
        p = self.root / "d.jsonl"
        good = {"day": "2021-03-01", "official": {"equity": 1.0}, "appended_at": "2021-03-01T23:00:00.000Z",
                "regime": {"vix": 1.0, "vix_vix3m": 1.0, "hyg_ief_chg20": 0.0}}
        reseal(p, [good, good])
        self.assertEqual(official.read_prefix(p)[1], "LEDGER_ORDER: line 2")
        bad = dict(good, day="2021-03-02", regime={"vix": None})
        reseal(p, [good, bad])
        rows, why = official.read_prefix(p)
        self.assertEqual((len(rows), why), (1, "LEDGER_REGIME: line 2"))
        p.write_text(json.dumps(good) + "\n")                   # an unsealed line is not a record
        self.assertEqual(official.read_prefix(p)[1], "LEDGER_BAD_LINE: 1")


class Hedges(unittest.TestCase):
    SPEC = {"position_and_hedge_policy": {"direction": "long", "hedge": {"instruments": ["SPY", "IWM"],
                                                                          "max_ratio": 0.5},
                                          "gross_cap": 1.5, "long_cap": 1.0, "short_cap": 0.5, "net_range": [0.0, 1.0]}}

    def off(self, orders, hedges, positions=None):
        pos = positions or [{"signal_id": "a", "ticker": "AAA", "side": 1, "kind": "trade", "shares": 1000,
                             "last_px": 100.0, "pending": None}]
        return {"equity": 1e6, "positions": pos, "pending": [], "preopen_orders": orders, "hedges": hedges}

    def test_merge_and_direction(self):
        off = self.off([["SPY", -1, -100], ["SPY", -1, -50], ["IWM", -1, None]],
                       {"SPY": {"side": -1, "shares": 400, "last_px": 100.0},
                        "IWM": {"side": -1, "shares": 10, "last_px": 100.0}})
        acts = {a["ticker"]: a for a in actions._hedge_actions(off)}
        self.assertEqual((acts["SPY"]["action"], acts["SPY"]["shares"]), ("COVER", 150))
        self.assertEqual((acts["IWM"]["action"], acts["IWM"]["shares"]), ("HEDGE_CLOSE", 10))
        self.assertEqual(actions.hedge_problems(off, self.SPEC), [])

    def test_violations(self):
        legs = {"SPY": {"side": -1, "shares": 400, "last_px": 100.0}}
        self.assertIn("HEDGE_FLIP: SPY", actions.hedge_problems(self.off([["SPY", -1, -500]], legs), self.SPEC))
        self.assertIn("HEDGE_OVER_RATIO", actions.hedge_problems(self.off([["SPY", -1, 200]], legs), self.SPEC))
        two = [{"signal_id": "a", "ticker": "AAA", "side": 1, "kind": "trade", "shares": 1000, "last_px": 100.0,
                "pending": None},
               {"signal_id": "b", "ticker": "BBB", "side": -1, "kind": "trade", "shares": 10, "last_px": 100.0,
                "pending": None}]
        self.assertIn("HEDGE_ON_TWO_SIDED_BASE", actions.hedge_problems(self.off([], legs, two), self.SPEC))
        self.assertIn("HEDGE_OFF_MENU: QQQ", actions.hedge_problems(self.off([["QQQ", -1, 10]], legs), self.SPEC))

    def test_reconcile_branches(self):
        sleeve = {"actions": [{"action": "COVER", "kind": "hedge", "ticker": "SPY", "leg_side": -1, "shares": 100,
                               "held_before": 400},
                              {"action": "HEDGE_CLOSE", "kind": "hedge", "ticker": "IWM", "leg_side": -1, "shares": 10,
                               "held_before": 10}]}
        nxt = {"official": {"events": [], "exits": [{"ticker": "IWM", "kind": "hedge", "signal_id": "",
                                                       "reason": "hedge_rebalance"}],
                            "positions": [], "hedges": {"SPY": {"side": -1, "shares": 300, "last_px": 100.0}},
                            "hedge_log": [{"point": "open", "legs": {"SPY": -300}, "moc": [],
                                           "after_moc": {"SPY": -300}}]}}
        self.assertEqual(actions.reconcile(sleeve, nxt), [])
        nxt["official"]["hedge_log"][0]["legs"] = {"SPY": -400}
        self.assertTrue(actions.reconcile(sleeve, nxt))
        nxt["official"]["hedge_log"] = []                       # both legs closed: no open entry at all
        nxt["official"]["hedges"] = {}
        sleeve["actions"][0] = dict(sleeve["actions"][0], action="HEDGE_CLOSE", shares=400)
        self.assertEqual(actions.reconcile(sleeve, nxt), ["HEDGE_CLOSE_UNRECONCILED: SPY"])   # SPY has no exit
        nxt["official"]["exits"].append({"ticker": "SPY", "kind": "hedge", "signal_id": "", "reason": "hedge_rebalance"})
        self.assertEqual(actions.reconcile(sleeve, nxt), [])
        nxt["official"]["exits"][-1]["reason"] = "stop"                                      # not a hedge close
        self.assertEqual(actions.reconcile(sleeve, nxt), ["HEDGE_CLOSE_UNRECONCILED: SPY"])

    def test_invariant_stops_the_sleeve(self):
        rec = {"day": "2021-03-01", "official": {"equity": 1e6, "positions": [], "pending": [], "preopen_orders": [],
                                                 "hedges": {}, "hedge_invariant": True, "unsettled": False}}
        self.assertIn("HEDGE_INVARIANT", actions.check_sleeve({"exec_day": "2021-03-02", "nominal": 1e6,
                                                               "actions": []}, rec,
                                                              {"trial_id": "T", "spec": GRID_SPEC}, {}, set())[0])



class SameSignals(unittest.TestCase):
    def test_c_and_its_base_both_promoted(self):
        tsha = v1bd.table_sha(TABLE)
        cands = [{"trial_id": t, "slice": "A2", "strategy_dir": f"evals/harness/strategies-v2/{t}", "spec_sha256": SSHA,
                  "plugin_sha256": PSHA, "params_table": TABLE, "params_table_sha256": tsha, "dev_mean_R": 0.1,
                  "dev_eval_seq": seq} for t, seq in (("T0001", 3), ("T0002", 4))]
        inputs = bd.seal_inputs_sha(cands, IMPL, FP, COMMIT)
        e = [{"seq": 1, "kind": "hypothesis", "gate_version": bd.GATE_VERSION, "trial_id": "T0001", "sleeve": "A",
              "base_trial": None, "spec_sha256": SSHA, "plugin_sha256": PSHA},
             {"seq": 2, "kind": "hypothesis", "gate_version": bd.GATE_VERSION, "trial_id": "T0002", "sleeve": "C",
              "base_trial": "T0001", "spec_sha256": SSHA, "plugin_sha256": PSHA}]
        e += [{"seq": s, "kind": "dev_eval", "gate_version": bd.GATE_VERSION, "trial_id": t, "tier": "dev_qualified",
               "gate": {"passed": True}, "params_table": TABLE, "params_table_sha256": tsha, "impl_sha256": IMPL}
              for t, s in (("T0001", 3), ("T0002", 4))]
        e += [{"seq": 5, "kind": "batch_seal", "gate_version": bd.GATE_VERSION, "batch_no": 1, "candidates": cands,
               "inputs_sha256": inputs},
              {"seq": 6, "kind": "holdout_result", "gate_version": bd.GATE_VERSION, "batch_no": 1,
               "inputs_sha256": inputs, "invalidated": False,
               "results": [{"trial_id": t, "passed": True, "public": {}} for t in ("T0001", "T0002")]}]
        e += [{"seq": s, "kind": "promotion", "gate_version": bd.GATE_VERSION, "trial_id": t, "batch_no": 1,
               "spec_sha256": SSHA, "plugin_sha256": PSHA, "params_table_sha256": tsha, "ts": ts_after(START)}
              for t, s in (("T0001", 7), ("T0002", 8))]
        c_spec = dict(GRID_SPEC, sleeve="C", base_trial="T0001")
        load = lambda d: ((c_spec if d.endswith("T0002") else GRID_SPEC), PLUGIN, SSHA, PSHA)   # noqa: E731
        b, ex = bd.bindings(e, impl_sha=IMPL, combined_fp=FP, commit_sha=COMMIT, load_strategy=load)
        self.assertEqual(ex, [])
        self.assertEqual({x["trial_id"]: x["same_signals_as"] for x in b}, {"T0001": None, "T0002": "T0001"})
        e.append({"seq": 9, "kind": "demotion", "gate_version": bd.GATE_VERSION, "trial_id": "T0001", "reason": "x"})
        b, _ = bd.bindings(e, impl_sha=IMPL, combined_fp=FP, commit_sha=COMMIT, load_strategy=load)
        self.assertEqual({x["trial_id"]: x["same_signals_as"] for x in b}, {"T0002": None})


HEDGE_PLUGIN = PLUGIN + '''
def hedge(ctx):
    return {"SPY": -1.0}
'''


class SleeveCEndToEnd(Base):
    """Gemini implementation r1 B1/B2: a leg opened tonight is priced and checked; the exposure check counts hedge
    legs like Engine2._queue (a fully hedged long leaves room for a second long under a tight net range)."""

    def setUp(self):
        super().setUp()
        self.entries = registry(hyp_sleeve="C")
        self.cfg["etf_menu"]["min_history"] = 1
        self.cfg["etf_menu"]["min_adv_usd"] = 1.0
        self.cfg["etf_menu"]["min_adv_short_usd"] = 1.0
        pp = self.spec["position_and_hedge_policy"]
        pp.update({"net_range": [0.0, 0.05], "short_cap": 0.5, "gross_cap": 1.0,
                   "hedge": {"instruments": ["SPY"], "max_ratio": 1.0, "rebalance_band": 0.02}})
        self.spec["sleeve"] = "C"
        self.spec["param_budget"]["fixed_params"]["script"]["value"] = SCRIPT + [
            {"day": CAL[START + 3], "ticker": "SAB", "side": "long", "stop": c("SAB", START + 3) * 0.7}]

    def env(self, **kw):
        e = super().env(**kw)
        e.load_strategy = lambda d: (self.spec, HEDGE_PLUGIN, SSHA, PSHA)
        return e

    def test_new_leg_then_hedged_room_for_a_second_long(self):
        docs = {}
        for k in range(START, START + 5):
            docs[k] = self.day(k)[0]
        opened = [a for k in docs for s in docs[k]["sleeves"] for a in s.get("actions", [])
                  if a.get("kind") == "hedge" and a["action"] == "SHORT"]
        self.assertTrue(opened, [s.get("no_list") for k in docs for s in docs[k]["sleeves"]])
        for k, d in docs.items():
            for s in d["sleeves"]:
                self.assertNotIn("no_list", s, (CAL[k], s.get("no_list")))
            self.assertFalse([w for w in d["warnings"] if "reconcile" in w], (CAL[k], d["warnings"]))
        buys = [a["ticker"] for s in docs[START + 3]["sleeves"] for a in s["actions"] if a["action"] == "BUY"]
        self.assertEqual(buys, ["SAB"])


class ArenaFetchRetry(unittest.TestCase):
    def test_gap_before_open_retries_tonight_and_after_open_is_missed(self):
        from product.arena_v2 import daily as adaily
        from tests.test_arena_v2_daily import ArenaV2Daily
        t = ArenaV2Daily("test_missing_columns_mean_not_ready")
        t.setUp()
        try:
            class Failing:
                def __init__(self):
                    self.fail = True

                def filings(self, ticker, as_of):
                    if self.fail:
                        raise TimeoutError("sec")
                    return []

                def filing_text(self, *a):
                    return {}

                def estimates(self, *a):
                    return []

                def news(self, *a):
                    return []
            t.fetch = Failing()
            ctx = t.ctx()
            t.run_to(ctx, START + 3)                       # SAA held since START+2
            path = t.root / "ledger" / "actions.jsonl"
            self.assertEqual([a for a in adaily._read(path) if a["decision_day"] == CAL[START + 3]], [])
            t.fetch.fail = False                            # same night, data back: decided now
            adaily.run(ctx, CAL[START + 3])
            recs = [a for a in adaily._read(path) if a["decision_day"] == CAL[START + 3]]
            self.assertEqual({a["status"] for a in recs}, {"NO_CALL"})
            t.fetch.fail = True
            t.evening(START + 4)
            adaily.run(ctx, CAL[START + 4])                 # tonight fails ...
            t.sim["now"] = clock.open_utc(clock.next_session(CAL[START + 4])) + timedelta(minutes=1)
            adaily.run(ctx, CAL[START + 4])                 # ... and is still unknown after the open
            recs = [a for a in adaily._read(path) if a["decision_day"] == CAL[START + 4]]
            self.assertTrue(recs and {a["status"] for a in recs} == {"MISSED"})
        finally:
            t.tearDown()


class ResearchBookRules(unittest.TestCase):
    def _rec(self, entries, spec=None, ssha=SSHA):
        from datetime import UTC, datetime
        from product.arena_v2 import book as abook
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        runs = Path(tempfile.mkdtemp(dir=base))
        try:
            (runs / "r").mkdir()
            (runs / "r" / "metrics.json").write_text(json.dumps({"report": {"params_table": {"2026": 0}},
                                                                 "ablation": {"status": "ABLATION_CAPACITY"}}))
            return abook.build_research_record("T0001", entries=entries, spec=spec or GRID_SPEC, spec_sha=ssha,
                                               plugin_sha=PSHA, strategy_dir="x", runs_dir=runs, pool={"A": "a"},
                                               impl_sha=IMPL, frozen_at=datetime(2026, 12, 10, 1, 0, tzinfo=UTC),
                                               warmup_snapshot=["A"], warmup_day="2026-12-09", warmup_rows={})
        finally:
            shutil.rmtree(runs, ignore_errors=True)

    def test_rules(self):
        from product.arena_v2 import book as abook
        ok = self._rec(registry(promoted=False, tier="arena_candidate"))
        self.assertEqual((ok["kind"], ok["forward"]["year"]), ("research", "2026"))
        for entries, spec, ssha, code in ((registry(), None, SSHA, "PROMOTED"),
                                          (registry(promoted=False, tier="dev"), None, SSHA, "NOT_A_CANDIDATE"),
                                          (registry(promoted=False, tier="arena_candidate", hyp_sleeve="C"),
                                           dict(GRID_SPEC, sleeve="C"), SSHA, "NOT_THE_RESEARCH_CANDIDATE"),
                                          (registry(promoted=False, tier="arena_candidate"), None, "x" * 64,
                                           "TRIAL_HASH")):
            with self.assertRaises(abook.BookError) as cm:
                self._rec(entries, spec, ssha)
            self.assertIn(code, str(cm.exception))


class SnapshotSameLineCount(unittest.TestCase):
    def test_last_line_replaced_with_the_same_count(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        root = Path(tempfile.mkdtemp(dir=base))
        try:
            reg = root / "registry-v2.jsonl"
            reg.write_bytes(b'{"a": 1}\n')

            def swap():
                reg.write_bytes(b'{"a": 2}\n')
                return {"ok": True, "registry": {"ok": True, "lines": 1, "anchored": True, "anchor_seq": 1,
                                                 "sha256": hashlib.sha256(b'{"a": 2}\n').hexdigest()}}
            with self.assertRaises(bd.Untrusted):
                bd.trusted_snapshot(reg, swap)
        finally:
            shutil.rmtree(root, ignore_errors=True)


class AuditR2(Base):
    """Gemini implementation r2 NB1/NB2."""

    def test_one_failing_sleeve_never_blanks_the_document(self):
        def panel_for(t, d):
            raise RuntimeError("panel source down")
        doc, app = self.day(START + 1, panel_for=panel_for)
        self.assertFalse([w for w in doc["warnings"] if w.startswith("RUN_FAILED")], doc["warnings"])
        self.assertEqual(doc["promotions"], 1)
        self.assertIn("ERROR: RuntimeError", doc["sleeves"][0]["no_list"])
        md = (self.root / "out" / CAL[START + 1] / "action-list.md").read_text()
        self.assertIn("No list today: ERROR: RuntimeError", md)

    def test_short_leg_add_ignores_long_side_drift(self):
        spec = {"position_and_hedge_policy": {"direction": "long", "hedge": {"instruments": ["SPY"], "max_ratio": 0.5},
                                              "gross_cap": 1.0, "long_cap": 0.20, "short_cap": 0.5,
                                              "net_range": [0.0, 0.20]}}
        off = {"equity": 1e6, "pending": [], "hedges": {"SPY": {"side": -1, "shares": 200, "last_px": 100.0}},
               "positions": [{"signal_id": "a", "ticker": "AAA", "side": 1, "kind": "trade", "shares": 2230,
                              "last_px": 100.0, "pending": None}],                 # 22.3% after drift (> long_cap)
               "preopen_orders": [["SPY", -1, 250]]}
        self.assertEqual(actions.hedge_problems(off, spec), [])
        off["preopen_orders"] = [["SPY", -1, 5000]]                              # short side really over its caps
        self.assertTrue(any("short side" in x or "OVER_RATIO" in x for x in actions.hedge_problems(off, spec)))

    def test_prefix_needs_append_time_and_equity(self):
        p = self.root / "d.jsonl"
        good = {"day": "2021-03-01", "official": {"equity": 1e6}, "appended_at": "2021-03-01T23:00:00.000Z",
                "regime": {"vix": 1.0, "vix_vix3m": 1.0, "hyg_ief_chg20": 0.0}}
        bad = dict(good, day="2021-03-02", appended_at="yesterday")
        reseal(p, [good, bad])
        rows, why = official.read_prefix(p)
        self.assertEqual(([r["day"] for r in rows], why), (["2021-03-01"], "LEDGER_BAD_LINE: 2"))


if __name__ == "__main__":
    unittest.main()

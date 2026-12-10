"""Harness v2 hardening, daily list and arena layers (design harness-v2-hardening.md D1-D9): official hashes
independent of unrelated research records; ledger and list code digests; rule S on every error and exclusion path;
fetch failures, polluted caches and data revisions (accepted tape); ledger damage stops publication without an
immediate demotion; rendering; hedge items on split days; independent cross-check; warm-up rows; appendix labels;
the shadow track after a demotion; ESTIMATE_DOWN, negative-source failures and explicit times."""

from __future__ import annotations

import ast
import copy
import fcntl
import importlib.util
import json
import shutil
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np

import tests.test_daily_v2 as T
from product.arena import clock
from product.arena_v2 import events
from product.arena_v2 import tape as tp
from product.daily_v2 import actions, appendix, binding as bd, official, run as run2
from product.harness.data import FIELDS, Panel
from product.harness_v2 import gatekeeper as gk

REPO = Path(__file__).resolve().parents[1]
CAL, START, FULL = T.CAL, T.START, T.FULL


def demoted_on(test, last):
    """Evenings START..last; the index of the evening whose run wrote a demotion, else None."""
    for k in range(START, last + 1):
        doc, _ = test.day(k)
        if any("DEMOTED" in x["reasons"] for x in doc["excluded"]):
            return k
    return None


class OfficialHashes(T.Base):
    def test_unrelated_dev_eval_changes_no_hash(self):
        self.days_to(START + 1)
        doc1, _ = self.day(START + 1)
        self.entries.append({"seq": len(self.entries) + 1, "kind": "dev_eval", "gate_version": bd.GATE_VERSION,
                             "trial_id": "T0099", "tier": "dev", "gate": {"passed": False}, "run_id": "x"})
        doc2, _ = self.day(START + 1)
        self.assertTrue(doc1["sleeves"] and "actions" in doc1["sleeves"][0])
        self.assertEqual(doc1["content_sha256"], doc2["content_sha256"])
        self.assertEqual(doc1["actions_sha256"], doc2["actions_sha256"])
        self.assertNotIn("registry", doc1)
        receipt = json.loads((self.root / "out" / CAL[START + 1] / "receipt.json").read_text())
        self.assertEqual(receipt["registry_lines"], len(self.entries))

    def test_list_code_is_recorded_and_does_not_stop(self):
        self.days_to(START + 1)
        doc, _ = self.day(START + 1, list_code=lambda: {"product/daily_v2/actions.py": "changed"})
        self.assertEqual(doc["list_code"], {"product/daily_v2/actions.py": "changed"})
        self.assertIn("actions", doc["sleeves"][0])
        doc, _ = self.day(START + 1, code=lambda: {"code": "changed"})
        self.assertIn("OFFICIAL_CODE_CHANGED", doc["sleeves"][0]["no_list"])


class LedgerCodeClosure(unittest.TestCase):
    def test_every_module_on_the_official_path_is_bound(self):
        frozen = set(gk.IMPL_FILES)
        seen, todo = set(), ["product/daily_v2/official.py", "product/daily_v2/binding.py",
                             "product/daily_v2/env.py"]
        leaves = set(bd.LIST_CODE) | {"product/daily_v2/appendix.py"}     # used by the list, never by the ledger
        while todo:
            f = todo.pop()
            if f in seen:
                continue
            seen.add(f)
            if f in frozen or f in leaves:
                continue
            for node in ast.walk(ast.parse((REPO / f).read_text())):
                names = []
                if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("product"):
                    names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
                elif isinstance(node, ast.Import):
                    names = [a.name for a in node.names if a.name.startswith("product")]
                for n in names:
                    path = n.replace(".", "/") + ".py"
                    if (REPO / path).exists():
                        todo.append(path)
        acquisition = ("product/mcp/", "product/runtime/", "product/arena_v2/forward.py")   # via the tape only
        unbound = sorted(f for f in seen if f not in frozen and f not in bd.LEDGER_CODE and f not in leaves and
                         not f.endswith("__init__.py") and not f.startswith(acquisition))
        self.assertEqual(unbound, [])
        self.assertFalse(set(bd.LEDGER_CODE) & set(bd.LIST_CODE))
        self.assertNotIn("product/daily_v2/appendix.py", bd.LEDGER_CODE + bd.LIST_CODE)
        # the orchestration (which decides and writes demotions) is ledger code; it uses only list code and the
        # appendix besides
        for node in ast.walk(ast.parse((REPO / "product/daily_v2/run.py").read_text())):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("product"):
                for a in node.names:
                    path = f"{node.module}.{a.name}".replace(".", "/") + ".py"
                    if (REPO / path).exists():
                        self.assertIn(path, bd.LEDGER_CODE + bd.LIST_CODE + ["product/daily_v2/appendix.py"]
                                      + sorted(frozen))
        self.assertIn("product/daily_v2/run.py", bd.LEDGER_CODE)
        self.assertIn("product/daily_v2/binding.py", bd.LEDGER_CODE)


class RuleSOnEveryPath(T.Base):
    def boom(self, *a):
        raise ConnectionError("yahoo down")

    def test_panel_errors_still_demote_after_three_sessions(self):
        self.env = (lambda orig: (lambda **kw: orig(**{"panel_for": self.boom, **kw})))(self.env)
        self.assertEqual(demoted_on(self, START + 5), START + 2)

    def test_regime_errors_still_demote_after_three_sessions(self):
        self.env = (lambda orig: (lambda **kw: orig(**{"regime_for": self.boom, **kw})))(self.env)
        self.assertEqual(demoted_on(self, START + 5), START + 2)

    def test_unbindable_promotion_is_demoted_by_rule_s(self):
        self.env = (lambda orig: (lambda **kw: orig(**{"impl_sha": lambda: "j" * 64, **kw})))(self.env)
        k = demoted_on(self, START + 5)
        self.assertEqual(k, START + 2)

    def test_run_failed_after_a_trusted_snapshot_still_applies_rule_s(self):
        self.env = (lambda orig: (lambda **kw: orig(**{"frozen_inputs": self.boom, **kw})))(self.env)
        k = demoted_on(self, START + 5)
        self.assertEqual(k, START + 2)
        doc, _ = self.day(START + 2)
        self.assertTrue(any(w.startswith("RUN_FAILED") for w in doc["warnings"]))


def with_meta(p: Panel, **meta) -> Panel:
    return Panel(p.calendar, p.data, dict(p.sector), set(p.etfs), dict(p.filings), set(p.early_closes), p.role,
                 dict(p.meta, **meta))


def revised(p: Panel, ticker: str, k: int, factor: float) -> Panel:
    data = {t: {f: a[f].copy() for f in FIELDS} for t, a in p.data.items()}
    for f in ("o", "h", "l", "c", "adj"):
        data[ticker][f][k] *= factor
    return Panel(p.calendar, data, dict(p.sector), set(p.etfs), dict(p.filings), set(p.early_closes), p.role,
                 dict(p.meta))


class FetchAndTape(T.Base):
    def test_filing_fetch_failure_is_not_ready_and_recovers_the_same_night(self):
        self.days_to(START + 1)
        bad = lambda t, d: with_meta(FULL.truncated(CAL.index(d)), missing_filings={"SAA": "Timeout"})  # noqa: E731
        doc, _ = self.day(START + 2, panel_for=bad)
        self.assertIn("FILINGS_FETCH_FAILED", doc["sleeves"][0]["no_list"])
        doc, _ = run2.run_day(self.env(), CAL[START + 2])
        self.assertIn("actions", doc["sleeves"][0])

    def test_revised_history_no_longer_breaks_the_replay(self):
        # every night the fresh panel shows yesterday's bars of the held SAA revised by +3%
        fresh = lambda t, d: revised(FULL.truncated(CAL.index(d)), "SAA", CAL.index(d) - 1, 1.03)  # noqa: E731
        self.env = (lambda orig: (lambda **kw: orig(**{"panel_for": fresh, **kw})))(self.env)
        out = self.days_to(START + 6)
        doc = out[0]
        self.assertFalse(self.demoted)
        self.assertIn("actions", doc["sleeves"][0], doc["sleeves"])
        rows = official.parsable_rows(self.root / "arena" / "official-T0001" / "days.jsonl")
        self.assertTrue(any((r.get("tape_notes") or {}).get("revised_bars") for r in rows))

    def test_tampered_tape_stops_but_does_not_demote_at_once(self):
        self.days_to(START + 2)
        tdir = self.root / "tapes" / "T0001"
        tp.TapeStore(tdir).write_base(revised(FULL.truncated(START + 2), "SAB", START, 1.5))
        doc, _ = self.day(START + 3)
        self.assertIn("TAPE_MISMATCH", doc["sleeves"][0]["no_list"])
        self.assertFalse(self.demoted)

    def test_interrupted_commit_is_recovered(self):
        self.days_to(START + 1)
        with mock.patch.object(tp.TapeStore, "commit", side_effect=OSError("power cut")):
            self.day(START + 2)
        tdir = self.root / "tapes" / "T0001"
        self.assertTrue((tdir / "tape.next.npz").exists())
        doc, _ = self.day(START + 3)
        self.assertIn("actions", doc["sleeves"][0], doc["sleeves"])
        self.assertFalse((tdir / "tape.next.npz").exists())

    def test_append_day_keeps_history_and_rejects_late_filings(self):
        tape = FULL.truncated(START)
        fresh = revised(FULL.truncated(START + 1), "SAA", START, 1.10)
        late = f"{CAL[START - 3]}T10:00"                         # visible on a recorded session: ignored
        new = f"{CAL[START]}T17:00"                              # after the last close: visible next session
        fresh = Panel(fresh.calendar, fresh.data, dict(fresh.sector), set(fresh.etfs),
                      dict(fresh.filings, SAA=sorted(set(fresh.filings.get("SAA", [])) | {late, new})),
                      set(fresh.early_closes), fresh.role, dict(fresh.meta))
        out, notes = tp.append_day(tape, fresh, CAL[START + 1])
        self.assertEqual(out.calendar, CAL[:START + 2])
        self.assertEqual(float(out.data["SAA"]["c"][START]), float(tape.data["SAA"]["c"][START]))
        self.assertGreater(notes["revised_bars"], 0)
        self.assertEqual(notes["late_filings"], 1)
        self.assertIn(new, out.filings["SAA"])
        self.assertNotIn(late, out.filings["SAA"])
        with self.assertRaises(tp.TapeError):
            tp.append_day(tape, FULL.truncated(START + 2), CAL[START + 2])

    def test_forward_panel_cache_only_when_complete_and_rebuilds_a_polluted_one(self):
        day = CAL[START]
        good = FULL.truncated(START)
        calls = []

        def build(*a, **k):
            calls.append(1)
            return builds.pop(0)
        cache = self.root / "cache"
        pool = {t: t for t in good.tickers()}
        with mock.patch("product.arena_v2.forward.build", build), \
                mock.patch("product.harness.gatekeeper.dev_pool", lambda: pool), \
                mock.patch("product.harness.gatekeeper.bench_etfs", lambda cfg: sorted(good.etfs)):
            builds = [with_meta(good, missing_prices={"SAA": "429"}), good]
            self.assertTrue(official.forward_panel(day, self.cfg, cache).meta.get("missing_prices"))
            self.assertFalse(list(cache.glob("*.npz")) if cache.exists() else [])
            official.forward_panel(day, self.cfg, cache)
            self.assertEqual(len(list(cache.glob("*.npz"))), 1)
            path = next(cache.glob("*.npz"))
            path.write_bytes(with_meta(good, missing_filings={"SAB": "timeout"}).to_bytes())   # an old polluted file
            builds = [good]
            p = official.forward_panel(day, self.cfg, cache)
            self.assertFalse(p.meta.get("missing_filings"))
            self.assertEqual(len(calls), 3)


class LedgerDamage(T.Base):
    def ledger(self):
        return self.root / "arena" / "official-T0001" / "days.jsonl"

    def test_swapped_lines_stop_and_demote_only_after_three_sessions(self):
        self.days_to(START + 3)
        lines = self.ledger().read_text().splitlines()
        lines[1], lines[2] = lines[2], lines[1]
        self.ledger().write_text("\n".join(lines) + "\n")
        doc, _ = self.day(START + 3)
        self.assertIn("LEDGER_CHAIN", doc["sleeves"][0]["no_list"])
        self.assertFalse(self.demoted)
        for k in (START + 4, START + 5):
            self.day(k)
            self.assertFalse(self.demoted, k)
        self.day(START + 6)
        self.assertEqual(len(self.demoted), 1)
        self.assertIn("STALL_NOW", self.demoted[0][1])

    def test_duplicate_line_stops_without_demotion(self):
        self.days_to(START + 2)
        lines = self.ledger().read_text().splitlines()
        self.ledger().write_text("\n".join(lines + [lines[-1]]) + "\n")
        doc, _ = self.day(START + 2)
        self.assertIn("LEDGER_CHAIN", doc["sleeves"][0]["no_list"])
        self.assertFalse(self.demoted)

    def test_partial_line_is_moved_aside(self):
        self.days_to(START + 2)
        with open(self.ledger(), "ab") as fh:
            fh.write(b'{"day": "2021-0')
        doc, _ = self.day(START + 3)
        self.assertIn("actions", doc["sleeves"][0], doc["sleeves"])
        self.assertTrue(any("LEDGER_PARTIAL_LINE_MOVED" in w for w in doc["warnings"]))
        self.assertTrue(list(self.ledger().parent.glob("days.partial-*.txt")))
        self.assertTrue(self.ledger().read_bytes().endswith(b"\n"))

    def test_ledger_lock_is_exclusive(self):
        locks = self.root / "locks"
        with official.ledger_lock(locks, "T0001"):
            with open(locks / "official-v2-T0001.lock", "a") as fh:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)


class Rendering(unittest.TestCase):
    def doc(self, **kw):
        d = {"decision_day": "2021-03-01", "exec_day": "2021-03-02", "sleeves": [], "excluded": [], "warnings": [],
             "promotions": 0, "content_sha256": "x"}
        d.update(kw)
        return actions.render_md(d)

    def test_no_actions_only_when_true(self):
        self.assertIn("No v2 strategy is promoted: **no actions**", self.doc())
        md = self.doc(untrusted="VERIFY_NOT_OK", promotions=None)
        self.assertNotIn("no actions", md)
        self.assertIn("No list published today", md)
        md = self.doc(warnings=["RUN_FAILED: boom — no list published"])
        self.assertNotIn("no actions", md)
        md = self.doc(promotions=1, sleeves=[{"trial_id": "T0001", "sleeve": "A", "no_list": "LEDGER_BAD_LINE: 3"}])
        self.assertNotIn("no actions", md)
        self.assertIn("No list published for T0001", md)
        md = self.doc(promotions=1, sleeves=[{"trial_id": "T0001", "sleeve": "A", "actions": [],
                                              "official_equity": 1.0, "nominal": 1.0}])
        self.assertIn("none has actions: **no actions**", md)


class HedgeItems(unittest.TestCase):
    SPEC = T.Hedges.SPEC

    def test_split_day_reconciles_item_by_item(self):
        off = {"equity": 1e6, "positions": [], "pending": [], "preopen_orders": [["SPY", -1, -3], ["SPY", -1, -3]],
               "hedges": {"SPY": {"side": -1, "shares": 10, "last_px": 100.0}}}
        act = actions._hedge_actions(off)[0]
        self.assertEqual((act["action"], act["shares"], act["items"]), ("COVER", 6, [["SPY", -1, -3], ["SPY", -1, -3]]))
        self.assertIn("rounded down", act["execution"])
        nxt = {"official": {"events": [], "exits": [], "positions": [],
                            "hedges": {"SPY": {"side": -1, "shares": 7, "last_px": 66.0}},
                            "hedge_log": [{"point": "open", "legs": {"SPY": -7}, "moc": [], "after_moc": {}}]}}
        sleeve = {"actions": [act]}
        self.assertEqual(actions.reconcile(sleeve, nxt, split_of=lambda e: 1.5), [])   # 15 - 4 - 4 = 7
        self.assertTrue(actions.reconcile(sleeve, nxt))                                 # without the split: 4 != 7

    def test_unfilled_add_needs_a_missing_open(self):
        sleeve = {"actions": [{"action": "SHORT", "kind": "hedge", "ticker": "SPY", "leg_side": -1, "shares": 50,
                               "held_before": 100, "items": [["SPY", -1, 50]]}]}
        nxt = {"official": {"events": [], "exits": [], "positions": [],
                            "hedges": {"SPY": {"side": -1, "shares": 100, "last_px": 100.0}},
                            "hedge_log": [{"point": "open", "legs": {"SPY": -100}, "moc": [], "after_moc": {}}]}}
        self.assertEqual(actions.reconcile(sleeve, nxt, has_open=lambda e: False), [])
        self.assertTrue(actions.reconcile(sleeve, nxt, has_open=lambda e: True))

    def test_long_hedge_add_checks_cash(self):
        spec = copy.deepcopy(self.SPEC)
        spec["position_and_hedge_policy"].update(direction="short", net_range=[-1.0, 1.0], long_cap=1.0)
        short = [{"signal_id": "s", "ticker": "AAA", "side": -1, "kind": "trade", "shares": 1000, "last_px": 100.0,
                  "pending": None}]
        off = {"equity": 1e6, "cash": 1.1e6, "positions": short, "pending": [], "preopen_orders": [["SPY", 1, 400]],
               "hedges": {}, "hedge_log": [{"point": "preopen", "prices": {"SPY": 100.0}}]}
        self.assertNotIn("HEDGE_ADD_OVER_CAP: cash", actions.hedge_problems(off, spec))
        off["cash"] = 120000.0
        self.assertIn("HEDGE_ADD_OVER_CAP: cash", actions.hedge_problems(off, spec))
        del off["cash"]
        self.assertIn("HEDGE_CASH_UNKNOWN", actions.hedge_problems(off, spec))


class CrossCheck(T.Base):
    def test_a_changed_action_is_caught(self):
        self.days_to(START + 1)
        rec = official.read_prefix(self.root / "arena" / "official-T0001" / "days.jsonl")[0][-1]
        b = bd.bindings(self.entries, impl_sha=T.IMPL, combined_fp=T.FP, commit_sha=T.COMMIT,
                        load_strategy=lambda d: (self.spec, T.PLUGIN, T.SSHA, T.PSHA))[0][0]
        s = actions.build_sleeve(b, rec, CAL[START + 2], 1e6, set())
        self.assertEqual(actions.cross_check(s["actions"], rec["official"], 10), [])
        buy = next(a for a in s["actions"] if a["action"] == "BUY")
        bad = [dict(a, queued_shares=a["queued_shares"] + 1) if a is buy else a for a in s["actions"]]
        self.assertTrue(actions.cross_check(bad, rec["official"], 10))
        self.assertTrue(actions.cross_check([a for a in s["actions"] if a is not buy], rec["official"], 10))
        off = dict(rec["official"], preopen_orders=[["SPY", -1, 10]])
        self.assertTrue(any("HEDGE_ITEMS" in x for x in actions.cross_check(s["actions"], off, 10)))


class WarmRows(T.Base):
    def test_a_hole_in_the_warm_up_rows_creates_no_book(self):
        del self.rows[CAL[START - 5]]
        doc, _ = self.day(START)
        self.assertIn("WARMUP_REGIME_HOLES", doc["sleeves"][0]["no_list"])
        self.assertFalse((self.root / "arena" / "official-T0001" / "book.json").exists())


class AppendixLabels(unittest.TestCase):
    def test_research_book_is_never_labelled_promoted(self):
        t = {"tier": "dev_qualified", "current": "promotion"}
        self.assertTrue(appendix.research_label(t, "T0001").startswith("research (dev_qualified"))
        self.assertIn("official-T0001", appendix.research_label(t, "T0001"))
        self.assertEqual(appendix.shadow_label({"tier": "x", "current": "demotion"}), "demoted (shadow track stopped)")


def load_arena_script():
    spec = importlib.util.spec_from_file_location("harness_arena_v2_script", REPO / "scripts" / "harness-arena-v2.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class ShadowTrack(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_shadow_track_follows_the_official_book_and_stops_after_demotion(self):
        from product.arena import book as v1book
        from product.arena_v2 import book as bk
        script = load_arena_script()
        off_dir = self.root / "official-T0001"
        off_dir.mkdir()
        warm = {"2021-01-04": {"vix": 20.0, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.0}}
        pool = {"AAA": "XLK"}
        off = {"kind": "promoted", "trial_id": "T0001", "sleeve": "A", "impl_sha256": "i", "spec_sha256": "s",
               "plugin_sha256": "p", "pool_sha256": v1book.pool_digest(pool), "regime_rule": bk.regime_rule(),
               "warmup_regime_sha256": bk.rows_sha(warm), "forward_start": "2021-03-01", "params": {"x": 1},
               "warmup": {"snapshot": ["AAA"]}}
        (off_dir / "book.json").write_text(json.dumps(off))
        (off_dir / "regime-warmup.json").write_text(json.dumps(warm))
        promo = [{"kind": "promotion", "gate_version": "harness-gate-v2", "trial_id": "T0001", "seq": 5}]
        g2 = mock.Mock(impl_sha=lambda: "i", load_config=lambda: {"gate_version": "harness-gate-v2"})
        g1 = mock.Mock(dev_pool=lambda: pool)
        with mock.patch.object(script, "_v2", lambda: (g1, g2)), \
                mock.patch.object(script, "strategy", lambda tid: (promo, {}, "", "s", "p", "x")):
            book, w = script.shadow_book(off_dir / "shadow")
            self.assertEqual((book["forward_start"], book["forward"]["params"], w), ("2021-03-01", {"x": 1}, warm))
            self.assertTrue((off_dir / "shadow" / "book.json").exists())
        demoted = promo + [{"kind": "demotion", "gate_version": "harness-gate-v2", "trial_id": "T0001", "seq": 6}]
        with mock.patch.object(script, "_v2", lambda: (g1, g2)), \
                mock.patch.object(script, "strategy", lambda tid: (demoted, {}, "", "s", "p", "x")):
            with self.assertRaises(bk.BookError) as cm:
                script.shadow_book(off_dir / "shadow")
            self.assertIn("NOT_PROMOTED", str(cm.exception))
        with mock.patch.object(script, "_v2", lambda: (g1, g2)), \
                mock.patch.object(script, "strategy", lambda tid: (promo, {}, "", "s", "CHANGED", "x")):
            with self.assertRaises(bk.BookError) as cm:
                script.shadow_book(off_dir / "shadow")
            self.assertIn("STRATEGY_CHANGED", str(cm.exception))


def utc(day, hm):
    return datetime.fromisoformat(f"{day}T{hm}:00+00:00").astimezone(UTC)


def snap(at, eps, end="2027-12-31"):
    return {"retrieved_at": at, "periods": [{"period": "+1y", "end_date": end, "eps_avg": eps},
                                            {"period": "0y", "end_date": "2026-12-31", "eps_avg": 1.0}]}


class EstimateDown(unittest.TestCase):
    KW = dict(entry_close=utc("2026-12-01", "21:00"), baseline=None)

    def test_baseline_new_snapshot_and_threshold(self):
        snaps = [snap("2026-12-01T22:00:00Z", 10.0), snap("2026-12-03T22:00:00Z", 9.75),
                 snap("2026-12-04T22:00:00Z", 9.69)]
        t = events.estimate_trigger(snaps, prev_close=utc("2026-12-03", "21:00"), close_at=utc("2026-12-04", "21:00"),
                                    **self.KW)
        self.assertIsNone(t)                                    # -2.5%: below the threshold
        t = events.estimate_trigger(snaps, prev_close=utc("2026-12-04", "21:00"), close_at=utc("2026-12-07", "21:00"),
                                    **self.KW)
        self.assertEqual((t["trigger"], round(t["eps_pct"], 2), t["before"]["eps_avg"]), ("ESTIMATE_DOWN", -3.1, 10.0))
        again = events.estimate_trigger(snaps + [snap("2026-12-07T22:00:00Z", 9.6)], prev_close=utc("2026-12-07", "21:00"),
                                        close_at=utc("2026-12-08", "21:00"), entry_close=self.KW["entry_close"],
                                        baseline=t["after"])
        self.assertIsNone(again)                                # reset to 9.69: -0.9% only
        self.assertIsNone(events.estimate_trigger(snaps, prev_close=utc("2026-12-04", "21:00"),
                                                  close_at=utc("2026-12-04", "22:00"), **self.KW))   # strictly before
        at_prev = events.estimate_trigger([snap("2026-12-01T22:00:00Z", 10.0), snap("2026-12-04T21:00:00Z", 9.0)],
                                          prev_close=utc("2026-12-04", "21:00"), close_at=utc("2026-12-07", "21:00"),
                                          **self.KW)
        self.assertIsNotNone(at_prev)                           # retrieved exactly at the previous close: new

    def test_entry_decision_close_baseline_fiscal_roll_and_exact_three_percent(self):
        # a snapshot after the entry decision close but before the fill open is the baseline
        pre_fill = [snap("2026-12-01T23:00:00Z", 10.0), snap("2026-12-03T22:00:00Z", 9.0)]
        t = events.estimate_trigger(pre_fill, entry_close=events.entry_close("2026-12-02"),
                                    prev_close=utc("2026-12-02", "21:00"), close_at=utc("2026-12-03", "23:00"),
                                    baseline=None)
        self.assertEqual(t["before"]["eps_avg"], 10.0)
        # after a fiscal-year roll the next +1y period starts its own baseline
        old = {"retrieved_at": "2026-12-01T22:00:00Z", "end_date": "2027-12-31", "eps_avg": 5.0}
        rolled = [snap("2026-12-05T22:00:00Z", 10.0, end="2028-12-31"), snap("2026-12-08T22:00:00Z", 9.0, end="2028-12-31")]
        t = events.estimate_trigger(rolled, entry_close=utc("2026-11-01", "21:00"), prev_close=utc("2026-12-08", "21:00"),
                                    close_at=utc("2026-12-09", "21:00"), baseline=old)
        self.assertEqual((t["before"]["source"], t["before"]["eps_avg"]), ("fiscal_roll", 10.0))
        # exactly -3.00%: 3.00 -> 2.91
        t = events.estimate_trigger([snap("2026-12-01T22:00:00Z", 3.00), snap("2026-12-03T22:00:00Z", 2.91)],
                                    prev_close=utc("2026-12-03", "21:00"), close_at=utc("2026-12-04", "21:00"), **self.KW)
        self.assertIsNotNone(t)

    def test_corrupt_archive_is_a_data_error(self):
        from product.mcp import context_state_tools as cst
        root = Path(tempfile.mkdtemp(dir=REPO / ".local" / "runs" / "harness-tests"))
        try:
            (root / "estimates").mkdir()
            (root / "estimates" / "2026-12.jsonl").write_text('{"ticker": "NVDA"\n')
            with mock.patch.object(cst, "_history_dir", lambda: root):
                with self.assertRaises(RuntimeError):
                    events.LiveFetch().estimates("NVDA", "2026-12-07T21:00:00.000Z")
        finally:
            shutil.rmtree(root, ignore_errors=True)

    def test_failed_negative_source_never_lets_a_winner_be_protected(self):
        class Down:
            def filings(self, *a):
                raise TimeoutError("sec")

            def estimates(self, *a):
                return []

            def news(self, *a):
                return []
        pos = {"signal_id": "s1", "ticker": "NVDA", "side": 1, "unrealized_R": 2.5, "pending": "stop_close",
               "is_etf": False, "entry_day": "2026-11-02"}
        d = events.detect(pos, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), Down())
        self.assertEqual((d["allowed"], d["default"], d["skip"]), ([], "FOLLOW", "negative_source_unavailable"))
        self.assertTrue(d["data_errors"])


class ExplicitTimes(unittest.TestCase):
    def test_veto_adapter_and_gdelt(self):
        class Inner:
            def filings(self, *a):
                return [{"published_at": "2026-12-04"}, {"published_at": "2026-12-04T21:45:13Z"}]

            def filing_text(self, *a):
                return {"text": "x", "published_at": "2026-12-04T21:45"}

            def news(self, *a):
                return [{"seen_at": "2026-12-07T11:45", "title": "t"}, {"seen_at": "2026-12-07", "title": "u"}]
        f = events.StrictVetoFetch(Inner())
        self.assertEqual([r["published_at"] for r in f.filings("X", "a")], [None, "2026-12-04T21:45:13Z"])
        self.assertIsNone(f.filing_text("X", "acc", "a")["published_at"])
        self.assertEqual([n["seen_at"] for n in f.news("X", "a")], ["2026-12-07T11:45:00Z", None])
        self.assertEqual(events.utc_seen({"seen_at": "2026-12-07T11:45"})["seen_at"], "2026-12-07T11:45:00Z")


if __name__ == "__main__":
    unittest.main()


class Round2Daily(T.Base):
    """astra hardening review r1, daily layer: #6 #7 #8 #9 #10 #12."""

    def ledger(self):
        return self.root / "arena" / "official-T0001" / "days.jsonl"

    def test_research_lines_before_the_promotion_change_no_hash(self):
        self.days_to(START + 1)
        doc1, _ = self.day(START + 1)
        # another history: the same promotion with an unrelated research record before it (sequence numbers shift)
        e = [dict(x) for x in T.registry()]
        extra = {"seq": 3, "kind": "dev_eval", "gate_version": bd.GATE_VERSION, "trial_id": "T0099", "tier": "dev",
                 "gate": {"passed": False}, "run_id": "x", "metrics": {"report": {"per_year": {"2026": 0.5}}}}
        shifted = [x if x["seq"] < 3 else dict(x, seq=x["seq"] + 1) for x in e]
        old_root = self.root
        self.root = Path(tempfile.mkdtemp(dir=old_root.parent))
        self.addCleanup(lambda r=self.root: shutil.rmtree(r, ignore_errors=True))
        self.entries = shifted[:2] + [extra] + shifted[2:]
        self.days_to(START + 1)
        doc2, _ = self.day(START + 1)
        self.assertIn("actions", doc2["sleeves"][0])
        self.assertEqual((doc1["content_sha256"], doc1["actions_sha256"]), (doc2["content_sha256"], doc2["actions_sha256"]))
        self.assertNotIn("promotion_seq", json.dumps(doc1))

    def test_unbindable_promotion_is_rendered_as_unpublished(self):
        self.env = (lambda orig: (lambda **kw: orig(**{"impl_sha": lambda: "j" * 64, **kw})))(self.env)
        doc, _ = self.day(START)
        self.assertEqual((doc["promotions"], doc["bound"]), (1, 0))
        md = (self.root / "out" / CAL[START] / "action-list.md").read_text()
        self.assertIn("No list published for T0001", md)
        self.assertNotIn("no actions", md)

    def test_bad_bytes_broken_types_and_prewritten_rows(self):
        self.days_to(START + 2)
        with open(self.ledger(), "ab") as fh:
            fh.write(b"\xff\xfe not utf-8\n")
            fh.write(json.dumps({"day": CAL[START + 3], "official": {"equity": 1e6}, "regime": "broken",
                                 "appended_at": "2021-01-01T00:00:00.000Z"}).encode() + b"\n")
        self.assertEqual(len(official.parsable_rows(self.ledger(), clock.close_utc(CAL[START + 2], set()) +
                                                    timedelta(hours=3))), 3)
        rows, why = official.read_prefix(self.ledger())
        self.assertEqual((len(rows), why), (3, "LEDGER_BAD_LINE: 4"))
        # a sealed record written before its session was due does not pay for that session
        pre = {k: v for k, v in rows[-1].items() if k not in ("prev_sha256", "row_sha256")}
        pre.update(day=CAL[START + 3], appended_at=rows[-1]["appended_at"])
        official.append_row(self.ledger(), pre)
        self.assertNotIn(CAL[START + 3], [r["day"] for r in official.parsable_rows(
            self.ledger(), clock.close_utc(CAL[START + 5], set()) + timedelta(hours=3))])
        for k in (START + 3, START + 4):
            self.day(k)
            self.assertFalse(self.demoted, k)
        self.day(START + 5)
        self.assertEqual(len(self.demoted), 1)                  # three unrecorded due sessions: rule S

    def test_a_damaged_append_time_cannot_fake_a_late_record(self):
        self.days_to(START + 3)
        lines = self.ledger().read_text().splitlines()
        row = json.loads(lines[1])
        row["appended_at"] = "2021-12-31T00:00:00.000Z"          # damage without a valid seal
        lines[1] = json.dumps(row, sort_keys=True)
        self.ledger().write_text("\n".join(lines) + "\n")
        doc, _ = self.day(START + 3)
        self.assertFalse(self.demoted)                          # no STALL_HISTORY from an unsealed field
        self.assertIn("LEDGER_BAD_LINE", doc["sleeves"][0]["no_list"])

    def test_markdown_lists_hedge_items_and_cross_check_derives_direction_and_size(self):
        off = {"equity": 1e6, "positions": [], "pending": [], "preopen_orders": [["SPY", -1, -3], ["SPY", -1, -3]],
               "hedges": {"SPY": {"side": -1, "shares": 10, "last_px": 100.0}}}
        acts = actions._hedge_actions(off)
        self.assertEqual(actions.cross_check(acts, off, 10), [])
        wrong = [dict(acts[0], action="SHORT", shares=600)]
        self.assertTrue(any("HEDGE_ITEMS" in x for x in actions.cross_check(wrong, off, 10)))
        md = actions.render_md({"decision_day": "2021-03-01", "exec_day": "2021-03-02", "promotions": 1,
                                "excluded": [], "warnings": [], "content_sha256": "x",
                                "sleeves": [{"trial_id": "T0001", "sleeve": "C", "actions": acts,
                                             "official_equity": 1.0, "nominal": 1.0}]})
        self.assertIn("items: -3; -3", md)
        zero = dict(off, preopen_orders=[["SPY", -1, 5], ["SPY", -1, -5]])
        ghost = [{"action": "SHORT", "kind": "hedge", "ticker": "SPY", "leg_side": -1, "shares": 5,
                  "items": [["SPY", -1, 5], ["SPY", -1, -5]]}]
        self.assertEqual(actions._hedge_actions(zero), [])
        self.assertTrue(any("NO_SOURCE" in x for x in actions.cross_check(ghost, zero, 10)))


class Round2Tape(unittest.TestCase):
    def tape_and_fresh(self):
        tape = FULL.truncated(START)
        fresh = FULL.truncated(START + 1)
        return tape, fresh

    def test_adj_chains_over_a_missing_value_and_blocks_only_must_names(self):
        tape, fresh = self.tape_and_fresh()
        data = {t: {f: a[f].copy() for f in FIELDS} for t, a in tape.data.items()}
        data["SAA"]["adj"][START] = float("nan")                  # the tape lost one adjusted close
        tape = Panel(tape.calendar, data, dict(tape.sector), set(tape.etfs), dict(tape.filings),
                     set(tape.early_closes), tape.role, dict(tape.meta))
        out, notes = tp.append_day(tape, fresh, CAL[START + 1])
        a = FULL.data["SAA"]["adj"]
        self.assertAlmostEqual(float(out.data["SAA"]["adj"][START + 1]),
                               float(tape.data["SAA"]["adj"][START - 1] * a[START + 1] / a[START - 1]))
        fdata = {t: {f: x[f].copy() for f in FIELDS} for t, x in fresh.data.items()}
        fdata["SAB"]["adj"][START] = float("nan")
        fdata["SAB"]["adj"][START + 1] = float("nan")
        fresh2 = Panel(fresh.calendar, fdata, dict(fresh.sector), set(fresh.etfs), dict(fresh.filings),
                       set(fresh.early_closes), fresh.role, dict(fresh.meta))
        _, notes = tp.append_day(tape, fresh2, CAL[START + 1], {"SAB"})
        self.assertIn("ADJ_UNCHAINED: SAB", notes["problems"])
        _, notes = tp.append_day(tape, fresh2, CAL[START + 1], set())
        self.assertEqual(notes["problems"], [])

    def test_basis_changes_are_never_rescaled_and_single_revisions_are_ignored(self):
        tape, fresh = self.tape_and_fresh()

        def fresh_with(fn):
            fdata = {t: {f: x[f].copy() for f in FIELDS} for t, x in fresh.data.items()}
            fn(fdata)
            return Panel(fresh.calendar, fdata, dict(fresh.sector), set(fresh.etfs), dict(fresh.filings),
                         set(fresh.early_closes), fresh.role, dict(fresh.meta))

        def halve(fd):                                    # every bar on another per-share basis
            for f in ("o", "h", "l", "c"):
                fd["SAA"][f] = fd["SAA"][f] / 2.0
        out, notes = tp.append_day(tape, fresh_with(halve), CAL[START + 1], {"SAA"})
        self.assertIn("PRICE_BASIS_CHANGED: SAA x2.0000", notes["problems"])
        out, notes = tp.append_day(tape, fresh_with(halve), CAL[START + 1], set())
        self.assertEqual(notes["problems"], [])
        self.assertTrue(np.isnan(out.data["SAA"]["c"][START + 1]))           # dropped, not halved

        def revise(fd):                                   # one bad bar of the last tape session, fixed at the source
            for f in ("o", "h", "l", "c"):
                fd["SAA"][f][START] *= 0.9
        out, notes = tp.append_day(tape, fresh_with(revise), CAL[START + 1], {"SAA"})
        self.assertEqual(notes["problems"], [])
        self.assertEqual(float(out.data["SAA"]["c"][START + 1]), float(FULL.data["SAA"]["c"][START + 1]))

        def split_today(fd):                              # a real 2:1 split on the new session, as traded
            for f in ("o", "h", "l", "c"):
                fd["SAA"][f][START + 1] /= 2.0
            fd["SAA"]["split"][START + 1] = 2.0
        out, notes = tp.append_day(tape, fresh_with(split_today), CAL[START + 1], {"SAA"})
        self.assertEqual(notes["problems"], [])
        self.assertEqual(float(out.data["SAA"]["split"][START + 1]), 2.0)
        self.assertAlmostEqual(float(out.data["SAA"]["c"][START + 1]), float(FULL.data["SAA"]["c"][START + 1]) / 2.0)
        fresh3 = Panel(fresh.calendar, fresh.data, dict(fresh.sector), set(fresh.etfs), dict(fresh.filings),
                       set(fresh.early_closes), fresh.role, dict(fresh.meta, corporate_action_unparsed=["SAA"]))
        _, notes = tp.append_day(tape, fresh3, CAL[START + 1], {"SAA"})
        self.assertIn("CORPORATE_ACTION_UNPARSED: SAA", notes["problems"])

    def test_forward_builder_asks_for_prices_as_traded_on_the_day(self):
        from product.arena_v2 import forward
        seen = []

        def hist(tk, **kw):
            seen.append(kw.get("as_of"))
            raise TimeoutError("offline")
        with mock.patch("product.mcp.data_tools.get_price_history", hist), \
                mock.patch("product.arena_v2.forward._retry", lambda fn: fn()), \
                mock.patch("product.arena_v2.forward.xnys_calendar", lambda s, e: (CAL[:START + 1], set())):
            p = forward.build({"SAA": "XLK"}, ["SPY"], start=CAL[0], end=CAL[START], sec_start=CAL[0])
        self.assertTrue(seen and all(a == CAL[START] for a in seen))
        self.assertEqual(sorted(p.meta["missing_prices"]), ["SAA", "SPY"])

    def test_the_evening_of_the_session_itself_is_not_in_the_future(self):
        """Gemini quick check #1: the run 2 h after the close asks for that same day; the real cutoff rule of the
        data tool must accept it (clamped to now) and a past day must read as its end of day."""
        from datetime import datetime as real_dt
        from product.arena_v2 import forward
        from product.mcp import data_tools

        class At(real_dt):
            fixed = None

            @classmethod
            def now(cls, tz=None):
                return cls.fixed.astimezone(tz) if tz else cls.fixed
        for day, at in (("2026-12-10", "2026-12-10T23:30:00+00:00"),       # 18:30 New York
                        ("2026-12-10", "2026-12-11T04:55:00+00:00"),       # 23:55 New York
                        ("2026-11-27", "2026-11-27T20:30:00+00:00")):      # 15:30 after an early close
            At.fixed = real_dt.fromisoformat(at)
            cut = []

            def hist(tk, **kw):
                cut.append(data_tools._cutoff(kw["as_of"]))
                raise TimeoutError("offline")
            with mock.patch.object(data_tools, "datetime", At), \
                    mock.patch("product.mcp.data_tools.get_price_history", hist), \
                    mock.patch("product.arena_v2.forward._retry", lambda fn: fn()), \
                    mock.patch("product.arena_v2.forward.xnys_calendar", lambda s, e: ([day], set())):
                p = forward.build({"SAA": "XLK"}, ["SPY"], start=day, end=day, sec_start=day)
            self.assertEqual([c.isoformat() for c in cut], [At.fixed.isoformat()] * 2, (day, at))
            self.assertFalse([v for v in p.meta["missing_prices"].values() if "AS_OF_IN_FUTURE" in v])
        At.fixed = real_dt.fromisoformat("2026-12-14T23:30:00+00:00")       # a later evening: the past day's end
        with mock.patch.object(data_tools, "datetime", At):
            self.assertEqual(data_tools._cutoff(forward.as_of_end("2026-12-10")).isoformat()[:19],
                             "2026-12-11T04:59:59")

    def test_cache_needs_every_name_and_regime_history(self):
        from product.arena_v2 import regime
        good = FULL.truncated(START)
        data = {t: {f: a[f].copy() for f in FIELDS} for t, a in good.data.items()}
        for f in ("o", "h", "l", "c"):
            data["SAA"][f][START - 1:] = float("nan")             # no bars yesterday and today, no fetch failure
        holey = Panel(good.calendar, data, dict(good.sector), set(good.etfs), dict(good.filings),
                      set(good.early_closes), good.role, dict(good.meta))
        pool = {t: t for t in good.tickers()}
        cfg = T.CFG2
        self.assertTrue(official._cacheable(good, CAL[START], pool, official.required_etfs(cfg)))
        self.assertFalse(official._cacheable(holey, CAL[START], pool, official.required_etfs(cfg)))
        rows = {d: {"vix": 20.0, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.0} for d in CAL[:START + 1]}
        self.assertTrue(regime.history_complete(rows))
        rows[CAL[START - 3]] = {"vix": None, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.0}
        self.assertFalse(regime.history_complete(rows))
        rows[CAL[START - 3]] = {"vix": 20.0, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.0}
        del rows[CAL[START - 7]]                                  # a whole session missing from the source
        self.assertFalse(regime.history_complete(rows))
        self.assertFalse(regime.complete("broken"))

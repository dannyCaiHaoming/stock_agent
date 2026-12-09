"""Daily Action List (design harness-daily.md section 3): admission, actions on real engine records, demotion.
No network: fake `verify`, temporary registries, scripted plugin panels."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from product.arena import accounts, clock
from product.daily import actions, binding as bd, official
from product.harness.registry import Registry
from product.harness.runner import InProcessDecider
from tests.harness_helpers import CFG, SCRIPT, days, flat, make_panel, set_bar

REPO = Path(__file__).resolve().parents[1]
GV = CFG["gate_version"]
S1A = json.loads((REPO / "evals/harness/strategies/s1a_earnings_follow/spec.json").read_text())


def factory(source, sector, etfs, capacity, **_):
    return InProcessDecider(SCRIPT, sector, etfs, capacity)


class Snapshot(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.path = self.root / "registry.jsonl"
        reg = Registry(self.path)
        for k in range(3):
            reg.append("note", GV, {"text": f"n{k}"})

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def ok(self, n=3, anchored=True):
        return lambda: {"ok": True, "registry": {"ok": True, "lines": n, "anchored": anchored}}

    def test_trusted_and_untrusted(self):
        snap = bd.trusted_snapshot(self.path, self.ok())
        self.assertEqual((snap["lines"], len(snap["entries"])), (3, 3))
        with self.assertRaises(bd.Untrusted):
            bd.trusted_snapshot(self.root / "missing.jsonl", self.ok())
        with self.assertRaises(bd.Untrusted):
            bd.trusted_snapshot(self.path, self.ok(anchored=False))
        with self.assertRaises(bd.Untrusted):
            bd.trusted_snapshot(self.path, lambda: {"ok": False, "registry": {"ok": True, "lines": 3, "anchored": True}})

        def replace_last_line():
            lines = self.path.read_bytes().split(b"\n")
            row = json.loads(lines[-2])
            row["text"] = "forged"                                   # same line count, same seq and prev hash
            lines[-2] = json.dumps(row, sort_keys=True).encode()
            self.path.write_bytes(b"\n".join(lines))
            return {"ok": True, "registry": {"ok": True, "lines": 3, "anchored": True}}
        with self.assertRaises(bd.Untrusted) as ctx:
            bd.trusted_snapshot(self.path, replace_last_line)
        self.assertIn("REGISTRY_CHANGED_DURING_VERIFY", str(ctx.exception))


def entries(promos=(("2026-12-01T21:00:00Z", 1),), table=None, tamper_table=False, passed=True, mdd=0.2):
    table = table or {"2020": 0, "2025": 0}
    tsha = bd.table_sha(table)
    cand = {"trial_id": "T0999", "strategy_dir": "evals/harness/strategies/s1a_earnings_follow", "spec_sha256": "s",
            "plugin_sha256": "p", "params_table": dict(table, **({"2025": 1} if tamper_table else {})),
            "params_table_sha256": tsha, "dev_eval_seq": 10}
    out, seq = [], 1
    for ts, batch in promos:
        out += [{"seq": seq, "kind": "batch_seal", "gate_version": GV, "batch_no": batch, "candidates": [cand]},
                {"seq": seq + 1, "kind": "holdout_result", "gate_version": GV, "batch_no": batch,
                 "results": [{"trial_id": "T0999", "passed": passed, "public": {"max_drawdown": mdd}}]},
                {"seq": seq + 2, "kind": "promotion", "gate_version": GV, "ts": ts, "trial_id": "T0999",
                 "batch_no": batch, "spec_sha256": "s", "plugin_sha256": "p", "params_table_sha256": tsha}]
        seq += 3
    return out


def loader(files_ok=True):
    return lambda d: (S1A, "src", "s" if files_ok else "changed", "p")


class Bindings(unittest.TestCase):
    def test_valid_binding_derives_params_and_start(self):
        b, ex = bd.bindings(entries(), GV, loader())
        self.assertEqual(ex, [])
        self.assertEqual(len(b), 1)
        self.assertEqual(b[0]["params"]["reaction_threshold"], 0.05)
        self.assertEqual(b[0]["forward_start"], "2026-12-02")       # first regular open after 21:00Z on Dec 1
        self.assertEqual(b[0]["holdout_max_drawdown"], 0.2)

    def test_exclusions(self):
        self.assertEqual(bd.bindings([], GV, loader()), ([], []))
        _, ex = bd.bindings(entries(tamper_table=True), GV, loader())
        self.assertIn("PARAMS_TABLE_HASH", ex[0]["reasons"])
        _, ex = bd.bindings(entries(passed=False), GV, loader())
        self.assertIn("NO_PASSED_HOLDOUT_RESULT", ex[0]["reasons"])
        _, ex = bd.bindings(entries(), GV, loader(files_ok=False))
        self.assertEqual(ex[0]["reasons"], ["STRATEGY_FILES_CHANGED"])

    def test_same_trial_promoted_twice_founds_one_sleeve(self):
        b, _ = bd.bindings(entries(promos=(("2026-12-01T21:00:00Z", 1), ("2026-12-08T21:00:00Z", 2))), GV, loader())
        self.assertEqual(len(b), 1)
        self.assertEqual(b[0]["forward_start"], "2026-12-02")
        self.assertEqual(len(b[0]["later_promotions"]), 1)

    def test_book_is_compared_never_trusted(self):
        b = bd.bindings(entries(), GV, loader())[0][0]
        good = {"kind": "official", "trial_id": "T0999", "promotion_seq": b["promotion_seq"],
                "forward_start": b["forward_start"], "params": b["params"],
                "params_table_sha256": b["params_table_sha256"], "code": bd.official_code(), "impl_sha256": "i"}
        self.assertEqual(bd.book_problems(b, good, "i"), [])
        self.assertIn("BOOK_PARAMS", bd.book_problems(b, good | {"params": {**b["params"], "reaction_threshold": 0.9}},
                                                      "i"))
        self.assertIn("BOOK_IDENTITY", bd.book_problems(b, good | {"kind": "research"}, "i"))   # a renamed research book
        self.assertIn("BOOK_START", bd.book_problems(b, good | {"forward_start": "2026-12-01"}, "i"))
        self.assertEqual(bd.book_problems(b, None, "i"), ["OFFICIAL_BOOK_MISSING"])


T = 40
D = days(T)
SPEC = {"strategy_id": "daily_test", "version": 1, "mechanism_hypothesis": {"mechanism_class": "earnings_repricing"},
        "universe_scope": {"min_price": 5, "min_adv_usd": 5e6, "min_history": 1, "etf_trades": False},
        "position_and_hedge_policy": {"direction": "long", "risk_per_trade": 0.01, "max_positions": 1,
                                      "max_per_sector": 1, "max_position_weight": 0.25, "long_cap": 1.0,
                                      "short_cap": 0.0, "gross_cap": 1.0, "net_range": [0.0, 1.0], "hedge": None},
        "exit_and_stop_geometry": {"stop_mode": "close", "hard_stop_R": 2, "max_hold_sessions": 6, "manage": False},
        "entry_mechanism": {"max_gap_pct": None}}


def swap_records():
    """AAA long from D[21]; its close breaks the stop on D[25] (exit pending) while BBB is queued the same evening:
    one out, one in with max_positions = 1."""
    a, b = flat(T, 100.0), flat(T, 100.0)
    set_bar(a, 25, 100.0, 100.5, 93.5, 94.0)
    p = make_panel(T, {"AAA": a, "BBB": b}, sectors={"AAA": "XLK", "BBB": "XLF"})
    params = {"script": [{"day": D[21], "ticker": "AAA", "side": "long", "stop": 95.0},
                         {"day": D[25], "ticker": "BBB", "side": "long", "stop": 95.0}]}
    _, rec = accounts.official(p, SPEC, SCRIPT, CFG, params, 20, 34, factory)
    return p, {r["day"]: {"day": r["day"], "official": r} for r in rec}


class Actions(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel, cls.rec = swap_records()
        cls.b = {"trial_id": "T0999", "spec": SPEC}

    def sleeve(self, day):
        return actions.build_sleeve(self.b, self.rec[day], "next", 1_000_000)

    def test_one_out_one_in_is_listed_and_passes(self):
        s = self.sleeve(D[25])
        kinds = {(a["action"], a["ticker"]) for a in s["actions"]}
        self.assertEqual(kinds, {("EXIT", "AAA"), ("BUY", "BBB")})
        problems, _ = actions.check_sleeve(s, self.rec[D[25]], SPEC, self.panel.sector)
        self.assertEqual(problems, [])
        self.assertEqual(actions.reconcile(s, self.rec[D[26]]), [])

    def test_tampered_lists_are_caught(self):
        base = self.sleeve(D[24])                                     # AAA held
        hold = next(a for a in base["actions"] if a["ticker"] == "AAA")
        self.assertEqual(hold["action"], "HOLD")
        wrong_stop = json.loads(json.dumps(base))
        next(a for a in wrong_stop["actions"] if a["ticker"] == "AAA")["stop"] = 59.0
        self.assertTrue(any(p.startswith("FIELD_MISMATCH") for p in actions.check_sleeve(
            wrong_stop, self.rec[D[24]], SPEC, self.panel.sector)[0]))
        dup = json.loads(json.dumps(base))
        dup["actions"].append(dict(dup["actions"][0]))
        self.assertIn("DUPLICATE_ACTION", actions.check_sleeve(dup, self.rec[D[24]], SPEC, self.panel.sector)[0])
        swap = self.sleeve(D[25])
        missing = json.loads(json.dumps(swap))
        missing["actions"] = [a for a in missing["actions"] if a["action"] != "BUY"]
        self.assertTrue(any(p.startswith("MISSING") for p in actions.check_sleeve(
            missing, self.rec[D[25]], SPEC, self.panel.sector)[0]))
        fake = json.loads(json.dumps(swap))
        next(a for a in fake["actions"] if a["action"] == "BUY")["signal_id"] = "deadbeef"
        self.assertTrue(any(p.startswith("OPEN_UNRECONCILED") for p in actions.reconcile(fake, self.rec[D[26]])))

    def test_expiry_and_its_reconciliation(self):
        # BBB filled at D[26] (held counts the entry session); max_hold 6 -> held 5 at D[30], time exit at D[31] close
        s = self.sleeve(D[30])
        exp = [a for a in s["actions"] if a["ticker"] == "BBB"]
        self.assertEqual(exp[0]["action"], "EXPIRE")
        self.assertEqual(actions.reconcile(s, self.rec[D[31]]), [])
        hold_claim = json.loads(json.dumps(s))
        hold_claim["actions"][0]["action"] = "HOLD"
        self.assertIn("HOLD_EXPIRED: BBB", actions.reconcile(hold_claim, self.rec[D[31]]))
        self.assertTrue(any(p.startswith("FIELD_MISMATCH") for p in actions.check_sleeve(
            hold_claim, self.rec[D[30]], SPEC, self.panel.sector)[0]))

    def test_new_opening_capacity(self):
        rec = json.loads(json.dumps(self.rec[D[25]]))
        rec["official"]["pending"][0]["shares"] *= 3                  # 75% of equity in one name
        s = actions.build_sleeve(self.b, rec, "next", 1_000_000)
        self.assertTrue(any(p.startswith("WEIGHT") for p in actions.check_sleeve(s, rec, SPEC, self.panel.sector)[0]))
        md = actions.render_md({"decision_day": D[25], "exec_day": "next", "registry": {"lines": 1, "sha256": "x" * 64},
                                "promotions": 1, "sleeves": [s], "excluded": [], "warnings": []})
        self.assertIn("| BUY | BBB |", md)


class Demotion(unittest.TestCase):
    B = {"forward_start": "2026-11-02", "holdout_max_drawdown": 0.2}

    def at(self, day, hours=3):
        _, early = clock.sessions(day, day)
        return clock.close_utc(day, early) + timedelta(hours=hours)

    def rows(self, spec):
        return [{"day": d, "official": {"equity": eq}, "appended_at": clock.to_ms(self.at(when))}
                for d, eq, when in spec]

    def test_stall_rules(self):
        mon, tue, wed, thu = "2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"
        on_time = self.rows([(mon, 1e6, mon), (tue, 1e6, tue), (wed, 1e6, wed)])
        self.assertEqual(official.demotion(self.B, on_time, self.at(wed), 1e6), [])
        backfilled = self.rows([(mon, 1e6, wed), (tue, 1e6, wed), (wed, 1e6, wed)])
        self.assertTrue(any(r.startswith("STALL_HISTORY") for r in official.demotion(self.B, backfilled,
                                                                                     self.at(thu), 1e6)))
        two_late = self.rows([(mon, 1e6, mon), (tue, 1e6, wed), (wed, 1e6, wed)])
        self.assertEqual(official.demotion(self.B, two_late, self.at(wed), 1e6), [])
        stalled = self.rows([(mon, 1e6, mon)])
        self.assertTrue(any(r.startswith("STALL_NOW") for r in official.demotion(self.B, stalled, self.at(thu), 1e6)))
        self.assertEqual(official.demotion(self.B, self.rows([(tue, 1e6, tue)]), self.at(tue), 1e6), ["LEDGER_GAP"])

    def test_thanksgiving_is_not_a_session(self):
        wed, fri = "2026-11-25", "2026-11-27"
        due = official.due_sessions(wed, self.at(fri))
        self.assertEqual(due, [wed, fri])

    def test_drawdown_threshold(self):
        d = "2026-11-02"
        at_limit = self.rows([(d, 0.70e6, d)])                       # 30% = min(35%, 1.5 x 20%)
        self.assertEqual(official.demotion(self.B, at_limit, self.at(d), 1e6), [])
        beyond = self.rows([(d, 0.699e6, d)])
        self.assertTrue(any(r.startswith("DRAWDOWN") for r in official.demotion(self.B, beyond, self.at(d), 1e6)))
        no_h = dict(self.B, holdout_max_drawdown=None)
        self.assertEqual(official.demotion(no_h, self.rows([(d, 0.66e6, d)]), self.at(d), 1e6), [])   # cap 35%


if __name__ == "__main__":
    unittest.main()

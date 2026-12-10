"""Gate v2: D2 trimmed mean and Calmar, D3 bound from the budget, D7 year concentration, D9 stock trades, tiers,
current promotion state, holdout H5 on stocks. Design: harness-v2-core.md section 3.8."""

from __future__ import annotations

import json
import unittest

from product.harness_v2 import gate as g

CFG = json.load(open("evals/harness/gate-v2.json"))
YEARS = [str(y) for y in CFG["gate_years"]]


def res_fixture(**kw):
    per_year = {y: {"excess_spy": e, "return": 0.1} for y, e in zip(YEARS, kw.get("excess", [0.05, 0.04, 0.03, 0.06, 0.02, -0.01]))}
    m = {"per_year": per_year, "active_monthly": kw.get("active", [0.002] * 72), "mean_return": 0.12,
         "max_drawdown": kw.get("dd", 0.2)}
    r = {"n": 300, "mean_R": 0.4, "payoff": 2.0, "beyond_minus2R": 0.01, "worst_loss_pct_equity": 0.02}
    r.update(kw.get("r", {}))
    c = {"p": kw.get("p", 0.001), "coverage": 0.95, "mean_diff": kw.get("mean_diff", 0.3), "active_months": 60,
         "paired": 300, "t": 3.5}
    r_all = dict(r)
    r_all.update(kw.get("r_all", {}))
    return {"metrics": m, "r_stock": r, "r_all": r_all, "control": c, "hold": {"mean_return": 0.05},
            "calmar": {"strategy": kw.get("calmar", 0.8), "spy": 0.44}, "stress": {"mean_excess_spy": 0.02},
            "stock_trades_per_year": kw.get("tpy", {y: 30 for y in YEARS}), "unsettled": False,
            "corporate_action_unparsed": [], "hedge_invariant": kw.get("hedge_invariant", False)}


PROBE = {"mismatches": 0, "checked": 30}


class D2(unittest.TestCase):
    def test_trimmed_mean_needs_all_72_months(self):
        self.assertIsNone(g.trimmed_mean([0.01] * 71, 72, 3))
        self.assertIsNone(g.trimmed_mean([0.01] * 71 + [float("nan")], 72, 3))
        xs = [0.0] * 66 + [1.0, 1.0, 1.0, -1.0, -1.0, -1.0]
        self.assertEqual(g.trimmed_mean(xs, 72, 3), 0.0)          # 3 largest and 3 smallest dropped -> 66 zeros
        xs2 = [0.001] * 66 + [-0.5] * 6                          # six crashes: three are kept
        self.assertLess(g.trimmed_mean(xs2, 72, 3), 0.0)

    def test_calmar_zero_drawdown_is_undecidable(self):
        self.assertIsNone(g.calmar(0.1, 0.0))
        self.assertAlmostEqual(g.calmar(0.1, 0.2), 0.5)

    def test_d2_passes_and_fails(self):
        self.assertTrue(g.dev_gate(res_fixture(), CFG, probe=PROBE)["D2"]["pass"])
        self.assertFalse(g.dev_gate(res_fixture(calmar=0.43), CFG, probe=PROBE)["D2"]["pass"])
        out = g.dev_gate(res_fixture(active=[0.01] * 60), CFG, probe=PROBE)["D2"]
        self.assertTrue(out["undecidable"])


class D3(unittest.TestCase):
    def test_bound_from_budget(self):
        self.assertEqual(g.d3_p_max(CFG), 0.05 / 15)
        at = g.dev_gate(res_fixture(p=0.05 / 15), CFG, probe=PROBE)["D3"]["pass"]
        above = g.dev_gate(res_fixture(p=0.05 / 15 + 1e-12), CFG, probe=PROBE)["D3"]["pass"]
        self.assertTrue(at)
        self.assertFalse(above)
        self.assertFalse(g.dev_gate(res_fixture(mean_diff=0.0), CFG, probe=PROBE)["D3"]["pass"])


class D7(unittest.TestCase):
    def test_year_concentration(self):
        ok, d = g.year_concentration([0.5, 0.25, 0.25, 0.0, 0.0, 0.0], 6, 0.5)
        self.assertTrue(ok)                                   # best = exactly half of the sum
        ok, _ = g.year_concentration([0.5001, 0.25, 0.25, 0.0, 0.0, 0.0], 6, 0.5)
        self.assertFalse(ok)
        ok, _ = g.year_concentration([0.1, 0.1, -0.3, 0.0, 0.0, 0.0], 6, 0.5)
        self.assertFalse(ok)                                  # sum <= 0
        ok, _ = g.year_concentration([0.6, 0.6, -0.3, 0.0, 0.0, 0.0], 6, 0.5)
        self.assertFalse(ok)                                  # a large negative year shrinks the sum: stricter
        ok, _ = g.year_concentration([0.1] * 5, 6, 0.5)
        self.assertIsNone(ok)                                 # a missing year is undecidable
        ok, _ = g.year_concentration([0.1] * 5 + [None], 6, 0.5)
        self.assertIsNone(ok)

    def test_t0020_like_profile_fails(self):
        # T0020's v1 excess: 86.7% of the sum came from 2024
        ex = [0.0969, -0.1748, 0.1324, 0.0361, 0.4795, -0.0171]
        self.assertFalse(g.dev_gate(res_fixture(excess=ex), CFG, probe=PROBE)["D7"]["pass"])


class D5D6AllTrades(unittest.TestCase):
    def test_etf_losses_count(self):
        # the stock subset is fine, the whole account (with ordinary ETF trades) is not
        bad = {"mean_R": -0.4, "payoff": 0.4, "worst_loss_pct_equity": 0.08}
        out = g.dev_gate(res_fixture(r_all=bad), CFG, probe=PROBE)
        self.assertFalse(out["D5"]["pass"])
        self.assertFalse(out["D6"]["pass"])
        self.assertNotEqual(out["tier"], "dev_qualified")


class D9D10Tiers(unittest.TestCase):
    def test_stock_trades_only(self):
        tpy = {y: 30 for y in YEARS}
        tpy["2021"] = 7
        self.assertFalse(g.dev_gate(res_fixture(tpy=tpy), CFG, probe=PROBE)["D9"]["pass"])

    def test_hedge_invariant_fails_d10(self):
        self.assertFalse(g.dev_gate(res_fixture(hedge_invariant=True), CFG, probe=PROBE)["D10"]["pass"])
        self.assertTrue(g.dev_gate(res_fixture(), CFG, probe=None)["D10"]["undecidable"])

    def test_tiers(self):
        self.assertEqual(g.dev_gate(res_fixture(), CFG, probe=PROBE)["tier"], "dev_qualified")
        # D3 fails at the budget bound but the plain pair test passes: research candidate only
        self.assertEqual(g.dev_gate(res_fixture(p=0.02), CFG, probe=PROBE)["tier"], "arena_candidate")
        self.assertEqual(g.dev_gate(res_fixture(p=0.2), CFG, probe=PROBE)["tier"], "dev")
        # D2 failing does not block the research tier, D7 failing does
        self.assertEqual(g.dev_gate(res_fixture(calmar=0.1), CFG, probe=PROBE)["tier"], "arena_candidate")
        ex = [0.0969, -0.1748, 0.1324, 0.0361, 0.4795, -0.0171]
        self.assertEqual(g.dev_gate(res_fixture(excess=ex), CFG, probe=PROBE)["tier"], "dev")


class PromotionState(unittest.TestCase):
    def test_latest_event_decides(self):
        gv = CFG["gate_version"]
        rows = [{"seq": 1, "kind": "promotion", "trial_id": "T0003", "gate_version": gv},
                {"seq": 2, "kind": "promotion", "trial_id": "T0005", "gate_version": gv},
                {"seq": 3, "kind": "demotion", "trial_id": "T0003", "gate_version": gv},
                {"seq": 4, "kind": "promotion", "trial_id": "T0009", "gate_version": "harness-gate-v1"}]
        now = g.promoted_now(rows, gv)
        self.assertEqual([e["trial_id"] for e in now], ["T0005"])
        self.assertEqual(g.current_status(rows, "T0003", gv)["kind"], "demotion")
        self.assertIsNone(g.current_status(rows, "T0009", gv))


class HoldoutGate(unittest.TestCase):
    def test_h5_uses_stock_trades_and_h0_sees_hedge_checks(self):
        h = {"metrics": {"mean_excess_spy": 0.05, "years_beating_spy": 5, "n_years": 6, "max_drawdown": 0.2},
             "r": {"n": 59, "mean_R": 0.3, "payoff": 2.0, "beyond_minus2R": 0.0},
             "control": {"p": 0.001, "coverage": 1.0, "mean_diff": 0.3, "active_months": 40},
             "unsettled": False, "corporate_action_unparsed": [], "hedge_invariant": False}
        out = g.holdout_gate(h, 0.4, CFG)
        self.assertFalse(out["H5"]["pass"])
        h["r"]["n"] = 60
        self.assertTrue(g.holdout_gate(h, 0.4, CFG)["passed"])
        h["hedge_invariant"] = True
        self.assertFalse(g.holdout_gate(h, 0.4, CFG)["H0"]["pass"])


if __name__ == "__main__":
    unittest.main()

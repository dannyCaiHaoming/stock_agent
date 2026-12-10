"""Sleeve C shadow-hedge ablation: base trades identical with and without the shadow legs; a C plugin that changes
manage() is caught as confounded; the sub-ledger never moves the base equity. Design: harness-v2-core.md 3.9."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from product.harness_v2 import evaluate as ev2
from product.harness_v2.runner import decider_factory
from tests.harness_fixtures import synthetic_panel
from tests.test_harness_v2_spec_host import v2_source, v2_spec

CFG = json.load(open("evals/harness/gate-v2.json"))
HEDGE = '''

def hedge(ctx):
    ms = ctx.market_state()
    if ms is None or ms.stock_above50 is None:
        return {}
    if ms.stock_above50 < ctx.params["breadth_floor"]:
        return {"SPY": -ctx.params["hedge_weight"]}
    return {}
'''


def specs():
    base = v2_spec()
    base["param_budget"]["fixed_params"]["breadth_floor"] = {"value": 0.5, "justification": "half the universe below its 50-session mean"}
    base["param_budget"]["fixed_params"]["hedge_weight"] = {"value": 0.5, "justification": "hedge half of the equity weight at most"}
    c = copy.deepcopy(base)
    c["sleeve"] = "C"
    c["base_trial"] = "T0001"
    c["mechanism_hypothesis"]["mechanism_class"] = "risk_regime_hedge"
    c["position_and_hedge_policy"]["hedge"] = {"instruments": ["SPY"], "max_ratio": 0.8, "rebalance_band": 0.05}
    c["position_and_hedge_policy"]["short_cap"] = 0.6
    return base, c


class Ablation(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel = synthetic_panel(n_stocks=14, seed=9, start="2018-06-01", end="2021-12-31")
        cls.cfg = dict(CFG, gate_years=[2020, 2021], report_years=[])

    def test_base_trades_identical_and_base_equity_untouched(self):
        base, c = specs()
        out = ev2.shadow_ablation(c, v2_source() + HEDGE, base, v2_source(), self.panel, self.cfg,
                                  table={"2020": 0, "2021": 0}, decider_factory=decider_factory(False), snap=None)
        self.assertFalse(out["confounded"])
        self.assertGreater(out["base_trades"], 0)
        self.assertGreater(out["hedge_days_share"], 0.0)          # the regime switch did turn the hedge on
        self.assertFalse(out["hedge_invariant"])
        for y, r in out["per_year"].items():
            self.assertIsNotNone(r["diff"], y)

    def test_changed_manage_is_confounded(self):
        base, c = specs()
        src_c = v2_source() + HEDGE + '''

def manage(ctx, pos):
    if pos.sessions_held >= 5:
        return Exit(reason="different")
    return None
'''
        src_c = src_c.replace("from product.harness_v2.api import Signal, StopClipOpen",
                              "from product.harness_v2.api import Exit, Signal, StopClipOpen")
        c["exit_and_stop_geometry"]["manage"] = True
        base2 = copy.deepcopy(base)
        base2["exit_and_stop_geometry"]["manage"] = True
        out = ev2.shadow_ablation(c, src_c, base2, v2_source(), self.panel, self.cfg,
                                  table={"2020": 0, "2021": 0}, decider_factory=decider_factory(False), snap=None)
        self.assertTrue(out["confounded"])
        self.assertEqual(out["status"], "ABLATION_CONFOUNDED")


if __name__ == "__main__":
    unittest.main()


class ShadowCapacityAndSplits(unittest.TestCase):
    """Gemini implementation confirmation, B3: combined caps on base + sub-ledger, splits of a hedge leg."""

    def _run(self, panel, pol, params, end):
        from product.harness_v2.data import Eligibility2
        from product.harness_v2.engine import Costs2, ShadowHedgeEngine
        from product.harness_v2.runner import InProcessDecider2
        from tests.harness_v2_helpers import CFG2, SCRIPT2
        elig = Eligibility2(panel, min_price=5, min_adv=5e6, min_history=1)
        dec = InProcessDecider2(SCRIPT2, panel.sector, sorted(panel.etfs), panel.T)
        eng = ShadowHedgeEngine(panel, elig, pol, Costs2.from_config(CFG2), dec, strategy_id="t", version=1,
                                params_by_version={0: params}, schedule=[(0, 0)], initial_equity=1_000_000)
        eng.run(0, end)
        return eng

    def test_combined_gross_cap_cuts_the_legs(self):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2
        d = days(40)
        p = make_panel(40, {"AAA": flat(40, 100.0), "BBB": flat(40, 100.0)})
        script = [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0},
                  {"day": d[25], "ticker": "BBB", "side": "long", "stop": 96.0}]
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=0.6,
                      max_position_weight=0.25, etf_min_history=1)
        eng = self._run(p, pol, {"script": script, "hedge": {"SPY": -0.25}}, 30)
        for row, srow in zip(eng.daily[22:], eng.shadow_daily[22:]):
            gross = row["long"] + row["short"] + abs(srow["hedge_net"])
            eq = row["equity"] + srow["shadow_equity"]
            self.assertLessEqual(gross, 0.6 * eq * (1 + 1e-6) + 2 * 100.0, row["t"])
        self.assertGreaterEqual(eng.notes.get("ABLATION_CUT", 0) + eng.notes.get("ABLATION_CAPACITY", 0), 1)

    def test_hedge_split_keeps_the_sub_ledger_continuous(self):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2
        d = days(40)
        p = make_panel(40, {"AAA": flat(40, 100.0)})
        p.data["SPY"]["split"][28] = 2.0
        for f in ("o", "h", "l", "c", "adj"):
            p.data["SPY"][f][28:] = p.data["SPY"][f][28:] / 2.0
        p._derive()
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, etf_min_history=1)
        eng = self._run(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}],
                                 "hedge": {"SPY": -0.1}}, 30)
        se = {r["t"]: r["shadow_equity"] for r in eng.shadow_daily}
        self.assertLess(abs(se[28] - se[27]), 500.0)          # no jump on the split day (only fees and borrow)
        self.assertFalse(eng.hedge_invariant_broken)


class CRegistrationRules(unittest.TestCase):
    """Gemini B4 / N2: sleeve C keeps its base's grid and adds only hedge_* fixed parameters."""

    def test_params_rule(self):
        from product.harness_v2.gatekeeper import c_params_problem
        from product.harness_v2.spec import validate_spec
        base = v2_spec()
        base["param_budget"]["fixed_params"]["breadth_floor"] = {"value": 0.5, "justification": "half the universe below its 50-session mean"}
        c = copy.deepcopy(base)
        c["sleeve"], c["base_trial"] = "C", "T0001"
        c["mechanism_hypothesis"]["mechanism_class"] = "risk_regime_hedge"
        c["position_and_hedge_policy"]["hedge"] = {"instruments": ["SPY"], "max_ratio": 0.8, "rebalance_band": 0.05}
        c["position_and_hedge_policy"]["short_cap"] = 0.6
        for k, v in (("hedge_weight", 0.4), ("hedge_min_dims", 2), ("hedge_etf", "QQQ")):
            c["param_budget"]["fixed_params"][k] = {"value": v, "justification": "fixed hedge setting, written before any run"}
        self.assertEqual(c_params_problem(base, c), "")
        self.assertEqual(len(c["param_budget"]["fixed_params"]) - len(base["param_budget"]["fixed_params"]), 3)
        validate_spec(c)                                                    # 9 fixed incl. 3 hedge_*: allowed for C
        c4 = copy.deepcopy(c)
        c4["param_budget"]["fixed_params"]["hedge_extra"] = {"value": 1, "justification": "one more than allowed here"}
        self.assertNotEqual(c_params_problem(base, c4), "")
        bad = copy.deepcopy(c)
        bad["param_budget"]["fixed_params"]["breadth_floor"]["value"] = 0.4
        self.assertIn("changed", c_params_problem(base, bad))
        other = copy.deepcopy(c)
        other["param_budget"]["fixed_params"]["vix_cut"] = {"value": 1, "justification": "not a hedge_ prefixed name"}
        self.assertNotEqual(c_params_problem(base, other), "")


class ShadowCheckpointTiming(unittest.TestCase):
    """Gemini final confirmation B1: combined-cap cuts never trade at the open on what the open revealed; no double
    cut; no false capacity flag for a full long base with short legs; a needed cut to zero is exact."""

    def _run(self, panel, pol, params, end):
        return ShadowCapacityAndSplits._run(self, panel, pol, params, end)

    def _world(self, aaa_open):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2, set_bar
        d = days(40)
        a = flat(40, 100.0)
        set_bar(a, 26, aaa_open, aaa_open, aaa_open, aaa_open)       # the base gaps (or not) at the open of 26
        p = make_panel(40, {"AAA": a})
        p.data["SPY"]["c"][26] = 120.0
        p.data["SPY"]["h"][26] = 120.0
        p.data["SPY"]["adj"][26] = 120.0
        p._derive()
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=0.52,
                      max_position_weight=0.25, stop_mode="close", etf_min_history=1)
        return self._run(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0}],
                                  "hedge": {"SPY": -0.25}}, 26)

    def test_no_open_trade_on_what_the_open_revealed(self):
        w_up, w_flat = self._world(130.0), self._world(100.0)
        o_up = next(r for r in w_up.hedge_log if r["t"] == 26 and r["point"] == "open")
        o_flat = next(r for r in w_flat.hedge_log if r["t"] == 26 and r["point"] == "open")
        self.assertEqual(o_up["legs"], o_flat["legs"])           # same holdings at the open in both worlds
        self.assertTrue(o_up["moc"])                              # the gap-up's excess is cut ...
        self.assertEqual(-w_up.hedges["SPY"].shares, o_up["after_moc"]["SPY"])   # ... once, at the close
        self.assertGreater(-o_up["legs"]["SPY"] - w_up.hedges["SPY"].shares, 0)
        self.assertEqual(o_flat["moc"], [])                        # nothing revealed at the flat open, no cut

    def test_full_long_base_with_short_legs_is_no_capacity_case(self):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2
        d = days(40)
        names = ["AAA", "BBB", "CCC", "DDD"]
        p = make_panel(40, {k: flat(40, 100.0) for k in names})
        script = [{"day": d[21], "ticker": k, "side": "long", "stop": 99.0} for k in names]
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=1.5, long_cap=1.0,
                      short_cap=0.5, risk_per_trade=0.02, max_position_weight=0.25, etf_min_history=1)
        eng = self._run(p, pol, {"script": script, "hedge": {"SPY": -0.3}}, 30)
        self.assertEqual(eng.notes.get("ABLATION_CAPACITY", 0), 0)
        self.assertEqual(eng.notes.get("ABLATION_CUT", 0), 0)
        self.assertIn("SPY", eng.hedges)

    def test_cut_to_zero_is_exact_and_flags_only_when_zero_is_not_enough(self):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2
        d = days(40)
        p = make_panel(40, {"AAA": flat(40, 100.0), "BBB": flat(40, 100.0)})
        script = [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0},
                  {"day": d[25], "ticker": "BBB", "side": "long", "stop": 96.0}]
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=0.5,
                      max_position_weight=0.25, etf_min_history=1)
        eng = self._run(p, pol, {"script": script, "hedge": {"SPY": -0.25}}, 30)
        self.assertNotIn("SPY", eng.hedges)                       # base alone uses the whole gross cap
        self.assertFalse(eng.ablation_capacity)
        pol2 = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=0.4,
                       max_position_weight=0.25, etf_min_history=1)
        eng2 = self._run(p, pol2, {"script": script, "hedge": {"SPY": -0.25}}, 30)
        self.assertNotIn("SPY", eng2.hedges)                      # no leg fits: zero legs, and that is no failure
        self.assertFalse(eng2.ablation_capacity)


class ShadowExitCash(unittest.TestCase):
    """Gemini r4 B1: base positions removed from the exposure (time exits, pending exits) or queued entries counted
    in it carry their cash into the combined equity; a healthy account is neither flagged nor cut."""

    def _run(self, panel, pol, params, end):
        return ShadowCapacityAndSplits._run(self, panel, pol, params, end)

    def _longs(self, entry_days, **kw):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2
        d = days(40)
        names = ["AAA", "BBB", "CCC", "DDD"]
        stocks = {k: flat(40, 100.0) for k in names}
        for k in kw.pop("drop", ()):
            for i in range(25, 40):
                stocks[k]["o"][i] = stocks[k]["h"][i] = stocks[k]["l"][i] = stocks[k]["c"][i] = stocks[k]["adj"][i] = 95.0
        p = make_panel(40, stocks)
        script = [{"day": d[day], "ticker": k, "side": "long", "stop": 96.0 if kw.get("close_stop") else 99.0}
                  for k, day in zip(names, entry_days)]
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=1.5, long_cap=1.0,
                      short_cap=0.5, risk_per_trade=0.02, max_position_weight=0.25, etf_min_history=1,
                      max_hold=kw.get("max_hold", 60), stop_mode="close" if kw.get("close_stop") else "hybrid")
        return self._run(p, pol, {"script": script, "hedge": {"SPY": -0.3}}, 32)

    def _clean(self, eng):
        self.assertFalse(eng.ablation_capacity)
        self.assertEqual(eng.notes.get("ABLATION_CAPACITY", 0), 0)
        self.assertEqual(eng.notes.get("ABLATION_CUT", 0), 0)
        self.assertEqual(eng.cut_days, [])

    def test_full_long_base_all_expiring(self):
        eng = self._longs([21, 21, 21, 21], max_hold=5)
        self.assertTrue(any(r.get("point") == "open" for r in eng.hedge_log))
        self.assertGreater(len(eng.closed), 0)
        self._clean(eng)

    def test_partial_expiry_keeps_the_valid_short_leg(self):
        eng = self._longs([21, 21, 21, 24], max_hold=5)
        self._clean(eng)

    def test_all_pending_close_stops(self):
        eng = self._longs([21, 21, 21, 21], close_stop=True, drop=("AAA", "BBB", "CCC", "DDD"))
        self.assertTrue(any(p.exit_reason for p in eng.closed))
        self._clean(eng)

    def test_short_base_with_queued_shorts_keeps_the_long_leg(self):
        from tests.harness_v2_helpers import days, flat, make_panel, policy2
        d = days(40)
        names = ["AAA", "BBB", "CCC", "DDD"]
        p = make_panel(40, {k: flat(40, 100.0) for k in names})
        script = [{"day": d[21], "ticker": "AAA", "side": "short", "stop": 101.0}] + \
                 [{"day": d[24], "ticker": k, "side": "short", "stop": 101.0} for k in names[1:]]
        pol = policy2(direction="short", hedge_instruments=("SPY",), hedge_max_ratio=1.0, gross_cap=1.5, long_cap=0.5,
                      short_cap=1.0, net_lo=-1.0, net_hi=0.5, risk_per_trade=0.02, max_position_weight=0.25,
                      etf_min_history=1)
        eng = self._run(p, pol, {"script": script, "hedge": {"SPY": 0.2}}, 30)
        self.assertIn("SPY", eng.hedges)
        self.assertGreater(eng.hedges["SPY"].side, 0)
        self._clean(eng)

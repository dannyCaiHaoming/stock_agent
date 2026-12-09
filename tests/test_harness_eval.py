"""Evaluation driver and statistics: continuous-account walk-forward, gate-cut invariance, controls, hold account,
DSR and Newey-West numbers, undecidable gates. Design: harness-core.md sections 3.7-3.8, 5."""

from __future__ import annotations

import copy
import json
import math
import unittest
from pathlib import Path

from product.harness import harness_eval as he
from product.harness import promotion_gate as pg
from product.harness import stats
from product.harness.runner import InProcessDecider
from product.harness.spec import validate_strategy
from tests.harness_fixtures import synthetic_panel

CFG = he.load_config()
S1A = Path("evals/harness/strategies/s1a_earnings_follow")


class Statistics(unittest.TestCase):
    def test_student_t_tail(self):
        self.assertAlmostEqual(stats.t_sf(2.0, 10), 0.036694, places=5)
        self.assertAlmostEqual(stats.t_sf(1.96, 10000), 0.025, places=3)
        self.assertAlmostEqual(stats.t_sf(-1.0, 5), 1 - stats.t_sf(1.0, 5), places=12)

    def test_dsr_reduces_to_psr_for_one_trial(self):
        x = [0.01 * math.sin(k) + 0.004 for k in range(72)]
        d = stats.deflated_sharpe(x, 1, [])
        self.assertEqual(d["sr0"], 0.0)
        z = d["sr"] * math.sqrt(71) / math.sqrt(1 - d["skew"] * d["sr"] + (d["kurtosis"] - 1) / 4 * d["sr"] ** 2)
        self.assertAlmostEqual(d["dsr"], stats._N.cdf(z), places=12)
        more = stats.deflated_sharpe(x, 50, [0.1, -0.1, 0.2])
        self.assertLess(more["dsr"], d["dsr"])                   # more trials -> deflated
        self.assertGreaterEqual(more["variance"], 1 / 72)        # variance floor
        self.assertIsNone(stats.deflated_sharpe(x[:40], 1, [])["dsr"])   # T < 60 -> undecidable

    def test_newey_west_matches_hand_calc(self):
        x = [1.0, -0.5, 0.0, 2.0, 0.5, -1.0, 1.5, 0.0]
        m = sum(x) / len(x)
        e = [v - m for v in x]
        lrv = sum(v * v for v in e) / 8
        for L in (1, 2, 3):
            w = 1 - L / 4
            lrv += 2 * w * sum(e[i] * e[i - L] for i in range(L, 8)) / 8
        out = stats.newey_west_test(x, lags=3, min_months=1)
        self.assertAlmostEqual(out["t"], m / math.sqrt(lrv / 8), places=12)
        self.assertAlmostEqual(out["p"], stats.t_sf(out["t"], 7), places=12)


class Driver(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel = synthetic_panel(n_stocks=16, seed=5)
        cls.spec, cls.src = validate_strategy(S1A)

    def test_gate_metrics_ignore_data_after_the_cut(self):
        res = he.evaluate(self.spec, self.src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        cut = he.last_index_on_or_before(self.panel, CFG["gate_cut"])
        res2 = he.evaluate(self.spec, self.src, self.panel.truncated(cut), CFG, decider_factory=InProcessDecider,
                           report=False)
        self.assertEqual(res["metrics"]["active_monthly"], res2["metrics"]["active_monthly"])
        self.assertEqual(res["r"], res2["r"])
        self.assertEqual(res["control"], res2["control"])
        self.assertEqual(res["panel_fingerprint"], res2["panel_fingerprint"])
        self.assertTrue(all(t["entry"] >= "2020-01-01" for t in res["trades"]))
        self.assertGreaterEqual(res["r"]["marked"], 0)

    def test_walk_forward_one_continuous_account(self):
        spec = copy.deepcopy(self.spec)
        fixed = spec["param_budget"]["fixed_params"]
        del fixed["reaction_threshold"]
        spec["param_budget"]["free_params"] = {"reaction_threshold": {"grid": [0.03, 0.08]}}
        res = he.evaluate(spec, self.src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        table = res["params_table"]
        self.assertEqual(sorted(table), [str(y) for y in CFG["gate_years"]])
        self.assertEqual(len(res["combo_monthly_sr"]), 2)
        versions = {t["params_version"] for t in res["trades"]}
        self.assertTrue(versions <= {0, 1})
        # every trade uses the version of the year it was decided in
        for t in res["trades"]:
            self.assertEqual(t["params_version"], table[t["entry"][:4]] if t["entry"][:4] in table else t["params_version"])

    def test_h2_base_is_stock_trades_only(self):
        # astra round 4: a mixed account (stocks + ETF trades + marked positions) -> the sealed H2 base is the mean
        # net R of the stock-issuer trades, marked included, ETF trades excluded
        spec = copy.deepcopy(self.spec)
        spec["universe_scope"]["etf_trades"] = ["XLK", "XLF", "XLV", "XLE"]
        spec["exit_and_stop_geometry"]["max_hold_sessions"] = 120          # positions still open at the cut
        spec["exit_and_stop_geometry"]["hard_stop_R"] = 4
        src = self.src.replace(
            "        out.append(Signal(ticker=ticker, side=\"long\", stop=stop, priority=float(reaction), tag=\"earnings_follow\"))",
            "        out.append(Signal(ticker=ticker, side=\"long\", stop=stop, priority=float(reaction), tag=\"earnings_follow\"))\n"
            "        etf = ctx.sector_of(ticker)\n"
            "        if etf in tradable:\n"
            "            eb = ctx.etf_bars(etf, 1)\n"
            "            s2 = ctx.sigma(etf, window)\n"
            "            if s2 is not None and len(eb) == 1:\n"
            "                out.append(Signal(ticker=etf, side=\"long\", stop=StopClipOpen(raw=float(eb.low[-1]), sigma=s2, lo=1, hi=2), priority=0.0, tag=\"etf\"))")
        self.assertNotEqual(src, self.src)
        res = he.evaluate(spec, src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        etf_trades = [t for t in res["trades"] if t["ticker"] in self.panel.etfs]
        stock_trades = [t for t in res["trades"] if t["ticker"] not in self.panel.etfs]
        self.assertTrue(etf_trades and stock_trades)
        self.assertTrue(any(t["status"] == "marked" for t in res["trades"]))
        rs = [t["R"] for t in stock_trades if t["R"] is not None]
        self.assertAlmostEqual(res["r_stock"]["mean_R"], sum(rs) / len(rs), places=12)
        self.assertEqual(res["r_stock"]["n"], len(rs))
        self.assertNotAlmostEqual(res["r"]["mean_R"], res["r_stock"]["mean_R"], places=6)   # dev "r" keeps ETFs (D5)

    def test_controls_are_deterministic_and_paired(self):
        res = he.evaluate(self.spec, self.src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        res2 = he.evaluate(self.spec, self.src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        self.assertEqual(res["control_pairs"], res2["control_pairs"])
        paired = [p for p in res["control_pairs"] if p["paired"]]
        self.assertTrue(paired)
        for p in paired:
            self.assertEqual(len(p["control_R"]), CFG["controls"]["draws"])
            self.assertAlmostEqual(p["diff"], p["orig_R"] - sum(p["control_R"]) / len(p["control_R"]))
        self.assertIsNotNone(res["hold"]["mean_return"])

    def test_controls_use_the_same_manage_rule(self):
        spec = copy.deepcopy(self.spec)
        spec["exit_and_stop_geometry"]["manage"] = True
        src = self.src + "\n\ndef manage(ctx, pos):\n    if pos.sessions_held >= 2:\n        from_api = Exit\n        return from_api('hold_cap')\n    return None\n"
        src = src.replace("from product.harness.api import Signal, StopClipOpen", "from product.harness.api import Exit, Signal, StopClipOpen")
        res = he.evaluate(spec, src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        held = {t["held"] for t in res["trades"] if t["status"] == "closed"}
        self.assertTrue(held and max(held) <= 3)
        base = he.evaluate(self.spec, self.src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        self.assertNotEqual([p.get("control_R") for p in res["control_pairs"]],
                            [p.get("control_R") for p in base["control_pairs"]])

    def test_undecidable_fails(self):
        res = he.evaluate(self.spec, self.src, self.panel, CFG, decider_factory=InProcessDecider, report=False)
        g = pg.dev_gate(res, CFG, n_trials=1, trial_srs=[], probe=None)
        self.assertTrue(g["D10"]["undecidable"])
        self.assertFalse(g["D10"]["pass"])
        self.assertFalse(g["passed"])


class ControlAcrossSplit(unittest.TestCase):
    """Gemini implementation audit B, B5: a replacement order meets the same split conversion as the engine's."""

    def test_control_order_converted_by_next_day_split(self):
        import numpy as np
        from product.harness.engine import scale_stop
        from tests.harness_helpers import CFG, SCRIPT, days, make_panel, policy, run
        T = 40
        rng = np.random.default_rng(4)

        def walk():
            c = 100 * np.cumprod(1 + 0.01 * rng.standard_normal(T))
            return {"o": c.copy(), "h": c * 1.01, "l": c * 0.99, "c": c.copy(), "adj": c.copy(),
                    "v": np.full(T, 1e7), "div": np.zeros(T), "split": np.ones(T)}
        a, c0 = walk(), walk()
        for f in ("o", "h", "l", "c", "adj"):
            c0[f][22:] = c0[f][22:] / 2                # 2:1 split effective at session 22
        c0["adj"][:22] = c0["adj"][:22] / 2
        c0["split"][22] = 2.0
        p = make_panel(T, {"AAA": a, "C0": c0})
        d = days(T)
        stop = float(a["c"][21]) * 0.97
        eng = run(p, policy(max_hold=10), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": stop}]})
        od = next(o for o in eng.order_log if o["ticker"] == "AAA")
        sig = he._sigma(p, "AAA", 21)
        path = {row["t"]: row["equity"] for row in eng.daily}
        ce = he._control_open(p, eng, CFG, eng.pol, eng.costs, od, "C0", 21, T - 1, sig, path)
        self.assertIsNotNone(ce)                       # was None before: the unconverted stop sat above the open
        pos = ce.positions["C0"]
        self.assertLess(pos.initial_stop, float(c0["o"][22]))
        self.assertGreater(pos.shares, 0)


class HoldAccountSuspension(unittest.TestCase):
    """Design section 3.7: a holding without a price on the rebalance day stays frozen; no cash is released."""

    def _run(self, gap_start: int, gap_len: int, resume_px: float):
        import numpy as np
        from datetime import date
        from product.harness.data import Eligibility, Panel
        from tests.harness_helpers import CFG, days, flat
        cal = days(330, start=date(2020, 11, 2))
        r2 = next(i for i, d in enumerate(cal) if d[:4] == "2022")
        a, b = flat(330, 50.0, vol=1e7), flat(330, 50.0, vol=1e7)        # $500M a day: 12 bps
        lo, hi = r2 + gap_start, r2 + gap_start + gap_len
        for f in ("o", "h", "l", "c", "adj"):
            b[f][lo:hi] = np.nan
            b[f][hi:] = resume_px
        etfs = {"SPY", "BIL", "XLK"}
        data = {"AAA": a, "BBB": b, **{e: flat(330, 100.0, vol=1e9) for e in etfs}}
        p = Panel(cal, data, {"AAA": "XLK", "BBB": "XLK", **{e: e for e in etfs}}, etfs, {"AAA": [], "BBB": []}, set(),
                  "test", {})
        elig = Eligibility(p, min_price=5, min_adv=5e6, min_history=1)
        return p, r2, he.hold_account(p, elig, CFG, [2021, 2022])

    def test_frozen_through_rebalance(self):
        p, r2, out = self._run(-5, 10, 25.0)
        self.assertFalse(out["unsettled"])
        k = 1.0012                                   # 12 bps on entry
        n1 = math.floor(500_000 / (50 * k))          # 9,988 shares each at the 2021 rebalance
        cash = 1_000_000 - 2 * n1 * 50 * k
        eq_2021 = cash + 2 * n1 * 50                 # BBB valued at its last price, 50
        cash += n1 * 50 * (1 - 0.0012)               # 2022: AAA sold at the open; BBB has no price -> frozen
        n2 = math.floor(cash / (50 * k))             # all of the cash back into AAA (BBB is not a new name)
        cash -= n2 * 50 * k
        eq_2022 = cash + n2 * 50 + n1 * 25.0         # BBB resumes at 25 and is still held
        self.assertAlmostEqual(out["per_year"]["2022"], eq_2022 / eq_2021 - 1, places=12)

    def test_stale_over_limit_or_at_end_is_unsettled(self):
        _, _, out = self._run(-5, 25, 50.0)
        self.assertTrue(out["unsettled"])
        self.assertIsNone(out["mean_return"])
        _, _, out = self._run(10, 400, 50.0)        # 15 sessions, suspended until the end of the panel
        self.assertTrue(out["unsettled"])


if __name__ == "__main__":
    unittest.main()

"""A split and a dividend after session t change nothing up to t: plugin input, eligibility, cost tier, orders, equity.
Design: harness-core.md section 3.4."""

from __future__ import annotations

import unittest

import numpy as np

from product.harness.data import Eligibility, Panel, day_payload
from product.harness.engine import Costs, Engine
from product.harness.runner import InProcessDecider
from tests.harness_helpers import CFG, SCRIPT, days, flat, policy

T = 60
CUT = 40


def build(future_actions: bool) -> Panel:
    rng = np.random.default_rng(11)
    c = 100 * np.cumprod(1 + 0.01 * rng.standard_normal(T))
    a = {"o": c * 0.999, "h": c * 1.01, "l": c * 0.99, "c": c.copy(), "adj": c.copy(), "v": np.full(T, 1e7),
         "div": np.zeros(T), "split": np.ones(T)}
    if future_actions:
        # Yahoo-style: after the 2:1 split at 45 the actual prices halve; the dividend of $1 at 50 scales every
        # earlier adj_close by (1 - 1/close_49); the split scales earlier adj_close by 1/2. Actual prices before
        # 45 are unchanged.
        for f in ("o", "h", "l", "c"):
            a[f][45:] = a[f][45:] / 2
        a["split"][45] = 2.0
        a["div"][50] = 1.0
        adj = a["c"].copy()
        adj[:50] *= 1 - 1.0 / a["c"][49]
        adj[:45] /= 2
        a["adj"] = adj
    cal = days(T)
    data = {"AAA": a, "SPY": flat(T, 100.0, 1e9), "BIL": flat(T, 100.0, 1e9), "XLK": flat(T, 100.0, 1e9)}
    sector = {"AAA": "XLK", "SPY": "SPY", "BIL": "BIL", "XLK": "XLK"}
    return Panel(cal, data, sector, {"SPY", "BIL", "XLK"}, {"AAA": []}, set(), "test", {})


class FutureCorporateActions(unittest.TestCase):
    def test_nothing_before_t_changes(self):
        p0, p1 = build(False), build(True)
        e0 = Eligibility(p0, min_price=5, min_adv=5e6, min_history=1)
        e1 = Eligibility(p1, min_price=5, min_adv=5e6, min_history=1)
        for t in range(CUT + 1):
            x, y = day_payload(p0, e0, t), day_payload(p1, e1, t)
            self.assertEqual(x["universe"], y["universe"])
            for tk in x["bars"]:
                np.testing.assert_allclose(np.array(x["bars"][tk], dtype=float), np.array(y["bars"][tk], dtype=float),
                                           rtol=1e-12)
        d = days(T)
        params = {"script": [{"day": d[30], "ticker": "AAA", "side": "long", "stop": float(p0.data["AAA"]["c"][30] * 0.95)}]}
        runs = []
        for p, e in ((p0, e0), (p1, e1)):
            dec = InProcessDecider(SCRIPT, p.sector, sorted(p.etfs), p.T)
            eng = Engine(p, e, policy(max_hold=5), Costs.from_config(CFG), dec, strategy_id="t", version=1,
                         params_by_version={0: params}, schedule=[(0, 0)], initial_equity=1_000_000)
            eng.run(25, CUT)
            runs.append(eng)
        self.assertEqual([r["equity"] for r in runs[0].daily], [r["equity"] for r in runs[1].daily])
        self.assertEqual(runs[0].order_log, runs[1].order_log)


class ShortOverDividendAndWeekend(unittest.TestCase):
    def test_hand_calc(self):
        # short 1,000 shares at the Friday open 50; ex-dividend $0.50 on Monday; cover Tuesday at the open 49
        cal = days(30)
        fri = next(i for i, d in enumerate(cal) if i > 22 and __import__("datetime").date.fromisoformat(d).weekday() == 4)
        a = flat(30, 50.0, vol=1e7)          # $500M dollar volume: 12 bps, borrow 1.0%
        a["div"][fri + 1] = 0.5
        a["c"][fri + 1] = 49.0
        a["o"][fri + 2] = 49.0
        p = Panel(cal, {"AAA": a, "SPY": flat(30, 100.0, 1e9), "BIL": flat(30, 100.0, 1e9), "XLK": flat(30, 100.0, 1e9)},
                  {"AAA": "XLK", "SPY": "SPY", "BIL": "BIL", "XLK": "XLK"}, {"SPY", "BIL", "XLK"}, {"AAA": []}, set(),
                  "test", {})
        e = Eligibility(p, min_price=5, min_adv=5e6, min_history=1)
        params = {"script": [{"day": cal[fri - 1], "ticker": "AAA", "side": "short", "stop": 52.0}]}
        dec = InProcessDecider(SCRIPT, p.sector, sorted(p.etfs), p.T)
        eng = Engine(p, e, policy(stop_mode="close", max_hold=60, risk_per_trade=0.002), Costs.from_config(CFG), dec,
                     strategy_id="t", version=1, params_by_version={0: params}, schedule=[(0, 0)],
                     initial_equity=1_000_000)
        eng.run(21, fri + 1)
        pos = eng.positions["AAA"]
        pos.pending = "test_exit"            # cover at the next open
        eng.run(fri + 2, fri + 2)
        t = next(x for x in eng.closed if x.ticker == "AAA")
        shares = 1000                        # floor(2,000 / (52 - 50))
        self.assertEqual(t.shares, shares)
        self.assertAlmostEqual(t.entry_cost, shares * 50 * 12 / 1e4)
        self.assertAlmostEqual(t.dividends, -shares * 0.5)
        borrow = shares * 50 * 0.01 / 252 + shares * 49 * 0.01 / 252      # closes on Friday and Monday
        self.assertAlmostEqual(t.borrow, borrow)
        self.assertAlmostEqual(t.exit_cost, shares * 49 * 12 / 1e4)
        net = (50 - 49) * shares - shares * 0.5 - t.entry_cost - t.exit_cost - borrow
        self.assertAlmostEqual(eng.pnl(t, t.exit_px), net)
        self.assertAlmostEqual(net / t.R0, net / (2.0 * shares))


class ExitCostTierFromDecisionDay(unittest.TestCase):
    def test_tier_uses_last_close_before_execution(self):
        # $500M a day until session 29, then $15M: the 20-day median is still >= $250M at 39 (12 bps) and drops to
        # $15M at 40 (35 bps). An exit decided at the close of 39 and filled at the open of 40 pays 12 bps.
        T = 60
        cal = days(T)
        a = flat(T, 50.0, vol=1e7)
        a["v"][30:] = 3e5
        p = Panel(cal, {"AAA": a, "SPY": flat(T, 100.0, 1e9), "BIL": flat(T, 100.0, 1e9), "XLK": flat(T, 100.0, 1e9)},
                  {"AAA": "XLK", "SPY": "SPY", "BIL": "BIL", "XLK": "XLK"}, {"SPY", "BIL", "XLK"}, {"AAA": []}, set(),
                  "test", {})
        costs = Costs.from_config(CFG)
        self.assertEqual(costs.exit_bps(p.adv20["AAA"][39], False), 12.0)
        self.assertEqual(costs.exit_bps(p.adv20["AAA"][40], False), 35.0)
        e = Eligibility(p, min_price=5, min_adv=5e6, min_history=1)
        params = {"script": [{"day": cal[25], "ticker": "AAA", "side": "long", "stop": 48.0}]}
        dec = InProcessDecider(SCRIPT, p.sector, sorted(p.etfs), p.T)
        eng = Engine(p, e, policy(stop_mode="close", max_hold=60, risk_per_trade=0.002), costs, dec,
                     strategy_id="t", version=1, params_by_version={0: params}, schedule=[(0, 0)],
                     initial_equity=1_000_000)
        eng.run(21, 39)
        eng.positions["AAA"].pending = "test_exit"
        eng.run(40, 40)
        t = next(x for x in eng.closed if x.ticker == "AAA")
        self.assertEqual(t.shares, 1000)
        self.assertAlmostEqual(t.exit_cost, 1000 * 50 * 12 / 1e4)


if __name__ == "__main__":
    unittest.main()

"""plan_math：风险算术与三线结算。全部用手造 Bars，离线；每个数值用例的手算过程写在注释里。

日历（无假日）：idx0 3/2 周一、1 3/3、2 3/4、3 3/5、4 3/6、5 3/9 周一、6 3/10、7 3/11、8 3/12、9 3/13 ...
基准计划：3/2 17:00 纽约冻结，成交 = idx1（3/3）开盘；entry_band [99, 101]、失效价 95、200 股、r0 = (100-95)*200 = 1000、
horizon 7 天 → cap_date 3/9 → cap 交易日 idx5。成本每边 10bp。
"""

import json
import unittest
from datetime import date, timedelta

from product.deterministic import plan_math as pm
from product.deterministic.plan_math import Bars, PlanMathError, settle, size_position

FROZEN = "2026-03-02T17:00:00-05:00"


def business_days(start: str, n: int) -> list[str]:
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


DAYS = business_days("2026-03-02", 16)

# Base path: fills at 100 on idx1, never touches 95, cap close (idx5) = 105.
OPEN = [99, 100, 101, 102, 103, 104, 105, 106]
CLOSE = [99.5, 101, 102, 103, 104, 105, 106, 107]
# Gap path: close 94 on idx2 (<= 95) then the next open gaps to 90.
GAP_OPEN = [99, 100, 98, 90, 89, 88, 87, 86]
GAP_CLOSE = [99.5, 99, 94, 89, 88, 87, 86, 85]


def mk_plan(**kw):
    p = {"frozen_at": FROZEN, "entry_band": [99, 101], "price_invalidation": 95, "shares_planned": 200,
         "r0": 1000, "horizon_cap_days": 7}
    p.update(kw)
    return p


def mk_bars(opens, closes, adj=None, low=None):
    n = len(opens)
    return Bars(DAYS[:n], list(opens), list(closes), list(closes) if adj is None else list(adj),
                None if low is None else list(low))


def run(opens=OPEN, closes=CLOSE, as_of="2026-03-11", plan=None, revisions=(), reviews=(), adj=None, low=None, **kw):
    return settle(plan or mk_plan(), list(revisions), list(reviews), mk_bars(opens, closes, adj, low), as_of, **kw)


def rev(at, **changes):
    return {"effective_at": at, "changes": changes}


def review(rid, at, action):
    return {"review_id": rid, "reviewed_at_effective": at, "action": action}


def legs(line):
    return [(g["date"], g["side"], g["price"], g["shares"], g["reason"]) for g in line["legs"]]


class SizePositionTests(unittest.TestCase):
    def test_values(self):
        # 100 - 95 = 5 per share; 1000 / 5 = 200 shares; r0 = 5 * 200 = 1000
        self.assertEqual(size_position(100, 95, 1000), {"risk_per_share": 5.0, "shares": 200, "r0": 1000.0})
        # 50 - 47 = 3; floor(1000 / 3) = 333; r0 = 999
        self.assertEqual(size_position(50, 47, 1000), {"risk_per_share": 3.0, "shares": 333, "r0": 999.0})
        # decimal arithmetic: 10.1 - 10.0 = 0.1 exactly → 1000 / 0.1 = 10000 (float would give 9999.99..)
        s = size_position(10.1, 10.0, 1000)
        self.assertEqual(s["shares"], 10000)
        self.assertAlmostEqual(s["r0"], 1000.0)

    def test_invalid_number(self):
        for args in [(float("nan"), 95, 1000), (100, 0, 1000), (100, 95, -1), (-5, 95, 1000),
                     (100, 95, float("inf")), (100, "95", 1000), (True, 95, 1000), (100, None, 1000)]:
            with self.assertRaises(PlanMathError, msg=str(args)) as cm:
                size_position(*args)
            self.assertTrue(str(cm.exception).startswith("INVALID_NUMBER:"), str(cm.exception))

    def test_stop_not_below_entry(self):
        for stop in (100, 101):
            with self.assertRaises(PlanMathError) as cm:
                size_position(100, stop, 1000)
            self.assertTrue(str(cm.exception).startswith("STOP_NOT_BELOW_ENTRY:"))

    def test_budget_too_small(self):
        with self.assertRaises(PlanMathError) as cm:      # 4 / 5 → 0 shares
            size_position(100, 95, 4)
        self.assertTrue(str(cm.exception).startswith("RISK_BUDGET_TOO_SMALL:"))


class FillTests(unittest.TestCase):
    def test_pending_no_later_session(self):
        # only the frozen day exists in the (cut) calendar → no entry session yet
        r = run(as_of="2026-03-02")
        self.assertEqual(r["fill"]["status"], "pending")
        self.assertEqual({k: v["status"] for k, v in r["lines"].items()},
                         {"plan": "pending", "hold": "pending", "simple_exit": "pending"})
        self.assertEqual(r["pairs"], {"plan_minus_hold": None, "plan_minus_simple": None})
        r2 = settle(mk_plan(), [], [], mk_bars(OPEN[:1], CLOSE[:1]), "2026-03-06")
        self.assertEqual(r2["fill"]["status"], "pending")

    def test_unfilled_outside_band(self):
        o = list(OPEN)
        o[1] = 101.5                                       # 101.5 > hi 101
        r = run(opens=o)
        self.assertEqual(r["fill"]["status"], "unfilled")
        self.assertEqual({v["status"] for v in r["lines"].values()}, {"unfilled"})
        self.assertEqual(r["lines"]["plan"]["legs"], [])
        self.assertIsNone(r["lines"]["plan"]["net"])
        o[1] = 98.9
        self.assertEqual(run(opens=o)["fill"]["status"], "unfilled")

    def test_band_endpoints_fill(self):
        for px in (99, 101):
            o = list(OPEN)
            o[1] = px
            r = run(opens=o)
            self.assertEqual(r["fill"]["status"], "filled")
            self.assertEqual(r["lines"]["hold"]["legs"][0]["price"], px)

    def test_not_fillable_missing_open(self):
        o = list(OPEN)
        o[1] = None
        r = run(opens=o)
        self.assertEqual(r["fill"]["status"], "not_fillable")
        self.assertEqual({v["status"] for v in r["lines"].values()}, {"not_fillable"})

    def test_cap_date_uses_new_york_date(self):
        # 2026-03-03 03:00Z = 3/2 22:00 New York → date 3/2, + 7 = 3/9
        r = run(plan=mk_plan(frozen_at="2026-03-03T03:00:00Z"))
        self.assertEqual(r["cap_date"], "2026-03-09")
        self.assertEqual(run()["cap_date"], "2026-03-09")


class SettlementTests(unittest.TestCase):
    def test_hold_to_cap_three_lines_equal(self):
        r = run()
        # fill 100 x 200 on 3/3; cap trading day idx5 (3/9) close 105
        # gross = (105 - 100) * 200 = 1000; costs = 100*200*10bp = 20 + 105*200*10bp = 21 → 41
        # net = 959; R = 959 / 1000 = 0.959; return = 959 / 20000 = 4.795%; min close while held = 101 → 0.2 R
        self.assertEqual(r["cap_trading_day"], "2026-03-09")
        for name in ("plan", "hold", "simple_exit"):
            ln = r["lines"][name]
            self.assertEqual(ln["status"], "closed", name)
            self.assertEqual(legs(ln), [("2026-03-03", "buy", 100, 200, "fill"),
                                        ("2026-03-09", "sell", 105, 200, "cap")], name)
            self.assertEqual((ln["gross"], ln["costs"], ln["net"], ln["r"]), (1000.0, 41.0, 959.0, 0.959), name)
            self.assertAlmostEqual(ln["return_pct"], 4.795, delta=0.006)
            self.assertEqual(ln["min_close_r"], 0.2)
            self.assertEqual(ln["flags"], [])
            self.assertFalse(ln["unrealized"])
        self.assertEqual(r["pairs"]["plan_minus_hold"], {"usd": 0.0, "r": 0.0})
        self.assertEqual(r["pairs"]["plan_minus_simple"], {"usd": 0.0, "r": 0.0})

    def test_cost_both_sides_and_parameter(self):
        # 0 bp → net = gross = 1000
        self.assertEqual(run(cost_bps_per_side=0)["lines"]["hold"]["net"], 1000.0)
        # 25 bp: buy 20000 * .0025 = 50, sell 21000 * .0025 = 52.5 → costs 102.5, net 897.5
        ln = run(cost_bps_per_side=25)["lines"]["hold"]
        self.assertEqual((ln["costs"], ln["net"]), (102.5, 897.5))

    def test_gap_below_stop_r_below_minus_one(self):
        r = run(opens=GAP_OPEN, closes=GAP_CLOSE)
        # idx2 close 94 <= 95 → exit at idx3 open 90 (gap). gross = (90-100)*200 = -2000;
        # costs = 20 + 90*200*10bp = 18 → 38; net = -2038; R = -2.038; min close while held = 94 → -1.2 R
        plan = r["lines"]["plan"]
        self.assertEqual(legs(plan), [("2026-03-03", "buy", 100, 200, "fill"),
                                      ("2026-03-05", "sell", 90, 200, "stop")])
        self.assertEqual(plan["legs"][1]["trigger_date"], "2026-03-04")
        self.assertEqual(plan["legs"][1]["trigger_close"], 94)
        self.assertEqual(plan["legs"][1]["stop"], 95)
        self.assertEqual((plan["gross"], plan["costs"], plan["net"], plan["r"]), (-2000.0, 38.0, -2038.0, -2.038))
        self.assertLess(plan["r"], -1)
        self.assertEqual(plan["min_close_r"], -1.2)
        # hold: cap close idx5 = 87 → gross -2600, costs 20 + 87*200*10bp = 17.4 → 37.4, net -2637.4, R -2.637
        hold = r["lines"]["hold"]
        self.assertEqual((hold["gross"], hold["costs"], hold["net"], hold["r"]), (-2600.0, 37.4, -2637.4, -2.637))
        self.assertEqual(hold["min_close_r"], -2.6)                      # closes 99,94,89,88,87 → (87-100)*200/1000
        # simple exit uses the same initial stop → same as plan
        self.assertEqual(r["lines"]["simple_exit"]["net"], -2038.0)
        # plan - hold = -2038 + 2637.4 = 599.4 → 0.599 R; plan - simple = 0
        self.assertEqual(r["pairs"]["plan_minus_hold"], {"usd": 599.4, "r": 0.599})
        self.assertEqual(r["pairs"]["plan_minus_simple"], {"usd": 0.0, "r": 0.0})

    def test_revision_raises_stop(self):
        o = [99, 100, 100.5, 99, 98, 97, 96, 95]
        c = [99.5, 101, 99.5, 98, 97, 96, 95, 94]
        # revision 2 → stop 100, effective 3/3 10:00 (before 16:00 of 3/3). idx1 close 101 > 100: no trigger;
        # idx2 close 99.5 <= 100 → exit idx3 open 99. gross = -200; costs = 20 + 99*200*10bp = 19.8 → 39.8; net -239.8
        r = run(opens=o, closes=c, revisions=[rev("2026-03-03T10:00:00-05:00", price_invalidation=100)])
        plan = r["lines"]["plan"]
        self.assertEqual(legs(plan)[-1], ("2026-03-05", "sell", 99, 200, "stop"))
        self.assertEqual(plan["legs"][-1]["stop"], 100)
        self.assertEqual((plan["gross"], plan["costs"], plan["net"], plan["r"]), (-200.0, 39.8, -239.8, -0.24))
        # hold: cap close idx5 = 96 → gross -800, costs 20 + 19.2 = 39.2, net -839.2; simple (stop 95) never hit → same
        self.assertEqual(r["lines"]["hold"]["net"], -839.2)
        self.assertEqual(r["lines"]["simple_exit"]["net"], -839.2)
        self.assertEqual(r["lines"]["simple_exit"]["legs"][-1][("reason")], "cap")
        # plan - hold = -239.8 + 839.2 = 599.4
        self.assertEqual(r["pairs"]["plan_minus_hold"], {"usd": 599.4, "r": 0.599})
        self.assertEqual(r["pairs"]["plan_minus_simple"], {"usd": 599.4, "r": 0.599})
        self.assertEqual([v["price_invalidation"] for v in r["stop_versions"]], [95, 100])
        self.assertEqual(r["stop_versions"][1]["version"], 2)

    def test_revision_effective_at_close_applies_next_day(self):
        o = [99, 100, 100.5, 99, 98, 97, 96, 95]
        c = [99.5, 101, 99.5, 98, 97, 96, 95, 94]
        # effective exactly 3/4 16:00 is not "earlier than 16:00" → idx2 close 99.5 is not checked against 100.
        # idx3 close 98 <= 100 → exit idx4 open (open[4] = 98) → gross -400; costs 20 + 19.6 = 39.6; net -439.6
        r = run(opens=o, closes=c, revisions=[rev("2026-03-04T16:00:00-05:00", price_invalidation=100)])
        plan = r["lines"]["plan"]
        self.assertEqual(legs(plan)[-1], ("2026-03-06", "sell", 98, 200, "stop"))
        self.assertEqual(plan["legs"][-1]["trigger_date"], "2026-03-05")
        self.assertEqual(plan["net"], -439.6)

    def test_revision_without_stop_keeps_stop_chain(self):
        o = [99, 100, 100.5, 99, 98, 97, 96, 95]
        c = [99.5, 101, 99.5, 98, 97, 96, 95, 94]
        r = run(opens=o, closes=c, revisions=[rev("2026-03-03T10:00:00-05:00", price_invalidation=100),
                                              rev("2026-03-03T11:00:00-05:00", hold_basis="new basis")])
        self.assertEqual(r["lines"]["plan"]["net"], -239.8)            # still stop 100, not reset to 95
        self.assertEqual([v["version"] for v in r["stop_versions"]], [1, 2])

    def test_review_reduce_then_exit(self):
        o = [99, 100, 102, 103, 104, 105, 106, 107]
        c = [99.5, 101, 102, 103, 104, 105, 106, 107]
        revs = [review("r1", "2026-03-03T17:00:00-05:00", "REDUCE"),      # executes idx2 open (3/4) 102
                review("r2", "2026-03-05T17:00:00-05:00", "EXIT")]        # executes idx4 open (3/6) 104
        r = run(opens=o, closes=c, reviews=revs)
        plan = r["lines"]["plan"]
        # REDUCE sells floor(200/2) = 100 at 102; EXIT sells the remaining 100 at 104
        # gross = (102-100)*100 + (104-100)*100 = 600; costs = 20 + 10.2 + 10.4 = 40.6; net 559.4; R 0.559
        self.assertEqual(legs(plan), [("2026-03-03", "buy", 100, 200, "fill"),
                                      ("2026-03-04", "sell", 102, 100, "review"),
                                      ("2026-03-06", "sell", 104, 100, "review")])
        self.assertEqual([g.get("review_id") for g in plan["legs"]], [None, "r1", "r2"])
        self.assertEqual((plan["gross"], plan["costs"], plan["net"], plan["r"]), (600.0, 40.6, 559.4, 0.559))
        self.assertEqual(plan["min_close_r"], 0.2)                         # held closes 101, 102, 103 → min 101
        # hold: cap close 105 → net 959 (see base test). plan - hold = 559.4 - 959 = -399.6 → -0.4 R
        self.assertEqual(r["lines"]["hold"]["net"], 959.0)
        self.assertEqual(r["pairs"]["plan_minus_hold"], {"usd": -399.6, "r": -0.4})
        # review actions never touch the simple-exit line
        self.assertEqual(r["lines"]["simple_exit"]["net"], 959.0)

    def test_reduce_with_one_share_sells_all(self):
        # 1 share, r0 = 5: floor(1/2) = 0 → sell all 1 at idx2 open 102. gross 2; costs 0.1 + 0.102 = 0.202; net 1.798
        o = [99, 100, 102, 103, 104, 105, 106, 107]
        r = run(opens=o, plan=mk_plan(shares_planned=1, r0=5),
                reviews=[review("r1", "2026-03-03T17:00:00-05:00", "REDUCE")])
        plan = r["lines"]["plan"]
        self.assertEqual(legs(plan)[1:], [("2026-03-04", "sell", 102, 1, "review")])
        self.assertEqual(plan["status"], "closed")
        self.assertAlmostEqual(plan["net"], 1.8, places=2)
        self.assertAlmostEqual(plan["r"], 0.36, places=3)                   # 1.798 / 5 = 0.3596

    def test_review_hold_has_no_effect(self):
        r = run(reviews=[review("r1", "2026-03-03T17:00:00-05:00", "HOLD")])
        self.assertEqual(r["lines"]["plan"]["net"], 959.0)

    def test_exit_review_before_fill_cancels_plan_line(self):
        # reviewed 3/2 18:00 (after the freeze, before the fill open) → executes at the fill open idx1 → cancelled
        r = run(reviews=[review("r1", "2026-03-02T18:00:00-05:00", "EXIT")])
        plan = r["lines"]["plan"]
        self.assertEqual((plan["status"], plan["legs"], plan["net"]), ("cancelled_before_fill", [], None))
        self.assertEqual(r["lines"]["hold"]["status"], "closed")           # the comparison lines still fill
        self.assertEqual(r["lines"]["hold"]["net"], 959.0)
        self.assertEqual(r["pairs"], {"plan_minus_hold": None, "plan_minus_simple": None})

    def test_reduce_review_before_fill_is_ignored(self):
        r = run(reviews=[review("r1", "2026-03-02T18:00:00-05:00", "REDUCE")])
        plan = r["lines"]["plan"]
        self.assertEqual(plan["net"], 959.0)
        self.assertIn("review_ignored_before_fill", plan["flags"])

    def test_stop_and_exit_review_same_open_executes_once(self):
        # stop triggers idx2 (close 94); EXIT and REDUCE also execute at idx3 open (reviewed 3/4 17:00) → one sell, EXIT wins
        revs = [review("r_red", "2026-03-04T17:00:00-05:00", "REDUCE"),
                review("r_exit", "2026-03-04T17:30:00-05:00", "EXIT")]
        plan = run(opens=GAP_OPEN, closes=GAP_CLOSE, reviews=revs)["lines"]["plan"]
        sells = [g for g in plan["legs"] if g["side"] == "sell"]
        self.assertEqual(len(sells), 1)
        self.assertEqual((sells[0]["reason"], sells[0]["review_id"], sells[0]["shares"]), ("review", "r_exit", 200))
        # stop + REDUCE only → the stop's full exit wins
        plan = run(opens=GAP_OPEN, closes=GAP_CLOSE,
                   reviews=[review("r_red", "2026-03-04T17:00:00-05:00", "REDUCE")])["lines"]["plan"]
        sells = [g for g in plan["legs"] if g["side"] == "sell"]
        self.assertEqual([(g["reason"], g["shares"]) for g in sells], [("stop", 200)])

    def test_open_valued_at_as_of(self):
        r = run(as_of="2026-03-04")                          # as_of idx2 < cap_date 3/9 → still held
        # value at 3/4 close 102: gross = (102-100)*200 = 400; costs = buy only 20 (no sell cost on a valuation); net 380
        for name in ("plan", "hold", "simple_exit"):
            ln = r["lines"][name]
            self.assertEqual(ln["status"], "open", name)
            self.assertTrue(ln["unrealized"])
            self.assertEqual(legs(ln)[-1], ("2026-03-04", "sell", 102, 200, "value"), name)
            self.assertEqual((ln["gross"], ln["costs"], ln["net"], ln["r"]), (400.0, 20.0, 380.0, 0.38), name)
            self.assertEqual(ln["min_close_r"], 0.2)          # closes 101, 102
        self.assertIsNone(r["cap_trading_day"])
        self.assertEqual(r["pairs"]["plan_minus_hold"], {"usd": 0.0, "r": 0.0})

    def test_open_with_pending_stop_exit(self):
        # stop triggered on the as_of close (idx2); the exit open (idx3) is not on the calendar yet
        r = run(opens=GAP_OPEN, closes=GAP_CLOSE, as_of="2026-03-04")
        plan = r["lines"]["plan"]
        self.assertEqual(plan["status"], "open")
        self.assertIn("exit_pending_at_as_of", plan["flags"])
        # valued at 94: gross -1200, costs 20, net -1220
        self.assertEqual((plan["gross"], plan["net"]), (-1200.0, -1220.0))

    def test_bars_after_as_of_are_ignored(self):
        cut = run(opens=GAP_OPEN[:3], closes=GAP_CLOSE[:3], as_of="2026-03-04")
        full = run(opens=GAP_OPEN, closes=GAP_CLOSE, as_of="2026-03-04")
        self.assertEqual(cut, full)

    def test_cap_reached_only_when_as_of_reaches_cap_date(self):
        # horizon 5 → cap_date 3/7 (Saturday) → cap trading day idx4 (3/6), close 104
        p = mk_plan(horizon_cap_days=5)
        before = run(plan=p, as_of="2026-03-06")                  # as_of < cap_date: conservative, still open
        self.assertEqual(before["lines"]["hold"]["status"], "open")
        after = run(plan=p, as_of="2026-03-09")
        hold = after["lines"]["hold"]
        # gross = (104-100)*200 = 800; costs = 20 + 104*200*10bp = 20.8 → 40.8; net 759.2
        self.assertEqual((after["cap_trading_day"], hold["status"], hold["net"]), ("2026-03-06", "closed", 759.2))
        self.assertEqual(legs(hold)[-1], ("2026-03-06", "sell", 104, 200, "cap"))

    def test_horizon_one_day_exits_on_fill_day_close(self):
        # cap_date 3/3 = fill day: sell at idx1 close 101. gross 200; costs 20 + 20.2 = 40.2; net 159.8
        r = run(plan=mk_plan(horizon_cap_days=1))
        self.assertEqual(legs(r["lines"]["plan"])[-1], ("2026-03-03", "sell", 101, 200, "cap"))
        self.assertEqual(r["lines"]["plan"]["net"], 159.8)

    def test_cap_beats_stop_on_cap_day(self):
        c = [99.5, 101, 102, 103, 104, 94, 93, 92]           # idx5 (cap day) close 94 <= stop
        r = run(closes=c)
        plan = r["lines"]["plan"]
        # cap exit at close 94: gross -1200; costs 20 + 18.8 = 38.8; net -1238.8; no stop leg
        self.assertEqual(legs(plan)[-1], ("2026-03-09", "sell", 94, 200, "cap"))
        self.assertEqual(plan["net"], -1238.8)

    def test_missing_open_delays_stop_exit(self):
        o = list(GAP_OPEN)
        o[3] = None                                            # exit open missing → next open (idx4 = 89)
        r = run(opens=o, closes=GAP_CLOSE)
        plan = r["lines"]["plan"]
        # gross = (89-100)*200 = -2200; costs 20 + 17.8 = 37.8; net -2237.8
        self.assertEqual(legs(plan)[-1], ("2026-03-06", "sell", 89, 200, "stop"))
        self.assertEqual(plan["net"], -2237.8)
        self.assertIn("delayed_exit", plan["flags"])
        self.assertNotIn("delayed_exit", r["lines"]["hold"]["flags"])

    def test_missing_close_delays_cap(self):
        c = list(CLOSE)
        c[5] = None                                            # cap close missing → next close idx6 = 106
        r = run(closes=c)
        # gross = 1200; costs 20 + 106*200*10bp = 21.2 → 41.2; net 1158.8
        for name in ("plan", "hold", "simple_exit"):
            ln = r["lines"][name]
            self.assertEqual(legs(ln)[-1], ("2026-03-10", "sell", 106, 200, "cap"), name)
            self.assertEqual(ln["net"], 1158.8, name)
            self.assertIn("delayed_cap", ln["flags"], name)
        self.assertEqual(r["cap_trading_day"], "2026-03-09")

    def test_missing_close_skips_stop_check(self):
        c = list(CLOSE)
        c[2] = None
        r = run(closes=c)
        self.assertIn("missing_close", r["lines"]["plan"]["flags"])
        self.assertIn("missing_close", r["lines"]["simple_exit"]["flags"])
        self.assertNotIn("missing_close", r["lines"]["hold"]["flags"])      # hold has no stop rule
        self.assertEqual(r["lines"]["plan"]["status"], "closed")

    def test_corporate_action_marks_not_settleable(self):
        # 2:1 split inside the window: adj/close ratio 0.5 on idx0-2, 1.0 afterwards → drift 100% > 1.5%
        adj = [c * 0.5 if k <= 2 else c for k, c in enumerate(CLOSE)]
        r = run(adj=adj)
        for name in ("plan", "hold", "simple_exit"):
            ln = r["lines"][name]
            self.assertEqual(ln["status"], "not_settleable", name)
            self.assertIn("corporate_action_suspect", ln["flags"], name)
            self.assertIsNone(ln["net"], name)
        self.assertEqual(r["pairs"], {"plan_minus_hold": None, "plan_minus_simple": None})

    def test_small_adj_drift_is_tolerated(self):
        # ratio 1.01 vs 1.00 → 1.0% <= 1.5% (adjustment before the fill day is outside the window)
        adj = [c * 1.01 if k <= 3 else c for k, c in enumerate(CLOSE)]
        self.assertEqual(run(adj=adj)["lines"]["hold"]["status"], "closed")
        adj = [c * 1.02 if k <= 3 else c for k, c in enumerate(CLOSE)]      # 2% > 1.5%
        self.assertEqual(run(adj=adj)["lines"]["hold"]["status"], "not_settleable")
        adj = [c * 2.0 if k == 0 else c for k, c in enumerate(CLOSE)]       # change only before the fill day
        self.assertEqual(run(adj=adj)["lines"]["hold"]["status"], "closed")


class ReworkTests(unittest.TestCase):
    """Rework 1 (astra review #1, #3, #6, #7): splits, cutting at as_of, expired plans, same-day revisions."""

    def statuses(self, r):
        return {k: v["status"] for k, v in r["lines"].items()}

    def test_split_after_fill_before_as_of_is_not_settleable(self):
        # 2:1 split on 3/5 (idx3), after the 3/3 fill and before as_of 3/11 -> window holds a split
        r = run(splits=[["2026-03-05", "2:1"]])
        self.assertEqual(self.statuses(r), {"plan": "not_settleable", "hold": "not_settleable",
                                            "simple_exit": "not_settleable"})
        for ln in r["lines"].values():
            self.assertIn("split_in_window", ln["flags"])
            self.assertIsNone(ln["net"])
        self.assertEqual(r["pairs"], {"plan_minus_hold": None, "plan_minus_simple": None})

    def test_split_after_position_ended_does_not_matter(self):
        # cap close on 3/9 (idx5) ends every line; a split on 3/10 is after the end -> same numbers as the base case
        r = run(splits=[["2026-03-10", "2:1"]])
        self.assertEqual(r, run())
        self.assertEqual(r["lines"]["hold"]["net"], 959.0)
        self.assertNotIn("split_in_window", r["lines"]["hold"]["flags"])

    def test_split_after_as_of_is_ignored_by_bars_cut(self):
        # as_of 3/4: only idx0-2 exist; a split dated 3/10 is later than the window end (last bar 3/4)
        r = run(as_of="2026-03-04", splits=[["2026-03-10", "2:1"]])
        self.assertEqual(r["lines"]["hold"]["status"], "open")
        self.assertEqual(r["lines"]["hold"]["net"], 380.0)

    def test_split_between_freeze_and_fill_is_not_settleable(self):
        # frozen 3/2 17:00, fill 3/3 open; ex-date 3/3 means the band (pre-split) and the open are on different bases
        r = run(splits=[["2026-03-03", "2:1"]])
        self.assertEqual(r["fill"]["status"], "not_settleable")
        self.assertEqual(set(self.statuses(r).values()), {"not_settleable"})
        self.assertIn("split_in_window", r["lines"]["plan"]["flags"])

    def test_split_on_freeze_day_counts_and_before_it_does_not(self):
        self.assertEqual(run(splits=[["2026-03-02", "2:1"]])["lines"]["hold"]["status"], "not_settleable")
        self.assertEqual(run(splits=[["2026-03-01", "2:1"]])["lines"]["hold"]["status"], "closed")

    def test_invalid_splits(self):
        for bad in ([["03/05/2026", "2:1"]], [[None, "2:1"]], [5]):
            with self.assertRaises(PlanMathError, msg=str(bad)) as cm:
                run(splits=bad)
            self.assertTrue(str(cm.exception).startswith("INVALID_SPLITS:"))

    def test_future_revisions_and_reviews_are_ignored(self):
        o = [99, 100, 100.5, 99, 98, 97, 96, 95]
        c = [99.5, 101, 99.5, 98, 97, 96, 95, 94]
        # as_of 3/3: the revision (stop 100) effective 3/4 10:00 and the EXIT review of 3/4 17:00 are not known yet
        r = run(opens=o, closes=c, as_of="2026-03-03",
                revisions=[rev("2026-03-04T10:00:00-05:00", price_invalidation=100)],
                reviews=[review("rx", "2026-03-04T17:00:00-05:00", "EXIT")])
        self.assertEqual([v["price_invalidation"] for v in r["stop_versions"]], [95])
        for ln in r["lines"].values():
            self.assertEqual(ln["status"], "open")
            self.assertEqual(ln["flags"], [])
        # identical to a ledger that never contained them
        self.assertEqual(r, run(opens=o, closes=c, as_of="2026-03-03"))

    def test_revision_known_at_as_of_close_is_kept_but_later_is_not(self):
        o = [99, 100, 100.5, 99, 98, 97, 96, 95]
        c = [99.5, 101, 99.5, 98, 97, 96, 95, 94]
        kept = run(opens=o, closes=c, as_of="2026-03-04", revisions=[rev("2026-03-04T16:00:00-05:00", price_invalidation=100)])
        self.assertEqual([v["version"] for v in kept["stop_versions"]], [1, 2])
        late = run(opens=o, closes=c, as_of="2026-03-04", revisions=[rev("2026-03-04T16:00:01-05:00", price_invalidation=100)])
        self.assertEqual([v["version"] for v in late["stop_versions"]], [1])

    def test_expired_unfilled_over_a_weekend(self):
        # frozen Friday 3/6 17:00, horizon 1 -> cap_date Saturday 3/7; the first open after freezing is Monday 3/9
        r = run(plan=mk_plan(frozen_at="2026-03-06T17:00:00-05:00", horizon_cap_days=1), as_of="2026-03-11")
        self.assertEqual(r["cap_date"], "2026-03-07")
        self.assertEqual(r["fill"]["status"], "expired_unfilled")
        self.assertEqual(self.statuses(r), {"plan": "expired_unfilled", "hold": "expired_unfilled",
                                            "simple_exit": "expired_unfilled"})
        for ln in r["lines"].values():
            self.assertEqual((ln["legs"], ln["costs"], ln["net"]), ([], None, None))
        self.assertIsNone(r["cap_trading_day"])
        self.assertEqual(r["pairs"], {"plan_minus_hold": None, "plan_minus_simple": None})

    def test_expired_unfilled_over_a_closed_day(self):
        # frozen Wed 3/4 17:00, horizon 1 -> cap_date Thu 3/5, but 3/5 is a holiday (not on the calendar) -> next open 3/6
        days = [d for d in DAYS[:8] if d != "2026-03-05"]
        n = len(days)
        bars = Bars(days, [100.0] * n, [100.0] * n, [100.0] * n)
        r = settle(mk_plan(frozen_at="2026-03-04T17:00:00-05:00", horizon_cap_days=1), [], [], bars, "2026-03-11")
        self.assertEqual(r["fill"]["status"], "expired_unfilled")
        self.assertEqual(r["fill"]["date"], "2026-03-06")

    def test_expired_as_soon_as_the_cap_date_is_reached_without_waiting_for_the_next_session(self):
        # frozen Friday 3/6 17:00, horizon 1 -> cap Saturday 3/7; the calendar ends Friday 3/6 (no Monday yet)
        plan = mk_plan(frozen_at="2026-03-06T17:00:00-05:00", horizon_cap_days=1)
        bars = Bars(DAYS[:5], [100.0] * 5, [100.0] * 5, [100.0] * 5)
        self.assertEqual(bars.dates[-1], "2026-03-06")
        for as_of in ("2026-03-07", "2026-03-08"):
            r = settle(plan, [], [], bars, as_of)
            self.assertEqual(r["fill"]["status"], "expired_unfilled", as_of)
            self.assertEqual(self.statuses(r), {"plan": "expired_unfilled", "hold": "expired_unfilled",
                                                "simple_exit": "expired_unfilled"})
            self.assertIsNone(r["cap_trading_day"])
        # the day before the cap date it is still pending; a calendar that stops before the freeze is "missing", not expired
        self.assertEqual(settle(plan, [], [], bars, "2026-03-06")["fill"]["status"], "pending")
        short = Bars(DAYS[:3], [100.0] * 3, [100.0] * 3, [100.0] * 3)
        self.assertEqual(settle(plan, [], [], short, "2026-03-08")["fill"]["status"], "pending")
        self.assertEqual(settle(plan, [], [], Bars([], [], [], []), "2026-03-08")["fill"]["status"], "pending")

    def test_unparsed_split_after_the_freeze_is_not_settleable(self):
        r = run(unparsed_splits=["2026-03-10"])
        self.assertEqual(r["fill"]["status"], "not_settleable")
        for ln in r["lines"].values():
            self.assertEqual((ln["status"], ln["flags"], ln["net"]), ("not_settleable", ["split_ratio_unparsed"], None))
        # on or before the freeze day: the bars used are all on the post-split basis
        self.assertEqual(run(unparsed_splits=["2026-03-02"])["lines"]["hold"]["status"], "closed")
        self.assertEqual(run(unparsed_splits=["2026-02-20"]), run())
        # combined with a split in the window both flags are reported
        both = run(splits=[["2026-03-03", "2:1"]], unparsed_splits=["2026-03-03"])
        self.assertEqual(both["lines"]["plan"]["flags"], ["split_in_window", "split_ratio_unparsed"])

    def test_cap_on_the_fill_day_is_not_expired(self):
        # frozen Mon 3/2 17:00, horizon 1 -> cap 3/3 = fill day -> still fills and exits at that close
        r = run(plan=mk_plan(horizon_cap_days=1))
        self.assertEqual(r["fill"]["status"], "filled")
        self.assertEqual(r["lines"]["hold"]["status"], "closed")

    def test_revision_between_1300_and_1600_is_flagged(self):
        o = [99, 100, 100.5, 99, 98, 97, 96, 95]
        c = [99.5, 101, 99.5, 98, 97, 96, 95, 94]
        r = run(opens=o, closes=c, revisions=[rev("2026-03-04T14:00:00-05:00", price_invalidation=100)])
        self.assertIn("revision_same_day_check", r["lines"]["plan"]["flags"])
        self.assertNotIn("revision_same_day_check", r["lines"]["hold"]["flags"])
        for at in ("2026-03-04T12:59:59-05:00", "2026-03-04T16:00:00-05:00"):
            r = run(opens=o, closes=c, revisions=[rev(at, price_invalidation=100)])
            self.assertNotIn("revision_same_day_check", r["lines"]["plan"]["flags"], at)


# ---------------------------------------------------------------- rework 3: limit buy order

def mu_case(with_low=False):
    """Acceptance case A (MU, record without entry_valid_sessions): 13 shares, band 1100-1132.33, stop 1060, R0 940.29,
    fill 06-29 open 1128.70, close 07-01 = 1032.28 <= 1060, exit 07-02 open 1041.50, cap close 10-23 = 877.55."""
    days = [d for d in business_days("2026-06-26", 100) if d <= "2026-10-23"]
    n = len(days)
    idx = {d: k for k, d in enumerate(days)}
    opens, closes = [1120.0] * n, [1110.0] * n
    opens[idx["2026-06-29"]] = 1128.70
    closes[idx["2026-06-30"]] = 1100.0
    closes[idx["2026-07-01"]] = 1032.28
    opens[idx["2026-07-02"]] = 1041.50
    closes[idx["2026-07-02"]] = 1030.0
    for k in range(idx["2026-07-03"], n):
        opens[k] = closes[k] = 1000.0
    closes[-1] = 877.55
    plan = {"frozen_at": "2026-06-26T23:59:59-04:00", "entry_band": [1100.0, 1132.33], "price_invalidation": 1060.0,
            "shares_planned": 13, "r0": 940.29, "horizon_cap_days": 119}
    low = [x * 0.5 for x in opens] if with_low else None     # far below the band top: would limit-fill if consulted
    return settle(plan, [], [], Bars(days, opens, closes, list(closes), low), "2026-10-23")


# Settlement output of the code before rework 3 for plans WITHOUT entry_valid_sessions (generated from the old code).
LEGACY_GOLDEN = json.loads(r'''{"base": {"as_of": "2026-03-11", "cap_date": "2026-03-09", "cap_trading_day": "2026-03-09", "cost_bps_per_side": 10.0, "fill": {"date": "2026-03-03", "entry_band": [99.0, 101.0], "index": 1, "open": 100.0, "shares": 200, "status": "filled"}, "lines": {"hold": {"costs": 41.0, "end_date": "2026-03-09", "flags": [], "gross": 1000.0, "legs": [{"date": "2026-03-03", "price": 100.0, "reason": "fill", "shares": 200, "side": "buy"}, {"date": "2026-03-09", "price": 105.0, "reason": "cap", "shares": 200, "side": "sell"}], "min_close_r": 0.2, "net": 959.0, "r": 0.959, "return_pct": 4.79, "status": "closed", "unrealized": false}, "plan": {"costs": 41.0, "end_date": "2026-03-09", "flags": [], "gross": 1000.0, "legs": [{"date": "2026-03-03", "price": 100.0, "reason": "fill", "shares": 200, "side": "buy"}, {"date": "2026-03-09", "price": 105.0, "reason": "cap", "shares": 200, "side": "sell"}], "min_close_r": 0.2, "net": 959.0, "r": 0.959, "return_pct": 4.79, "status": "closed", "unrealized": false}, "simple_exit": {"costs": 41.0, "end_date": "2026-03-09", "flags": [], "gross": 1000.0, "legs": [{"date": "2026-03-03", "price": 100.0, "reason": "fill", "shares": 200, "side": "buy"}, {"date": "2026-03-09", "price": 105.0, "reason": "cap", "shares": 200, "side": "sell"}], "min_close_r": 0.2, "net": 959.0, "r": 0.959, "return_pct": 4.79, "status": "closed", "unrealized": false}}, "pairs": {"plan_minus_hold": {"r": 0.0, "usd": 0.0}, "plan_minus_simple": {"r": 0.0, "usd": 0.0}}, "stop_versions": [{"effective_at": "2026-03-02T22:00:00+00:00", "price_invalidation": 95.0, "version": 1}]}, "gap": {"as_of": "2026-03-11", "cap_date": "2026-03-09", "cap_trading_day": "2026-03-09", "cost_bps_per_side": 10.0, "fill": {"date": "2026-03-03", "entry_band": [99.0, 101.0], "index": 1, "open": 100.0, "shares": 200, "status": "filled"}, "lines": {"hold": {"costs": 37.4, "end_date": "2026-03-09", "flags": [], "gross": -2600.0, "legs": [{"date": "2026-03-03", "price": 100.0, "reason": "fill", "shares": 200, "side": "buy"}, {"date": "2026-03-09", "price": 87.0, "reason": "cap", "shares": 200, "side": "sell"}], "min_close_r": -2.6, "net": -2637.4, "r": -2.637, "return_pct": -13.19, "status": "closed", "unrealized": false}, "plan": {"costs": 38.0, "end_date": "2026-03-05", "flags": [], "gross": -2000.0, "legs": [{"date": "2026-03-03", "price": 100.0, "reason": "fill", "shares": 200, "side": "buy"}, {"date": "2026-03-05", "price": 90.0, "reason": "stop", "shares": 200, "side": "sell", "stop": 95.0, "trigger_close": 94.0, "trigger_date": "2026-03-04"}], "min_close_r": -1.2, "net": -2038.0, "r": -2.038, "return_pct": -10.19, "status": "closed", "unrealized": false}, "simple_exit": {"costs": 38.0, "end_date": "2026-03-05", "flags": [], "gross": -2000.0, "legs": [{"date": "2026-03-03", "price": 100.0, "reason": "fill", "shares": 200, "side": "buy"}, {"date": "2026-03-05", "price": 90.0, "reason": "stop", "shares": 200, "side": "sell", "stop": 95.0, "trigger_close": 94.0, "trigger_date": "2026-03-04"}], "min_close_r": -1.2, "net": -2038.0, "r": -2.038, "return_pct": -10.19, "status": "closed", "unrealized": false}}, "pairs": {"plan_minus_hold": {"r": 0.599, "usd": 599.4}, "plan_minus_simple": {"r": 0.0, "usd": 0.0}}, "stop_versions": [{"effective_at": "2026-03-02T22:00:00+00:00", "price_invalidation": 95.0, "version": 1}]}, "mu": {"as_of": "2026-10-23", "cap_date": "2026-10-23", "cap_trading_day": "2026-10-23", "cost_bps_per_side": 10.0, "fill": {"date": "2026-06-29", "entry_band": [1100.0, 1132.33], "index": 1, "open": 1128.7, "shares": 13, "status": "filled"}, "lines": {"hold": {"costs": 26.08, "end_date": "2026-10-23", "flags": [], "gross": -3264.95, "legs": [{"date": "2026-06-29", "price": 1128.7, "reason": "fill", "shares": 13, "side": "buy"}, {"date": "2026-10-23", "price": 877.55, "reason": "cap", "shares": 13, "side": "sell"}], "min_close_r": -3.472, "net": -3291.03, "r": -3.5, "return_pct": -22.43, "status": "closed", "unrealized": false}, "plan": {"costs": 28.21, "end_date": "2026-07-02", "flags": [], "gross": -1133.6, "legs": [{"date": "2026-06-29", "price": 1128.7, "reason": "fill", "shares": 13, "side": "buy"}, {"date": "2026-07-02", "price": 1041.5, "reason": "stop", "shares": 13, "side": "sell", "stop": 1060.0, "trigger_close": 1032.28, "trigger_date": "2026-07-01"}], "min_close_r": -1.333, "net": -1161.81, "r": -1.236, "return_pct": -7.92, "status": "closed", "unrealized": false}, "simple_exit": {"costs": 28.21, "end_date": "2026-07-02", "flags": [], "gross": -1133.6, "legs": [{"date": "2026-06-29", "price": 1128.7, "reason": "fill", "shares": 13, "side": "buy"}, {"date": "2026-07-02", "price": 1041.5, "reason": "stop", "shares": 13, "side": "sell", "stop": 1060.0, "trigger_close": 1032.28, "trigger_date": "2026-07-01"}], "min_close_r": -1.333, "net": -1161.81, "r": -1.236, "return_pct": -7.92, "status": "closed", "unrealized": false}}, "pairs": {"plan_minus_hold": {"r": 2.264, "usd": 2129.22}, "plan_minus_simple": {"r": 0.0, "usd": 0.0}}, "stop_versions": [{"effective_at": "2026-06-27T03:59:59+00:00", "price_invalidation": 1060.0, "version": 1}]}, "not_fillable": {"as_of": "2026-03-11", "cap_date": "2026-03-09", "cap_trading_day": null, "cost_bps_per_side": 10.0, "fill": {"date": "2026-03-03", "entry_band": [99.0, 101.0], "index": 1, "open": null, "shares": null, "status": "not_fillable"}, "lines": {"hold": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "not_fillable", "unrealized": false}, "plan": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "not_fillable", "unrealized": false}, "simple_exit": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "not_fillable", "unrealized": false}}, "pairs": {"plan_minus_hold": null, "plan_minus_simple": null}, "stop_versions": [{"effective_at": "2026-03-02T22:00:00+00:00", "price_invalidation": 95.0, "version": 1}]}, "pending": {"as_of": "2026-03-02", "cap_date": "2026-03-09", "cap_trading_day": null, "cost_bps_per_side": 10.0, "fill": {"date": null, "entry_band": [99.0, 101.0], "index": null, "open": null, "shares": null, "status": "pending"}, "lines": {"hold": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "pending", "unrealized": false}, "plan": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "pending", "unrealized": false}, "simple_exit": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "pending", "unrealized": false}}, "pairs": {"plan_minus_hold": null, "plan_minus_simple": null}, "stop_versions": [{"effective_at": "2026-03-02T22:00:00+00:00", "price_invalidation": 95.0, "version": 1}]}, "unfilled_above": {"as_of": "2026-03-11", "cap_date": "2026-03-09", "cap_trading_day": null, "cost_bps_per_side": 10.0, "fill": {"date": "2026-03-03", "entry_band": [99.0, 101.0], "index": 1, "open": 101.5, "shares": null, "status": "unfilled"}, "lines": {"hold": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "unfilled", "unrealized": false}, "plan": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "unfilled", "unrealized": false}, "simple_exit": {"costs": null, "end_date": null, "flags": [], "gross": null, "legs": [], "min_close_r": null, "net": null, "r": null, "return_pct": null, "status": "unfilled", "unrealized": false}}, "pairs": {"plan_minus_hold": null, "plan_minus_simple": null}, "stop_versions": [{"effective_at": "2026-03-02T22:00:00+00:00", "price_invalidation": 95.0, "version": 1}]}}''')

LEGACY_SCENARIOS = {
    "base": lambda low: run(low=low),
    "unfilled_above": lambda low: run(opens=[99, 101.5] + OPEN[2:], low=low),
    "not_fillable": lambda low: run(opens=[99, None] + OPEN[2:], low=low),
    "gap": lambda low: run(opens=GAP_OPEN, closes=GAP_CLOSE, low=low),
    "pending": lambda low: run(as_of="2026-03-02", low=low),
    "mu": lambda low: mu_case(with_low=low is not None),
}


def with_sessions(n, **kw):
    return mk_plan(entry_valid_sessions=n, horizon_cap_days=kw.pop("horizon_cap_days", 30), **kw)


class LegacyRecordTests(unittest.TestCase):
    """A record without entry_valid_sessions is settled exactly as before rework 3: one session, open only."""

    def test_output_is_identical_to_the_old_code(self):
        for name, build in LEGACY_SCENARIOS.items():
            with self.subTest(name=name):
                self.assertEqual(json.loads(json.dumps(build(None))), LEGACY_GOLDEN[name])

    def test_supplying_lows_changes_nothing_for_a_legacy_record(self):
        # lows at half the open would limit-fill the "above the band" scenario if they were consulted
        for name, build in LEGACY_SCENARIOS.items():
            with self.subTest(name=name):
                self.assertEqual(json.loads(json.dumps(build([0.5 * x for x in OPEN]))), LEGACY_GOLDEN[name])

    def test_mu_case_numbers(self):
        r = mu_case()
        plan, hold, simple = (r["lines"][k] for k in ("plan", "hold", "simple_exit"))
        self.assertEqual((plan["net"], plan["r"]), (-1161.81, -1.236))      # 13 x (1041.50 - 1128.70) - 28.21
        self.assertEqual((hold["net"], hold["r"]), (-3291.03, -3.5))        # 13 x (877.55 - 1128.70) - 26.08
        self.assertEqual((simple["net"], simple["r"]), (-1161.81, -1.236))
        self.assertEqual(legs(plan), [("2026-06-29", "buy", 1128.7, 13, "fill"), ("2026-07-02", "sell", 1041.5, 13, "stop")])
        self.assertEqual(r["fill"]["status"], "filled")
        self.assertNotIn("method", r["fill"])                               # legacy fill dict is unchanged
        self.assertEqual(mu_case(with_low=True)["lines"]["plan"]["net"], -1161.81)

    def test_explicit_one_session_is_the_new_rule_not_the_legacy_one(self):
        o = [99, 102, 102, 102, 103, 104, 105, 106]       # idx1 opens above the band top 101 ...
        low = [98, 100.5, 101.5, 101.5, 102, 103, 104, 105]   # ... and traded down to 100.5
        self.assertEqual(run(opens=o, low=low)["fill"]["status"], "unfilled")        # legacy: open only
        explicit = run(opens=o, low=low, plan=with_sessions(1))
        self.assertEqual((explicit["fill"]["status"], explicit["fill"]["price"], explicit["fill"]["method"]),
                         ("filled", 101, "limit"))


class EntryOrderTests(unittest.TestCase):
    """Limit buy order: band [99, 101], stop 95, valid for N sessions from idx1 (3/3); cap far away unless stated."""

    def entry(self, opens, low=None, sessions=5, closes=None, **kw):
        closes = CLOSE if closes is None else closes
        return run(opens=opens, closes=closes, low=low, plan=with_sessions(sessions, **kw.pop("plan_kw", {})), **kw)

    def test_open_inside_band_fills_at_the_open(self):
        r = self.entry([99, 100, 101, 102, 103, 104, 105, 106], low=[0.5] * 8)
        f = r["fill"]
        self.assertEqual((f["status"], f["index"], f["date"], f["price"], f["method"]), ("filled", 1, DAYS[1], 100, "open"))
        self.assertEqual((f["valid_sessions"], f["sessions_scanned"]), (5, 1))
        self.assertEqual(r["lines"]["hold"]["legs"][0]["price"], 100)

    def test_open_above_band_but_low_touches_the_top_fills_at_the_top(self):
        # buy 200 @ 101 = 20,200.00; hold to cap day idx5 close 105 -> sell 21,000.00; gross +800.00
        # costs 20.20 + 21.00 = 41.20; net +758.80; R0 stays 1000 -> R +0.759
        o = [99, 102, 102, 102, 103, 104, 105, 106]
        r = self.entry(o, low=[98, 100.5, 101, 101, 102, 103, 104, 105], plan_kw={"horizon_cap_days": 7})
        f = r["fill"]
        self.assertEqual((f["status"], f["price"], f["method"], f["open"], f["index"]), ("filled", 101, "limit", 102, 1))
        hold = r["lines"]["hold"]
        self.assertEqual(legs(hold)[0], (DAYS[1], "buy", 101, 200, "fill"))
        self.assertEqual((hold["gross"], hold["costs"], hold["net"], hold["r"]), (800.0, 41.2, 758.8, 0.759))
        self.assertEqual(hold["min_close_r"], round((101 - 101) * 200 / 1000, 3))     # lowest close 101 vs fill 101

    def test_open_below_the_band_does_not_fill_and_does_not_chase(self):
        o = [99, 98, 98, 98, 98, 98, 98, 98]
        r = self.entry(o, low=[97] * 8, sessions=1)
        self.assertEqual(r["fill"]["status"], "unfilled")
        self.assertEqual({v["status"] for v in r["lines"].values()}, {"unfilled"})
        self.assertEqual(r["lines"]["plan"]["legs"], [])

    def test_open_above_the_band_without_touching_the_top_does_not_fill(self):
        o = [99, 102, 102, 102, 102, 102, 102, 102]
        r = self.entry(o, low=[101.5] * 8, sessions=1)
        self.assertEqual(r["fill"]["status"], "unfilled")
        self.assertEqual(self.entry(o, low=None, sessions=1)["fill"]["status"], "unfilled")     # no lows: rule 2 off

    def test_fills_on_the_third_session_of_the_window(self):
        # idx1 opens below the band, idx2 above it without touching, idx3 opens inside at 100 -> filled on idx3
        o = [99, 98, 102, 100, 103, 104, 105, 106]
        low = [98, 97, 101.5, 99, 103, 104, 105, 106]
        r = self.entry(o, low=low)
        f = r["fill"]
        self.assertEqual((f["status"], f["index"], f["date"], f["price"], f["sessions_scanned"]),
                         ("filled", 3, DAYS[3], 100, 3))
        hold = r["lines"]["hold"]
        self.assertEqual(legs(hold)[0], (DAYS[3], "buy", 100, 200, "fill"))
        self.assertEqual(r["lines"]["plan"]["legs"][0]["date"], DAYS[3])
        self.assertEqual(r["lines"]["simple_exit"]["legs"][0]["date"], DAYS[3])
        # idx5 is the cap day (horizon 7 days): sell 200 x 105 = 21,000; buy 20,000; costs 20 + 21; net 959
        r7 = self.entry(o, low=low, plan_kw={"horizon_cap_days": 7})
        self.assertEqual(r7["lines"]["hold"]["net"], 959.0)
        self.assertEqual(r7["lines"]["hold"]["r"], 0.959)

    def test_window_without_a_fill_is_unfilled_and_a_later_day_does_not_count(self):
        o = [99, 98, 98, 98, 98, 100, 100, 100]           # would fill on idx5, the 5th session
        r = self.entry(o, low=[97] * 8, sessions=3)
        self.assertEqual((r["fill"]["status"], r["fill"]["sessions_scanned"]), ("unfilled", 3))
        self.assertEqual(self.entry(o, low=[97] * 8, sessions=4)["fill"]["status"], "unfilled")
        self.assertEqual(self.entry(o, low=[97] * 8, sessions=5)["fill"]["index"], 5)

    def test_close_at_or_below_the_initial_stop_before_the_fill_cancels_the_order(self):
        o = [99, 98, 100, 100, 100, 100, 100, 100]        # idx2 would fill, but idx1 closed at 94 <= 95
        c = [99.5, 94, 99, 99, 99, 99, 99, 99]
        r = self.entry(o, closes=c, low=[97] * 8)
        self.assertEqual(r["fill"]["status"], "cancelled_stop_before_fill")
        for ln in r["lines"].values():
            self.assertEqual((ln["status"], ln["legs"], ln["net"], ln["costs"]), ("cancelled_stop_before_fill", [], None, None))
        self.assertEqual(r["pairs"], {"plan_minus_hold": None, "plan_minus_simple": None})
        c[1] = 95                                          # exactly at the stop counts
        self.assertEqual(self.entry(o, closes=c, low=[97] * 8)["fill"]["status"], "cancelled_stop_before_fill")
        c[1] = 95.01
        self.assertEqual(self.entry(o, closes=c, low=[97] * 8)["fill"]["status"], "filled")

    def test_stop_check_starts_at_the_close_of_the_fill_session(self):
        o = [99, 100, 90, 89, 88, 87, 86, 85]              # fills idx1 @100, closes 94 (<= 95) the same day
        c = [99.5, 94, 89, 88, 87, 86, 85, 84]
        r = self.entry(o, closes=c, low=[80] * 8)
        self.assertEqual(r["fill"]["status"], "filled")
        plan = r["lines"]["plan"]
        self.assertEqual(legs(plan), [(DAYS[1], "buy", 100, 200, "fill"), (DAYS[2], "sell", 90, 200, "stop")])
        self.assertEqual(plan["legs"][1]["trigger_date"], DAYS[1])

    def test_a_close_below_the_stop_on_the_fill_day_of_a_limit_fill_is_a_stop_not_a_cancel(self):
        o = [99, 102, 90, 89, 88, 87, 86, 85]
        c = [99.5, 94, 89, 88, 87, 86, 85, 84]
        r = self.entry(o, closes=c, low=[93] * 8)
        self.assertEqual(r["fill"]["status"], "filled")
        self.assertEqual(r["fill"]["method"], "limit")
        self.assertEqual(legs(r["lines"]["plan"])[1][4], "stop")

    def test_missing_open_skips_the_session_and_is_flagged(self):
        o = [99, None, 100, 100, 100, 100, 100, 100]
        r = self.entry(o, low=[97] * 8, sessions=3)
        self.assertEqual((r["fill"]["status"], r["fill"]["index"]), ("filled", 2))
        for ln in r["lines"].values():
            self.assertIn("missing_open", ln["flags"])
        o2 = [99, None, 98, 98, 98, 98, 98, 98]
        r2 = self.entry(o2, low=[97] * 8, sessions=2)
        self.assertEqual(r2["fill"]["status"], "unfilled")
        self.assertIn("missing_open", r2["lines"]["hold"]["flags"])

    def test_every_session_of_the_window_without_an_open_is_not_fillable(self):
        o = [99, None, None, 100, 100, 100, 100, 100]
        r = self.entry(o, low=[97] * 8, sessions=2)
        self.assertEqual(r["fill"]["status"], "not_fillable")
        self.assertEqual({v["status"] for v in r["lines"].values()}, {"not_fillable"})
        self.assertEqual(self.entry(o, low=[97] * 8, sessions=3)["fill"]["status"], "filled")

    def test_missing_low_disables_the_limit_rule_only(self):
        o = [99, 102, 100, 100, 100, 100, 100, 100]
        low = [98, None, 99, 99, 99, 99, 99, 99]
        self.assertEqual(self.entry(o, low=low)["fill"]["index"], 2)

    def test_window_still_open_is_pending(self):
        o = [99, 98, 98, 98, 98, 98, 98, 98]
        r = self.entry(o, low=[97] * 8, sessions=5, as_of="2026-03-05")        # idx0..3 known, 3 of 5 scanned
        self.assertEqual(r["fill"]["status"], "pending")
        self.assertEqual({v["status"] for v in r["lines"].values()}, {"pending"})
        r2 = self.entry(o, low=[97] * 8, sessions=5, as_of="2026-03-09")      # idx5: all 5 sessions scanned
        self.assertEqual(r2["fill"]["status"], "unfilled")

    def test_cap_date_inside_the_window_ends_it_as_expired(self):
        # horizon 2 -> cap_date 3/4 (idx2); idx3 is past it, so only idx1 and idx2 can fill
        o = [99, 98, 98, 100, 100, 100, 100, 100]
        r = self.entry(o, low=[97] * 8, plan_kw={"horizon_cap_days": 2})
        self.assertEqual(r["fill"]["status"], "expired_unfilled")
        self.assertEqual(r["fill"]["sessions_scanned"], 2)
        self.assertEqual(self.entry([99, 98, 100, 100, 100, 100, 100, 100], low=[97] * 8,
                                    plan_kw={"horizon_cap_days": 2})["fill"]["index"], 2)

    def test_exit_review_before_a_late_fill_cancels_the_plan_line_only(self):
        # EXIT effective 3/3 23:59:59 executes at the 3/4 open (idx2); the order fills on idx3 -> plan line cancelled
        o = [99, 98, 98, 100, 100, 100, 100, 100]
        r = self.entry(o, low=[97] * 8, reviews=[review("r1", "2026-03-03T23:59:59-05:00", "EXIT")])
        self.assertEqual(r["fill"]["index"], 3)
        self.assertEqual(r["lines"]["plan"]["status"], "cancelled_before_fill")
        self.assertEqual(r["lines"]["hold"]["status"], "open")

    def test_splits_in_the_scanned_window_are_not_settleable(self):
        o = [99, 98, 98, 100, 100, 100, 100, 100]
        r = self.entry(o, low=[97] * 8, splits=[[DAYS[2], "2:1"]])
        self.assertEqual(r["fill"]["status"], "not_settleable")
        self.assertIn("split_in_window", r["lines"]["plan"]["flags"])

    def test_entry_valid_sessions_validation(self):
        for bad in (0, 11, -1, 2.5, True, "5", None):
            with self.subTest(bad=bad):
                with self.assertRaises(PlanMathError) as ctx:
                    run(plan=mk_plan(entry_valid_sessions=bad))
                self.assertTrue(str(ctx.exception).startswith("INVALID_PLAN"))
        for ok in (1, 10, 5.0):
            run(plan=mk_plan(entry_valid_sessions=ok))


# ---------------------------------------------------------------- rework 4 (astra recheck 3)

def bars_for(opens, closes, low=None, n=None):
    n = len(opens) if n is None else n
    return mk_bars(opens[:n], closes[:n], None, None if low is None else low[:n])


class ReworkFourTests(unittest.TestCase):
    """astra recheck 3: splits before every price-dependent outcome (#1), EXIT before any fill (#3), calendar coverage
    of a non-trading cap date (#4)."""

    def statuses(self, r):
        return {k: v["status"] for k, v in r["lines"].items()}

    def entry(self, opens, low=None, sessions=5, closes=None, **kw):
        closes = CLOSE if closes is None else closes
        return run(opens=opens, closes=closes, low=low, plan=with_sessions(sessions, **kw.pop("plan_kw", {})), **kw)

    # #1 -------------------------------------------------------------------------------------------------------
    def test_unparsed_split_is_checked_before_an_expiry(self):
        # astra's counterexample: 5-session order, band [99, 101]; 3/3 opens 105 and trades down to 103 only; horizon 1
        # (cap 3/3) truncates the window to that one session; 3/4 has a split whose ratio is unreadable.
        o = [99, 105, 105, 105, 105, 105, 105, 105]
        low = [98, 103, 103, 103, 103, 103, 103, 103]
        kw = dict(low=low, plan_kw={"horizon_cap_days": 1})
        base = self.entry(o, **kw)
        self.assertEqual((base["fill"]["status"], base["fill"]["sessions_scanned"]), ("expired_unfilled", 1))
        r = self.entry(o, unparsed_splits=["2026-03-04"], **kw)
        self.assertEqual(r["fill"]["status"], "not_settleable")
        for ln in r["lines"].values():
            self.assertEqual((ln["status"], ln["flags"], ln["net"]), ("not_settleable", ["split_ratio_unparsed"], None))
        # a READABLE split after the truncated window does not matter (the caller restored the 3/3 prices) ...
        self.assertEqual(self.entry(o, splits=[["2026-03-04", "2:1"]], **kw)["fill"]["status"], "expired_unfilled")
        # ... one inside it does
        inside = self.entry(o, splits=[["2026-03-03", "2:1"]], **kw)
        self.assertEqual(set(self.statuses(inside).values()), {"not_settleable"})
        self.assertIn("split_in_window", inside["lines"]["plan"]["flags"])

    def test_split_checks_come_before_pending_unfilled_and_stop_cancellation(self):
        o = [99, 98, 98, 98, 98, 98, 98, 98]
        later = ["2026-03-20"]                   # e.g. the day after the scoring window: every bar is affected
        cases = {
            "pending": dict(opens=o, low=[97] * 8, sessions=5, as_of="2026-03-05"),
            "unfilled": dict(opens=o, low=[97] * 8, sessions=3),
            "cancelled_stop_before_fill": dict(opens=[99, 98, 100, 100, 100, 100, 100, 100], low=[97] * 8,
                                               closes=[99.5, 94, 99, 99, 99, 99, 99, 99]),
        }
        for status, kw in cases.items():
            with self.subTest(status=status):
                self.assertEqual(self.entry(**kw)["fill"]["status"], status)
                r = self.entry(unparsed_splits=later, **kw)
                self.assertEqual(r["fill"]["status"], "not_settleable")
                self.assertEqual(set(self.statuses(r).values()), {"not_settleable"})

    def test_no_session_on_or_before_the_cap_is_expired_whatever_the_splits(self):
        # frozen Friday 3/6 after the close, horizon 1 -> cap Saturday 3/7; the first open is Monday 3/9: no price is
        # ever compared with the band, so splits do not matter
        plan = with_sessions(5, horizon_cap_days=1, frozen_at="2026-03-06T17:00:00-05:00")
        r = run(plan=plan, unparsed_splits=["2026-03-09"], splits=[["2026-03-09", "2:1"]])
        self.assertEqual(self.statuses(r), dict.fromkeys(pm.LINE_NAMES, "expired_unfilled"))
        self.assertEqual(r["lines"]["plan"]["flags"], [])
        friday = Bars(DAYS[:5], [100.0] * 5, [100.0] * 5, [100.0] * 5)
        r = settle(plan, [], [], friday, "2026-03-08", unparsed_splits=["2026-03-09"])
        self.assertEqual(r["fill"]["status"], "expired_unfilled")

    # #3 -------------------------------------------------------------------------------------------------------
    def test_exit_before_any_fill_cancels_the_plan_line_whatever_comes_later(self):
        # astra's counterexample: frozen 3/2 after the close, 3 sessions, opens 105 and lows 104 (the top is 101);
        # EXIT effective 3/3 17:00 takes effect at the 3/4 open
        o = [99, 105, 105, 105, 105, 105, 105, 105]
        low = [98, 104, 104, 104, 104, 104, 104, 104]
        exit_ = [review("x", "2026-03-03T17:00:00-05:00", "EXIT")]
        on_0304 = self.entry(o, low=low, sessions=3, as_of="2026-03-04", reviews=exit_)
        on_0305 = self.entry(o, low=low, sessions=3, as_of="2026-03-05", reviews=exit_)
        touched = list(low)
        touched[3] = 101                          # 3/5, the last session of the order, trades down to the top
        filled_late = self.entry(o, low=touched, sessions=3, as_of="2026-03-05", reviews=exit_)
        self.assertEqual(self.statuses(on_0304), {"plan": "cancelled_before_fill", "hold": "pending",
                                                  "simple_exit": "pending"})
        self.assertEqual(self.statuses(on_0305), {"plan": "cancelled_before_fill", "hold": "unfilled",
                                                  "simple_exit": "unfilled"})
        self.assertEqual(self.statuses(filled_late), {"plan": "cancelled_before_fill", "hold": "open",
                                                      "simple_exit": "open"})
        self.assertEqual((filled_late["fill"]["price"], filled_late["fill"]["method"]), (101, "limit"))
        for r in (on_0304, on_0305, filled_late):
            plan_line = r["lines"]["plan"]
            self.assertEqual((plan_line["legs"], plan_line["net"], plan_line["costs"]), ([], None, None))

    def test_exit_after_the_order_ended_or_not_yet_executed_changes_nothing(self):
        o = [99, 105, 105, 105, 105, 105, 105, 105]
        low = [98, 104, 104, 104, 104, 104, 104, 104]
        exit_ = [review("x", "2026-03-03T17:00:00-05:00", "EXIT")]
        # a one-session order already ended unfilled at the 3/3 close, before the EXIT's 3/4 open
        self.assertEqual(set(self.statuses(self.entry(o, low=low, sessions=1, reviews=exit_)).values()), {"unfilled"})
        # cancelled at the 3/3 close by the stop before the EXIT's 3/4 open
        stop = self.entry(o, low=low, closes=[99.5, 94, 99, 99, 99, 99, 99, 99], reviews=exit_)
        self.assertEqual(set(self.statuses(stop).values()), {"cancelled_stop_before_fill"})
        # the EXIT's first open (3/4) is not in the calendar yet: the order is still live
        early = self.entry(o, low=low, sessions=3, as_of="2026-03-03",
                           reviews=[review("x", "2026-03-03T15:00:00-05:00", "EXIT")])
        self.assertEqual(set(self.statuses(early).values()), {"pending"})

    # #4 -------------------------------------------------------------------------------------------------------
    def test_saturday_freeze_with_a_sunday_cap_is_expired_once_the_weekend_is_covered(self):
        # astra's counterexample: frozen Saturday 3/7, horizon 1 -> cap Sunday 3/8, scored Sunday, calendar to Friday 3/6
        for plan in (with_sessions(5, horizon_cap_days=1, frozen_at="2026-03-07T12:00:00-05:00"),
                     mk_plan(horizon_cap_days=1, frozen_at="2026-03-07T12:00:00-05:00")):     # new and old records
            friday = Bars(DAYS[:5], [100.0] * 5, [100.0] * 5, [100.0] * 5)
            r = settle(plan, [], [], friday, "2026-03-08")
            self.assertEqual(r["cap_date"], "2026-03-08")
            self.assertEqual(self.statuses(r), dict.fromkeys(pm.LINE_NAMES, "expired_unfilled"))
            self.assertEqual(settle(plan, [], [], friday, "2026-03-07")["fill"]["status"], "pending")    # before the cap
            # Friday has no bar: a missing weekday is unknown (missing data or a holiday), not "no session"
            thursday = Bars(DAYS[:4], [100.0] * 4, [100.0] * 4, [100.0] * 4)
            self.assertEqual(settle(plan, [], [], thursday, "2026-03-08")["fill"]["status"], "pending")

    def test_a_missing_weekday_before_the_cap_keeps_a_started_order_pending(self):
        # frozen 3/2 after the close, 5 sessions, horizon 3 -> cap Thursday 3/5; opens 98 below the band; scored Friday
        plan = with_sessions(5, horizon_cap_days=3)
        o, c = [99, 98, 98, 98], CLOSE[:4]
        gap = Bars(DAYS[:3], o[:3], c[:3], c[:3], [97] * 3)      # Thursday 3/5 has no bar yet
        self.assertEqual(settle(plan, [], [], gap, "2026-03-06")["fill"]["status"], "pending")
        full = Bars(DAYS[:4], o, c, c, [97] * 4)                # the calendar reaches the cap date
        self.assertEqual(settle(plan, [], [], full, "2026-03-06")["fill"]["status"], "expired_unfilled")
        past = Bars(DAYS[:5], o + [98], CLOSE[:5], CLOSE[:5], [97] * 5)   # a session after the cap date is in the calendar
        self.assertEqual(settle(plan, [], [], past, "2026-03-06")["fill"]["status"], "expired_unfilled")

    def test_calendar_end(self):
        self.assertIsNone(pm._calendar_end([], "2026-03-08"))
        self.assertEqual(pm._calendar_end(DAYS[:5], "2026-03-08"), "2026-03-08")    # Fri, then Sat and Sun only
        self.assertEqual(pm._calendar_end(DAYS[:5], "2026-03-06"), "2026-03-06")
        self.assertEqual(pm._calendar_end(DAYS[:5], "2026-03-09"), "2026-03-06")    # Monday has no bar: unknown
        self.assertEqual(pm._calendar_end(DAYS[:4], "2026-03-08"), "2026-03-05")


# ---------------------------------------------------------------- rework 4: shared price preparation and paper position

def response(rows, splits=(), incomplete=False, unparsed_after=0):
    out = {"rows": [list(r) for r in rows], "splits": [list(s) for s in splits], "last_row_incomplete_session": incomplete}
    if unparsed_after:
        out["unparsed_splits_after_cutoff"] = unparsed_after
    return out


ROWS = [["2026-03-02", "50", "51", "49", "50", "50", "2000"], ["2026-03-03", "100", "102", "99", "101", "101", "1000"],
        ["2026-03-04", "101", "103", "100", "102", "102", "1000"]]


class AsTradedTests(unittest.TestCase):
    def test_split_restored_and_unfinished_last_row_dropped(self):
        prep = pm.as_traded(response(ROWS, splits=[["2026-03-03", "2:1"]], incomplete=True), "2026-03-04")
        self.assertEqual(prep["rows"], [["2026-03-02", 100.0, 102.0, 98.0, 100.0, 100.0, 1000],
                                        ["2026-03-03", "100", "102", "99", "101", "101", "1000"]])
        self.assertEqual((prep["dropped"], prep["splits"], prep["unparsed_splits"], prep["unreadable"]),
                         ("2026-03-04", [["2026-03-03", "2:1"]], [], []))

    def test_rows_after_end_or_last_complete_and_splits_after_end_are_left_out(self):
        prep = pm.as_traded(response(ROWS, splits=[["2026-03-04", "2:1"]]), "2026-03-03")
        self.assertEqual([r[0] for r in prep["rows"]], ["2026-03-02", "2026-03-03"])
        self.assertEqual((prep["splits"], prep["dropped"]), ([], None))
        self.assertEqual(prep["rows"][0][1], "50")
        late = pm.as_traded(response(ROWS), "2026-03-04", last_complete="2026-03-03")
        self.assertEqual(([r[0] for r in late["rows"]], late["dropped"]), (["2026-03-02", "2026-03-03"], "2026-03-04"))

    def test_unreadable_ratios_are_reported_for_settle(self):
        prep = pm.as_traded(response(ROWS, splits=[["2026-03-03", "N/A"]]), "2026-03-04")
        self.assertEqual(prep["rows"][0][1], "50")                          # not restored, not guessed
        self.assertEqual((prep["unparsed_splits"], prep["unreadable"]), (["2026-03-03"], ["2026-03-03（N/A）"]))
        after = pm.as_traded(response(ROWS, unparsed_after=1), "2026-03-04")
        self.assertEqual((after["unparsed_splits"], after["unparsed_after_cutoff"]), (["2026-03-05"], 1))

    def test_split_factor(self):
        self.assertEqual([pm.split_factor(x) for x in ("2:1", "1:10", "N/A", None, "0:1", "3")], [2.0, 0.1, None, None,
                                                                                                 None, None])


class PositionSnapshotTests(unittest.TestCase):
    """Base path with a 5-session order: fill 3/3 open 100 x 200 shares, R0 1000."""

    def snap(self, opens=OPEN, closes=CLOSE, as_of="2026-03-06", plan=None, reviews=(), **kw):
        plan = plan or with_sessions(5)
        bars = mk_bars(opens, closes)
        settled = settle(plan, [], list(reviews), bars, as_of, **kw)
        return pm.position_snapshot(settled, bars, plan["r0"])

    def test_open_position_is_valued_at_the_last_close(self):
        s = self.snap()          # close 3/6 = 104: (104 - 100) x 200 = 800 -> 0.8R
        self.assertEqual((s["line_status"], s["remaining_shares"], s["last_close"], s["last_close_date"]),
                         ("open", 200, 104, "2026-03-06"))
        self.assertEqual((s["unrealized_pnl"], s["unrealized_r"], s["reason"]), (800.0, 0.8, None))
        self.assertEqual(s["fill"], {"filled": True, "date": "2026-03-03", "price": 100, "method": "open", "shares": 200,
                                     "valid_sessions": 5, "sessions_scanned": 1})

    def test_after_a_reduce_only_the_remaining_shares_count(self):
        # REDUCE effective 3/3 17:00 sells 100 at the 3/4 open; 100 left: (104 - 100) x 100 = 400 -> 0.4R
        s = self.snap(reviews=[review("r", "2026-03-03T17:00:00-05:00", "REDUCE")])
        self.assertEqual((s["remaining_shares"], s["unrealized_pnl"], s["unrealized_r"]), (100, 400.0, 0.4))

    def test_closed_position_has_no_unrealized_r(self):
        s = self.snap(opens=GAP_OPEN, closes=GAP_CLOSE, as_of="2026-03-09")    # stopped out at the 3/5 open
        self.assertEqual((s["line_status"], s["remaining_shares"], s["unrealized_pnl"], s["unrealized_r"]),
                         ("closed", 0, None, None))
        self.assertIn("closed", s["reason"])
        self.assertEqual((s["last_close"], s["last_close_date"]), (87, "2026-03-09"))

    def test_no_fill_has_no_unrealized_r_and_says_why(self):
        pending = self.snap(as_of="2026-03-02")
        self.assertEqual((pending["line_status"], pending["fill"]["filled"], pending["unrealized_r"]),
                         ("pending", False, None))
        self.assertIn("not filled yet", pending["reason"])
        cancelled = self.snap(opens=[99, 98, 100, 100, 100, 100, 100, 100],
                              reviews=[review("x", "2026-03-02T18:00:00-05:00", "EXIT")])
        self.assertEqual((cancelled["line_status"], cancelled["fill"]["filled"], cancelled["remaining_shares"],
                          cancelled["unrealized_r"]), ("cancelled_before_fill", False, 0, None))

    def test_not_settleable_gives_no_numbers(self):
        s = self.snap(splits=[["2026-03-04", "2:1"]])
        self.assertEqual((s["line_status"], s["remaining_shares"], s["last_close"], s["unrealized_r"]),
                         ("not_settleable", None, None, None))
        self.assertIn("split_in_window", s["reason"])

    def test_stale_close_is_flagged(self):
        closes = list(CLOSE)
        closes[4] = None                     # 3/6 has no close: valued at the 3/5 close 103
        s = self.snap(closes=closes)
        self.assertEqual((s["last_close"], s["last_close_date"], s["unrealized_pnl"]), (103, "2026-03-05", 600.0))
        self.assertIn("stale_valuation", s["flags"])

    def test_old_record_fill(self):
        s = self.snap(plan=mk_plan())
        self.assertEqual(s["fill"], {"filled": True, "date": "2026-03-03", "price": 100, "method": "open", "shares": 200})


class ReworkFiveSnapshotTests(unittest.TestCase):
    """Opus review 4 #6: a pending order with an EXIT review already saved says it is cancelled at the next open."""

    ABOVE = [99, 110, 110, 110, 110, 110, 110, 110]       # every open above the band [99, 101], low = open: no fill

    def snap(self, as_of, reviews, saved, opens=ABOVE):
        plan, bars = with_sessions(5), mk_bars(opens, CLOSE)
        settled = settle(plan, [], list(reviews), bars, as_of)
        return pm.position_snapshot(settled, bars, plan["r0"], exit_review_saved=saved)

    def test_exit_after_the_price_cutoff(self):
        # EXIT effective 3/4 23:59:59 (a replay review that day): settle at 3/4 ignores it, the order is still pending
        exit_ = [review("x", "2026-03-04T23:59:59-05:00", "EXIT")]
        s = self.snap("2026-03-04", exit_, True)
        self.assertEqual((s["line_status"], s["remaining_shares"], s["unrealized_r"]), ("pending", 0, None))
        self.assertEqual(s["reason"], "an EXIT review is already saved: the limit order is cancelled at the next open, "
                                      "before any fill; nothing is held")
        self.assertIn("still live", self.snap("2026-03-04", [], False)["reason"])     # no EXIT: unchanged text
        # the next session: cancelled_before_fill, its own reason
        after = self.snap("2026-03-05", exit_, True)
        self.assertEqual((after["line_status"], after["reason"]),
                         ("cancelled_before_fill", "an EXIT review cancelled the order before any fill: nothing is held"))

    def test_exit_within_the_cutoff_whose_open_is_not_in_the_bars_yet(self):
        s = self.snap("2026-03-04", [review("x", "2026-03-04T15:00:00-05:00", "EXIT")], True)
        self.assertEqual(s["line_status"], "pending")
        self.assertIn("EXIT review is already saved", s["reason"])

    def test_other_statuses_keep_their_reason(self):
        exit_ = [review("x", "2026-03-06T23:59:59-05:00", "EXIT")]
        held = self.snap("2026-03-06", exit_, True, opens=OPEN)            # filled 3/3: still open at 3/6
        self.assertEqual((held["line_status"], held["reason"]), ("open", None))
        unfilled = self.snap("2026-03-10", [review("x", "2026-03-10T23:59:59-04:00", "EXIT")], True)
        self.assertEqual((unfilled["line_status"], unfilled["reason"]),
                         ("unfilled", "the limit order expired without a fill: nothing is held"))


def walkthrough(start, end, frozen_at, band, stop, shares, r0, horizon, opens, closes, as_of):
    """Synthetic bars that carry the prices of a historical walkthrough on the days that matter (weekday calendar)."""
    days = [d for d in business_days(start, 200) if d <= end]
    o = [opens.get(d, opens["default"]) for d in days]
    c = [closes.get(d, closes["default"] if d < closes["switch"] else closes["after"]) for d in days]
    plan = {"frozen_at": frozen_at, "entry_band": band, "price_invalidation": stop, "shares_planned": shares, "r0": r0,
            "horizon_cap_days": horizon, "entry_valid_sessions": 3}
    return settle(plan, [], [], Bars(days, o, c, list(c), list(o)), as_of)


class WalkthroughRegressionTests(unittest.TestCase):
    """IBM and GS (hist-plan2, astra recheck 3 hand calculation): the numbers must not change."""

    def check(self, r, plan_line, hold, pairs):
        for name, want in (("plan", plan_line), ("simple_exit", plan_line), ("hold", hold)):
            ln = r["lines"][name]
            self.assertEqual((ln["status"], ln["gross"], ln["costs"], ln["net"], ln["r"], ln["min_close_r"]), want, name)
        self.assertEqual(r["pairs"], pairs)

    def test_ibm(self):
        # 54 x (242.75 - 265.71) = -1,239.84; costs 54 x (265.71 + 242.75) x 0.001 = 27.46; net -1,267.30; R -1.271
        # hold: 54 x (266.68 - 265.71) = +52.38; costs 28.75; net +23.63; R +0.024; lowest close 221.04 -> -2.420R
        r = walkthrough("2025-02-04", "2025-05-16", "2025-02-05T04:59:59Z", [259.0, 270.0], 246.0, 54, 996.84, 100,
                        {"default": 255.0, "2025-02-05": 265.71, "2025-03-14": 242.75},
                        {"default": 250.0, "switch": "2025-03-14", "after": 240.0, "2025-03-13": 245.80,
                         "2025-04-08": 221.04, "2025-05-15": 266.68}, "2025-11-27")
        self.assertEqual((r["fill"]["date"], r["fill"]["price"], r["cap_trading_day"]), ("2025-02-05", 265.71, "2025-05-15"))
        self.check(r, ("closed", -1239.84, 27.46, -1267.3, -1.271, -1.079), ("closed", 52.38, 28.75, 23.63, 0.024, -2.42),
                   {"plan_minus_hold": {"usd": -1290.93, "r": -1.295}, "plan_minus_simple": {"usd": 0.0, "r": 0.0}})

    def test_gs(self):
        # 16 x (1,074.65 - 1,148.42) = -1,180.32; costs 35.57; net -1,215.89; R -1.267; lowest close 1,065.22 -> -1.387R
        # hold: 16 x (926.81 - 1,148.42) = -3,545.76; costs 33.20; net -3,578.96; R -3.728; lowest 865.84 -> -4.710R
        r = walkthrough("2026-07-14", "2026-11-13", "2026-07-15T03:59:59Z", [1110.0, 1170.0], 1080.0, 16, 960.0, 120,
                        {"default": 1100.0, "2026-07-15": 1148.42, "2026-07-20": 1074.65},
                        {"default": 1100.0, "switch": "2026-07-20", "after": 950.0, "2026-07-17": 1065.22,
                         "2026-09-15": 865.84, "2026-11-11": 926.81}, "2026-11-27")
        self.assertEqual((r["fill"]["date"], r["fill"]["price"], r["cap_trading_day"]), ("2026-07-15", 1148.42, "2026-11-11"))
        self.check(r, ("closed", -1180.32, 35.57, -1215.89, -1.267, -1.387),
                   ("closed", -3545.76, 33.2, -3578.96, -3.728, -4.71),
                   {"plan_minus_hold": {"usd": 2363.07, "r": 2.462}, "plan_minus_simple": {"usd": 0.0, "r": 0.0}})


class HardStopTests(unittest.TestCase):
    """earnings_follow: hard stop = fill - 2 x (fill - 95) = 100 - 10 = 90 on the plan and simple_exit lines only.
    Legacy plan (no entry_valid_sessions): fills at the idx1 open 100; cap close idx5 = 105."""

    LOW = [98, 99, 100, 101, 102, 103, 104, 105]

    def go(self, template="earnings_follow", opens=OPEN, low=LOW, **kw):
        plan = mk_plan() if template is None else mk_plan(template=template)
        return run(opens=opens, plan=plan, low=low, **kw)

    def test_intraday_low_sells_at_hard_stop_price(self):
        low = list(self.LOW)
        low[3] = 89                      # idx3 (3/5) low <= 90, open 102 above it
        r = self.go(low=low)
        self.assertEqual(r["hard_stop"], 90.0)
        for name in ("plan", "simple_exit"):
            self.assertEqual(legs(r["lines"][name]), [("2026-03-03", "buy", 100, 200, "fill"),
                                                      ("2026-03-05", "sell", 90.0, 200, "hard_stop")], name)
            self.assertEqual(r["lines"][name]["status"], "closed")
        self.assertEqual(r["lines"]["plan"]["gross"], -2000.0)      # (90 - 100) x 200

    def test_gap_open_below_hard_stop_sells_at_open(self):
        opens = [99, 100, 101, 85, 84, 83, 82, 81]
        low = [98, 99, 100, 84, 83, 82, 81, 80]
        r = self.go(opens=opens, low=low)
        self.assertEqual(legs(r["lines"]["plan"])[-1], ("2026-03-05", "sell", 85, 200, "hard_stop"))
        self.assertEqual(legs(r["lines"]["simple_exit"])[-1], ("2026-03-05", "sell", 85, 200, "hard_stop"))

    def test_fill_day_intraday_trigger(self):
        low = list(self.LOW)
        low[1] = 88                      # fill day low touches 90: fill assumed first, then stopped
        r = self.go(low=low)
        self.assertEqual(legs(r["lines"]["plan"]), [("2026-03-03", "buy", 100, 200, "fill"),
                                                    ("2026-03-03", "sell", 90.0, 200, "hard_stop")])

    def test_missing_low_skips_check_and_flags(self):
        r = self.go(low=None)            # no lows at all: nothing can trigger
        self.assertIn("missing_low", r["lines"]["plan"]["flags"])
        self.assertEqual(legs(r["lines"]["plan"])[-1], ("2026-03-09", "sell", 105, 200, "cap"))
        low = list(self.LOW)
        low[3] = None                    # one missing day among valid lows: flagged, others still checked
        r = self.go(low=low)
        self.assertIn("missing_low", r["lines"]["plan"]["flags"])

    def test_catalyst_event_and_legacy_records_unchanged(self):
        low = list(self.LOW)
        low[3] = 89
        low[4] = 50                      # would trigger a hard stop twice over
        base = self.go(template=None, low=low)
        cat = self.go(template="catalyst_event", low=low)
        self.assertEqual(base, cat)
        self.assertNotIn("hard_stop", cat)
        for name in ("plan", "hold", "simple_exit"):
            self.assertNotIn("hard_stop", [g[4] for g in legs(cat["lines"][name])])
            self.assertNotIn("missing_low", cat["lines"][name]["flags"])
        self.assertEqual(legs(cat["lines"]["plan"])[-1], ("2026-03-09", "sell", 105, 200, "cap"))

    def test_hold_line_has_no_hard_stop(self):
        low = list(self.LOW)
        low[3] = 89
        r = self.go(low=low)
        self.assertEqual(legs(r["lines"]["hold"])[-1], ("2026-03-09", "sell", 105, 200, "cap"))
        self.assertNotIn("missing_low", r["lines"]["hold"]["flags"])

    def test_revision_does_not_move_hard_stop(self):
        low = list(self.LOW)
        low[3] = 91                      # above 90: not triggered even though a revised stop is higher
        r = self.go(low=low, revisions=[rev("2026-03-03T17:00:00-05:00", price_invalidation=98)])
        self.assertEqual(r["hard_stop"], 90.0)
        self.assertNotIn("hard_stop", [g[4] for g in legs(r["lines"]["plan"])])


class InputValidationTests(unittest.TestCase):
    def test_errors_carry_codes(self):
        cases = [
            (dict(as_of="03/11/2026"), "INVALID_AS_OF"),
            (dict(plan=mk_plan(horizon_cap_days=0)), "INVALID_PLAN"),
            (dict(plan=mk_plan(horizon_cap_days=121)), "INVALID_PLAN"),
            (dict(plan=mk_plan(entry_band=[101, 99])), "INVALID_PLAN"),
            (dict(plan=mk_plan(shares_planned=0)), "INVALID_PLAN"),
            (dict(plan=mk_plan(r0=0)), "INVALID_NUMBER"),
            (dict(reviews=[review("r", "2026-03-03T17:00:00-05:00", "BUY")]), "INVALID_REVIEW"),
            (dict(revisions=[rev("2026-03-03T10:00:00-05:00", price_invalidation=-1)]), "INVALID_REVISION"),
        ]
        for kw, code in cases:
            with self.assertRaises(PlanMathError, msg=str(kw)) as cm:
                run(**kw)
            self.assertTrue(str(cm.exception).startswith(code + ":"), f"{kw}: {cm.exception}")

    def test_bad_bars(self):
        bad = Bars(["2026-03-03", "2026-03-02"], [1, 1], [1, 1], [1, 1])
        with self.assertRaises(PlanMathError) as cm:
            settle(mk_plan(), [], [], bad, "2026-03-11")
        self.assertTrue(str(cm.exception).startswith("INVALID_BARS:"))
        short = Bars(DAYS[:3], [1, 1], [1, 1, 1], [1, 1, 1])
        with self.assertRaises(PlanMathError):
            settle(mk_plan(), [], [], short, "2026-03-11")

    def test_constants(self):
        self.assertEqual((pm.COST_BPS_PER_SIDE, pm.CORP_ACTION_TOL, pm.MAX_HORIZON_DAYS), (10, 0.015, 120))


if __name__ == "__main__":
    unittest.main()

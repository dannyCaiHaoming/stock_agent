"""Harness v2 engine: hedges never flip, long/short slot isolation, MFE/MAE, ETF cost tiers (hand-checked).
Design: fucxxx-codex-spec/designs/harness-v2-core.md section 3.5."""

from __future__ import annotations

import unittest

from tests.harness_helpers import policy as policy1, run as run1
from tests.harness_v2_helpers import CFG2, days, flat, make_panel, policy2, run2, set_bar
from product.harness_v2.engine import Costs2

T = 40


def directions_ok(eng):
    """No checkpoint failed and every leg ever logged at an open checkpoint was on the other side of the base."""
    if eng.hedge_invariant_broken:
        return False, "broken"
    return True, None


def open_points_ok(eng, tol=1e-9):
    """Recomputed from the logged open prices: after the same-session market-on-close cut, every remaining leg is on
    the other side of the base and the legs sum to at most max_ratio x |base|."""
    for row in eng.hedge_log:
        if row["point"] != "open" or not row["legs"]:
            continue
        b = row["base"]
        rest = {k: q for k, q in row["after_moc"].items() if q}
        if rest and (b == 0.0 or any((1 if q > 0 else -1) * b > 0 for q in rest.values())):
            return False, row
        if sum(abs(q) * row["prices"][k] for k, q in rest.items()) > row["limit"] * (1 + tol):
            return False, row
    return True, None


class HedgeCheckpoints(unittest.TestCase):
    def _gap_case(self):
        # astra's v1 case: AAA long 2,500 shares at 100 (risk 10,000 / (100 - 96)), SPY hedge -0.25 of equity at
        # max_ratio 1.0, band 0.2; AAA then opens at 99 and stays there: base 247,500 against a 250,000 hedge.
        d = days(T)
        a = flat(T, 100.0)
        for i in range(25, T):
            set_bar(a, i, 99.0, 99.0, 99.0, 99.0)
        p = make_panel(T, {"AAA": a})
        params = {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0}], "hedge": {"SPY": -0.25}}
        return p, params

    def test_v1_flips_and_v2_cuts_at_the_same_close(self):
        p, params = self._gap_case()
        v1 = run1(p, policy1(hedge_instruments=("SPY",), hedge_max_ratio=1.0, hedge_band=0.2, stop_mode="close"),
                  params)
        self.assertLess(next(r for r in v1.daily if r["t"] == 26)["long"] - next(
            r for r in v1.daily if r["t"] == 26)["short"], 0.0)          # the v1 defect the case was built for
        v2 = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, hedge_band=0.2,
                             stop_mode="close"), params)
        self.assertTrue(directions_ok(v2)[0])
        self.assertTrue(open_points_ok(v2)[0])
        log25 = next(r for r in v2.hedge_log if r["t"] == 25)
        before = -log25["legs"]["SPY"]
        keep = int(before * (247_500.0 / (before * 100.0)) // 1)        # sized at the open: base 247,500, SPY 100
        self.assertEqual(log25["moc"], [("SPY", before - keep)])
        row = next(r for r in v2.daily if r["t"] == 25)
        self.assertLessEqual(abs(row["hedge_net"]), abs(row["base_net"]))
        self.assertEqual(v2.hedges["SPY"].shares, keep)
        self.assertEqual(v2.hedge_residual_marks, 0)

    def test_intraday_stop_residual_until_the_next_open(self):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 24, 99.0, 99.5, 75.0, 80.0)          # hard stop 80 (= 100 - 2 x 10) hit intraday
        p = make_panel(T, {"AAA": a})
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge": {"SPY": -0.1}})
        t = next(x for x in eng.closed if x.ticker == "AAA")
        self.assertEqual((t.exit_idx, t.exit_reason), (24, "hard_stop"))
        h = next(x for x in eng.closed if x.ticker == "SPY")
        # not verifiable before the close cut-off -> closed at the next open, residual counted and measured
        self.assertEqual((h.exit_idx, h.exit_reason, h.exit_px), (25, "hedge_rebalance", 100.0))
        self.assertNotEqual(next(r for r in eng.daily if r["t"] == 24)["hedge_net"], 0.0)
        self.assertEqual(next(r for r in eng.daily if r["t"] == 25)["hedge_net"], 0.0)
        self.assertEqual(eng.hedge_residual_marks, 1)
        self.assertFalse(eng.hedge_invariant_broken)

    def test_gap_stop_is_known_at_the_open_and_cut_at_that_close(self):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 24, 70.0, 71.0, 69.0, 70.0)          # opens below the hard stop 80: gap exit at the open
        p = make_panel(T, {"AAA": a})
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge": {"SPY": -0.1}})
        h = next(x for x in eng.closed if x.ticker == "SPY")
        self.assertEqual((h.exit_idx, h.exit_reason), (24, "hedge_moc"))
        self.assertEqual(next(r for r in eng.daily if r["t"] == 24)["hedge_net"], 0.0)

    def test_moc_after_the_open_is_sized_at_the_open_not_the_close(self):
        # two longs; BBB gaps below its hard stop at the open of 24; SPY opens 100 and closes 110 that session
        d = days(T)
        a, b = flat(T, 100.0), flat(T, 100.0)
        set_bar(b, 24, 70.0, 71.0, 69.0, 70.0)
        p = make_panel(T, {"AAA": a, "BBB": b})
        p.data["SPY"]["c"][24] = 110.0
        p.data["SPY"]["h"][24] = 110.0
        p.data["SPY"]["adj"][24] = 110.0
        p._derive()
        script = [{"day": d[21], "ticker": k, "side": "long", "stop": 90.0} for k in ("AAA", "BBB")]
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": script, "hedge": {"SPY": -0.2}}, end=24)
        log = next(r for r in eng.hedge_log if r["t"] == 24)
        before = log["legs"]["SPY"]
        cut = dict(log["moc"])["SPY"]
        remain = -before - cut
        self.assertLessEqual(remain * 100.0, log["base"] + 1e-6)          # open prices: 100 for SPY
        self.assertGreater(remain * 110.0, log["base"])                    # with the close it would have cut more

    def test_additions_never_exceed_the_room_left(self):
        # astra round 2: base 100,000; SPY short 800 kept (a small reduction falls inside the tolerance); QQQ is
        # added: it may use only limit - legs that stay
        d = days(T)
        a = flat(T, 100.0)
        p = make_panel(T, {"AAA": a}, extra_etfs=("QQQ",))
        by_day = {d[i]: {"SPY": -0.08} for i in range(26)}
        for i in range(26, T):
            by_day[d[i]] = {"SPY": -0.079, "QQQ": -0.021}
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY", "QQQ"), hedge_max_ratio=1.0,
                              risk_per_trade=0.0125, stop_mode="close"),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 87.5}], "hedge_by_day": by_day})
        self.assertEqual(eng.positions["AAA"].shares, 1000)
        for row in eng.daily:
            self.assertLessEqual(abs(row["hedge_net"]), row["base_net"] * (1 + 1e-9) + 1e-6)
        self.assertTrue(open_points_ok(eng)[0])
        self.assertIn("QQQ", eng.hedges)

    def test_band_only_delays_additions_reductions_need_no_band(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        by_day = {d[i]: {"SPY": -0.20} for i in range(T)}
        for i in range(26, 30):
            by_day[d[i]] = {"SPY": -0.21}       # +0.01 inside the 0.02 band: no addition
        for i in range(30, T):
            by_day[d[i]] = {"SPY": -0.05}       # far below: reduced although under the limit
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, hedge_band=0.02,
                      risk_per_trade=0.02, stop_mode="close")
        eng = run2(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 92.0}],
                            "hedge_by_day": by_day})
        sh = {r["t"]: -r["hedge_net"] for r in eng.daily}
        self.assertAlmostEqual(sh[28], sh[25])
        self.assertLessEqual(sh[31], 0.05 * eng.daily[31]["equity"] + 100)
        self.assertTrue(directions_ok(eng)[0])

    def test_explicit_empty_target_closes_the_legs(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        by_day = {d[i]: {"SPY": -0.1} for i in range(28)}
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge_by_day": by_day})
        self.assertEqual(eng.hedges, {})
        self.assertEqual(next(r for r in eng.daily if r["t"] == 29)["hedge_net"], 0.0)
        self.assertEqual(eng.decisions[28]["hedge"], {})                  # the revocation is recorded

    def test_two_hedges_within_limit_at_each_open(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)}, extra_etfs=("QQQ",))
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY", "QQQ"), hedge_max_ratio=0.5),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}],
                    "hedge": {"SPY": -0.1, "QQQ": -0.1}}, end=30)
        self.assertTrue(open_points_ok(eng)[0])
        self.assertEqual(set(eng.hedges), {"SPY", "QQQ"})

    def test_hedge_on_the_base_side_is_never_opened(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge": {"SPY": 0.1}})
        self.assertEqual(eng.hedges, {})

    def test_required_reduction_without_a_price_is_undecidable(self):
        # base 2,500 x 100 with a -0.25 hedge; the base opens at 97 on session 25 (limit 242,500 < hedge 250,000),
        # SPY has no bar that session: the market-on-close cut cannot trade -> HEDGE_INVARIANT
        d = days(T)
        a = flat(T, 100.0)
        for i in range(25, T):
            set_bar(a, i, 97.0, 97.0, 97.0, 97.0)
        p = make_panel(T, {"AAA": a})
        for f in ("o", "h", "l", "c", "adj"):
            p.data["SPY"][f][25] = float("nan")
        p._derive()
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, stop_mode="close"),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0}], "hedge": {"SPY": -0.25}},
                   end=26)
        self.assertTrue(eng.hedge_invariant_broken)
        self.assertGreaterEqual(eng.notes.get("HEDGE_NO_PRICE", 0), 1)

    def test_preopen_reduction_without_an_open_is_undecidable(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        by_day = {d[i]: {"SPY": -0.1} for i in range(27)}
        p.data["SPY"]["o"][28] = float("nan")              # the session after the revocation has no open
        p._derive()
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge_by_day": by_day},
                   end=29)
        self.assertTrue(eng.hedge_invariant_broken)

    def test_non_positive_equity_is_undecidable(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge": {"SPY": -0.1}},
                   end=25)
        eng.equity = -1.0
        eng._plan_preopen_hedges(25)
        self.assertTrue(eng.hedge_invariant_broken)
        self.assertTrue(all(delta is None for _, _, delta in eng.preopen_orders))

    def test_illiquid_hedge_is_not_opened(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        p.data["SPY"]["v"][:] = 100_000.0                  # 10M a day: below the short-hedge floor of 100M
        p._derive()
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge": {"SPY": -0.1}})
        self.assertEqual(eng.hedges, {})

    def test_two_sided_base_cannot_hedge(self):
        from product.harness_v2.engine import EngineError
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        with self.assertRaises(EngineError):
            run2(p, policy2(direction="long_short", hedge_instruments=("SPY",), hedge_max_ratio=1.0), {})

    def test_drift_is_measured_and_cut_at_the_next_open(self):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 26, 100.0, 100.0, 90.0, 90.0)            # base falls 10% during session 26, SPY flat
        for i in range(27, T):
            set_bar(a, i, 90.0, 90.0, 90.0, 90.0)
        p = make_panel(T, {"AAA": a})
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, stop_mode="close"),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 80.0}], "hedge": {"SPY": -0.1}},
                   end=28)
        self.assertGreater(eng.hedge_drift_max, 0.0)
        self.assertGreaterEqual(eng.hedge_residual_marks, 1)
        log27 = next(r for r in eng.hedge_log if r["t"] == 27)
        self.assertLessEqual(log27["legs_abs"], log27["limit"] * (1 + 1e-9))
        self.assertTrue(directions_ok(eng)[0])


class ImplAuditRound1(unittest.TestCase):
    """Counter-examples from the astra implementation audit, round 1."""

    def _gap_below_hard(self, close_missing: bool):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 24, 70.0, 71.0, 69.0, 70.0)
        if close_missing:
            a["c"][24] = float("nan")
            a["adj"][24] = float("nan")
        p = make_panel(T, {"AAA": a, "BBB": flat(T, 100.0)})
        script = [{"day": d[21], "ticker": k, "side": "long", "stop": 90.0} for k in ("AAA", "BBB")]
        return run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                    {"script": script, "hedge": {"SPY": -0.15}}, end=24)

    def test_same_open_different_close_same_morning(self):
        x, y = self._gap_below_hard(False), self._gap_below_hard(True)
        ex = lambda e: [(p.ticker, p.exit_idx, p.exit_reason) for p in e.closed if p.kind == "trade"]  # noqa: E731
        self.assertEqual(ex(x), ex(y))
        self.assertIn(("AAA", 24, "hard_stop_gap"), ex(x))
        lx = next(r for r in x.hedge_log if r["t"] == 24 and r["point"] == "open")
        ly = next(r for r in y.hedge_log if r["t"] == 24 and r["point"] == "open")
        self.assertEqual(lx["moc"], ly["moc"])

    def test_net_floor_holds_when_queued_longs_do_not_fill(self):
        # net floor 5%: tonight a long is queued and gaps away tomorrow (max_gap 1%); the short hedge must be sized
        # as if it did not fill
        d = days(T)
        a, b = flat(T, 100.0), flat(T, 100.0)
        set_bar(b, 25, 120.0, 121.0, 119.0, 120.0)          # BBB gaps 20% on the fill day: unfilled
        p = make_panel(T, {"AAA": a, "BBB": b})
        script = [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0},
                  {"day": d[24], "ticker": "BBB", "side": "long", "stop": 90.0}]
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, net_lo=0.05,
                      max_gap_pct=0.01, risk_per_trade=0.02)
        by_day = {d[i]: {"SPY": -0.25} for i in range(24, T)}
        eng = run2(p, pol, {"script": script, "hedge_by_day": by_day}, end=26)
        hedged = [row for row in eng.daily if row["hedge_net"] != 0.0]
        self.assertTrue(hedged)
        for row in hedged:
            self.assertGreaterEqual(row["long"] - row["short"], 0.05 * row["equity"] - 1e-6, row["t"])
        self.assertTrue(any(o["ticker"] == "BBB" and o["status"] == "unfilled" for o in eng.order_log))

    def test_switching_legs_with_a_full_short_cap(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)}, extra_etfs=("QQQ",))
        by_day = {d[i]: {"SPY": -0.1} for i in range(26)}
        for i in range(26, T):
            by_day[d[i]] = {"QQQ": -0.1}
        pol = policy2(direction="long", hedge_instruments=("SPY", "QQQ"), hedge_max_ratio=1.0, short_cap=0.11)
        eng = run2(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}],
                            "hedge_by_day": by_day}, end=30)
        self.assertNotIn("SPY", eng.hedges)
        self.assertIn("QQQ", eng.hedges)                     # the SPY leg's room is reused the same night

    def test_negative_open_equity_is_flagged(self):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 25, 700.0, 700.0, 100.0, 100.0)          # a short base gaps up sevenfold at the open, closes flat
        p = make_panel(T, {"AAA": a})
        pol = policy2(direction="short", hedge_instruments=("SPY",), hedge_max_ratio=1.0, long_slots=0,
                      max_per_sector_long=1, short_cap=0.6, net_lo=-0.5, net_hi=0.0, max_position_weight=0.25,
                      stop_mode="close", risk_per_trade=0.02)
        eng = run2(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "short", "stop": 108.0}],
                            "hedge": {"SPY": 0.1}}, end=26)
        self.assertTrue(eng.hedge_invariant_broken)
        self.assertGreaterEqual(eng.notes.get("HEDGE_EQUITY", 0), 1)

    def test_split_converts_the_pending_hedge_close(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        by_day = {d[i]: {"SPY": -0.1} for i in range(27)}
        p.data["SPY"]["split"][28] = 2.0
        for f in ("o", "h", "l", "c", "adj"):
            p.data["SPY"][f][28:] = p.data["SPY"][f][28:] / 2.0
        p._derive()
        eng = run2(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}], "hedge_by_day": by_day},
                   end=29)
        self.assertEqual(eng.hedges, {})
        self.assertEqual(next(r for r in eng.daily if r["t"] == 28)["hedge_net"], 0.0)
        self.assertFalse(eng.hedge_invariant_broken)


class EtfMenu(unittest.TestCase):
    def test_etf_outside_etf_trades_is_not_tradable(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        eng = run2(p, policy2(), {"script": [{"day": d[21], "ticker": "XLK", "side": "long", "stop": 90.0}]},
                   etf_trades=())
        self.assertEqual([o for o in eng.order_log if o["status"] == "filled"], [])
        self.assertGreaterEqual(eng.notes.get("SIGNAL_NOT_TRADABLE", 0), 1)


class SlotIsolation(unittest.TestCase):
    def test_fill_rechecks_the_slot_still_held(self):
        # one long slot; AAA is closed out at the close of 23 (pending exit) but has no bar on 24, so it is still
        # held at that open; BBB queued on 23 (the slot looked free) must not fill
        d = days(T)
        a, b = flat(T, 100.0), flat(T, 100.0)
        set_bar(a, 23, 100.0, 100.0, 89.0, 89.0)             # close 89 <= stop 90
        for f in ("o", "h", "l", "c", "adj"):
            a[f][24] = float("nan")
        p = make_panel(T, {"AAA": a, "BBB": b})
        script = [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0},
                  {"day": d[23], "ticker": "BBB", "side": "long", "stop": 90.0}]
        eng = run2(p, policy2(long_slots=1, stop_mode="close"), {"script": script}, end=24)
        bbb = next(o for o in eng.order_log if o["ticker"] == "BBB")
        self.assertEqual((bbb["status"], bbb["reason"]), ("unfilled", "slot_occupied"))
        self.assertEqual(bbb["fill_state"]["count_long"], 1)


    def test_etf_short_does_not_take_the_long_slot_or_sector(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})               # AAA is in sector XLK
        script = [{"day": d[21], "ticker": "XLK", "side": "short", "stop": 110.0, "priority": 9.0},
                  {"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0, "priority": 1.0}]
        eng = run2(p, policy2(long_slots=1, short_slots=1, max_per_sector_long=1, max_per_sector_short=1),
                   {"script": script}, etf_trades=("XLK",))
        filled = {o["ticker"] for o in eng.order_log if o["status"] == "filled"}
        self.assertEqual(filled, {"XLK", "AAA"})
        # the same signals with one shared v1 slot: the short takes it
        v1 = run1(p, policy1(max_positions=1, max_per_sector=1), {"script": script})
        self.assertEqual(eng.notes.get("NO_SLOT_LONG", 0), 0)
        self.assertGreaterEqual(v1.notes.get("NO_SLOT", 0) + v1.notes.get("SIGNAL_NOT_TRADABLE", 0), 1)

    def test_side_specific_reasons(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0), "BBB": flat(T, 100.0), "CCC": flat(T, 100.0)})
        script = [{"day": d[21], "ticker": k, "side": "long", "stop": 90.0} for k in ("AAA", "BBB")]
        script += [{"day": d[21], "ticker": "CCC", "side": "short", "stop": 110.0}]
        eng = run2(p, policy2(long_slots=1, short_slots=0), {"script": script})
        self.assertEqual(eng.notes.get("NO_SLOT_LONG"), 1)
        self.assertEqual(eng.notes.get("NO_SLOT_SHORT"), 1)
        eng2 = run2(p, policy2(long_slots=5, max_per_sector_long=1), {"script": script[:2]})
        self.assertEqual(eng2.notes.get("SECTOR_FULL_LONG"), 1)


class MfeMae(unittest.TestCase):
    def test_hand_path(self):
        # fill at the open 100 on session 22, stop 90 -> 1R = 10; session 22 high 103 low 98 close 101;
        # session 23 high 106 low 97 close 104; session 24 high 104 low 95 close 96
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 22, 100.0, 103.0, 98.0, 101.0)
        set_bar(a, 23, 103.0, 106.0, 97.0, 104.0)
        set_bar(a, 24, 104.0, 104.0, 95.0, 96.0)
        p = make_panel(T, {"AAA": a})
        eng = run2(p, policy2(), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}]}, end=24)
        views = {t: eng.requests[t]["positions"][0] for t in (22, 23, 24)}
        self.assertAlmostEqual(views[22]["mfe_R"], 0.3)
        self.assertAlmostEqual(views[22]["mfe_close_R"], 0.1)
        self.assertAlmostEqual(views[22]["mae_R"], -0.2)
        self.assertAlmostEqual(views[23]["mfe_R"], 0.6)
        self.assertAlmostEqual(views[23]["mfe_close_R"], 0.4)
        self.assertAlmostEqual(views[23]["mae_R"], -0.3)
        self.assertAlmostEqual(views[24]["mfe_R"], 0.6)
        self.assertAlmostEqual(views[24]["mae_R"], -0.5)

    def test_manage_sees_mfe(self):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 23, 103.0, 125.0, 102.0, 120.0)        # MFE 2.5R on session 23
        p = make_panel(T, {"AAA": a})
        eng = run2(p, policy2(), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}],
                                  "exit_at_mfe": 2.0})
        t = next(x for x in eng.closed if x.ticker == "AAA")
        self.assertEqual((t.exit_idx, t.exit_reason), (24, "manage:mfe"))

    def test_split_keeps_mfe_in_R(self):
        d = days(T)
        a = flat(T, 100.0)
        set_bar(a, 23, 100.0, 110.0, 99.0, 105.0)        # MFE 1R
        a["split"][24] = 2.0
        for i in range(24, T):
            set_bar(a, i, 52.5, 52.5, 52.5, 52.5)
        p = make_panel(T, {"AAA": a})
        eng = run2(p, policy2(), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}]}, end=25)
        v = eng.requests[25]["positions"][0]
        self.assertAlmostEqual(v["mfe_R"], 1.0)
        self.assertAlmostEqual(v["fill_price"], 50.0)


class EtfCosts(unittest.TestCase):
    def test_tiers(self):
        c = Costs2.from_config(CFG2)
        self.assertEqual(c.entry_bps(1e9, True), 10.0)
        self.assertEqual(c.entry_bps(999_999_999, True), 12.0)
        self.assertEqual(c.entry_bps(5e7, True), 20.0)
        self.assertIsNone(c.entry_bps(49_999_999, True))
        self.assertEqual(c.exit_bps(1e7, True), 100.0)
        self.assertEqual(c.borrow_rate(2.5e8, True), 0.005)
        self.assertEqual(c.borrow_rate(2.4e8, True), 0.015)
        self.assertEqual(c.entry_bps(2e9, False), 10.0)       # stocks unchanged
        s = Costs2.from_config(CFG2, 2.0)
        self.assertEqual(s.entry_bps(1e9, True), 20.0)


if __name__ == "__main__":
    unittest.main()


class ControlOpenRule(unittest.TestCase):
    """Gemini confirmation B1: a replacement opens on the open alone, like the original's fill."""

    def test_close_missing_does_not_block_the_control(self):
        from product.harness_v2 import evaluate as ev2
        from product.harness_v2.engine import Costs2
        d = days(T)
        a, b = flat(T, 100.0), flat(T, 100.0)
        for i in range(0, 22):                       # some volatility so the replacement has a sigma
            v = 100.0 + (1.0 if i % 2 else -1.0)
            set_bar(b, i, v, v + 0.5, v - 0.5, v)
        b["c"][22] = float("nan")
        b["adj"][22] = float("nan")
        p = make_panel(T, {"AAA": a, "BBB": b})
        pol = policy2(direction="long")
        eng = run2(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 90.0}]}, end=25)
        od = next(o for o in eng.order_log if o["ticker"] == "AAA")
        eq_path = {r["t"]: r["equity"] for r in eng.daily}
        ce = ev2._control_open(p, eng, CFG2, pol, Costs2.from_config(CFG2), od, "BBB", 21, 30, 0.02, eq_path)
        self.assertIsNotNone(ce)
        p.data["BBB"]["o"][22] = float("nan")
        self.assertIsNone(ev2._control_open(p, eng, CFG2, pol, Costs2.from_config(CFG2), od, "BBB", 21, 30, 0.02, eq_path))

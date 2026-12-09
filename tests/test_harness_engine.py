"""Harness engine: fills, costs, R, stops, event-table order, shorts, borrow, dividends, splits, hedges (hand-checked).
Design: fucxxx-codex-spec/designs/harness-core.md sections 3.4-3.6."""

from __future__ import annotations

import math
import unittest

from product.harness.engine import EngineError, resolve_stop
from product.harness.api import StopClipOpen, StopLevel
from tests.harness_helpers import days, flat, make_panel, policy, run, set_bar

T = 40


def trade(eng, ticker):
    return next(p for p in eng.closed if p.ticker == ticker and p.kind == "trade")


class StopResolution(unittest.TestCase):
    def test_clip_open_uses_signed_distance(self):
        # long: raw 100, open 90, sigma 2% -> distance clip(-10, 1.8, 7.2) = 1.8 -> stop 88.2 (phase A rule)
        self.assertAlmostEqual(resolve_stop(StopClipOpen(100.0, 0.02, 1, 4), 90.0, 1), 88.2)
        # long: raw 95, open 100 -> distance clip(5, 2, 8) = 5 -> 95
        self.assertAlmostEqual(resolve_stop(StopClipOpen(95.0, 0.02, 1, 4), 100.0, 1), 95.0)
        # short mirrored: raw 105, open 100 -> distance clip(5, 2, 8) = 5 -> 105
        self.assertAlmostEqual(resolve_stop(StopClipOpen(105.0, 0.02, 1, 4), 100.0, -1), 105.0)
        self.assertEqual(resolve_stop(StopLevel(97.5), 100.0, 1), 97.5)


class LongTrade(unittest.TestCase):
    def test_pending_close_stop_fills_at_open_before_hard_stop(self):
        a = flat(T, 100.0)
        d = days(T)
        set_bar(a, 22, 101, 102, 99, 100)     # fill day: open 101
        set_bar(a, 23, 100, 100, 93.5, 94)    # close 94 <= stop 95 -> exit next open
        set_bar(a, 24, 93, 93, 85, 86)        # open 93; low 85 would breach the hard stop 89, but the pending exit is first
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})
        t = trade(eng, "AAA")
        self.assertEqual(t.shares, 2000)                     # floor(10,000 / (100 - 95))
        self.assertEqual(t.open_px, 101.0)
        self.assertAlmostEqual(t.rps, 6.0)
        self.assertAlmostEqual(t.hard, 89.0)
        self.assertEqual((t.exit_idx, t.exit_px, t.exit_reason), (24, 93.0, "stop_close"))
        self.assertAlmostEqual(t.entry_cost, 2000 * 101 * 10 / 1e4)
        self.assertAlmostEqual(t.exit_cost, 2000 * 93 * 10 / 1e4)
        net = (93 - 101) * 2000 - t.entry_cost - t.exit_cost
        self.assertAlmostEqual(eng.pnl(t, t.exit_px), net)
        self.assertAlmostEqual(net / t.R0, (-16000 - 202 - 186) / 12000)

    def test_hard_stop_intraday_and_gap(self):
        a, b = flat(T, 50.0), flat(T, 50.0)
        d = days(T)
        set_bar(a, 22, 50, 50.5, 49.5, 50)
        set_bar(a, 23, 49, 49.2, 45, 47)      # low 45 <= hard 46 -> exit at 46
        set_bar(b, 22, 50, 50.5, 49.5, 50)
        set_bar(b, 23, 44, 44.5, 43, 44)      # gap below hard 46 -> exit at the open 44
        p = make_panel(T, {"AAA": a, "BBB": b})
        eng = run(p, policy(), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 48.0},
                                           {"day": d[21], "ticker": "BBB", "side": "long", "stop": 48.0}]})
        ta, tb = trade(eng, "AAA"), trade(eng, "BBB")
        self.assertEqual((ta.exit_px, ta.exit_reason), (46.0, "hard_stop"))
        self.assertEqual((tb.exit_px, tb.exit_reason), (44.0, "hard_stop_gap"))

    def test_time_exit_at_close_before_daily_equity(self):
        a = flat(T, 100.0)
        d = days(T)
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(max_hold=3), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})
        t = trade(eng, "AAA")
        self.assertEqual((t.entry_idx, t.exit_idx, t.exit_reason), (22, 24, "time"))
        row = next(r for r in eng.daily if r["t"] == 24)
        self.assertEqual(row["long"], 0.0)                   # exit happened before the day's equity
        self.assertAlmostEqual(row["equity"], 1_000_000 - t.entry_cost - t.exit_cost)

    def test_gap_and_capacity_rules(self):
        a = flat(T, 100.0)
        d = days(T)
        set_bar(a, 22, 112, 113, 111, 112)    # 12% gap > max_gap 10% -> unfilled
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(max_gap_pct=0.10), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})
        self.assertEqual(eng.order_log[0]["status"], "unfilled")
        self.assertEqual(eng.order_log[0]["reason"], "gap")
        # weight cap 25%: budget 1% / risk 0.5 per share = 20,000 shares -> capped at 2,500
        eng2 = run(make_panel(T, {"AAA": flat(T, 100.0)}), policy(),
                   {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 99.5}]})
        self.assertEqual(eng2.order_log[0]["filled_shares"], 2500)


class ShortTrade(unittest.TestCase):
    def test_short_borrow_and_dividend_paid(self):
        a = flat(T, 100.0, vol=1e6)          # dollar volume 1e8 -> 20 bps, borrow 2.5%
        d = days(T)
        a["div"][24] = 1.0
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(max_hold=5, stop_mode="close"),
                  {"script": [{"day": d[21], "ticker": "AAA", "side": "short", "stop": 105.0}]})
        t = trade(eng, "AAA")
        self.assertEqual(t.side, -1)
        self.assertEqual(t.shares, 2000)
        self.assertAlmostEqual(t.dividends, -2000.0)
        # borrow charged at each close while held after the time-exit check: sessions 22..25 (exit at close of 26)
        self.assertAlmostEqual(t.borrow, 4 * 2000 * 100 * 0.025 / 252)
        self.assertAlmostEqual(t.entry_cost, 2000 * 100 * 20 / 1e4)
        net = 0 - 2000 - t.entry_cost - t.exit_cost - t.borrow
        self.assertAlmostEqual(eng.pnl(t, t.exit_px), net)


class SplitsAndOrders(unittest.TestCase):
    def test_pending_order_converted_by_split(self):
        a = flat(T, 100.0)
        d = days(T)
        for i in range(22, T):
            for f in ("o", "h", "l", "c", "adj"):
                a[f][i] = a[f][i] / 2
        a["split"][22] = 2.0
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(max_hold=2), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})
        log = eng.order_log[0]
        self.assertEqual(log["status"], "filled")
        self.assertEqual(log["filled_shares"], 4000)         # 2,000 before the split
        self.assertAlmostEqual(log["final_stop"], 47.5)
        t = trade(eng, "AAA")
        self.assertAlmostEqual(t.R0, 2.5 * 4000)

    def test_position_split_keeps_R0(self):
        a = flat(T, 100.0)
        d = days(T)
        for i in range(25, T):
            for f in ("o", "h", "l", "c", "adj"):
                a[f][i] = a[f][i] / 2
        a["split"][25] = 2.0
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(max_hold=6), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})
        t = trade(eng, "AAA")
        self.assertEqual(t.shares, 4000)
        self.assertAlmostEqual(t.R0, 5.0 * 2000)
        self.assertAlmostEqual(t.stop, 47.5)

    def _reverse(self, ratio: float, no_bar: bool = False):
        a = flat(T, 100.0)
        d = days(T)
        for i in range(25, T):
            for f in ("o", "h", "l", "c", "adj"):
                a[f][i] = a[f][i] / ratio
        a["split"][25] = ratio
        if no_bar:
            for f in ("o", "h", "l", "c", "adj"):
                a[f][25] = float("nan")
        p = make_panel(T, {"AAA": a})
        return run(p, policy(max_hold=6), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})

    def test_reverse_split_fraction_settled_at_the_open(self):
        eng = self._reverse(1 / 3)
        t = trade(eng, "AAA")
        self.assertEqual(t.shares, 666)                      # floor(2,000 / 3); 2/3 share paid in cash
        self.assertAlmostEqual(t.cash_in_lieu, 0.0)          # 2/3 x open 300 = 200, no gain against entry 300
        self.assertIn("CASH_IN_LIEU", eng.notes)
        self.assertAlmostEqual(t.R0, 5.0 * 2000)
        self.assertFalse(eng.unsettled)

    def test_reverse_split_below_one_share_closes_the_position(self):
        eng = self._reverse(1 / 5000)
        t = trade(eng, "AAA")
        self.assertEqual((t.shares, t.exit_reason), (0, "cash_in_lieu"))
        self.assertAlmostEqual(eng.pnl(t, t.exit_px) + t.entry_cost, 0.0)   # 0.4 share x 500,000 = 200,000 back

    def test_position_without_a_price_at_the_end_is_unsettled(self):
        from product.harness.harness_eval import account_unsettled
        a = flat(T, 100.0)
        d = days(T)
        for f in ("o", "h", "l", "c", "adj"):
            a[f][T - 3:] = float("nan")              # 3 sessions without a price, still held at the end
        p = make_panel(T, {"AAA": a})
        eng = run(p, policy(max_hold=60), {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 95.0}]})
        self.assertFalse(eng.unsettled)
        self.assertTrue(account_unsettled(eng))

    def test_reverse_split_without_a_price_is_unsettled(self):
        eng = self._reverse(1 / 3, no_bar=True)
        self.assertTrue(eng.unsettled)
        self.assertIn("CASH_IN_LIEU_NO_PRICE", eng.notes)


class Hedges(unittest.TestCase):
    def test_hedge_reduces_net_at_most_to_zero(self):
        a = flat(T, 100.0)
        d = days(T)
        p = make_panel(T, {"AAA": a}, extra_etfs=("QQQ",))
        pol = policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0, max_position_weight=0.25)
        eng = run(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 99.0}],
                           "hedge": {"SPY": -0.9, "QQQ": -0.1}})
        self.assertIn("SPY", eng.hedges)
        h = eng.hedges["SPY"]
        base = eng.positions["AAA"].shares * 100.0
        self.assertLessEqual(h.shares * 100.0, base + 100.0)  # no flip beyond the base net exposure
        self.assertGreaterEqual(eng.notes.get("HEDGE_INSTRUMENT_REJECTED", 0), 1)
        self.assertGreaterEqual(eng.notes.get("HEDGE_CLIPPED", 0), 1)

    def _daily_limits(self, eng):
        out = []
        for row in eng.daily:
            eq = row["equity"]
            out.append((row["long"] / eq, row["short"] / eq, (row["long"] + row["short"]) / eq,
                        (row["long"] - row["short"]) / eq))
        return out

    def test_hedge_respects_short_and_gross_caps(self):
        # Gemini implementation audit B, case 2a: four 25% longs, hedge SPY -1.0 at max_ratio 1.0
        d = days(T)
        names = ["AAA", "BBB", "CCC", "DDD"]
        p = make_panel(T, {k: flat(T, 100.0) for k in names})
        pol = policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0, max_position_weight=0.25,
                     risk_per_trade=0.02, short_cap=0.6, gross_cap=1.6)
        eng = run(p, pol, {"script": [{"day": d[21], "ticker": k, "side": "long", "stop": 99.0} for k in names],
                           "hedge": {"SPY": -1.0}})
        for lg, sh, gr, net in self._daily_limits(eng):
            self.assertLessEqual(sh, 0.6 + 1e-3)
            self.assertLessEqual(gr, 1.6 + 1e-3)
        self.assertIn("SPY", eng.hedges)

    def test_no_naked_hedge_after_the_base_exits_at_the_open(self):
        # case 2b: the long is stopped at the close, leaves at the next open; the hedge decided that evening is dropped
        a = flat(T, 100.0)
        d = days(T)
        a["c"][23] = 97.0
        a["l"][23] = 97.0
        p = make_panel(T, {"AAA": a})
        pol = policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0, max_position_weight=0.25, stop_mode="close",
                     net_lo=0.0)
        eng = run(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 98.0}],
                           "hedge": {"SPY": -0.25}})
        closed = [x for x in eng.closed if x.ticker == "AAA"]
        self.assertTrue(closed)
        after = [r for r in eng.daily if r["date"] >= d[closed[0].exit_idx]]
        self.assertTrue(after)
        for row in after:
            self.assertEqual(row["short"], 0.0)

    def test_long_hedge_cannot_lever_up(self):
        # case 2c: a 60% short book, a new 100% long and a +0.6 SPY hedge on the same evening
        d = days(T)
        shorts = ["S1", "S2", "S3"]
        p = make_panel(T, {k: flat(T, 100.0) for k in shorts + ["L1", "L2", "L3", "L4"]})
        pol = policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0, max_position_weight=0.25, risk_per_trade=0.02)
        script = [{"day": d[20], "ticker": k, "side": "short", "stop": 101.0} for k in shorts]
        script += [{"day": d[21], "ticker": k, "side": "long", "stop": 99.0} for k in ["L1", "L2", "L3", "L4"]]
        eng = run(p, pol, {"script": script, "hedge": {"SPY": 0.6}})
        for lg, sh, gr, net in self._daily_limits(eng):
            self.assertLessEqual(lg, 1.0 + 1e-3)
            self.assertLessEqual(gr, 1.6 + 1e-3)
        for row in eng.daily:          # only borrow fees can push free cash below zero, never a leveraged buy
            self.assertGreaterEqual(row["cash"] - row["short"], -1e-3 * row["equity"])
        self.assertTrue(eng.notes.get("HEDGE_CAPPED", 0) or "SPY" not in eng.hedges
                        or eng.hedges["SPY"].shares * 100.0 < 0.6 * 1_000_000)

    def _hedged(self):
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        pol = policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0, max_position_weight=0.25)
        eng = run(p, pol, {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 99.0}],
                           "hedge": {"SPY": -0.2}}, end=25)
        self.assertEqual(eng.hedges["SPY"].side, -1)
        return eng

    def test_hedge_capped_to_nothing_is_closed(self):
        # Gemini confirmation advisory 1: no zero-share hedge left behind when a cap leaves no room
        import dataclasses
        eng = self._hedged()
        eng.pol = dataclasses.replace(eng.pol, short_cap=0.0)
        eng._rebalance_hedges(26, {"SPY": -0.25})            # outside the band, so the caps are applied
        self.assertNotIn("SPY", eng.hedges)
        self.assertEqual(eng.closed[-1].exit_reason, "hedge_rebalance")
        self.assertGreaterEqual(eng.notes.get("HEDGE_CAPPED", 0), 1)

    def test_hedge_flips_even_inside_the_band(self):
        # Gemini confirmation advisory 1: a small target on the other side still closes the old hedge
        eng = self._hedged()
        h = eng.hedges["SPY"]
        h.shares = int(0.005 * eng.equity / 100.0)
        eng.positions["AAA"].side = -1                 # the base is now net short
        eng._rebalance_hedges(26, {"SPY": 0.005})
        self.assertEqual(eng.hedges["SPY"].side, 1)
        self.assertEqual(eng.closed[-1].ticker, "SPY")

    def test_no_hedge_without_base_exposure(self):
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        eng = run(p, policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0), {"hedge": {"SPY": -0.5}})
        self.assertEqual(eng.hedges, {})
        self.assertGreaterEqual(eng.notes.get("HEDGE_DIRECTION_REJECTED", 0), 1)


class CrossYearLongShortHedge(unittest.TestCase):
    """MVP 3 design section 2.7: a long-short account with an ETF hedge, held across a year end with a holding cap a
    spec may register (120). Stepped day by day: the cash identity holds every session, borrow on quiet sessions
    equals an independent fee calculation (stock tier by ADV, ETF fixed rate), positions open at the year end are
    valued at that day's close, and the cash flows reconcile with the per-position accounting at the end."""

    def setUp(self):
        import numpy as np
        from product.harness.data import Eligibility
        from product.harness.engine import Costs, Engine
        from product.harness.runner import InProcessDecider
        from tests.harness_helpers import CFG, SCRIPT
        rng = np.random.default_rng(31)
        self.T = 380                                     # 2021-01-04 .. 2022-06: crosses the year end
        d = days(self.T)

        def walk(drift):
            c = 100.0 * np.exp(np.cumsum(rng.normal(drift, 0.015, self.T)))
            a = flat(self.T, 100.0, vol=2e6)             # about $2e8 a day: stock borrow tier 2.5%
            a["o"], a["c"], a["adj"] = c * (1 + rng.normal(0, 0.003, self.T)), c, c.copy()
            a["h"], a["l"] = np.maximum(a["o"], c) * 1.004, np.minimum(a["o"], c) * 0.996
            return a
        stocks = {"AAA": walk(0.0008), "BBB": walk(0.0004), "CCC": walk(-0.0006), "DDD": walk(-0.0002)}
        stocks["CCC"]["div"][300] = 0.8                  # the short pays a dividend after the year end
        stocks["AAA"]["div"][240] = 0.5
        p = make_panel(self.T, stocks)
        p.data["SPY"] = walk(0.0003)
        self.d, self.p = d, p
        self.pol = policy(hedge_instruments=("SPY",), hedge_max_ratio=1.0, hedge_band=0.02, max_hold=120,
                          max_position_weight=0.2, risk_per_trade=0.01, stop_mode="close")
        script = [{"day": d[200], "ticker": k, "side": "long", "stop": float(stocks[k]["c"][200]) * 0.5}
                  for k in ("AAA", "BBB")]
        script += [{"day": d[220], "ticker": k, "side": "short", "stop": float(stocks[k]["c"][220]) * 1.8}
                   for k in ("CCC", "DDD")]
        elig = Eligibility(p, min_price=5, min_adv=5e6, min_history=1)
        dec = InProcessDecider(SCRIPT, p.sector, sorted(p.etfs), p.T)
        self.costs = Costs.from_config(CFG, 1.0)
        self.eng = Engine(p, elig, self.pol, self.costs, dec, strategy_id="t", version=1,
                          params_by_version={0: {"script": script, "hedge": {"SPY": -0.3}}}, schedule=[(0, 0)],
                          initial_equity=1_000_000)
        self.year_end = max(i for i, day in enumerate(d) if day.startswith("2021"))
        self.quiet_checked = 0
        eng = self.eng
        for t in range(self.T):
            before = (eng.cash, eng.traded_turnover, {x.pid: (x.shares, x.kind) for x in eng.all_positions()})
            eng.step(t)
            row = eng.daily[-1]
            # 1. cash identity from the day's aggregate exposures
            self.assertAlmostEqual(row["equity"], row["cash"] + row["long"] - row["short"], delta=1e-6)
            # 2. borrow on a quiet session: nothing traded, nothing paid out, the same positions
            same = {x.pid: (x.shares, x.kind) for x in eng.all_positions()} == before[2]
            div_today = any(float(p.data[x.ticker]["div"][t]) != 0 for x in eng.all_positions())
            if t > 0 and same and eng.traded_turnover == before[1] and not div_today and before[2]:
                fee = 0.0
                for x in eng.all_positions():
                    if x.side < 0:
                        rate = CFG["costs"]["etf_borrow_annual"] if x.ticker in p.etfs else next(
                            r for lo, r in CFG["costs"]["borrow_annual"] if eng.adv(x.ticker, t) >= lo)
                        fee += x.shares * x.last_px * rate / 252
                self.assertAlmostEqual(eng.cash - before[0], -fee, delta=1e-6)
                self.quiet_checked += 1
            # 3. year-end valuation at that day's close; open stock positions become `marked` trade records there
            if t == self.year_end:
                from product.harness.engine import trade_record
                self.open_at_year_end = [(x.ticker, x.kind) for x in eng.all_positions()]
                for x in eng.all_positions():
                    self.assertAlmostEqual(x.last_px, float(p.data[x.ticker]["c"][t]))
                self.year_end_marked = {}
                for x in eng.positions.values():
                    r = trade_record(x, p, marked_idx=t)
                    self.assertEqual((r["ticker"], r["status"], r["kind"], r["shares"]),
                                     (x.ticker, "marked", "trade", x.shares))
                    self.assertAlmostEqual(r["exit_px"], float(p.data[x.ticker]["c"][t]))
                    self.year_end_marked[x.ticker] = r

    def test_daily_identity_borrow_and_year_end(self):
        self.assertGreater(self.quiet_checked, 30)
        self.assertEqual(sorted(k for k, kind in self.open_at_year_end if kind == "trade"), ["AAA", "BBB", "CCC", "DDD"])
        self.assertIn(("SPY", "hedge"), self.open_at_year_end)
        self.assertEqual(sorted(self.year_end_marked), ["AAA", "BBB", "CCC", "DDD"])
        self.assertEqual({k: r["side"] for k, r in self.year_end_marked.items()},
                         {"AAA": 1, "BBB": 1, "CCC": -1, "DDD": -1})

    def test_cash_flows_reconcile_with_positions(self):
        from product.harness.engine import trade_record
        eng = self.eng
        trades = [x for x in eng.closed if x.kind == "trade"] + list(eng.positions.values())
        short_c = next(x for x in trades if x.ticker == "CCC")
        self.assertLess(short_c.dividends, 0)                              # the short paid the dividend
        self.assertGreater(short_c.borrow, 0)
        trade_pnl = sum(eng.pnl(x, x.exit_px if x.exit_idx is not None else x.last_px) for x in trades)
        hedge_open = sum(eng.pnl(h, h.last_px) for h in eng.hedges.values())
        self.assertAlmostEqual(eng.equity - 1_000_000, trade_pnl + eng.hedge_pnl + hedge_open, delta=1e-6)
        self.assertGreater(abs(eng.hedge_pnl) + abs(hedge_open), 0)       # the hedge really traded
        self.assertAlmostEqual(eng.daily[-1]["hedge_pnl_cum"], eng.hedge_pnl + hedge_open)
        # open stock positions become `marked` trade records; the ETF hedge stays out of trade statistics and is
        # carried in the account equity only
        marked = [trade_record(x, self.p, marked_idx=self.T - 1) for x in eng.positions.values()]
        self.assertTrue(all(r["status"] == "marked" and r["kind"] == "trade" for r in marked))
        self.assertTrue(all(x.kind == "hedge" for x in eng.hedges.values()))
        # no bound on the end-of-day net exposure is asserted here: the hedge is set at the open only, and the v1
        # engine can keep a hedge past the base net inside the rebalance band (MVP 3 audit; harness-core.md 13)


class OrdinaryEtfShort(unittest.TestCase):
    """MVP 3 (design v3): an index ETF short placed as an ordinary trade (`etf_trades`, `hedge` null) is a `trade`
    position: it enters the trade records, pays the ETF borrow rate and its P&L is in the account like any trade."""

    def test_etf_short_is_an_ordinary_trade(self):
        from product.harness.data import Eligibility
        from product.harness.engine import Costs, Engine, trade_record
        from product.harness.runner import InProcessDecider
        from tests.harness_helpers import CFG, SCRIPT
        d = days(T)
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        spy = p.data["SPY"]
        spy["c"][24:] = 98.0
        spy["o"][25:] = 98.0
        spy["adj"][24:] = 98.0
        elig = Eligibility(p, min_price=5, min_adv=5e6, min_history=1, etf_trades=("SPY",))
        dec = InProcessDecider(SCRIPT, p.sector, sorted(p.etfs), p.T)
        pol = policy(max_hold=5, stop_mode="close")
        eng = Engine(p, elig, pol, Costs.from_config(CFG, 1.0), dec, strategy_id="t", version=1,
                     params_by_version={0: {"script": [{"day": d[21], "ticker": "SPY", "side": "short",
                                                         "stop": 103.0}]}},
                     schedule=[(0, 0)], initial_equity=1_000_000)
        eng.run(0, T - 1)
        self.assertEqual(eng.hedges, {})
        t = next(x for x in eng.closed if x.ticker == "SPY")
        self.assertEqual((t.kind, t.side), ("trade", -1))
        held = t.exit_idx - t.entry_idx                     # borrow at each close while held, ETF fixed 0.5%
        expect = sum(t.shares * float(spy["c"][k]) * CFG["costs"]["etf_borrow_annual"] / 252
                     for k in range(t.entry_idx, t.entry_idx + held))
        self.assertAlmostEqual(t.borrow, expect)
        rec = trade_record(t, p)
        self.assertEqual((rec["kind"], rec["status"], rec["side"]), ("trade", "closed", -1))
        self.assertAlmostEqual(eng.equity - 1_000_000, eng.pnl(t, t.exit_px), delta=1e-6)


class Modes(unittest.TestCase):
    def test_vetoes_only_in_forward_mode(self):
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        eng = run(p, policy(), {}, end=25)
        with self.assertRaises(EngineError):
            eng.apply_vetoes([{"signal_id": "x", "decided_at": "2021-01-01T00:00:00Z", "model": "m",
                               "input_sha256": "h"}], "2021-01-02T14:30:00Z")


if __name__ == "__main__":
    unittest.main()

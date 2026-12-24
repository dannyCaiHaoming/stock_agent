"""Harness V3 outcomes (design harness-v3.md 4.3, 5.5): y20 by hand on an explicit panel (dividend-adjusted open,
void, suspension proxy, immature), and the independent single-trade replay reproducing the account's own R for the
orders it filled. Synthetic data, in-process plugin host."""

from __future__ import annotations

import math
import unittest

import numpy as np

from product.arena_v3 import outcome
from product.harness_v2.engine import trade_record2
from tests.harness_v2_helpers import CFG2, flat, make_panel
from tests.test_arena_v3_tape import PANEL, factory, run_pair, t6_spec


def panel_case():
    T = 40
    a = flat(T, 100.0)
    a["c"][11:] = 102.0
    a["h"][11:], a["l"][11:] = 102.5, 101.5
    a["o"][11] = 100.0
    a["c"][30] = 110.0
    a["adj"][:] = a["c"]
    a["adj"][:15] *= 0.98                         # ex-dividend at session 15: earlier adjusted closes scaled
    b = flat(T, 50.0)
    b["o"][11] = np.nan                           # no open after the decision day -> void
    c = flat(T, 20.0)
    c["c"][30] = c["o"][30] = np.nan              # no bar on the 20th session, later bars exist -> proxy
    c["c"][25:30] = 21.0
    c["adj"][:] = c["c"]
    d = flat(T, 40.0)
    d["c"][11] = d["adj"][11] = np.nan            # next open exists, its close does not: fillable, no factor
    e = flat(T, 100.0)
    e["o"][30] = np.nan                           # 20th session: no open, but a close and adjusted close
    e["c"][30] = e["adj"][30] = 110.0
    return make_panel(T, {"AAA": a, "BBB": b, "CCC": c, "DDD": d, "EEE": e})


class Labels(unittest.TestCase):
    def test_y20_by_hand(self):
        p = panel_case()
        r = outcome.y_h(p, "AAA", 10, 20, "XLK")
        self.assertEqual(r["status"], "ok")
        # adjusted open = 100 x (102 x 0.98) / 102 = 98; end adjusted close 110; XLK flat
        self.assertAlmostEqual(r["value"], math.log(110 / 98), places=12)
        self.assertAlmostEqual(r["bench_return"], 0.0, places=12)

    def test_void_proxy_immature(self):
        p = panel_case()
        self.assertEqual(outcome.y_h(p, "BBB", 10, 20, "XLK")["status"], "void_no_open")
        r = outcome.y_h(p, "CCC", 10, 20, "XLK")
        self.assertEqual((r["status"], r["end_idx"]), ("last_close_proxy", 29))
        self.assertAlmostEqual(r["stock"], math.log(21 / 20), places=12)
        # the proxy class does not depend on whether the panel ends at the window end or later sessions exist
        self.assertEqual(outcome.y_h(p.truncated(30), "CCC", 10, 20, "XLK")["status"], "last_close_proxy")
        self.assertEqual(outcome.y_h(p, "AAA", 25, 20, "XLK")["status"], "immature")

    def test_open_close_and_adjusted_close_are_separate(self):
        p = panel_case()
        r = outcome.y_h(p, "DDD", 10, 20, "XLK")
        self.assertEqual((r["status"], r["why"]), ("unknown", "no_adjustment_factor_at_entry"))
        self.assertTrue(outcome.has_open(p, "DDD", 11))
        r = outcome.y_h(p, "EEE", 10, 20, "XLK")
        self.assertEqual((r["status"], r["end_idx"]), ("ok", 30))           # no open needed at the end
        self.assertAlmostEqual(r["stock"], math.log(110 / 100), places=12)


class SingleTrade(unittest.TestCase):
    def test_reproduces_the_account_R_of_filled_orders(self):
        spec, source, params = t6_spec()
        base, _, _ = run_pair(PANEL, spec, source, params, 130, PANEL.T - 1)
        filled = [o for o in base.order_log if o["status"] == "filled"]
        self.assertGreater(len(filled), 10)
        items = [{"key": o["signal_id"], "ticker": o["ticker"], "side": "long", "stop": o["stop"],
                  "decided_idx": o["decided_idx"], "params_version": o["params_version"]} for o in filled]
        eq = {r["t"]: r["equity"] for r in base.daily}
        rows = outcome.single_trades(PANEL, spec, source, CFG2, items=items, params_by_version={0: params},
                                     schedule=[(0, 0)], states=[{}] * PANEL.T, equity_path=eq,
                                     end_idx=PANEL.T - 1, decider_factory=factory)
        by_sig = {}
        for p in base.closed + list(base.positions.values()):
            rec = trade_record2(base, p) if p.exit_idx is not None else trade_record2(base, p, marked_idx=PANEL.T - 1)
            by_sig[p.signal_id] = (rec, p)
        same_shares = 0
        for row, od in zip(rows, filled):
            rec, pos = by_sig[od["signal_id"]]
            self.assertEqual(row["entry"], rec["entry"])
            self.assertEqual(row["reason"], rec["reason"] if rec["status"] == "closed" else "marked")
            if row["shares"] == pos.shares:
                same_shares += 1
                self.assertAlmostEqual(row["R"], rec["R"], places=9)
            else:                     # account rooms cut the size: R moves only by whole-share rounding of costs
                self.assertAlmostEqual(row["R"], rec["R"], places=3)
        self.assertGreater(same_shares, 0)

    def test_not_filled_reasons(self):
        spec, source, params = t6_spec()
        p = PANEL
        stop_above = {"type": "level", "price": float(p.data["SAA"]["c"][200]) * 2}
        rows = outcome.single_trades(p, spec, source, CFG2,
                                     items=[{"key": "x", "ticker": "SAA", "side": "long", "stop": stop_above,
                                             "decided_idx": 200}],
                                     params_by_version={0: params}, schedule=[(0, 0)], states=[{}] * p.T,
                                     equity_path={}, end_idx=p.T - 1, decider_factory=factory)
        self.assertEqual((rows[0]["status"], rows[0]["reason"]), ("not_filled", "STOP_WRONG_SIDE"))

    def test_open_alone_is_enough_to_fill(self):
        """astra impl r1 B5: the replay fills like Engine2 when the next session has an open but no close."""
        spec, source, params = t6_spec()
        import copy
        p = copy.deepcopy(PANEL)
        d = 200
        tk = "SAA"
        p.data[tk]["c"][d + 1] = np.nan
        p.data[tk]["adj"][d + 1] = np.nan
        p._derive()
        ref = float(p.data[tk]["c"][d])
        stop = {"type": "level", "price": ref * 0.9}
        rows = outcome.single_trades(p, spec, source, CFG2,
                                     items=[{"key": "x", "ticker": tk, "side": "long", "stop": stop, "decided_idx": d}],
                                     params_by_version={0: params}, schedule=[(0, 0)], states=[{}] * p.T,
                                     equity_path={}, end_idx=p.T - 1, decider_factory=factory)
        self.assertTrue(rows[0]["status"].startswith("filled"), rows[0])
        self.assertEqual(rows[0]["entry"], p.calendar[d + 1])


if __name__ == "__main__":
    unittest.main()

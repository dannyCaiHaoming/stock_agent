"""Event timing: six fixed cases (visible session, P, D0, reaction) and the leak probe catching an event made visible
too early. Design: harness-core.md sections 3.3 and 3.7."""

from __future__ import annotations

import unittest
from pathlib import Path

import numpy as np

from product.harness import probe as pr
from product.harness.data import Eligibility, Panel, compute_events, day_payload, p_d0, xnys_calendar
from product.harness.runner import InProcessDecider
from product.harness.spec import grid_combos, validate_strategy

CAL, EARLY = xnys_calendar("2025-10-01", "2025-12-31")
IDX = {d: i for i, d in enumerate(CAL)}
CASES = [  # stamp, P, D0, visible
    ("2025-11-26T07:00", "2025-11-25", "2025-11-26", "2025-11-26"),   # pre-market
    ("2025-11-26T11:00", "2025-11-25", "2025-11-28", "2025-11-26"),   # intraday (Thanksgiving closed on 27th)
    ("2025-11-26T16:00", "2025-11-26", "2025-11-28", "2025-11-28"),   # exactly 16:00
    ("2025-11-26T16:30", "2025-11-26", "2025-11-28", "2025-11-28"),   # after hours
    ("2025-11-29T10:00", "2025-11-28", "2025-12-01", "2025-12-01"),   # weekend
    ("2025-11-28T14:00", "2025-11-28", "2025-12-01", "2025-12-01"),   # after the 13:00 early close
]


class FixedCases(unittest.TestCase):
    def test_early_close_calendar(self):
        self.assertIn("2025-11-28", EARLY)
        self.assertNotIn("2025-11-26", EARLY)

    def test_visible_p_d0(self):
        closes = {d: ("13:00" if d in EARLY else "16:00") for d in CAL}
        for stamp, p, d0, vis in CASES:
            with self.subTest(stamp=stamp):
                ev = compute_events(CAL, [stamp], EARLY)[0]
                self.assertEqual((CAL[ev[1]], CAL[ev[2]], CAL[ev[3]]), (p, d0, vis))
                # the probe's separate reading agrees
                v2, p2, d2 = pr._visible_and_d0(stamp, CAL, closes)
                self.assertEqual((CAL[p2], CAL[d2], CAL[v2]), (p, d0, vis))

    def test_reaction_uses_the_early_close_session_as_P(self):
        spec, source = validate_strategy(Path("evals/harness/strategies/s1a_earnings_follow"))
        T = len(CAL)
        data = {}
        for tk, base in (("AAA", 50.0), ("XLK", 100.0), ("SPY", 100.0), ("BIL", 100.0)):
            c = np.full(T, base)
            data[tk] = {"o": c.copy(), "h": c * 1.01, "l": c * 0.99, "c": c.copy(), "adj": c.copy(),
                        "v": np.full(T, 1e7), "div": np.zeros(T), "split": np.ones(T)}
        p = IDX["2025-11-28"]
        d0 = IDX["2025-12-01"]
        noise = np.where(np.arange(T) % 2 == 0, 1.002, 0.998)
        data["AAA"]["c"] = data["AAA"]["c"] * noise
        data["AAA"]["c"][p] = 50.0
        data["AAA"]["c"][d0] = 54.0                      # +8% vs P, sector flat -> reaction 0.08
        data["AAA"]["adj"] = data["AAA"]["c"].copy()
        data["AAA"]["l"][d0] = 52.0
        panel = Panel(CAL, data, {"AAA": "XLK", "XLK": "XLK", "SPY": "SPY", "BIL": "BIL"}, {"XLK", "SPY", "BIL"},
                      {"AAA": ["2025-11-28T14:00"]}, EARLY, "test", {})
        elig = Eligibility(panel, min_price=5, min_adv=5e6, min_history=1)
        dec = InProcessDecider(source, panel.sector, sorted(panel.etfs), T)
        req = {"version": 0, "params": {"0": grid_combos(spec)[0]}, "positions": [], "candidates": True}
        out = None
        for t in range(T):
            res = dec.day(day_payload(panel, elig, t), req if t in (p, d0) else None)
            if t == p:
                self.assertEqual(res["signals"], [])         # D0 has not closed yet
            if t == d0:
                out = res
        self.assertEqual(len(out["signals"]), 1)
        self.assertAlmostEqual(out["signals"][0]["priority"], 0.08, places=9)
        self.assertAlmostEqual(out["signals"][0]["stop"]["raw"], 52.0)


class ProbeCatchesInjectedLeak(unittest.TestCase):
    def setUp(self):
        self.spec, self.source = validate_strategy(Path("evals/harness/strategies/s1a_earnings_follow"))
        self.cal, self.early = xnys_calendar("2024-01-01", "2024-06-28")
        T = len(self.cal)
        rng = np.random.default_rng(3)
        self.series = {}
        for tk in ("AAA", "XLK", "SPY", "BIL"):
            c = 50 * np.cumprod(1 + 0.005 * rng.standard_normal(T))
            if tk == "AAA":
                c[80:] *= 1.10                            # +10% on session 80
            self.series[tk] = c
        self.stamp = f"{self.cal[79]}T07:00"              # D0 = session 79, P = 78
        self.sector = {"AAA": "XLK", "XLK": "XLK", "SPY": "SPY", "BIL": "BIL"}

    def official(self, shift: bool):
        T = len(self.cal)
        data = {}
        for tk, c in self.series.items():
            c2 = np.r_[c[1:], c[-1]] if (shift and tk == "AAA") else c   # look-ahead bug: tomorrow's bar today
            data[tk] = {"o": c2.copy(), "h": c2 * 1.01, "l": c2 * 0.99, "c": c2.copy(), "adj": c2.copy(),
                        "v": np.full(T, 1e7), "div": np.zeros(T), "split": np.ones(T)}
        panel = Panel(self.cal, data, self.sector, {"XLK", "SPY", "BIL"}, {"AAA": [self.stamp]}, self.early, "test", {})
        elig = Eligibility(panel, min_price=5, min_adv=5e6, min_history=1)
        dec = InProcessDecider(self.source, panel.sector, sorted(panel.etfs), T)
        req = {"version": 0, "params": {"0": grid_combos(self.spec)[0]}, "positions": [], "candidates": True}
        official, requests = {}, {}
        for t in range(T):
            res = dec.day(day_payload(panel, elig, t), req if t >= 60 else None)
            if t >= 60:
                requests[t] = req
                if res.get("signals"):
                    official[t] = res
        return official, requests

    def probe(self, official, requests):
        T = len(self.cal)
        raw = {tk: {"o": list(c), "h": list(c * 1.01), "l": list(c * 0.99), "c": list(c), "adj": list(c),
                    "v": [1e7] * T} for tk, c in self.series.items()}
        closes = {d: ("13:00" if d in self.early else "16:00") for d in self.cal}
        stream = pr.IndependentStream(self.cal, closes, raw, {"AAA": [self.stamp]}, {"XLK", "SPY", "BIL"},
                                      min_price=5, min_adv=5e6, min_history=1)
        return pr.run_probe(stream, requests, official, [78, 79, 80], InProcessDecider, self.source, self.sector,
                            ["BIL", "SPY", "XLK"])

    def test_future_bar_leak_is_a_mismatch(self):
        official, requests = self.official(shift=True)
        self.assertIn(79, official)                       # the bug lets the plugin buy on the leaked jump
        self.assertGreater(self.probe(official, requests)["mismatches"], 0)

    def test_clean_run_has_no_mismatch(self):
        official, requests = self.official(shift=False)
        out = self.probe(official, requests)
        self.assertEqual((out["checked"], out["mismatches"]), (3, 0))


class AnchoredPrices(unittest.TestCase):
    """Design section 3.3: anchored close[k] = actual close[t] / product of total-return ratios k+1..t."""

    def _host(self, closes, divs):
        from product.harness.plugin_host import HostSource, HostStore
        store = HostStore({"AAA": "XLK"}, [], len(closes))
        prev_adj = None
        adj = []
        # Yahoo-style adj_close: every close before an ex-date scaled by (1 - div / previous close)
        factor = [1.0] * len(closes)
        for i in range(len(closes)):
            if divs[i]:
                for j in range(i):
                    factor[j] *= 1 - divs[i] / closes[i - 1]
        adj = [c * f for c, f in zip(closes, factor)]
        for t, c in enumerate(closes):
            g = adj[t] / prev_adj if prev_adj else None
            prev_adj = adj[t]
            store.append({"t": t, "date": f"2026-01-{t + 2:02d}",
                          "bars": {"AAA": [c, c, c, c, 1e6, c * 1e6, g]}, "universe": ["AAA"]})
        return HostSource(store)

    def test_no_corporate_action_keeps_actual_prices(self):
        src = self._host([100.0, 110.0], [0.0, 0.0])
        b = src.bars("AAA", 1, 2, 0)
        self.assertEqual([round(x, 9) for x in b.close], [100.0, 110.0])

    def test_dividend_divides_the_past_by_the_ratio(self):
        # $2 dividend on the second session; the stock closes at 99 (ratio 99 / (100 - 2) = 1.0102...)
        src = self._host([100.0, 99.0], [0.0, 2.0])
        b = src.bars("AAA", 1, 2, 0)
        self.assertAlmostEqual(b.close[1], 99.0)
        self.assertAlmostEqual(b.close[0], 99.0 / (99.0 / 98.0))     # = 98: the past is lowered by the dividend
        self.assertAlmostEqual(b.close[1] / b.close[0] - 1, 99.0 / 98.0 - 1)


if __name__ == "__main__":
    unittest.main()

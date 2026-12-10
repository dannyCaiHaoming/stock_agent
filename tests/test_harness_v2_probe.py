"""Leak probe v2: the independent market_state rebuild equals the trusted one; a future value written into a day and a
state function that reads rows after t are both caught. Design: harness-v2-core.md section 3.4."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from product.harness_v2 import evaluate as ev2
from product.harness_v2 import probe as pr2
from product.harness_v2.data import build_regime_snapshot, market_states
from tests.harness_fixtures import synthetic_panel

REPO = Path(__file__).resolve().parents[1]


def raw_from_panel(panel):
    out = {}
    for tk, a in panel.data.items():
        out[tk] = {k: [float(x) for x in a[k]] for k in ("o", "h", "l", "c", "adj", "v")}
    return out


class ProbeV2(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel = synthetic_panel(n_stocks=16, seed=5, start="2019-01-02", end="2020-12-31")
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        cls.tmp = Path(tempfile.mkdtemp(dir=base))
        rows = []
        for i, d in enumerate(cls.panel.calendar):
            rows.append({"date": d, "vix": 15 + (i % 7), "vix_vix3m": 0.9, "hyg_ief_chg20": 0.001 * (i % 5 - 2),
                         "hy_oas": 3.0, "tgt_ret20": 0.5})
        cls.macro = cls.tmp / "panel.jsonl"
        cls.macro.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        cls.snap = build_regime_snapshot(cls.panel.calendar, cls.macro)
        cls.states = ev2.states_for(cls.panel, cls.snap)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def stream(self):
        p = self.panel
        closes = {d: "16:00" for d in p.calendar}
        return pr2.IndependentStream2(p.calendar, closes, raw_from_panel(p), {k: [] for k in p.tickers()}, set(p.etfs),
                                      min_price=5, min_adv=5e6, min_history=60, sector=p.sector,
                                      regime=pr2.read_regime(self.macro, p.calendar), etf_min_adv=5e7,
                                      etf_min_adv_short=1e8)

    def test_snapshot_is_whitelisted(self):
        row = self.snap["rows"][self.panel.calendar[10]]
        self.assertEqual(set(row), {"vix", "vix_term", "credit_chg20"})

    def test_independent_rebuild_matches(self):
        s = self.stream()
        bad = [self.panel.calendar[t] for t in range(self.panel.T)
               if not pr2.same_state(s.payload(t)["market_state"], self.states[t])]
        self.assertEqual(bad, [])
        self.assertIsNotNone(self.states[200]["stock_above50"])
        self.assertIsNotNone(self.states[200]["themes"]["SMH"]["rs120"])

    def test_future_value_written_into_a_day_is_caught(self):
        poisoned = copy.deepcopy(self.states)
        t = 150
        poisoned[t]["stock_up20"] = self.states[t + 1]["stock_up20"]
        poisoned[t]["themes"]["XLE"]["rs20"] = self.states[t + 1]["themes"]["XLE"]["rs20"]
        s = self.stream()
        for k in range(t):
            s.payload(k)
        self.assertFalse(pr2.same_state(s.payload(t)["market_state"], poisoned[t]))

    def test_truncation_catches_a_state_function_reading_rows_after_t(self):
        def leaky(p):
            st = market_states(p, ev2.state_elig(p), self.snap)
            adj = {k: p.data[k]["adj"] for k in p.data}
            for t in range(p.T):
                fwd = [adj[k][min(t + 5, p.T - 1)] / adj[k][t] - 1 for k in p.tickers() if np.isfinite(adj[k][t])]
                st[t]["stock_up20"] = float(np.mean([x > 0 for x in fwd])) if fwd else None
            return st
        full = dict(enumerate(leaky(self.panel)))
        out = pr2.truncation_check(self.panel, full, [100, 200, 300], leaky)
        self.assertEqual(out["mismatches"], 3)
        ok = pr2.truncation_check(self.panel, dict(enumerate(self.states)), [100, 200, 300],
                                  lambda p: ev2.states_for(p, self.snap))
        self.assertEqual(ok["mismatches"], 0)

    def test_a_poisoned_send_is_caught_even_if_no_plugin_reads_it(self):
        sent = dict(enumerate(copy.deepcopy(self.states)))
        sent[150]["vix"] = sent[151]["vix"] + 1.0              # only the sent record carries tomorrow's value
        out = pr2.truncation_check(self.panel, sent, [100, 150], lambda p: ev2.states_for(p, self.snap))
        self.assertEqual(out["mismatches"], 1)
        self.assertEqual(out["detail"], [self.panel.calendar[150]])

    def test_sector_breadth_needs_all_eleven(self):
        from product.harness.data import Panel
        p = self.panel
        keep = {k: v for k, v in p.data.items() if k != "XLRE"}
        p2 = Panel(p.calendar, keep, {k: v for k, v in p.sector.items() if k != "XLRE"}, set(p.etfs) - {"XLRE"},
                   p.filings, set(p.early_closes), "test", {})
        st = ev2.states_for(p2, self.snap)
        self.assertIsNone(st[200]["sector_above50"])

    def test_etf_floor_in_the_independent_universe(self):
        s = self.stream()
        s.etf_trades = {"XLK"}
        for k in range(100):
            p = s.payload(k)
        self.assertIn("XLK", p["universe"])
        s2 = self.stream()
        s2.etf_trades = {"XLK"}
        s2.etf_min_adv = 1e15
        for k in range(100):
            p2 = s2.payload(k)
        self.assertNotIn("XLK", p2["universe"])


if __name__ == "__main__":
    unittest.main()

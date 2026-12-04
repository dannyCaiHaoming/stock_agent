"""L1 close-out fixes: score-plans missing ledger, earnings_follow_levels entry_window, size_trade_plan entry_high.
Offline; every ledger lives in a temp dir (STOCK_AGENT_DATA_DIR)."""

import importlib.util
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest import mock

from product.deterministic import plan_math
from product.mcp import decision_tools, plan_ledger
from product.mcp.decision_log import DecisionLogError

REPO = Path(__file__).resolve().parents[1]


def load_script(name: str):
    spec = importlib.util.spec_from_file_location(name.replace("-", "_"), REPO / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ScorePlansMissingLedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        env = mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": self.tmp.name}, clear=False)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("STOCK_AGENT_REPLAY_AS_OF", None)
        self.root = Path(self.tmp.name).resolve()
        self.script = load_script("score-plans")

    def test_missing_ledger_is_an_error_and_writes_nothing(self):
        out_file, err = self.root / "o.md", io.StringIO()
        missing = self.root / "missing.jsonl"
        with redirect_stderr(err), redirect_stdout(io.StringIO()):
            code = self.script.main(["--plans", str(missing), "--out", str(out_file)])
        self.assertEqual(code, 2)
        self.assertIn(f"PLANS_NOT_FOUND: {missing}", err.getvalue())
        self.assertFalse(out_file.exists())

    def test_default_path_missing_is_also_an_error(self):
        err = io.StringIO()
        with mock.patch.object(self.script, "PLANS", self.root / "none.jsonl"), redirect_stderr(err):
            code = self.script.main([])
        self.assertEqual(code, 2)
        self.assertIn("PLANS_NOT_FOUND", err.getvalue())

    def test_candidate_only_ledger_still_prints_the_funnel(self):
        plan_ledger.save_plan_candidate("LRCX", "not_formed", "没有可核实的论点。", replay_as_of="2026-03-10")
        out_file = self.root / "o.md"
        with redirect_stdout(io.StringIO()):
            code = self.script.main(["--plans", str(self.root / "trade_plans.jsonl"), "--as-of", "2026-03-12",
                                     "--out", str(out_file)])
        self.assertEqual(code, 0)
        self.assertIn("not_formed", out_file.read_text(encoding="utf-8"))


def weekdays_ending(last: str, n: int) -> list[str]:
    out, d = [], date.fromisoformat(last)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


class EntryWindowTests(unittest.TestCase):
    def run_tool(self, d0, as_of=None, extra_rows=(), incomplete=False, cutoff=None):
        dates = weekdays_ending(d0, 40)
        closes = {d: 100.0 + (k % 2) for k, d in enumerate(dates)}
        closes[dates[-2]] = 100.0
        closes[dates[-1]] = 106.0
        rows = [[d, closes[d], closes[d], closes[d] - 0.5, closes[d], closes[d], 1000] for d in dates]
        low_row = rows[-1]
        low_row[3] = 102.0
        rows += [list(r) for r in extra_rows]
        prov = {"source_id": "yahoo-chart:X", "as_of": rows[-1][0], "retrieved_at": "2026-12-04T00:00:00Z"}

        def history(ticker, start=None, end=None, as_of=None, max_rows=1200, **_):
            if ticker == "BENCH":
                brows = [[d, 50.0, 50.0, 50.0, 50.0, 50.0, 1] for d in dates]
                return {"rows": brows, "provenance": prov}
            return {"rows": rows, "provenance": prov, "last_row_incomplete_session": incomplete}

        def list_filings(ticker, forms=None, limit=20, as_of=None):
            return {"rows": [["A1", "8-K", dates[-2], dates[-2] + "T21:00:00Z", "http://x", "2.02"]],
                    "provenance": {"source_id": "sec", "as_of": "x", "retrieved_at": "2026-12-04T00:00:00Z"}}

        patches = [mock.patch.object(decision_tools.data_tools, "get_price_history", history),
                   mock.patch.object(decision_tools.data_tools, "list_filings", list_filings),
                   mock.patch.object(decision_tools, "_benchmark_with_source", lambda t: ("BENCH", "test"))]
        if cutoff is not None:
            patches.append(mock.patch.object(decision_tools, "_cutoff", lambda a: cutoff))
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        return decision_tools.earnings_follow_levels("ABC", as_of=as_of)

    def test_before_next_open_for_a_thursday_d0_in_replay(self):
        r = self.run_tool("2026-12-03", as_of="2026-12-03")
        self.assertTrue(r["qualifies"] and r["d0_is_last_session"])
        self.assertEqual(r["entry_window"], "before_next_open")
        self.assertEqual(r["next_open_at"], "2026-12-04T14:30:00Z")
        self.assertIn("XNYS", r["entry_window_source"])

    def test_live_cutoff_after_the_open_with_an_incomplete_row_is_missed(self):
        cutoff = datetime(2026, 12, 4, 15, 0, tzinfo=UTC)      # 10:00 New York
        r = self.run_tool("2026-12-03", extra_rows=[["2026-12-04", 107, 107, 106, 107, 107, 10]],
                          incomplete=True, cutoff=cutoff)
        self.assertTrue(r["d0_is_last_session"])               # the old flag cannot see it
        self.assertEqual(r["entry_window"], "missed_next_open")
        self.assertEqual(r["next_open_at"], "2026-12-04T14:30:00Z")

    def test_later_row_in_the_data_is_missed_even_before_the_open_time(self):
        cutoff = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)
        r = self.run_tool("2026-12-03", extra_rows=[["2026-12-04", 107, 107, 106, 107, 107, 10]],
                          incomplete=True, cutoff=cutoff)
        self.assertEqual(r["entry_window"], "missed_next_open")

    def test_calendar_failure_is_session_unknown(self):
        with mock.patch.dict(sys.modules, {"exchange_calendars": None}):
            r = self.run_tool("2026-12-03", as_of="2026-12-03")
        self.assertEqual((r["entry_window"], r["next_open_at"]), ("session_unknown", None))
        self.assertTrue(r["qualifies"])                         # existing fields untouched

    def test_friday_d0_next_open_is_monday(self):
        r = self.run_tool("2026-11-20", as_of="2026-11-20")
        self.assertEqual((r["entry_window"], r["next_open_at"]), ("before_next_open", "2026-11-23T14:30:00Z"))


class EntryHighTests(unittest.TestCase):
    def test_lrcx_numbers(self):
        r = plan_math.size_position(240.85, 225.0, 300, entry_high=245.01)
        self.assertEqual((r["shares"], r["r0"], r["risk_per_share"]), (18, 285.3, 15.85))
        self.assertAlmostEqual(r["risk_per_share_at_high"], 20.01, places=6)
        self.assertAlmostEqual(r["risk_at_high"], 360.18, places=6)
        self.assertEqual(r["risk_at_high_multiple"], 1.262)

    def test_without_entry_high_the_result_is_unchanged(self):
        base = plan_math.size_position(240.85, 225.0, 300)
        self.assertEqual(set(base), {"risk_per_share", "shares", "r0"})
        self.assertEqual(plan_math.size_position(240.85, 225.0, 300, entry_high=None), base)
        self.assertEqual(plan_ledger.size_trade_plan(240.85, 225.0, 300), base)

    def test_entry_high_equal_to_ref_gives_one_r(self):
        self.assertEqual(plan_math.size_position(240.85, 225.0, 300, entry_high=240.85)["risk_at_high_multiple"], 1.0)

    def test_below_ref_and_invalid_values_are_rejected(self):
        with self.assertRaisesRegex(plan_math.PlanMathError, "ENTRY_HIGH_BELOW_REF"):
            plan_math.size_position(240.85, 225.0, 300, entry_high=240.0)
        for bad in (0, -1, float("nan"), float("inf"), True):
            with self.assertRaisesRegex(plan_math.PlanMathError, "INVALID_NUMBER"):
                plan_math.size_position(240.85, 225.0, 300, entry_high=bad)

    def test_ledger_layer_raises_decision_log_error(self):
        with self.assertRaisesRegex(DecisionLogError, "ENTRY_HIGH_BELOW_REF"):
            plan_ledger.size_trade_plan(240.85, 225.0, 300, entry_high=240.0)
        self.assertEqual(plan_ledger.size_trade_plan(240.85, 225.0, 300, entry_high=245.01)["risk_at_high_multiple"], 1.262)


if __name__ == "__main__":
    unittest.main()

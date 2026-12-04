"""get_estimate_change: same-period, point-in-time pairing from the estimates archive (fixtures only, offline)."""
import inspect
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from product.mcp import context_state_tools as cst
from product.mcp import settings
from product.mcp.data_tools import DataToolError

FIXTURES = Path(__file__).parent / "fixtures" / "estimates"
# NVDA fixture rows (copied from the real archive). 10-20: 0q ends 2026-10-31, +1q ends 2027-01-31 (EPS 2.74622).
# 11-18: 0q has rolled to 2027-01-31 (EPS 2.88399, 39 analysts). 11-19: same 0q, EPS 2.88028, 42 analysts.
T_1119 = "2026-11-19T21:28:30Z"
BEFORE_1119 = "2026-11-19T21:27:30Z"  # one minute before the 11-19 row's retrieved_at


def load(name: str) -> dict:
    return json.loads((FIXTURES / f"{name}.jsonl").read_text())


def write_rows(root: Path, name: str, rows: list[dict], extra_lines: list[str] | None = None) -> None:
    (root / "estimates").mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(r) for r in rows] + (extra_lines or [])
    (root / "estimates" / f"{name}.jsonl").write_text("\n".join(lines) + "\n")


class EstimateChangeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.hist = self.tmp / "history"
        for name in ("2026-10-20", "2026-11-18", "2026-11-19"):
            (self.hist / "estimates").mkdir(parents=True, exist_ok=True)
            shutil.copy(FIXTURES / f"{name}.jsonl", self.hist / "estimates" / f"{name}.jsonl")
        patcher = mock.patch.object(cst, "_history_dir", return_value=self.hist)
        patcher.start()
        self.addCleanup(patcher.stop)

    def call(self, before_at=BEFORE_1119, as_of="2026-11-19", kind="quarter", end="2027-01-31"):
        return cst.get_estimate_change("NVDA", end, kind, before_at, as_of=as_of)

    def test_pairs_same_period_across_days(self):
        out = self.call()
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["source_id"], "yahoo-estimates-archive")
        self.assertEqual((out["before"]["eps_avg"], out["before"]["eps_analysts"]), (2.88399, 39))
        self.assertEqual((out["after"]["eps_avg"], out["after"]["eps_analysts"]), (2.88028, 42))
        self.assertAlmostEqual(out["change"]["eps_abs"], -0.00371, places=5)
        self.assertEqual(out["change"]["analysts_delta"], 3)
        self.assertEqual(out["corrupt_rows_skipped"], 0)
        self.assertAlmostEqual(out["gap_days"], 1.0, places=2)

    def test_cutoff_before_after_row_hides_it(self):
        out = self.call(as_of="2026-11-19T21:27:30Z")
        self.assertEqual(out["status"], "NO_OBSERVATION_AFTER")
        self.assertIsNone(out["after"])
        self.assertIsNone(out["change"])

    def test_future_rows_invisible(self):
        # as_of 11-18: the 11-19 row is in the future, so there is no observation at or after 11-18 00:00 except 11-18's.
        out = self.call(before_at="2026-11-19T00:00:00Z", as_of="2026-11-18")
        self.assertEqual(out["status"], "NO_OBSERVATION_AFTER")
        self.assertIsNone(out["after"])

    def test_quarter_rollover_not_matched_by_label(self):
        # Before 11-18: the only prior row is 10-20, whose 0q ends 2026-10-31; the 2027-01-31 quarter is its +1q.
        out = self.call(before_at="2026-11-18T00:00:00Z")
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["before"]["period"], "+1q")
        self.assertEqual(out["before"]["eps_avg"], 2.74622)
        self.assertEqual(out["after"]["snapshot_date"], "2026-11-19")
        # The 0q of 10-20 is a different quarter and must never be paired.
        old = self.call(end="2026-10-31", before_at="2026-11-18T00:00:00Z")
        self.assertEqual(old["status"], "PERIOD_NOT_FOUND")  # 2026-10-31 exists before but not after
        self.assertIsNone(old["change"])

    def test_quarter_and_year_ending_same_day_are_separate(self):
        quarter, year = self.call(), self.call(kind="year")
        self.assertEqual(year["status"], "OK")
        self.assertTrue(quarter["before"]["period"].endswith("q"))
        self.assertTrue(year["before"]["period"].endswith("y"))
        self.assertNotEqual(quarter["before"]["eps_avg"], year["before"]["eps_avg"])
        self.assertEqual(year["after"]["period"], "0y")

    def test_same_hash_is_same_snapshot(self):
        dup = load("2026-11-19")
        dup["retrieved_at"] = "2026-11-19T22:00:00Z"
        write_rows(self.hist, "2026-11-20", [dup])
        out = self.call(before_at="2026-11-19T21:50:00Z", as_of="2026-11-20")
        self.assertEqual(out["status"], "SAME_SNAPSHOT")
        self.assertIsNone(out["change"])

    def test_no_archive(self):
        shutil.rmtree(self.hist / "estimates")
        self.assertEqual(self.call()["status"], "NO_ARCHIVE")
        empty = cst.get_estimate_change("MSFT", "2027-01-31", "quarter", BEFORE_1119, as_of="2026-11-19")
        self.assertEqual(empty["status"], "NO_ARCHIVE")  # no rows for this ticker

    def test_corrupt_rows_skipped_and_counted(self):
        path = self.hist / "estimates" / "2026-11-19.jsonl"
        path.write_text(path.read_text() + "{not json\n" + json.dumps({"ticker": "NVDA", "retrieved_at": "bad",
                                                                       "estimates": []}) + "\n")
        out = self.call()
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["corrupt_rows_skipped"], 2)

    def test_bare_date_before_at_is_new_york_midnight(self):
        # 11-19 row is 16:28 NY on 11-19: a bare 11-19 splits 11-18 (before) from 11-19 (after).
        out = self.call(before_at="2026-11-19")
        self.assertEqual(out["status"], "OK")
        self.assertEqual(out["before"]["snapshot_date"], "2026-11-18")
        self.assertEqual(out["after"]["snapshot_date"], "2026-11-19")

    def test_validation_errors(self):
        for kwargs, code in (({"kind": "month"}, "PERIOD_KIND_INVALID"), ({"end": "2027/01/31"}, "PERIOD_END_INVALID"),
                             ({"before_at": "2026-11-19T10:00:00"}, "BEFORE_AT_INVALID"),
                             ({"before_at": "nope"}, "BEFORE_AT_INVALID")):
            with self.assertRaises(DataToolError) as ctx:
                self.call(**kwargs)
            self.assertIn(code, str(ctx.exception))
        with self.assertRaises(DataToolError) as ctx:
            cst.get_estimate_change("bad ticker!", "2027-01-31", "quarter", BEFORE_1119)
        self.assertIn("TICKER_INVALID", str(ctx.exception))

    def test_zero_base_gives_null_pct(self):
        a, b = load("2026-11-18"), load("2026-11-19")
        a["estimates"][0]["eps_estimate"]["avg"] = 0
        write_rows(self.hist, "2026-11-18", [a])
        write_rows(self.hist, "2026-11-19", [b])
        out = self.call()
        self.assertEqual(out["status"], "OK")
        self.assertIsNone(out["change"]["eps_pct"])
        self.assertAlmostEqual(out["change"]["eps_abs"], 2.88028)


class HistoryRootTest(unittest.TestCase):
    def test_env_root_is_read_only_and_data_dir_untouched(self):
        data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data, ignore_errors=True)
        env = {"STOCK_AGENT_HISTORY_DIR": str(FIXTURES.parent / "estimates_root"), "STOCK_AGENT_DATA_DIR": str(data)}
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, ignore_errors=True)
        for name in ("2026-11-18", "2026-11-19"):
            (root / "estimates").mkdir(exist_ok=True)
            shutil.copy(FIXTURES / f"{name}.jsonl", root / "estimates" / f"{name}.jsonl")
        env["STOCK_AGENT_HISTORY_DIR"] = str(root)
        with mock.patch.dict(os.environ, env):
            out = cst.get_estimate_change("NVDA", "2027-01-31", "quarter", BEFORE_1119, as_of="2026-11-19")
            self.assertEqual(out["status"], "OK")
        self.assertEqual(list(data.iterdir()), [])
        self.assertEqual(sorted(p.name for p in (root / "estimates").iterdir()), ["2026-11-18.jsonl", "2026-11-19.jsonl"])

    def test_default_falls_back_to_data_dir_history(self):
        data = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, data, ignore_errors=True)
        env = {k: v for k, v in os.environ.items() if k != "STOCK_AGENT_HISTORY_DIR"}
        env["STOCK_AGENT_DATA_DIR"] = str(data)
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(settings.history_dir(), data.resolve() / "history")
            env["STOCK_AGENT_HISTORY_DIR"] = str(data / "elsewhere")
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(settings.history_dir(), (data / "elsewhere").resolve())


class ServerWiringTest(unittest.TestCase):
    def test_server_signatures(self):
        from product.mcp import server
        self.assertIn("entry_high", inspect.signature(server.size_trade_plan).parameters)
        self.assertIn("before_at", inspect.signature(server.get_estimate_change).parameters)


if __name__ == "__main__":
    unittest.main()

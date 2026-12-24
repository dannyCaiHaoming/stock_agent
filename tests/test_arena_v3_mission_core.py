"""Mission core: evidence and source chains, calculations at the cutoff, lifecycle and state machine, charts."""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from product.arena_v3.mission import calc, chart, evidence as ev, session as ss

REPO = Path(__file__).resolve().parents[1]
CUT = "2026-12-01T03:00:00Z"


class Tmp(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))

    def tearDown(self):
        for p in self.tmp.rglob("*"):
            if p.is_file():
                p.chmod(0o644)
        shutil.rmtree(self.tmp, ignore_errors=True)


class Evidence(Tmp):
    def reg(self, name="a"):
        return ev.Registry(self.tmp / name, "v1")

    def test_same_query_same_id_across_sessions(self):
        r1, r2 = self.reg("b"), self.reg("c")
        a = r1.add("technical_stats", {"ticker": "AAA"}, {"x": 1}, category="single", tickers=["AAA"])
        b = r2.add("technical_stats", {"ticker": "AAA"}, {"x": 1}, category="single", tickers=["AAA"])
        self.assertEqual(a, b)
        c = r2.add("technical_stats", {"ticker": "AAA"}, {"x": 2}, category="single", tickers=["AAA"])
        self.assertNotEqual(a, c)

    def test_batch_row_speaks_only_for_its_ticker(self):
        r = self.reg()
        e = r.add("screen_universe", {"metric": "m"}, {"rows": {"AAA": {"value": 1.5}, "BRK.B": {"value": 2}},
                                                             "eligible": 300}, category="batch", tickers=["AAA", "BRK.B"])
        self.assertEqual(r.field(e, "/rows/BRK.B/value")["tickers"], ["BRK.B"])
        # a batch path that names no row is refused, never promoted to a public fact (audit r1 B13)
        with self.assertRaisesRegex(ev.EvidenceError, "BATCH_PATH_NOT_A_ROW"):
            r.field(e, "/eligible")
        with self.assertRaises(ev.EvidenceError):
            r.field(e, "/rows/CCC/value")

    def test_model_echoes_in_a_calculation_are_not_citable(self):
        """A label the model typed into a calculation (even a number-like one) never becomes a fact (audit r1 B13)."""
        r = self.reg()
        f = r.add("get_price_history", {"ticker": "AAA"}, {"close": "50"}, category="single", tickers=["AAA"])
        _, e = calc.run(r, "probability_weighted_value",
                        {"price": {"evidence_id": f, "path": "/close"},
                         "values": [{"evidence_id": f, "path": "/close"}, {"assumption": 40, "why": "bear"}],
                         "probabilities": [{"assumption": 0.5, "why": "w"}, {"assumption": 0.5, "why": "w"}],
                         "labels": ["123456", "bear"]}, cutoff_utc=CUT)
        with self.assertRaisesRegex(ev.EvidenceError, "PATH_NOT_CITABLE"):
            r.field(e, "/scenarios/0/label")
        self.assertEqual(r.field(e, "/weighted_value")["value"], "45.0")

    def test_assumption_propagates_through_levels(self):
        r = self.reg()
        f = r.add("get_financial_statements", {"ticker": "AAA"}, {"rev": {"value": "100", "unit": "USD"},
                                                                       "prev": "80"}, category="single", tickers=["AAA"])
        res, e1 = calc.run(r, "percent_change", {"earlier_value": {"evidence_id": f, "path": "/prev"},
                                                 "later_value": {"evidence_id": f, "path": "/rev"},
                                                 "earlier_period": "FY24", "later_period": "FY25", "unit": "USD"},
                           cutoff_utc=CUT)
        self.assertEqual(r.body(e1)["category"], "derived")
        self.assertEqual(r.body(e1)["tickers"], ["AAA"])
        res2, e2 = calc.run(r, "ratio", {"numerator": {"evidence_id": f, "path": "/rev"},
                                         "denominator": {"assumption": 4, "why": "guess"}}, cutoff_utc=CUT)
        self.assertEqual(r.body(e2)["category"], "assumption")
        pct_path = "/outputs/" + next(iter(r.result(e1)["outputs"]))
        res3, e3 = calc.run(r, "ratio", {"numerator": {"evidence_id": e2, "path": "/outputs/" + next(iter(res2["outputs"]))},
                                         "denominator": {"evidence_id": e1, "path": pct_path}}, cutoff_utc=CUT)
        self.assertEqual(r.body(e3)["category"], "assumption")           # an assumption two levels down

    def test_a_raw_tools_parameter_echo_is_not_citable(self):
        """r2 B13: get_filing_text echoes the requested offset; that number is the model's, not the filing's."""
        r = self.reg()
        e = r.add("get_filing_text", {"ticker": "AAA", "offset": 123456, "limit": 2000},
                  {"text": "", "offset": 123456, "chars": 0, "revenue": {"value": "100", "unit": "USD"}},
                  category="single", tickers=["AAA"])
        for path in ("/offset", "/limit"):
            with self.assertRaisesRegex(ev.EvidenceError, "PATH_NOT_CITABLE"):
                r.field(e, path)
        self.assertEqual(r.field(e, "/revenue")["value"], "100")
        with self.assertRaises(calc.CalcError):
            calc.run(r, "ratio", {"numerator": {"evidence_id": e, "path": "/offset"},
                                  "denominator": {"assumption": 1, "why": "w"}}, cutoff_utc=CUT)

    def test_a_renamed_parameter_echo_is_not_citable(self):
        """Confirmation check B13: get_insider_transactions(days=137) echoes `window_days: 137`; it never becomes a
        fact, also not through a ratio; the filings' own numbers stay citable."""
        r = self.reg()
        mk = lambda d: r.add("get_insider_transactions", {"ticker": "AAPL", "days": d},          # noqa: E731
                             {"ticker": "AAPL", "window_days": d, "form4_filings": 2,
                              "rows": [{"shares": "100", "price": "5"}]}, category="single", tickers=["AAPL"])
        a, b = mk(137), mk(1)
        with self.assertRaisesRegex(ev.EvidenceError, "PATH_NOT_CITABLE"):
            r.field(a, "/window_days")
        with self.assertRaises(calc.CalcError):
            calc.run(r, "ratio", {"numerator": {"evidence_id": a, "path": "/window_days"},
                                  "denominator": {"evidence_id": b, "path": "/window_days"}}, cutoff_utc=CUT)
        self.assertEqual(r.field(a, "/rows/0/shares")["value"], "100")
        self.assertEqual(r.field(a, "/form4_filings")["value"], "2")

    def test_a_refused_path_says_how_to_write_it(self):
        """First real sessions (2026-12-24): 18 of 22 calculations failed because nothing said how a path is written.
        Every way of writing it the sessions tried is refused with the format and an example; a path that leads
        nowhere is refused with what there is at the last level reached."""
        r = self.reg()
        e = r.add("get_price_history", {"ticker": "AAA", "sessions": 2},
                  {"rows": [["2026-11-30", 1.0, 2.0], ["2026-12-01", 3.0, 4.0]], "ttm": {"values": {"revenue": "5"}}},
                  category="single", tickers=["AAA"])
        for path in ("rows[1][2]", "rows.1.2", "result.rows[1][2]", "$.rows[1][2]", "result.rows.1.2", "", None, 3):
            with self.assertRaisesRegex(ev.EvidenceError, r"^PATH_INVALID: .*starts with / inside .*/rows/24/4"):
                r.field(e, path)
        self.assertEqual(r.field(e, "/rows/1/2")["value"], "4.0")
        for path, says in (("/result/rows/1/2", "the result is the fields rows, ttm"),
                           ("/rows/2/1", "/rows is a list of 2, numbered from 0"),
                           ("/rows/-1/2", "/rows is a list of 2, numbered from 0"),
                           ("/ttm/values/eps", "/ttm/values is the fields revenue"),
                           ("/ttm/values/revenue/0", "/ttm/values/revenue is a single value")):
            with self.assertRaises(ev.EvidenceError) as x:
                r.field(e, path)
            self.assertEqual(str(x.exception), f"PATH_NOT_FOUND: {path}: {says}")
        i = r.add("mission_input.private", {}, {"experiment_version": "exp1", "route": "C", "b_state_sha256": "s"},
                  category="batch", tickers=["AAA"])
        for path in ("/oops", "/experiment_version"):               # audit r1 A1: not even that there is such a field
            with self.assertRaisesRegex(ev.EvidenceError, f"^PATH_NOT_FOUND: {path}: the result is the fields route$"):
                r.field(i, path)
        b = r.add("screen_universe", {"metric": "m"}, {"rows": {"AAA": {"value": 1.5}}, "eligible": 3}, category="batch",
                  tickers=["AAA"])
        with self.assertRaisesRegex(ev.EvidenceError, r"^BATCH_PATH_NOT_A_ROW: /eligible: .*/rows/<TICKER>/<field>"):
            r.field(b, "/eligible")

    def test_the_values_read_are_shown_by_parameter(self):
        """The host's reading of each cited path, named by parameter and in no way evidence: scalars, lists, a mix
        with assumptions."""
        r = self.reg()
        f = r.add("get_price_history", {"ticker": "AAA"}, {"rows": [["d", 50.0], ["e", 60.0]], "n": "7"},
                  category="single", tickers=["AAA"])
        at = lambda p: {"evidence_id": f, "path": p}  # noqa: E731
        params = {"price": at("/rows/1/1"), "values": [at("/rows/0/1"), {"assumption": 40, "why": "bear"}, at("/n")],
                  "probabilities": [{"assumption": x, "why": "w"} for x in (0.5, 0.25, 0.25)]}
        res, e = calc.run(r, "probability_weighted_value", params, cutoff_utc=CUT)
        read = calc.inputs_read(r, "probability_weighted_value", params, e)
        self.assertEqual(read, {"price": "60.0", "values[0]": "50.0", "values[2]": "7"})
        self.assertNotIn("inputs_read", r.result(e))
        self.assertEqual(r.result(e), res)

    def test_optional_inputs_left_out_keep_the_names_right(self):
        """Parameters a caller leaves out (or gives as nothing) do not shift the names of the values read."""
        r = self.reg()
        f = r.add("get_price_history", {"ticker": "AAA"}, {"px": "10", "sh": "3", "rev": "6"}, category="single",
                  tickers=["AAA"])
        at = lambda p: {"evidence_id": f, "path": p}  # noqa: E731
        params = {"price": at("/px"), "shares_outstanding": at("/sh"), "ttm_eps": None, "ttm_revenue": at("/rev"),
                  "financial_period": "TTM"}
        _, e = calc.run(r, "valuation_multiples", params, cutoff_utc=CUT)
        self.assertEqual(calc.inputs_read(r, "valuation_multiples", params, e),
                         {"price": "10", "shares_outstanding": "3", "ttm_revenue": "6"})

    def test_reconciliation_spelling_and_no_decision(self):
        """r2 A4: `aapl` researched and `AAPL` decided are one name; `researched_no_decision` with a buy is a
        contradiction."""
        from product.arena_v3.mission import reconcile as rc
        calls = [{"tool": "get_price_history", "ok": True, "evidence_id": "e", "params": {"ticker": " aapl"}}]
        kw = dict(question_tickers=[], candidates={}, deep_tools=("get_price_history",), batch_tools=())
        d = {"research": [{"ticker": "AAPL", "status": "researched_no_decision"}],
             "actions": [{"type": "BUY", "ticker": "AAPL"}]}
        self.assertEqual(rc.reconcile(calls, d, route="C", **kw)["deep"], {"AAPL": "contradicts_decision"})
        d["actions"] = []
        self.assertEqual(rc.reconcile(calls, d, route="C", **kw)["deep"], {"AAPL": "researched_no_decision"})

    def test_reconciliation_follows_the_decision(self):
        """`selected` with the candidate skipped, `rejected` with a buy, `waiting` in route B: contradictions the host
        records instead of trusting the model's label (audit r1 B13)."""
        from product.arena_v3.mission import reconcile as rc
        calls = [{"tool": "get_price_history", "ok": True, "evidence_id": "e1", "params": {"ticker": t}}
                 for t in ("AAA", "BBB", "CCC")]
        kw = dict(question_tickers=[], candidates={"c1": "AAA", "c2": "BBB"}, deep_tools=("get_price_history",),
                  batch_tools=())
        b = {"research": [{"ticker": "AAA", "status": "selected"}, {"ticker": "BBB", "status": "selected"},
                          {"ticker": "CCC", "status": "waiting"}],
             "take": [{"cand_id": "c1", "take": False}, {"cand_id": "c2", "take": True}]}
        self.assertEqual(rc.reconcile(calls, b, route="B", **kw)["deep"],
                         {"AAA": "contradicts_decision", "BBB": "selected", "CCC": "contradicts_decision"})
        c = {"research": [{"ticker": "AAA", "status": "rejected"}, {"ticker": "BBB", "status": "selected"},
                          {"ticker": "CCC", "status": "waiting"}],
             "actions": [{"type": "BUY", "ticker": "AAA"}, {"type": "WAIT", "ticker": "CCC"}]}
        self.assertEqual(rc.reconcile(calls, c, route="C", **kw)["deep"],
                         {"AAA": "contradicts_decision", "BBB": "contradicts_decision", "CCC": "waiting"})

    def test_inputs_need_a_source(self):
        r = self.reg()
        for bad in ("100", 100, {"assumption": 1}, {"assumption": "x", "why": "w"}, {"evidence_id": "a" * 64}):
            with self.assertRaises(calc.CalcError, msg=str(bad)):
                calc.run(r, "ratio", {"numerator": bad, "denominator": {"assumption": 1, "why": "w"}}, cutoff_utc=CUT)

    def test_result_bytes_do_not_depend_on_the_host_clock(self):
        outs = []
        for when in (datetime(2026, 12, 1, 4, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC)):
            r = self.reg(str(when.timestamp()))
            with mock.patch("product.mcp.calc_tools.datetime") as dt:
                dt.now.return_value = when
                for tool, p in (("ratio", {"numerator": {"assumption": 3, "why": "a"},
                                           "denominator": {"assumption": 2, "why": "b"}}),
                                ("probability_weighted_value", {"values": [{"assumption": 10, "why": "a"}],
                                                                "probabilities": [{"assumption": 1, "why": "b"}],
                                                                "price": {"assumption": 8, "why": "c"}}),
                                ("valuation_multiples", {"price": {"assumption": 10, "why": "a"},
                                                         "shares_outstanding": {"assumption": 5, "why": "b"},
                                                         "financial_period": "TTM"})):
                    outs.append(calc.run(r, tool, p, cutoff_utc=CUT))
        n = len(outs) // 2
        self.assertEqual(outs[:n], outs[n:])


class Lifecycle(Tmp):
    def make(self, now=None, alive=lambda pid: True, **kw):
        self.clock = [now or datetime(2026, 12, 1, 3, 30, tzinfo=UTC)]
        lc = ss.Lifecycle(self.tmp, attempt_id="att1", config_sha256="c" * 64, tools=["get_mission_input", "x"],
                          schema_sha256="s", impl_sha256="i", now=lambda: self.clock[0], alive=alive, **kw)
        return lc

    def release(self, lc, **over):
        kw = dict(attempt_id="att1", instance_id=lc.instance_id, challenge=lc.challenge, config_sha256="c" * 64)
        kw.update(over)
        ss.write_release(self.tmp, **kw)

    def beat(self, seq=1, at=None, attempt="att1"):
        ss.write_heartbeat(self.tmp, attempt_id=attempt, launcher_pid=os.getpid(), seq=seq, at=at or self.clock[0])

    def refused(self, lc, tool, code):
        with self.assertRaises(ss.GateError) as e:
            lc.admit(tool)
        self.assertTrue(str(e.exception).startswith(code), str(e.exception))

    def test_locked_until_its_own_release(self):
        lc = self.make()
        self.beat()
        self.refused(lc, "get_mission_input", "LOCKED")
        self.release(lc, challenge="0" * 32)                       # a release for another instance or challenge
        self.refused(lc, "get_mission_input", "LOCKED")
        self.release(lc, config_sha256="d" * 64)
        self.refused(lc, "get_mission_input", "LOCKED")
        self.release(lc)
        self.assertEqual(lc.admit("get_mission_input"), ss.INPUT_GENERATING)
        self.assertFalse((self.tmp / "release.json").exists())    # consumed once

    def test_old_release_does_not_open_a_restarted_server(self):
        lc = self.make()
        self.beat()
        self.release(lc)
        lc.admit("get_mission_input")
        lc.input_done(True)
        ss.write_release(self.tmp, attempt_id="att1", instance_id=lc.instance_id, challenge=lc.challenge,
                         config_sha256="c" * 64)                    # a stale copy left behind
        lc2 = self.make()                                          # same attempt, restarted server
        self.refused(lc2, "get_mission_input", "LOCKED")
        self.assertEqual(len(ss.instances(self.tmp)), 2)

    def test_input_first_and_atomic(self):
        lc = self.make()
        self.beat()
        self.release(lc)
        self.refused(lc, "get_price_history", "MISSION_INPUT_FIRST")
        self.assertEqual(lc.admit("get_mission_input"), ss.INPUT_GENERATING)
        self.refused(lc, "get_price_history", "MISSION_INPUT_FIRST")   # concurrent call while the input is built
        self.refused(lc, "get_mission_input", "MISSION_INPUT_FIRST")
        lc.input_done(True)
        self.assertEqual(lc.admit("get_price_history"), ss.ACTIVE)

    def test_input_failure_closes(self):
        lc = self.make()
        self.beat()
        self.release(lc)
        lc.admit("get_mission_input")
        lc.input_done(False)
        self.refused(lc, "get_mission_input", "CLOSED_FAILED")

    def test_heartbeat_and_launcher(self):
        lc = self.make()
        self.release(lc)
        self.refused(lc, "get_mission_input", "LIFECYCLE: HEARTBEAT_MISSING")
        self.beat(at=self.clock[0] - timedelta(seconds=6))
        self.refused(lc, "get_mission_input", "LIFECYCLE: HEARTBEAT_STALE")
        self.beat(attempt="other")
        self.refused(lc, "get_mission_input", "LIFECYCLE: HEARTBEAT_FOREIGN")
        self.refused(lc, "get_mission_input", "CLOSED_FAILED")         # a foreign heartbeat closes the attempt

    def test_launcher_exit_closes(self):
        alive = {"v": True}
        lc = self.make(alive=lambda pid: alive["v"])
        self.beat()
        self.release(lc)
        lc.admit("get_mission_input")
        lc.input_done(True)
        alive["v"] = False
        self.refused(lc, "get_price_history", "LIFECYCLE: LAUNCHER_GONE")
        alive["v"] = True
        self.refused(lc, "get_price_history", "CLOSED_FAILED")

    def test_revoked(self):
        lc = self.make()
        self.beat()
        self.release(lc)
        ss.revoke(self.tmp)
        self.refused(lc, "get_mission_input", "LIFECYCLE: REVOKED")

    def test_submission_freeze_pending_and_idempotent(self):
        lc = self.make()
        self.beat()
        self.release(lc)
        lc.admit("get_mission_input")
        lc.input_done(True)
        frozen, first = lc.freeze("d1", lambda: {"log_head": [3, "h"]})
        self.assertTrue(first)
        self.refused(lc, "get_price_history", "SUBMIT_PENDING")
        again, first2 = lc.freeze("d1", lambda: {"log_head": [9, "x"]})
        self.assertFalse(first2)
        self.assertEqual(again, frozen)                             # the frozen prefix never moves
        with self.assertRaises(ss.GateError):
            lc.freeze("d2", lambda: {})
        lc.submitted({"ok": True})
        self.refused(lc, "get_news", "SUBMITTED")
        self.assertEqual(lc.admit("submit_decision"), ss.SUBMITTED)

    def test_two_different_submissions_race(self):
        lc = self.make()
        self.beat()
        self.release(lc)
        lc.admit("get_mission_input")
        lc.input_done(True)
        results = []

        def go(d):
            try:
                results.append(lc.freeze(d, lambda: {})[1])
            except ss.GateError:
                results.append("refused")
        ts = [threading.Thread(target=go, args=(d,)) for d in ("d1", "d2")]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(map(str, results)), ["True", "refused"])


class Charts(unittest.TestCase):
    def arrays(self, days):
        n = len(days)
        c = np.linspace(10, 12, n)
        return {"o": c, "h": c + 0.5, "l": c - 0.5, "c": c, "adj": c * 0.5, "v": np.full(n, 100.0),
                "split": np.ones(n), "div": np.zeros(n)}

    def test_weekly_and_monthly_completeness(self):
        from product.arena.clock import sessions
        days, _ = sessions("2026-11-02", "2026-12-04")
        a = self.arrays(days)
        # Wednesday 2026-11-25 (Thanksgiving week): the week continues (the next session is Friday 11-27)
        agg = chart.aggregate([r for r in chart.daily_rows(days, a) if r["day"] <= "2026-11-25"], "weekly", "2026-11-25")
        self.assertFalse(agg[-1]["complete"])
        # Friday 11-27 (half day) closes the holiday week
        agg = chart.aggregate([r for r in chart.daily_rows(days, a) if r["day"] <= "2026-11-27"], "weekly", "2026-11-27")
        self.assertTrue(agg[-1]["complete"])
        self.assertEqual((agg[-1]["first_day"], agg[-1]["last_day"]), ("2026-11-23", "2026-11-27"))
        # month: 11-30 is the last November session
        rows = [r for r in chart.daily_rows(days, a) if r["day"] <= "2026-11-30"]
        self.assertTrue(chart.aggregate(rows, "monthly", "2026-11-30")[-1]["complete"])
        rows = [r for r in chart.daily_rows(days, a) if r["day"] <= "2026-12-03"]
        last = chart.aggregate(rows, "monthly", "2026-12-03")[-1]
        self.assertFalse(last["complete"])
        sub = [r for r in rows if r["day"] >= "2026-12-01"]
        self.assertEqual(last["o"], sub[0]["o"])
        self.assertEqual(last["c"], sub[-1]["c"])
        self.assertEqual(last["h"], max(r["h"] for r in sub))
        self.assertEqual(last["v"], sum(r["v"] for r in sub))

    def test_filled_bars_are_marked(self):
        """A session whose high or volume had to be filled in marks its bar and the metadata (audit r1 A6)."""
        from product.arena.clock import sessions
        days, _ = sessions("2026-11-02", "2026-12-04")
        a = self.arrays(days)
        a["h"] = a["h"].copy()
        a["h"][days.index("2026-12-02")] = np.nan
        _, meta = chart.chart("AAA", days, a, period="weekly", bars=3, decision_day="2026-12-04")
        self.assertEqual(meta["filled_bars"], 1)
        self.assertTrue(meta["last_bars"][-1]["filled"])
        _, clean = chart.chart("AAA", days, self.arrays(days), period="weekly", bars=3, decision_day="2026-12-04")
        self.assertEqual(clean["filled_bars"], 0)

    def test_png_is_valid_and_deterministic(self):
        import struct
        import zlib
        from product.arena.clock import sessions
        days, _ = sessions("2026-06-01", "2026-12-04")
        a = self.arrays(days)
        p1, m1 = chart.chart("AAA", days, a, period="daily", bars=60, decision_day="2026-12-04")
        p2, _ = chart.chart("AAA", days, a, period="daily", bars=60, decision_day="2026-12-04")
        self.assertEqual(p1, p2)
        self.assertEqual(p1[:8], b"\x89PNG\r\n\x1a\n")
        w, h = struct.unpack(">II", p1[16:24])
        self.assertEqual((w, h), (chart.W, chart.H))
        idat = p1[p1.index(b"IDAT") + 4:p1.index(b"IEND") - 8]
        self.assertEqual(len(zlib.decompress(idat)), h * (w * 3 + 1))
        self.assertAlmostEqual(m1["last_bars"][-1]["c"], 12.0, places=6)     # the last close, not the host's level
        with self.assertRaises(chart.ChartError):
            chart.chart("AAA", days, a, period="daily", bars=261, decision_day="2026-12-04")


class VisiblePrices(unittest.TestCase):
    """Design §9.4 rule 3 (audit r1 B1; r2 B1-R2-1, B1-R2-2): everything a model gets on a day is the same whether or
    not a split or dividend followed. The histories go through the real rounding: the provider's float32 prices on its
    later scale, the data layer's four decimals, the harness's restoration, then the cut at the decision day."""
    N, DAY = 330, 320                                           # sessions downloaded; the decision day's index
    SPLIT, DIVS = 150, {200: 0.25, 290: 0.2075}                 # one 2:1 split and two dividends before the day
    NAMES = {"AAA": "XLK", "BBB": "XLK", "CCC": "XLF", "XLK": "XLK", "XLF": "XLF", "SPY": "SPY"}

    @classmethod
    def setUpClass(cls):
        from tests.test_arena_v3_tape import PANEL
        cls.cal = PANEL.calendar[:cls.N]
        rng = np.random.default_rng(5)
        cls.traded = {}
        for k, t in enumerate(cls.NAMES):
            c = np.round(900 / (k + 1) * np.exp(np.cumsum(rng.normal(0, 0.02, cls.N))), 2)
            o, w = np.round(c * (1 + rng.normal(0, 0.01, cls.N)), 2), np.round(c * 0.01, 2)
            cls.traded[t] = {"o": o, "h": np.maximum(o, c) + w, "l": np.minimum(o, c) - w, "c": c,
                             "v": rng.integers(10_000, 90_000, cls.N) * 100.0}

    def downloaded(self, t, splits=(), dividends=()):
        """The provider's answer for the traded history, taken after these later events, as the data layer returns it."""
        from product.mcp.data_tools import _num
        from product.deterministic.plan_math import split_factor
        from product.harness.data import series_from_response
        x = self.traded[t]
        splits = [(self.SPLIT, "2:1"), *splits]
        divs = {**self.DIVS, **dict(dividends)}
        later = np.array([np.prod([split_factor(r) for j, r in splits if j > i]) for i in range(self.N)])
        px = {f: x[f] / later for f in ("o", "h", "l", "c")}
        adj, f = px["c"].copy(), 1.0
        for i in range(self.N - 1, 0, -1):
            f *= 1 - divs.get(i, 0.0) / later[i] / px["c"][i - 1]
            adj[i - 1] = px["c"][i - 1] * f
        n4 = lambda v: _num(float(np.float32(v)))                                               # noqa: E731
        rows = [[d, *(n4(px[g][i]) for g in ("o", "h", "l", "c")), n4(adj[i]), _num(x["v"][i] * later[i], 0)]
                for i, d in enumerate(self.cal)]
        arr, flag = series_from_response({"rows": rows, "splits": [[self.cal[j], r] for j, r in splits], "dividends": [
            [self.cal[j], _num(d / later[j])] for j, d in sorted(divs.items())]}, self.cal)
        self.assertIsNone(flag)
        return arr

    def panel(self, **later):
        from product.harness.data import Panel
        full = Panel(list(self.cal), {t: self.downloaded(t, **later.get(t, {})) for t in self.NAMES}, dict(self.NAMES),
                     {"XLK", "XLF", "SPY"}, {t: [] for t in self.NAMES})
        return full.truncated(self.DAY)

    @staticmethod
    def state(p, hedge=False, names=("AAA", "BBB"), shares=100):
        """Route B's pre-queue state by the engine's own functions, positions at the panel's own prices."""
        from product.arena_v3.mission.route_b import RankedEngine
        k, px = p.T - 1, lambda t, f, i: float(p.data[t][f][i])
        pos = {t: SimpleNamespace(pid=n + 1, ticker=t, shares=shares, side=1, kind="trade", sector=p.sector[t],
                                  open_px=px(t, "o", k - 9) * 1.0005, initial_stop=px(t, "l", k - 9), stop=px(t, "l", k - 3),
                                  hard=None, held=9, R0=px(t, "o", k - 9) - px(t, "l", k - 9), last_px=px(t, "c", k),
                                  pending=None) for n, t in enumerate(names)}
        hedges = [SimpleNamespace(ticker="SPY", shares=50, side=-1, kind="hedge", last_px=px("SPY", "c", k))] * hedge
        e = SimpleNamespace(_half={"t": k}, p=p, positions=pos, all_positions=lambda: [*pos.values(), *hedges],
                            cash=1e6 - sum(x.shares * x.open_px for x in pos.values()), orders=[], order_no=2, notes={},
                            pol=SimpleNamespace(long_slots=16, max_per_sector_long=6))
        e.exposures = lambda t: RankedEngine.exposures(e, t)
        ex = e.exposures(k)
        e.equity = e.cash + ex["long"] - ex["short"]
        return RankedEngine.pre_queue_state(e)

    def seen(self, p):
        """Every price-derived thing a model can get: all price tools, the public input, the account."""
        from product.arena_v3.mission import inputs, tools as T
        from product.arena_v3.mission.rehearsal import account_from
        a, day = p.data["AAA"], p.calendar[-1]
        c, low = a["c"], float(a["l"][-2])
        view = SimpleNamespace(
            panel=lambda: p, decision_day=day, version="v", manifest={"cutoff_utc": "x"},
            regime=lambda: {day: {"date": day, "vix": 20.123456, "vix_vix3m": 0.9, "hyg_ief_chg20": -0.0141853}},
            questions=lambda: [{"question_id": "q" + t, "ticker": t, "sources": ["probe"]} for t in ("AAA", "BBB", "XLK")],
            tape=lambda s: {"signals": [
                {"ticker": "AAA", "side": "long", "priority": float(c[-1] / c[-2] - 1), "stop": {"type": "level", "price": low}},
                {"ticker": "AAA", "side": "long", "priority": float(c[-1] / c[-2] - 1), "stop": {
                    "type": "clip_open", "raw": low, "sigma": float(np.std(np.diff(np.log(c[-21:])))), "lo": 2.0, "hi": 4.0}}]})
        stocks = frozenset(t for t in p.data if t not in p.etfs)
        tl = T.Tools(view, T.Universe(stocks, frozenset({"XLK", "XLF"}), frozenset({"SPY"})))
        out = {"input": inputs.public(view, experiment="e", next_open_utc="n", exec_day="d"), "market": tl.get_market_state()[0],
               "peers": tl.get_peers("AAA")[0], "screens": [tl.screen_universe(x)[0] for x in T.SCREEN_METRICS],
               "accounts": [account_from(self.state(p, hedge=h, names=n)) for h, n in (
                   (False, ("AAA",)), (False, ("AAA", "BBB")), (True, ("AAA", "BBB")))]}
        for t in ("AAA", "BBB", "XLK"):
            out[t] = [tl.get_price_history(t, 320)[0], tl.technical_stats(t)[0], tl.technical_stats(t, "SPY")[0],
                      *(tl.get_chart(t, x, 200) for x in ("daily", "weekly", "monthly"))]
        return out

    def test_a_time_later_than_the_cutoff_is_found_anywhere(self):
        """First real sessions: the financial statements carried the host's real fetch time, two months after the
        historical day. However a time is written (audit r1 B1) and however little it is later; a time equal to the
        cutoff is not later, dates and texts are content."""
        from product.arena_v3.mission import visible
        cut = datetime(2026, 10, 24, 2, tzinfo=UTC)
        ok = {"accepted_at": "2026-10-24T02:00:00Z", "report_date": "2026-11-11", "compact": "20261111", "n": 20261214,
              "none": None, "digits": "202612141314", "local": "2026-10-23T22:00:00-04:00", "east": "2026-10-24T11:00+09",
              "text": "Filed 2026-12-14T13:14:52Z by the company", "zeros": "2026-10-24T02:00:00.000000000Z",
              "utc": "2026-10-24 02:00 UTC", "far": "2026-10-25T01:59:00+23:59", "small": "20261024t020000z",
              "rows": [["2026-10-23", 1.0], {"first_seen": "2026-10-24 01:59:59.9999999"}]}
        self.assertIsNone(visible.later_time(ok, cut))
        for late in ("2026-10-24T02:00:00.000001Z", "2026-10-24T02:00:00.0000001Z", "2026-10-24T02:00:00,0000001Z",
                     "2026-12-14T13:14:52.201257Z", "20261214T131452Z", "2026-12-14T131452Z", "2026-12-14t13:14:52Z",
                     "2026-12-14 13:14:52 UTC", "2026-12-14 13:14 gmt", "2026-12-14T13Z", "2026-10-23T22:00:01-04:00",
                     "2026-10-24T11:00:01+09", "2026-10-24 02:01", "2026-10-24T02:01:00+0000", " 2026-10-24  02:01:00 +00:00",
                     "2026-10-24T02:01:00.1234567890Z", "2026-10-24T25:00:00Z", "2026-02-30T10:00:00Z", "9999-12-31T23:59:59-23:00",
                     # offsets that do not exist, each the cutoff if they were folded (audit r2 B1-R2-1)
                     "2026-10-24T03:00:00+00:60", "2026-10-25T02:00:00+24:00", "2026-10-25T03:00:00+25:00",
                     "2026-10-25T03:00:00+2500"):
            self.assertEqual(visible.later_time({"a": 1, "rows": [{"x": ok}, {"p/q": late}]}, cut), "/rows/1/p/q", late)

    def test_only_registered_quotes_may_hold_a_later_time(self):
        """Audit r1 A2: a post, a headline or a passage of a filing that is nothing but a time is what someone wrote,
        only in the fields registered for that tool; the same field name elsewhere is checked."""
        from product.arena_v3.mission import visible
        cut, late = datetime(2026, 10, 24, 2, tzinfo=UTC), "2026-12-14T13:14:52Z"
        for tool, body, path in (("get_attention", {"samples": [{"title": "x", "text": late}]}, "/samples/0/text"),
                                 ("get_news", {"items": [{}, {"title": late}]}, "/items/1/title"),
                                 ("get_filing_text", {"matches": [{"text": late}]}, "/matches/0/text")):
            self.assertIsNone(visible.later_time(body, cut, visible.QUOTED[tool]), tool)
            self.assertEqual(visible.later_time(body, cut), path)
            self.assertEqual(visible.later_time({"other": body}, cut, visible.QUOTED[tool]), "/other" + path)
        news = visible.QUOTED["get_news"]
        self.assertEqual(visible.later_time({"items": [{"title": "x", "first_seen": late}]}, cut, news), "/items/0/first_seen")
        for odd in ({"items/0/title": late}, {"items": {"0": {"title": late}}}, {"items": {None: {"title": late}}}):
            self.assertIsNotNone(visible.later_time(odd, cut, news), odd)          # audit r2 A2-R2-1

    def test_nothing_after_the_day_shows(self):
        plain = self.panel()
        want = self.seen(plain)
        cases = {"8:1": {"AAA": {"splits": [(325, "8:1")]}}, "1328:1000": {"AAA": {"splits": [(323, "1328:1000")]}},
                 "1:20": {"AAA": {"splits": [(325, "1:20")]}}, "dividend": {"AAA": {"dividends": [(322, 3.07)]}},
                 "benchmark": {"XLK": {"splits": [(325, "3:1")], "dividends": [(328, 0.41)]}, "SPY": {"dividends": [(321, 1.93)]}},
                 "all": {"AAA": {"splits": [(325, "8:1")], "dividends": [(328, 0.33)]}, "BBB": {"splits": [(321, "5:1")]}}}
        for name, later in cases.items():
            with self.subTest(later=name):
                p = self.panel(**later)
                got = self.seen(p)
                self.assertFalse(all(np.array_equal(p.data[t]["adj"], plain.data[t]["adj"]) for t in later))   # the host's
                for k in want:
                    self.assertEqual(got[k], want[k], k)
        split = self.panel(**cases["8:1"])
        cents = split.data["AAA"]["c"] * 100
        self.assertGreater(float(np.mean(np.abs(cents - np.round(cents)) > 1e-3)), 0.5)      # the trace is in the host's

    def test_the_auditors_ten_dollar_case(self):
        """Audit r2 B1-R2-1: 10.00 throughout and 10.01 on the day; with a later 8:1 split the day's price is on
        half a digit (1.25125; 1.2513 from the provider's float32) and restores to 10.0104: the host's 20-session return
        is 0.00104, not 0.001."""
        x = {f: np.full(self.N, 10.0) for f in ("o", "h", "l", "c")}
        x["c"][self.DAY] = 10.01
        with mock.patch.dict(self.traded, {"AAA": {**x, "v": np.full(self.N, 1000.0)}}), \
                mock.patch.object(type(self), "DIVS", {}):
            p = self.panel(AAA={"splits": [(325, "8:1")]})
            host = p.data["AAA"]
            self.assertAlmostEqual(float(host["c"][-1]), 10.0104)
            self.assertAlmostEqual(float(host["adj"][-1] / host["adj"][-21] - 1), 0.00104)
            got = self.seen(p)
            self.assertEqual((got["AAA"][1]["return_20"], got["input"]["questions"][0]["fact_card"]["return_20"]), (0.001, 0.001))
            self.assertEqual(got, self.seen(self.panel()))

    def test_events_inside_the_history_stay(self):
        """The split and the dividends before the day are in the total returns, by hand from the traded prices."""
        from product.arena_v3.mission import visible
        p, c = self.panel(), self.traded["AAA"]["c"]
        a = visible.arrays(p.calendar, p.data["AAA"], p.calendar[-1])
        self.assertEqual(a["adj"][-1], c[self.DAY])
        step = lambda i: a["adj"][i] / a["adj"][i - 1]                                          # noqa: E731
        self.assertAlmostEqual(step(self.SPLIT), c[self.SPLIT] / (c[self.SPLIT - 1] / 2), places=12)
        self.assertAlmostEqual(step(200), c[200] / (c[199] - 0.25), places=12)
        self.assertAlmostEqual(step(290), c[290] / (c[289] - 0.21), places=12)                 # the dividend in cents
        self.assertAlmostEqual(step(250), c[250] / c[249], places=12)
        host = p.data["AAA"]["adj"]
        np.testing.assert_allclose(a["adj"] / a["adj"][-1], host / host[-1], rtol=1e-4)
        again = visible.arrays(p.calendar, a, p.calendar[-1])
        for f in a:
            np.testing.assert_array_equal(again[f], a[f], f)

    def test_missing_sessions_and_events_between_two_closes(self):
        from product.arena_v3.mission import visible
        c = np.array([np.nan, 100.0, np.nan, np.nan, 48.0, 50.0, np.nan])
        split, div = np.array([1, 1, 2.0, 1, 1, 1, 1]), np.array([0, 0, 0, 1.0, 0, 0, 9.0])     # a split, then a dividend
        got = visible.total_return(c, split, div)
        np.testing.assert_allclose(got, [np.nan, 100 / 2 - 1, np.nan, np.nan, 48.0, 50.0, np.nan])
        a = {"o": c, "h": c, "l": c, "c": c, "v": c, "split": split, "div": div, "adj": np.array([1, np.nan, 1, 1, 7, 7, 7.0])}
        cal = [f"d{i}" for i in range(7)]
        np.testing.assert_allclose(visible.arrays(cal, a, "d6")["adj"], [np.nan] * 4 + [48.0, 50.0, np.nan])  # none at the host
        np.testing.assert_allclose(visible.arrays(cal, a, "d4")["adj"][4], 48.0)                 # an earlier day's basis
        self.assertEqual(len(visible.arrays(cal, a, "d4")["c"]), 5)
        self.assertTrue(np.isnan(visible.total_return(np.array([1.0, 5.0]), np.ones(2), np.array([0, 2.0]))[0]))

    def test_the_account_gives_no_hidden_digit_back(self):
        """Audit r2 B1-R2-2: 100 shares at a hidden 1238.0304 and the exact long exposure gave the price back."""
        from product.arena_v3.mission.rehearsal import account_from
        import copy
        p = self.panel(AAA={"splits": [(325, "8:1")]})
        p.data["AAA"]["c"][-1] = 1238.0304
        for hedge in (False, True):
            state = self.state(p, hedge=hedge, names=("AAA",))
            before = copy.deepcopy(state)
            acct = account_from(state)
            self.assertEqual(state, before)
            self.assertAlmostEqual(state["long_exposure"] / 100, 1238.0304)                     # the engine's own
            self.assertEqual((acct["long_exposure"], acct["positions"][0]["last_px"]), (123803.0, 1238.03))
            self.assertEqual((acct["cash"] % 1000, acct["short_exposure"] % 1000), (0, 0))
            self.assertEqual(acct["short_exposure"] > 0, hedge)
            self.assertEqual(acct["equity"], acct["cash"] + acct["long_exposure"] - acct["short_exposure"])
            self.assertLess(abs(acct["equity"] - state["equity"]), 1001)
        with self.assertRaisesRegex(ValueError, "ACCOUNT_EXPOSURE"):
            account_from(dict(state, long_exposure=state["long_exposure"] + 1))

    def test_displayed_values(self):
        from product.arena_v3.mission import visible
        self.assertEqual([visible.price(x) for x in (388.630037, 1238.0304, 0.12345, float("nan"), None, True)],
                         [388.63, 1238.03, 0.1234, None, None, None])
        self.assertEqual(visible.candidate({"priority": 0.16994, "stop": {"type": "clip_open", "raw": 26.6104, "sigma": 0.0380437,
                                                                          "lo": 2.0, "hi": 4.0}}),
                         {"mechanical_priority": 0.17, "stop": {"type": "clip_open", "raw": 26.61, "sigma": 0.038, "lo": 2.0, "hi": 4.0}})
        self.assertEqual(visible.market_state({"date": "d", "vix": 17.52, "hyg_ief_chg20": -0.014185, "vix_vix3m": None}),
                         {"hyg_ief_chg20": -0.0142, "vix": 17.52, "vix_vix3m": None})


if __name__ == "__main__":
    unittest.main()

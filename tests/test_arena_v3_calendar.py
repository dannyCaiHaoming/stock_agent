"""Formal day status (design harness-v3-mission.md §9; second-round N6): Friday normal, Monday missing, Tuesday
recovered (prices after the cutoff, after the open, never); the question window by calendar position (sessions 20
and 21 back); state priority; research versus execution data; catch-up objects never feed a model."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path

from product.arena.clock import sessions
from product.arena_v3.mission import calendar as cal
from product.arena_v3.store import Store

REPO = Path(__file__).resolve().parents[1]
DAYS, _ = sessions("2026-10-01", "2026-12-31")
FRI, MON, TUE = "2026-11-20", "2026-11-23", "2026-11-24"


class Calendar(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.store = Store(self.tmp / "store")

    def tearDown(self):
        for p in self.tmp.rglob("*"):
            if p.is_file():
                p.chmod(0o644)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def rows_until(self, day, missing=(), qs=lambda d: [f"q-{d}"]):
        out = []
        for d in DAYS[:DAYS.index(day)]:
            if d in missing:
                out.append(cal.record(d, states={r: "DATA_NOT_READY" for r in cal.ROUTES}, version=None,
                                      catchup=None, determinable=False, questions=[],
                                      failure={"code": "MUST_NAME_BAR_MISSING"}))
            else:
                out.append(cal.record(d, states={r: "OK" for r in cal.ROUTES}, version="v-" + d, catchup=None,
                                      determinable=True, questions=qs(d), failure=None))
        return out

    def test_friday_monday_tuesday(self):
        rows = self.rows_until(TUE, missing={MON})
        cal.contiguous(rows, DAYS)
        mon = rows[-1]
        self.assertEqual((mon["day"], mon["version"], mon["determinable"]), (MON, None, False))
        # Monday's prices arrive after its cutoff: only a marked catch-up object, never a model input
        raw = self.store.put_bytes(b"monday bars")
        cu = cal.catchup_object(self.store, day=MON, observed_at="2026-11-24T05:00:00Z",
                                cutoff_utc="2026-11-24T03:00:00Z", source="yahoo", content_sha256=raw,
                                purpose="mechanical_execution", continues="v-" + FRI)
        obj = self.store.get_json(cu)
        self.assertFalse(cal.model_input_clean([obj], "2026-11-25T03:00:00Z"))
        with self.assertRaises(cal.CalendarError):                      # observed before the cutoff is not one
            cal.catchup_object(self.store, day=MON, observed_at="2026-11-24T02:59:59Z",
                               cutoff_utc="2026-11-24T03:00:00Z", source="yahoo", content_sha256=raw,
                               purpose="mechanical_execution", continues=None)
        # Tuesday's formal version may absorb Monday's object only if obtained and protected before Tuesday's cutoff
        self.assertTrue(cal.may_absorb("2026-11-24T05:00:00Z", "2026-11-24T05:00:01Z", "2026-11-25T03:00:00Z"))
        self.assertFalse(cal.may_absorb("2026-11-25T04:00:00Z", "2026-11-25T04:00:01Z", "2026-11-25T03:00:00Z"))
        self.assertFalse(cal.may_absorb("2026-11-24T05:00:00Z", None, "2026-11-25T03:00:00Z"))
        # Monday keeps its failure level whatever Tuesday absorbs
        self.assertEqual(mon["states"]["B"], "DATA_NOT_READY")

    def test_skipping_a_session_is_refused(self):
        rows = self.rows_until(TUE)
        del rows[-1]
        rows.append(cal.record(TUE, states={}, version="v", catchup=None, determinable=True, questions=[], failure=None))
        with self.assertRaises(cal.CalendarError):
            cal.contiguous(rows, DAYS)
        with self.assertRaises(cal.CalendarError):
            cal.record(MON, states={}, version=None, catchup=None, determinable=False, questions=[], failure=None)

    def test_window_is_twenty_sessions_by_position(self):
        day = DAYS[60]
        rows = self.rows_until(day, missing={DAYS[50]})
        w = cal.window(rows, day, DAYS)
        self.assertIn(f"q-{DAYS[40]}", w)                                # 20 sessions back
        self.assertNotIn(f"q-{DAYS[39]}", w)                             # 21 sessions back
        self.assertEqual(len(w), 19)                                     # the empty day still takes its place
        with self.assertRaises(cal.CalendarError):
            cal.window(rows[:-3], day, DAYS)                             # a session without a record

    def test_state_priority(self):
        self.assertEqual(cal.state_of(started=False, data_failure_proof=None, attempt_state=None), "MISSED")
        self.assertEqual(cal.state_of(started=False, data_failure_proof={"code": "X"}, attempt_state=None),
                         "DATA_NOT_READY")
        self.assertEqual(cal.state_of(started=True, data_failure_proof=None, attempt_state="LATE"), "LATE")

    def test_research_versus_execution(self):
        r = cal.research_vs_execution(research_ready=False, execution_ready_by_open=True)
        self.assertEqual((r["states"]["A"], r["states"]["B"], r["b_queue"], r["launch_models"]),
                         (None, "DATA_NOT_READY", [], False))
        e = cal.research_vs_execution(research_ready=True, execution_ready_by_open=False)
        self.assertEqual((set(e["states"].values()), e["determinable"]), ({"DATA_NOT_READY"}, False))


if __name__ == "__main__":
    unittest.main()

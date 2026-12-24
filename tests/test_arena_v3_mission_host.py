"""Host transactions for Mission attempts (design harness-v3-mission.md §5; second-round N4, N5; implementation audit
r1 B1, B8, B9): preregistration (one launch per key), acceptance with a completion proof read after the row and its
anchor persisted, idempotent requests, forged requests, closeout bound to the submission and the eligibility
cross-section at the open (usage, cost, stream, exit), nothing accepted after the closeout, recovery of interrupted
transactions (an interrupted proof is voided), the day's budget reservation."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from product.arena_v3.mission import attempts as at, session as ss
from product.arena_v3.status import Anchors, ChainLedger
from tests.test_arena_v3_mission_server import Fixture, call

OPEN = datetime(2026, 12, 2, 14, 30, tzinfo=UTC)
OPEN_S = "2026-12-02T14:30:00Z"


class HostBase(Fixture):
    def setUp(self):
        super().setUp()
        self.clock = [OPEN - timedelta(hours=10)]
        self.host = at.Host(self.tmp / "exp", self.c.store, Anchors(self.tmp / "anchors"), "exp1",
                            now=lambda: self.clock[0])

    def attempt(self, route="B", name="r1", model="claude-opus-5-5"):
        aid = self.host.new_attempt_id()
        m, server, lc, rundir, sha = self.mission(route, name=name, attempt=aid)
        row = self.host.preregister(attempt_id=aid, route=route, route_version=m.cfg["route_version"],
                                    decision_day=m.cfg["decision_day"], version=m.cfg["version"], mission_config=sha,
                                    input_public=m.cfg["input"]["public"], input_private=m.cfg["input"]["private"],
                                    prompt_sha256="p" * 64, tools_sha256="t" * 64, model=model, reserve_usd=5.0,
                                    rundir=str(rundir))
        self.open(m, lc, rundir, sha)
        return m, server, lc, rundir, row

    def decision(self, out, p=0.5):
        return {"schema": "mission_decision/v1",
                "scores": [{"question_id": q["question_id"], "p": p, "reason": "r", "evidence": [out["evidence"]["public"]]}
                           for q in out["public"]["questions"]],
                "take": [{"cand_id": c["cand_id"], "take": True, "reason": "r"} for c in out["public"]["tape_t0006"]]}

    def submit(self, m, server, rundir, p=0.5):
        out, _ = call(server, "get_mission_input")
        d = self.decision(out, p)
        with mock.patch.object(type(m), "wait_receipt", lambda self, rid, timeout=0: None):
            res, _ = call(server, "submit_decision", {"decision": d})
        self.assertEqual(res["status"], "SUBMIT_PENDING")
        return d

    def settle(self, row):
        return self.host.settle(route=row["route"], route_version=row["route_version"],
                                decision_day=row["decision_day"], next_open_utc=OPEN_S)

    def close(self, row, **kw):
        args = dict(model_observed="claude-opus-5-5", usage={"input_tokens": 100, "output_tokens": 10}, cost_usd=1.0,
                    exit_kind="normal", stream_sha256="s" * 64)
        args.update(kw)
        return self.host.closeout(row["attempt_id"], **args)


class Acceptance(HostBase):
    def test_ok_path(self):
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        rec = self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertEqual(len(rec), 1)
        self.assertTrue(rec[0]["accepted"] and rec[0]["proven"] and not rec[0]["late"])
        self.assertEqual(json.loads((rundir / "receipts" / f"{rec[0]['request_id']}.json").read_bytes()), rec[0])
        self.close(row)
        t = self.settle(row)
        self.assertEqual(t["state"], "OK")
        self.assertEqual(self.host.anchors.check("exp1-mission", self.host.ledgers())["ahead"], {})

    def test_committed_after_persistence_crosses_the_open(self):
        """The row is written before the open; the clock read after it is persisted is at the open: LATE."""
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        real = ChainLedger.append

        def append(led, body):
            out = real(led, body)
            if body.get("kind") == "submission":
                self.clock[0] = OPEN                                   # persistence finished exactly at the open
            return out
        with mock.patch.object(ChainLedger, "append", append):
            rec = self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertTrue(rec[0]["late"])
        self.close(row)
        self.assertEqual(self.settle(row)["state"], "LATE")

    def test_closeout_after_the_open(self):
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertIsNone(self.settle(row))                            # before the open nothing but OK is final
        self.clock[0] = OPEN + timedelta(minutes=1)
        self.close(row)
        t = self.settle(row)
        self.assertEqual((t["state"], t["detail"]["reason"]), ("MODEL_FAILED", "ELIGIBILITY_INCOMPLETE_AT_OPEN"))

    def test_closeout_persistence_crosses_the_open(self):
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        self.host.process(rundir, next_open_utc=OPEN_S)
        real = ChainLedger.append

        def append(led, body):
            out = real(led, body)
            if body.get("kind") == "closeout":
                self.clock[0] = OPEN
            return out
        with mock.patch.object(ChainLedger, "append", append):
            self.close(row)
        self.assertEqual(self.settle(row)["detail"]["reason"], "ELIGIBILITY_INCOMPLETE_AT_OPEN")

    def test_model_and_cost(self):
        for kw, reason in (({"model_observed": "claude-other"}, "MODEL_MISMATCH"), ({"cost_usd": 9.0}, "BUDGET_EXCEEDED"),
                           ({"cost_usd": None}, "COST_UNVERIFIED"), ({"cost_usd": -1.0}, "COST_UNVERIFIED"),
                           ({"cost_usd": float("nan")}, "COST_UNVERIFIED"),
                           ({"usage": None}, "USAGE_UNVERIFIED"), ({"usage": {"output_tokens": 3}}, "USAGE_UNVERIFIED"),
                           ({"model_observed": None}, "MODEL_MISMATCH"), ({"stream_sha256": None}, "STREAM_MISSING"),
                           ({"exit_kind": "killed"}, "ABNORMAL_EXIT: killed"),
                           ({"exit_kind": "process_exit_1"}, "ABNORMAL_EXIT: process_exit_1")):
            with self.subTest(reason=reason):
                self.tearDown()
                self.setUp()
                m, server, lc, rundir, row = self.attempt()
                self.submit(m, server, rundir)
                self.host.process(rundir, next_open_utc=OPEN_S)
                self.close(row, **kw)
                self.clock[0] = OPEN
                self.assertEqual(self.settle(row)["detail"]["reason"], reason)

    def test_duplicate_closeout_and_missed(self):
        m, server, lc, rundir, row = self.attempt()
        self.close(row)
        with self.assertRaises(at.HostError):
            self.close(row)
        self.clock[0] = OPEN
        self.assertEqual(self.settle(row)["detail"]["reason"], "NO_SUBMISSION")
        t = self.host.settle(route="C", route_version="rv-C", decision_day=row["decision_day"], next_open_utc=OPEN_S)
        self.assertEqual(t["state"], "MISSED")


class Requests(HostBase):
    def test_one_launch_per_key(self):
        """B8: a failed first session cannot be followed by a second launch of the same route-day."""
        m, server, lc, rundir, row = self.attempt(name="r1")
        self.close(row)                                            # the first session ended without a submission
        with self.assertRaisesRegex(at.HostError, "KEY_ALREADY_LAUNCHED"):
            self.attempt(name="r2")
        self.clock[0] = OPEN
        self.assertEqual(self.settle(row)["detail"]["reason"], "NO_SUBMISSION")

    def test_nothing_is_accepted_after_the_closeout(self):
        """B9: a request that appears after the closeout (closed without a submission) is refused."""
        m, server, lc, rundir, row = self.attempt()
        out, _ = call(server, "get_mission_input")
        with mock.patch.object(type(m), "wait_receipt", lambda self, rid, timeout=0: None):
            call(server, "submit_decision", {"decision": self.decision(out)})
        self.close(row)                                            # closed before the host processed the request
        rec = self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertEqual((rec[0]["accepted"], rec[0]["reason"]), (False, "ATTEMPT_CLOSED"))
        self.clock[0] = OPEN
        self.assertEqual(self.settle(row)["detail"]["reason"], "NO_SUBMISSION")

    def test_reservation_covers_the_whole_day(self):
        """B8: the day's budget for every route at once; beyond the cap every route is paused, none launched."""
        self.assertIsNotNone(self.host.reserve(day="2026-12-01", routes=["B", "C", "D"], per_route_usd=5.0,
                                               cap_usd=20.0))
        self.assertIsNone(self.host.reserve(day="2026-12-02", routes=["B", "C", "D"], per_route_usd=5.0,
                                            cap_usd=20.0))
        paused = [r for r in self.host.attempts.records() if r["kind"] == "budget_paused"]
        self.assertEqual(sorted(r["route"] for r in paused), ["B", "C", "D"])
        with self.assertRaisesRegex(at.HostError, "DAY_ALREADY_RESERVED"):
            self.host.reserve(day="2026-12-01", routes=["B"], per_route_usd=1.0, cap_usd=100.0)

    def forged(self, mutate):
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        req = next((rundir / "requests").glob("*.json"))
        req.chmod(0o644)
        mutate(m, rundir, req)
        rec = self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertFalse(rec[0]["accepted"])
        self.assertEqual(self.host.subs.records(), [])
        return rec[0]["reason"]

    def test_edited_request(self):
        def edit(m, rundir, req):
            d = json.loads(req.read_bytes())
            d["decision"]["scores"][0]["p"] = 0.99
            req.write_bytes(json.dumps(d).encode())
        self.assertEqual(self.forged(edit), "REQUEST_DIGEST_MISMATCH")

    def test_rewritten_call_log(self):
        def rewrite(m, rundir, req):
            """A consistently re-chained log whose first call says something else."""
            p = rundir / "calls.jsonl"
            recs = ChainLedger(p).records()
            p.unlink()
            led = ChainLedger(p)
            for i, r in enumerate(recs):
                body = {k: v for k, v in r.items() if k not in ("seq", "prev_sha256")}
                if i == 0:
                    body["at"] = "2000-01-01T00:00:00.000000Z"
                led.append(body)
        self.assertEqual(self.forged(rewrite), "REQUEST_LOG_PREFIX_MISMATCH")

    def test_foreign_instance(self):
        def foreign(m, rundir, req):
            log = ChainLedger(rundir / "host-log.jsonl")
            log.append({"event": "released", "instance_id": "x" * 32, "at": "t"})
        self.assertEqual(self.forged(foreign), "REQUEST_INSTANCE_NOT_RELEASED")


class Recovery(HostBase):
    def test_crash_between_submission_and_proof(self):
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        real = ChainLedger.append

        def append(led, body):
            if body.get("kind") == "commit_proof":
                raise KeyboardInterrupt("crash before the proof")
            return real(led, body)
        with mock.patch.object(ChainLedger, "append", append), self.assertRaises(KeyboardInterrupt):
            self.host.process(rundir, next_open_utc=OPEN_S)
        rec = self.host.process(rundir, next_open_utc=OPEN_S)        # retransmission after recovery
        self.assertEqual((rec[0]["accepted"], rec[0]["proven"]), (True, False))
        self.assertEqual([r["kind"] for r in self.host.subs.records()], ["submission"])   # no late proof
        self.close(row)
        self.clock[0] = OPEN
        self.assertEqual(self.settle(row)["detail"]["reason"], "COMMIT_UNPROVEN")

    def test_interrupted_commit_proof_is_voided(self):
        """B1: the commit proof row was appended before the open but its anchor never moved; recovery after the open
        keeps the row with a marker that voids it: COMMIT_UNPROVEN, not OK."""
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        real = Anchors.write

        def write(anc, name, ledgers, *, at):
            if ledgers["submissions"].records()[-1].get("kind") == "commit_proof":
                raise KeyboardInterrupt("crash after the proof row, before its anchor")
            return real(anc, name, ledgers, at=at)
        with mock.patch.object(Anchors, "write", write), self.assertRaises(KeyboardInterrupt):
            self.host.process(rundir, next_open_utc=OPEN_S)
        self.close(row)
        self.clock[0] = OPEN
        self.assertEqual(self.settle(row)["detail"]["reason"], "COMMIT_UNPROVEN")
        self.assertEqual([r["kind"] for r in self.host.subs.records()],
                         ["submission", "commit_proof", "recovered_proof"])

    def test_second_interruption_during_recovery_never_revives_the_commit_proof(self):
        """r2 N1: the recovery of an interrupted commit proof is interrupted again (after the marker, before the
        anchor); the next recovery still ends with the proof voided."""
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        real = Anchors.write

        def crash_on(kind):
            def write(anc, name, ledgers, *, at):
                if ledgers["submissions"].records() and ledgers["submissions"].records()[-1].get("kind") == kind:
                    raise KeyboardInterrupt(f"crash with {kind} as the tail")
                return real(anc, name, ledgers, at=at)
            return write
        with mock.patch.object(Anchors, "write", crash_on("commit_proof")), self.assertRaises(KeyboardInterrupt):
            self.host.process(rundir, next_open_utc=OPEN_S)
        with mock.patch.object(Anchors, "write", crash_on("recovered_proof")), self.assertRaises(KeyboardInterrupt):
            self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertEqual(self.host._rows("submissions")[-1]["kind"], "submission")    # nothing new is authoritative
        self.close(row)
        self.clock[0] = OPEN
        self.assertEqual(self.settle(row)["detail"]["reason"], "COMMIT_UNPROVEN")
        self.assertEqual([r["kind"] for r in self.host.subs.records()],
                         ["submission", "commit_proof", "recovered_proof"])

    def test_commit_anchor_persisted_at_the_open(self):
        """B1: the submission row is written before the open, its anchor replace completes at it: LATE."""
        m, server, lc, rundir, row = self.attempt()
        self.submit(m, server, rundir)
        real = Anchors.write

        def write(anc, name, ledgers, *, at):
            out = real(anc, name, ledgers, at=at)
            if ledgers["submissions"].records() and ledgers["submissions"].records()[-1].get("kind") == "submission":
                self.clock[0] = OPEN
            return out
        with mock.patch.object(Anchors, "write", write):
            rec = self.host.process(rundir, next_open_utc=OPEN_S)
        self.assertTrue(rec[0]["late"])
        self.close(row)
        self.assertEqual(self.settle(row)["state"], "LATE")

    def test_unexplained_row_stops(self):
        m, server, lc, rundir, row = self.attempt()
        self.host.attempts.append({"kind": "closeout", "attempt_id": row["attempt_id"]})
        with self.assertRaises(at.HostError):
            self.close(row)


if __name__ == "__main__":
    import unittest
    unittest.main()

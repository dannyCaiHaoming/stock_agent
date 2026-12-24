"""Issuance chain (design harness-v3-mission.md §2; second-round N2; implementation audit r1 B1-B3): receipts proven
before the cutoff and versions proven in [cutoff, next open), each proof read only after its row and the anchor
persisted (an anchor replace crossing the cutoff or the open counts); an interrupted proof is voided on recovery; a
simulated clock never issues; the issuer derives every binding from the manifest (receipts, derived objects, next
open from the calendar) and issuing is idempotent; formal reads need the full identity; foreign, relabelled or
unanchored versions are refused."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest import mock

from product.arena.clock import next_session, open_utc
from product.arena_v3 import snapshot as sn
from product.arena_v3.mission import issuance as iz
from product.arena_v3.status import Anchors, ChainLedger
from product.arena_v3.store import Store
from tests.test_arena_v3_snapshot import DAY, PANEL

REPO = Path(__file__).resolve().parents[1]
CUT = sn.cutoff_utc(DAY)
T_CUT = sn.parse_ts(CUT)
OPEN = open_utc(next_session(DAY))


class Base(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.store = Store(self.tmp / "store")
        self.anchors = Anchors(self.tmp / "anchors")
        self.clock = [T_CUT - timedelta(hours=2)]
        self.iss = self.issuer()
        self.raw = {"https://x/1": {"sha256": self.store.put_bytes(b"one")}}

    def issuer(self, clock="host", experiment="exp1", config="c" * 64, root="exp", required=()):
        return iz.Issuer(self.tmp / root, self.store, self.anchors, experiment, config_sha256=config,
                         program_sha256="p" * 64, required_categories=required, clock=clock,
                         now=lambda: self.clock[0])

    def tearDown(self):
        for p in self.tmp.rglob("*"):
            if p.is_file():
                p.chmod(0o644)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def receipt(self, iss=None, categories=None):
        return (iss or self.iss).receipt(decision_day=DAY, cutoff_utc=CUT, started_at="2026-12-11T00:00:00.000000Z",
                                         finished_at="2026-12-11T01:00:00.000000Z",
                                         categories=categories or {"sec": self.raw})

    def freeze(self, receipts, *, experiment="exp1", config="c" * 64, iss=None, cycle=True, questions=()):
        self.clock[0] = max(self.clock[0], T_CUT + timedelta(minutes=10))
        v, m, _ = sn.freeze_day(self.store, decision_day=DAY, panel=PANEL, regime_rows={}, tapes={},
                                nodes={"kept": []}, questions=list(questions), archives={},
                                meta={"experiment": experiment, "config_sha256": config}, purpose="live",
                                availability="contemporaneous", issuer=iss or self.iss, receipts=receipts)
        if cycle:
            self.cycle(v, experiment=experiment, config=config)
        return v

    def cycle(self, v, *, experiment="exp1", config="c" * 64, root="exp"):
        """What the experiment's daily cycle does when it accepts a day: the version row, anchored."""
        led = {k: ChainLedger(self.tmp / root / f"{k}.jsonl") for k in ("versions", "days-A", "status")}
        led["versions"].append({"experiment_version": experiment, "config_sha256": config, "decision_day": DAY,
                                "availability": "contemporaneous", "version": v})
        self.anchors.write(experiment, led, at="t")

    def expected(self, **kw):
        return dict({"experiment": "exp1", "config_sha256": "c" * 64, "purpose": "live", "decision_day": DAY,
                     "cutoff_utc": CUT}, **kw)


class Chain(Base):
    def test_ok_and_idempotent(self):
        row, proof = self.receipt()
        self.assertLess(sn.parse_ts(proof["persisted_at"]), T_CUT)
        self.assertEqual((proof["position"], proof["anchored_n"], proof["anchored_head"]),
                         (row["seq"], row["seq"], row["sha256"]))
        v = self.freeze([row["sha256"]])
        vrow, vproof = self.iss.issue(version=v)
        self.assertEqual(vrow["next_open_utc"], OPEN.strftime("%Y-%m-%dT%H:%M:%SZ"))   # from the calendar
        self.assertEqual(set(vrow["derived"]), {"panel", "regime", "nodes", "questions"})
        self.assertEqual(self.iss.issue(version=v)[0]["sha256"], vrow["sha256"])     # idempotent, no second row
        self.assertEqual(self.iss.verify(v, expected=self.expected())["version"], v)

    def test_receipt_anchor_persisted_at_the_cutoff(self):
        """B1: the receipt row is written before the cutoff but its anchor replace completes at it."""
        real = Anchors.write

        def write(anc, name, ledgers, *, at):
            out = real(anc, name, ledgers, at=at)
            if ledgers["issuance"].records()[-1].get("kind") == "receipt":
                self.clock[0] = T_CUT                                      # the anchor persisted at the cutoff
            return out
        with mock.patch.object(Anchors, "write", write):
            row, proof = self.receipt()
        self.assertEqual(sn.parse_ts(proof["persisted_at"]), T_CUT)
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_COMPLETED_AFTER_CUTOFF"):
            self.iss.check_receipt(row["sha256"], DAY, CUT)

    def test_version_anchor_persisted_at_the_open(self):
        row, _ = self.receipt()
        v = self.freeze([row["sha256"]])
        self.clock[0] = OPEN - timedelta(seconds=1)
        real = Anchors.write

        def write(anc, name, ledgers, *, at):
            out = real(anc, name, ledgers, at=at)
            if ledgers["issuance"].records()[-1].get("kind") == "version":
                self.clock[0] = OPEN
            return out
        with mock.patch.object(Anchors, "write", write):
            self.iss.issue(version=v)
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_PROOF_OUTSIDE_WINDOW"):
            self.iss.verify(v, expected=self.expected())

    def test_crash_before_the_proof_leaves_it_unproven(self):
        real = iz.Issuer._commit

        def commit(issuer, body):
            if body.get("kind") == "receipt_proof":
                raise KeyboardInterrupt("crash")
            return real(issuer, body)
        with mock.patch.object(iz.Issuer, "_commit", commit), self.assertRaises(KeyboardInterrupt):
            self.receipt()
        sha = ChainLedger(self.tmp / "exp" / "issuance.jsonl").records()
        self.assertEqual([r["kind"] for r in sha], ["receipt"])
        rec_sha = iz.sha256_hex(ChainLedger(self.tmp / "exp" / "issuance.jsonl").lines()[0])
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_UNPROVEN"):
            self.iss.check_receipt(rec_sha, DAY, CUT)

    def test_interrupted_proof_is_voided_by_recovery(self):
        """B1: the proof row was appended (time before the cutoff) but its anchor never moved; recovering after the
        cutoff anchors it with a marker that voids it - it is not trusted to have been in time."""
        real = Anchors.write

        def write(anc, name, ledgers, *, at):
            if ledgers["issuance"].records()[-1].get("kind") == "receipt_proof":
                raise KeyboardInterrupt("crash after the proof row, before its anchor")
            return real(anc, name, ledgers, at=at)
        with mock.patch.object(Anchors, "write", write), self.assertRaises(KeyboardInterrupt):
            self.receipt()
        self.clock[0] = T_CUT + timedelta(minutes=5)
        rec_sha = iz.sha256_hex(ChainLedger(self.tmp / "exp" / "issuance.jsonl").lines()[0])
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_UNPROVEN"):
            self.iss.check_receipt(rec_sha, DAY, CUT)
        kinds = [r["kind"] for r in ChainLedger(self.tmp / "exp" / "issuance.jsonl").records()]
        self.assertEqual(kinds, ["receipt", "receipt_proof", "recovered_proof"])
        self.assertEqual(self.iss.proven_receipts(DAY, CUT), [])

    def test_second_interruption_during_recovery_never_revives_the_proof(self):
        """r2 N1: recovery of an interrupted proof is itself interrupted - before the marker is appended, after it,
        and after the anchor moved but before the intent was cleared; the proof never becomes valid."""
        real_write = Anchors.write

        def crash_on_proof(anc, name, ledgers, *, at):
            if ledgers["issuance"].records()[-1].get("kind") == "receipt_proof":
                raise KeyboardInterrupt("crash after the proof row, before its anchor")
            return real_write(anc, name, ledgers, at=at)
        for stage in ("before_marker", "after_marker", "after_anchor"):
            with self.subTest(stage=stage):
                self.tearDown()
                self.setUp()
                with mock.patch.object(Anchors, "write", crash_on_proof), self.assertRaises(KeyboardInterrupt):
                    self.receipt()
                self.clock[0] = T_CUT + timedelta(minutes=5)
                led = ChainLedger(self.tmp / "exp" / "issuance.jsonl")
                if stage == "before_marker":
                    real_append = ChainLedger.append

                    def append(l, body):
                        if body.get("kind") == "recovered_proof":
                            raise KeyboardInterrupt("crash before the marker")
                        return real_append(l, body)
                    patch = mock.patch.object(ChainLedger, "append", append)
                elif stage == "after_marker":
                    def write(anc, name, ledgers, *, at):
                        if ledgers["issuance"].records()[-1].get("kind") == "recovered_proof":
                            raise KeyboardInterrupt("crash after the marker, before the anchor")
                        return real_write(anc, name, ledgers, at=at)
                    patch = mock.patch.object(Anchors, "write", write)
                else:
                    patch = mock.patch.object(Anchors, "clear_pending", side_effect=KeyboardInterrupt("crash"))
                with patch, self.assertRaises(KeyboardInterrupt):
                    self.iss.proven_receipts(DAY, CUT)
                rec_sha = iz.sha256_hex(led.lines()[0])
                with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_UNPROVEN"):     # verified after the crash
                    self.iss.check_receipt(rec_sha, DAY, CUT)
                self.assertEqual([r["kind"] for r in led.records()], ["receipt", "receipt_proof", "recovered_proof"])
                self.assertEqual(self.iss.proven_receipts(DAY, CUT), [])

    def test_a_manifest_the_cycle_did_not_accept_is_never_issued(self):
        """r2 B2: a complete, valid receipt with a manifest assembled outside the daily cycle (other questions,
        panel or tapes): refused, also when it names the right experiment, day and receipts."""
        row, _ = self.receipt()
        v = self.freeze([row["sha256"]])
        forged = self.freeze([row["sha256"]], cycle=False, questions=[{"question_id": "q", "ticker": "X"}])
        self.assertNotEqual(forged, v)
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_NOT_FROZEN_BY_THE_CYCLE"):
            self.iss.issue(version=forged)
        self.iss.issue(version=v)
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_NOT_ISSUED"):
            self.iss.verify(forged, expected=self.expected())

    def test_freeze_outside_the_window_and_simulated_clock(self):
        row, _ = self.receipt()
        v = self.freeze([row["sha256"]])
        self.clock[0] = OPEN
        with self.assertRaisesRegex(iz.IssuanceError, "FREEZE_OUTSIDE_WINDOW"):
            self.iss.issue(version=v)
        sim = self.issuer(clock="simulated")
        with self.assertRaisesRegex(iz.IssuanceError, "SIMULATED_CLOCK_NEVER_ISSUES"):
            self.receipt(sim)

    def test_foreign_relabelled_and_incomplete_identity(self):
        row, _ = self.receipt()
        v = self.freeze([row["sha256"]])
        self.iss.issue(version=v)
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_FOREIGN: experiment"):
            self.iss.verify(v, expected=self.expected(experiment="exp2"))
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_FOREIGN: purpose"):
            self.iss.verify(v, expected=self.expected(purpose="formal"))
        for k in iz.EXPECTED_KEYS:                                          # B3: no identity field may be left out
            with self.assertRaisesRegex(iz.IssuanceError, "EXPECTED_INCOMPLETE"):
                self.iss.verify(v, expected={x: y for x, y in self.expected().items() if x != k})
        m = self.store.get_json(v)
        copy = self.store.put_json(dict(m, meta=dict(m["meta"], label="formal")))
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_NOT_ISSUED"):
            self.iss.verify(copy, expected=self.expected())
        other = self.issuer(experiment="exp2", root="exp2")
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_MISSING"):
            other.check_receipt(row["sha256"], DAY, CUT)

    def test_manifest_must_be_this_experiments_and_name_its_receipts(self):
        """B2: the issuer reads the receipts from the manifest itself and checks its identity."""
        row, _ = self.receipt()
        foreign = self.freeze([row["sha256"]], experiment="other", cycle=False)
        self.cycle(foreign)                                          # even if this cycle had accepted it
        with self.assertRaisesRegex(iz.IssuanceError, "MANIFEST_FOREIGN"):
            self.iss.issue(version=foreign)
        retro, m, _ = sn.freeze_day(self.store, decision_day=DAY, panel=PANEL, regime_rows={}, tapes={},
                                    nodes={"kept": []}, questions=[], archives={},
                                    meta={"experiment": "exp1", "config_sha256": "c" * 64})
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_NOT_FROZEN_BY_THE_CYCLE"):
            self.iss.issue(version=retro)

    def test_required_categories(self):
        iss = self.issuer(root="req", required=("sec", "panel"))
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_INCOMPLETE"):
            self.receipt(iss)

    def test_unanchored_row_is_not_formal_and_stops_writes(self):
        row, _ = self.receipt()
        v = self.freeze([row["sha256"]])
        ChainLedger(self.tmp / "exp" / "issuance.jsonl").append({"kind": "version", "version": v, "experiment": "exp1"})
        with self.assertRaisesRegex(iz.IssuanceError, "VERSION_NOT_ISSUED"):
            self.iss.verify(v, expected=self.expected())
        with self.assertRaisesRegex(iz.IssuanceError, "TAIL_NOT_PENDING"):
            self.receipt()

    def test_missing_raw_object(self):
        self.raw["https://x/2"] = {"sha256": "e" * 64}
        with self.assertRaises(Exception):
            self.receipt()


class FormalRead(Base):
    """freeze_day and SnapshotView over the issuance chain."""

    def test_contemporaneous_end_to_end(self):
        row, _ = self.receipt()
        with self.assertRaises(sn.SnapshotError):                            # no issuer: refused
            sn.freeze_day(self.store, decision_day=DAY, panel=PANEL, regime_rows={}, tapes={}, nodes={"kept": []},
                          questions=[], archives={}, meta={}, availability="contemporaneous")
        v = self.freeze([row["sha256"]])
        self.assertEqual(self.store.get_json(v)["receipts"], [row["sha256"]])
        with self.assertRaises(sn.SnapshotError):
            sn.SnapshotView(self.store, v, formal=True, issuer=self.iss, expected=self.expected())   # not issued yet
        self.iss.issue(version=v)
        view = sn.SnapshotView(self.store, v, formal=True, issuer=self.iss, expected=self.expected())
        self.assertEqual(view.decision_day, DAY)
        with self.assertRaises(sn.SnapshotError):
            sn.SnapshotView(self.store, v, formal=True, issuer=self.iss, expected=self.expected(experiment="exp2"))
        with self.assertRaises(sn.SnapshotError):
            sn.SnapshotView(self.store, v, formal=True)                     # no issuer, no expected identity
        self.assertEqual(self.iss.receipt_categories(v)["sec"], self.store.put_json(dict(sorted(self.raw.items()))))

    def test_late_receipt_cannot_freeze_contemporaneous(self):
        self.clock[0] = T_CUT + timedelta(seconds=1)
        row, _ = self.receipt()
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_COMPLETED_AFTER_CUTOFF"):
            self.freeze([row["sha256"]])


if __name__ == "__main__":
    unittest.main()

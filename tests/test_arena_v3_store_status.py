"""Arena v3 store, chain ledger, status book and anchors."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest
from pathlib import Path

from product.arena_v3.status import (GENESIS, AnchorError, Anchors, ChainLedger, LedgerError, StatusBook)
from product.arena_v3.store import Store, StoreError, canonical, sha256_hex

REPO = Path(__file__).resolve().parents[1]


class Base(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


class StoreTests(Base):
    def test_round_trip_and_id(self):
        s = Store(self.tmp)
        obj = {"b": 1, "a": [1, "é"]}
        sha = s.put_json(obj)
        self.assertEqual(sha, sha256_hex(canonical(obj)))
        self.assertEqual(s.get_json(sha), obj)
        self.assertTrue(s.has(sha))

    def test_idempotent_and_readonly(self):
        s = Store(self.tmp)
        sha = s.put_bytes(b"hello")
        p = s.path(sha)
        mt = p.stat().st_mtime_ns
        self.assertEqual(s.put_bytes(b"hello"), sha)
        self.assertEqual(p.stat().st_mtime_ns, mt)
        self.assertEqual(p.stat().st_mode & 0o777, 0o444)

    def test_corrupt(self):
        s = Store(self.tmp)
        sha = s.put_bytes(b"hello")
        p = s.path(sha)
        os.chmod(p, 0o644)
        p.write_bytes(b"hellp")
        with self.assertRaisesRegex(StoreError, "STORE_CORRUPT"):
            s.get_bytes(sha)
        with self.assertRaisesRegex(StoreError, "STORE_CORRUPT"):
            s.put_bytes(b"hello")
        self.assertEqual(p.read_bytes(), b"hellp")

    def test_missing_bad_id_nan(self):
        s = Store(self.tmp)
        with self.assertRaisesRegex(StoreError, "STORE_MISSING"):
            s.get_bytes("a" * 64)
        self.assertFalse(s.has("a" * 64))
        for bad in ("abc", "A" * 64, "../" + "a" * 61):
            with self.assertRaisesRegex(StoreError, "STORE_BAD_ID"):
                s.path(bad)
        with self.assertRaises(ValueError):
            s.put_json({"x": float("nan")})
        with self.assertRaises(TypeError):
            s.put_json({"x": object()})


class LedgerTests(Base):
    def make(self, n=4):
        led = ChainLedger(self.tmp / "l.jsonl")
        for i in range(n):
            led.append({"i": i})
        return led

    def test_append_head_digest(self):
        led = ChainLedger(self.tmp / "l.jsonl")
        self.assertEqual(led.head(), (0, GENESIS))
        self.assertEqual(led.records(), [])
        r1 = led.append({"a": 1})
        r2 = led.append({"a": 2})
        self.assertEqual(r1["seq"], 1)
        self.assertEqual(r1["prev_sha256"], GENESIS)
        self.assertEqual(r2["prev_sha256"], r1["sha256"])
        self.assertEqual(led.head(), (2, r2["sha256"]))
        self.assertEqual(led.digest_at(1), r1["sha256"])
        self.assertEqual(led.digest_at(0), GENESIS)
        recs = led.records()
        self.assertEqual([r["a"] for r in recs], [1, 2])
        self.assertNotIn("sha256", recs[0])

    def test_tamper_delete_insert_torn(self):
        led = self.make()
        raw = led.path.read_bytes()
        lines = raw.split(b"\n")[:-1]

        def put(ls, tail=b"\n"):
            led.path.write_bytes(b"\n".join(ls) + tail)

        put([lines[0], lines[1].replace(b'"i":1', b'"i":9'), *lines[2:]])
        with self.assertRaisesRegex(LedgerError, "LEDGER_CHAIN_BROKEN"):
            led.verify()
        put([lines[0], *lines[2:]])
        with self.assertRaises(LedgerError):
            led.verify()
        put([lines[0], lines[1], lines[1], *lines[2:]])
        with self.assertRaises(LedgerError):
            led.records()
        put(lines, tail=b"")
        with self.assertRaisesRegex(LedgerError, "LEDGER_TORN_TAIL"):
            led.verify()
        put(lines)
        led.verify()
        led.path.write_bytes(raw + b"not json\n")
        with self.assertRaises(LedgerError):
            led.verify()

    def test_reserved_keys(self):
        led = self.make(1)
        for k in ("seq", "prev_sha256"):
            with self.assertRaises(LedgerError):
                led.append({k: 1})
        self.assertEqual(led.head()[0], 1)


class StatusTests(Base):
    K = ("exp1", "routeA", "v1")

    def test_terminal_duplicate(self):
        b = StatusBook(self.tmp / "s.jsonl")
        self.assertIsNone(b.terminal(*self.K, "2026-01-02"))
        t = b.set_terminal(*self.K, "2026-01-02", "OK", at="t1")
        self.assertEqual(t["state"], "OK")
        self.assertEqual(t["schema"], "status/v1")
        d = b.set_terminal(*self.K, "2026-01-02", "MISSED", at="t2")
        self.assertEqual(d["seq"], t["seq"])
        self.assertEqual(d["state"], "OK")
        self.assertEqual(b.terminal(*self.K, "2026-01-02")["state"], "OK")
        ev = b.ledger.records()[-1]
        self.assertEqual(ev["kind"], "event")
        self.assertEqual(ev["event"], "DUPLICATE_TERMINAL")
        self.assertEqual(ev["detail"]["requested"], "MISSED")

    def test_bad_state(self):
        b = StatusBook(self.tmp / "s.jsonl")
        with self.assertRaisesRegex(LedgerError, "STATUS_BAD_STATE"):
            b.set_terminal(*self.K, "2026-01-02", "DONE", at="t")

    def test_coverage(self):
        b = StatusBook(self.tmp / "s.jsonl")
        b.set_terminal(*self.K, "d1", "OK", at="t")
        b.set_terminal(*self.K, "d2", "LATE", at="t")
        b.set_terminal("exp1", "routeB", "v1", "d3", "OK", at="t")
        b.event(*self.K, "d3", "NOTE", at="t")
        cov = b.coverage(["d1", "d2", "d3"], *self.K)
        self.assertEqual(cov, {"expected": 3, "by_state": {"OK": 1, "LATE": 1}, "missing": ["d3"]})


class AnchorTests(Base):
    def setUp(self):
        super().setUp()
        self.anchors = Anchors(self.tmp / "anchors")
        self.led = ChainLedger(self.tmp / "a.jsonl")
        for i in range(3):
            self.led.append({"i": i})

    def test_new_write_ahead(self):
        self.assertEqual(self.anchors.check("e1", {"a": self.led}), {"ok": True, "new": True, "ahead": {}})
        doc = self.anchors.write("e1", {"a": self.led}, at="t")
        self.assertEqual(doc["ledgers"]["a"]["n"], 3)
        self.assertEqual(self.anchors.check("e1", {"a": self.led}), {"ok": True, "new": False, "ahead": {}})
        self.led.append({"i": 3})
        other = ChainLedger(self.tmp / "b.jsonl")
        other.append({"x": 1})
        res = self.anchors.check("e1", {"a": self.led, "b": other})
        self.assertEqual(res["ahead"], {"a": 1, "b": 1})

    def test_truncate_forks(self):
        self.anchors.write("e1", {"a": self.led}, at="t")
        lines = self.led.path.read_bytes().split(b"\n")[:-1]
        self.led.path.write_bytes(b"\n".join(lines[:2]) + b"\n")
        with self.assertRaisesRegex(AnchorError, "ANCHOR_FORK: a"):
            self.anchors.check("e1", {"a": self.led})
        with self.assertRaisesRegex(AnchorError, "ANCHOR_FORK"):
            self.anchors.check("e1", {})

    def test_rewrite_forks_and_write_refuses(self):
        self.anchors.write("e1", {"a": self.led}, at="t")
        before = (self.tmp / "anchors" / "e1.json").read_bytes()
        lines = self.led.path.read_bytes().split(b"\n")[:-1]
        lines[2] = lines[2].replace(b'"i":2', b'"i":7')
        self.led.path.write_bytes(b"\n".join(lines) + b"\n")
        with self.assertRaisesRegex(AnchorError, "ANCHOR_FORK"):
            self.anchors.check("e1", {"a": self.led})
        with self.assertRaisesRegex(AnchorError, "ANCHOR_FORK"):
            self.anchors.write("e1", {"a": self.led}, at="t2")
        self.assertEqual((self.tmp / "anchors" / "e1.json").read_bytes(), before)

    def test_bad_name(self):
        with self.assertRaisesRegex(AnchorError, "ANCHOR_BAD_NAME"):
            self.anchors.check("../x", {})


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- astra impl r1 B3: one terminal under a race

def _race_worker(path: str, state: str, barrier) -> None:
    from product.arena_v3.status import StatusBook as SB
    barrier.wait()
    SB(Path(path)).set_terminal("exp", "A", "r1", "2026-12-01", state, at="2026-12-02T00:00:00Z")


class TerminalRace(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[1] / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.dir = Path(tempfile.mkdtemp(dir=base))

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_two_processes_one_terminal(self):
        import multiprocessing as mp
        ctx = mp.get_context("spawn")
        path = self.dir / "status.jsonl"
        for _ in range(3):
            if path.exists():
                path.unlink()
            barrier = ctx.Barrier(2)
            ps = [ctx.Process(target=_race_worker, args=(str(path), s, barrier)) for s in ("OK", "DATA_NOT_READY")]
            for p in ps:
                p.start()
            for p in ps:
                p.join(30)
                self.assertEqual(p.exitcode, 0)
            book = StatusBook(path)
            rows = book.ledger.records()
            self.assertEqual(sum(r["kind"] == "terminal" for r in rows), 1)
            self.assertEqual([r.get("event") for r in rows if r["kind"] == "event"], ["DUPLICATE_TERMINAL"])
            cov = book.coverage(["2026-12-01"], "exp", "A", "r1")
            self.assertEqual(sum(cov["by_state"].values()), 1)

    def test_two_terminals_on_disk_stop_the_reading(self):
        path = self.dir / "status.jsonl"
        led = ChainLedger(path)
        row = {"schema": "status/v1", "kind": "terminal", "experiment_version": "e", "route": "A",
               "route_version": "r", "decision_day": "2026-12-01", "detail": {}, "at": "x"}
        led.append(dict(row, state="OK"))
        led.append(dict(row, state="MISSED"))           # written around the API: must not be resolved by order
        book = StatusBook(path)
        with self.assertRaises(LedgerError):
            book.terminal("e", "A", "r", "2026-12-01")
        with self.assertRaises(LedgerError):
            book.coverage(["2026-12-01"], "e", "A", "r")

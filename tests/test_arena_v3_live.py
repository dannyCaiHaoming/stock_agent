"""Live days (product/arena_v3/live.py; design harness-v3-mission.md §2, §11; implementation audit r1 B2, B4): the
night's raw inputs captured before the cutoff and bound by one proven receipt; after the cutoff the daily cycle reads
only those objects (a later change of the node file, an archive file or the online panel never reaches the version);
a receipt of another day, a late receipt or an incomplete one is refused; research readiness is recomputed from the
receipt's own objects, never from a stored flag. Synthetic panel, no network."""

from __future__ import annotations

import json
from datetime import timedelta

from product.arena_v3 import daily, live, snapshot as sn
from product.arena_v3.mission import issuance as iz
from product.arena_v3.sec import collect as col
from product.arena_v3.status import Anchors
from product.arena_v3.store import Store
from tests.test_arena_v3_daily import DAYS, ETFS, PANEL, Base

POOL = PANEL.tickers()


class Live(Base):
    def setUp(self):
        super().setUp()
        self.store = Store(self.tmp / "store")
        self.clock = [None]
        self.iss = self.issuer()
        self.day = DAYS[0]
        self.cut = sn.parse_ts(sn.cutoff_utc(self.day))
        self.nodes = self.tmp / "nodes.jsonl"
        self.nodes.write_text(json.dumps({"ticker": PANEL.tickers()[0], "detected_at": "2020-04-20T21:00:00Z",
                                          "kind": "x"}) + "\n")
        self.arch = self.tmp / "history"
        for k in live.ARCHIVE_KINDS:
            (self.arch / k).mkdir(parents=True)
            (self.arch / k / "2020-04-24.jsonl").write_text(json.dumps(
                {"ticker": PANEL.tickers()[0], "retrieved_at": "2020-04-24T20:00:00Z", "items": []}) + "\n")
        self.failures: dict = {}
        self.dropped: set = set()

    def issuer(self, required=live.CATEGORIES, root="exp1", experiment="exp1"):
        return iz.Issuer(self.tmp / root, self.store, Anchors(self.tmp / "anchors"), experiment, config_sha256="c" * 64,
                         program_sha256="p" * 64, required_categories=required, now=lambda: self.clock[0])

    def sec_map(self):
        tmap = {"fields": ["cik", "name", "ticker", "exchange"],
                "data": [[i + 1, t, t, "NYSE"] for i, t in enumerate(POOL) if t not in self.dropped]}
        urls = {col.TICKER_MAP: {"sha256": self.store.put_bytes(json.dumps(tmap).encode())}}
        for i, t in enumerate(POOL):
            urls[f"https://data.sec.gov/submissions/CIK{i + 1:010d}.json"] = {"sha256": self.store.put_bytes(b"{}")}
            urls[f"https://data.sec.gov/api/xbrl/companyfacts/CIK{i + 1:010d}.json"] = {
                "sha256": self.store.put_bytes(b"{}")}
        return urls

    def receipt(self, day=None, at=None, iss=None, meta=None):
        day = day or self.day
        self.clock[0] = at or self.cut - timedelta(hours=1)
        panel = PANEL.truncated(PANEL.index[self.day])
        if meta:
            panel.meta = dict(panel.meta or {}, **meta)
        cats = live.capture(self.store, panel=panel, regime_rows=self.rows,
                            node_path=self.nodes, node_name="nodes.jsonl", archive_root=self.arch,
                            sec_urls=self.sec_map(), sec_report={"failures": self.failures, "funds": {},
                                                                 "conflicts": [], "ready": True})
        row, _ = (iss or self.iss).receipt(decision_day=day, cutoff_utc=sn.cutoff_utc(day), started_at="a",
                                           finished_at="b", categories=cats)
        return row["sha256"]

    def readiness(self, inp):
        return inp.research_readiness(pool=POOL, expected_count=len(POOL), required_etfs=ETFS, structural={})

    def test_after_the_cutoff_only_the_captured_objects_are_read(self):
        rsha = self.receipt()
        # after the receipt: the node file, an archive file and the "online" panel all change
        self.nodes.write_text("")
        (self.arch / "news" / "2020-04-24.jsonl").write_text("")
        self.full = None                                             # any online read would fail
        self.clock[0] = self.cut + timedelta(minutes=10)
        inp = live.ReceiptInputs(self.store, self.iss, rsha, self.day)
        ctx = self.ctx(availability="contemporaneous", purpose="formal", store=self.store, issuer=self.iss,
                       receipt_inputs=lambda d: inp, fresh_for=None, regime_for=None, nodes_for=None,
                       archives_for=None)
        out = daily.run(ctx, [self.day])
        self.assertEqual(out.get("issued"), [self.day])
        v = self.ledgers(ctx)["versions"][0]["version"]
        m = self.store.get_json(v)
        self.assertEqual(m["receipts"], [rsha])
        self.assertEqual(m["nodes"]["receipt"]["receipt"], rsha)        # node prefix read from the receipt
        nodes, meta = inp.nodes_for()
        self.assertEqual(len(nodes), 1)                               # the captured prefix, not the emptied file
        self.assertEqual(len(inp.archives_for()["news"]), 1)
        self.assertEqual(inp.sec_urls, self.iss.check_receipt(rsha, self.day, sn.cutoff_utc(self.day))
                         ["categories"]["sec"])
        self.assertTrue(self.readiness(inp)["ready"], self.readiness(inp))

    def test_research_readiness_is_recomputed_from_the_objects(self):
        """B4: a stored `ready: true` proves nothing; failures, a missing ticker map, an empty archive or node file
        each make the night not ready for B, C and D."""
        self.failures = {t: {"submissions": "temporary: x"} for t in POOL[:2]}    # 2 of a small pool > 1%
        inp = live.ReceiptInputs(self.store, self.iss, self.receipt(), self.day)
        r = self.readiness(inp)
        self.assertFalse(r["ready"])
        self.assertTrue(any(p.startswith("SEC: UNREADY_TICKERS") for p in r["problems"]), r)
        self.failures = {}
        for p in (self.arch / "estimates").glob("*.jsonl"):
            p.unlink()
        self.nodes.write_text("")
        inp = live.ReceiptInputs(self.store, self.iss, self.receipt(at=self.cut - timedelta(minutes=30)), self.day)
        r = self.readiness(inp)
        self.assertIn("ARCHIVE_EMPTY: estimates", r["problems"])
        self.assertIn("NODES_EMPTY", r["problems"])

    def test_omissions_the_report_does_not_mention_still_count(self):
        """r2 B4: names missing from the receipt's ticker map count as identity failures even with an empty failure
        report; an archive file holding no record is an empty archive."""
        self.dropped = set(POOL[:2])
        inp = live.ReceiptInputs(self.store, self.iss, self.receipt(), self.day)
        r = self.readiness(inp)
        self.assertFalse(r["ready"])
        self.assertEqual(sorted(r["sec"]["unready"]), sorted(POOL[:2]))
        self.dropped = set()
        (self.arch / "community" / "2020-04-24.jsonl").write_text("")
        inp = live.ReceiptInputs(self.store, self.iss, self.receipt(at=self.cut - timedelta(minutes=30)), self.day)
        self.assertIn("ARCHIVE_EMPTY: community", self.readiness(inp)["problems"])

    def test_the_registered_names_metadata_survives_the_receipt(self):
        """Design §9.1 (design audit r1 A2): the panel captured in the receipt already carries the registered names
        without prices and the registry digest; reading it back gives the same metadata and a verifiable fingerprint."""
        meta = {"registered_unavailable": {"TECH": "acquired, delisted"}, "unavailable_registry_sha256": "r" * 64}
        inp = live.ReceiptInputs(self.store, self.iss, self.receipt(meta=meta), self.day)
        back = inp.fresh_for(self.day)
        self.assertEqual({k: back.meta.get(k) for k in meta}, meta)
        (entry,) = inp.maps["panel"].values()
        self.assertEqual(back.fingerprint(), entry["fingerprint"])
        again = live.ReceiptInputs(self.store, self.iss, inp.receipt_sha, self.day).fresh_for(self.day)
        self.assertEqual((again.meta, again.fingerprint()), (back.meta, back.fingerprint()))

    def test_receipt_of_another_day_late_or_incomplete(self):
        other = self.receipt(day=DAYS[1], at=sn.parse_ts(sn.cutoff_utc(DAYS[1])) - timedelta(hours=1))
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_FOREIGN"):
            live.ReceiptInputs(self.store, self.iss, other, self.day)
        late = self.receipt(at=self.cut + timedelta(seconds=1))
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_COMPLETED_AFTER_CUTOFF"):
            live.ReceiptInputs(self.store, self.iss, late, self.day)
        self.clock[0] = self.cut - timedelta(minutes=30)
        with self.assertRaisesRegex(iz.IssuanceError, "RECEIPT_INCOMPLETE"):      # the issuer refuses to bind it
            self.iss.receipt(decision_day=self.day, cutoff_utc=sn.cutoff_utc(self.day), started_at="a",
                             finished_at="b", categories={"sec": {}})
        loose = self.issuer(required=(), root="loose", experiment="loose")
        row, _ = loose.receipt(decision_day=self.day, cutoff_utc=sn.cutoff_utc(self.day), started_at="a",
                               finished_at="b", categories={"sec": {}})
        with self.assertRaisesRegex(live.LiveError, "RECEIPT_INCOMPLETE"):       # and the reader too
            live.ReceiptInputs(self.store, loose, row["sha256"], self.day)
        inp = live.ReceiptInputs(self.store, self.iss, self.receipt(at=self.cut - timedelta(minutes=20)), self.day)
        with self.assertRaisesRegex(live.LiveError, "RECEIPT_DAY"):
            inp.fresh_for(DAYS[1])


if __name__ == "__main__":
    import unittest
    unittest.main()

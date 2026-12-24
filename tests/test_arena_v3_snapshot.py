"""Harness V3 frozen data versions (design harness-v3.md 3.3): cutoff, availability rules and the counterexamples of
the V3-1 acceptance that need no model - late archive records, rewritten records, statistics-only records, the same
query an hour apart, a source missing from the version, date-only same-day data, untimed records - with no network and
no write outside the V3 store. Synthetic archives under .local/runs/harness-tests/, no private directory."""

from __future__ import annotations

import builtins
import copy
import json
import shutil
import socket
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

from product.arena_v3 import snapshot as sn
from product.arena_v3.store import Store
from tests.harness_fixtures import synthetic_panel

REPO = Path(__file__).resolve().parents[1]
DAY = "2026-12-10"
CUT = sn.cutoff_utc(DAY)                    # 2026-12-11T03:00:00Z (22:00 EST)
PANEL = synthetic_panel(n_stocks=4, seed=3, start="2026-09-01", end=DAY)


def rec(key, avail=None, date=None, seen=None, **content):
    r = {"key": key, "first_observed_at": seen, "content": {"key": key, **content}}
    if avail is not None:
        r["available_at"] = avail
    if date is not None:
        r["available_date"] = date
    return r


def target_median(view, ticker):
    xs = sorted(r["content"]["target"] for r in view.records("estimates", ticker))
    return xs[len(xs) // 2] if xs else None


class Base(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.store = Store(self.root / "store")

    def tearDown(self):
        for p in self.root.rglob("*"):
            if p.is_file():
                p.chmod(0o644)
        shutil.rmtree(self.root, ignore_errors=True)

    def freeze(self, archives, day=DAY, panel=PANEL):
        return sn.freeze_day(self.store, decision_day=day, panel=panel, regime_rows={day: {"vix": 20.0}},
                             tapes={"T0006": {"version": 0, "signals": []}}, nodes={"kept": [], "skipped": {}},
                             questions=[{"question_id": "q1", "ticker": "SAA"}], archives=archives, meta={"purpose": "test"})


class Rules(Base):
    def test_cutoff_is_22_new_york(self):
        self.assertEqual(sn.cutoff_utc("2026-12-10"), "2026-12-11T03:00:00Z")
        self.assertEqual(sn.cutoff_utc("2026-07-01"), "2026-07-02T02:00:00Z")

    def test_classify(self):
        c = lambda r: sn.classify(r, DAY, CUT)                                     # noqa: E731
        self.assertEqual(c(rec("a", avail="2026-12-10T21:00:00Z", seen="2026-12-10T22:00:00Z")), "visible")
        self.assertEqual(c(rec("a", avail="2026-12-10T21:00:00Z", seen="2026-12-11T03:00:01Z")), "late_observed")
        self.assertEqual(c(rec("a", avail="2026-12-11T04:00:00Z", seen="2026-12-11T02:00:00Z")), "future")
        self.assertEqual(c(rec("a", date="2026-12-09", seen="2026-12-10T01:00:00Z")), "visible")
        self.assertEqual(c(rec("a", date=DAY, seen="2026-12-10T23:00:00Z")), "deferred")
        self.assertEqual(c(rec("a", seen="2026-12-10T23:00:00Z")), "untimed")
        self.assertEqual(c(rec("a", avail="2026-12-10 21:00", seen="2026-12-10T23:00:00Z")), "untimed")   # naive time
        self.assertEqual(c(rec("a", avail="2026-12-10T21:00:00Z")), "unobserved")                       # never observed

    def test_microseconds_dates_and_zones(self):
        """astra impl r1 B1: no truncation to whole seconds; real calendar dates only; equal instants in any zone."""
        c = lambda r: sn.classify(r, DAY, CUT)                                     # noqa: E731
        self.assertEqual(c(rec("a", avail="2026-12-10T21:00:00Z", seen="2026-12-11T03:00:00.900000Z")), "late_observed")
        self.assertEqual(c(rec("a", avail="2026-12-11T03:00:00.100000Z", seen="2026-12-11T01:00:00Z")), "future")
        self.assertEqual(c(rec("a", avail="2026-12-11T03:00:00Z", seen="2026-12-11T03:00:00Z")), "visible")    # equal
        self.assertEqual(c(rec("a", avail="2026-12-11T02:59:59.999999Z", seen="2026-12-10T22:00:00-05:00")), "visible")
        self.assertEqual(c(rec("a", avail="2026-12-10T22:00:00.000001-05:00", seen="2026-12-11T01:00:00Z")), "future")
        self.assertEqual(c(rec("a", date="2026-02-31", seen="2026-12-10T01:00:00Z")), "untimed")
        self.assertEqual(c(rec("a", date="2026-2-03", seen="2026-12-10T01:00:00Z")), "untimed")
        kept, skipped = __import__("product.arena_v3.tape", fromlist=["x"]).on_time_nodes(
            [{"date": DAY, "ticker": "SAA", "strategy": "S2", "type": "breakout",
              "detected_at": "2026-12-11T03:00:00.500000Z"}], DAY, CUT, {"SAA"})
        self.assertEqual((kept, skipped["late"]), ([], 1))


class Counterexamples(Base):
    def base_archive(self):
        return {"estimates": [rec("SAA:2026-12-09", avail="2026-12-09T22:00:00Z", seen="2026-12-09T22:00:00Z", target=100.0),
                              rec("SAA:2026-12-10", avail="2026-12-10T22:30:00Z", seen="2026-12-10T22:30:00Z", target=110.0),
                              rec("SAA:2026-12-08", avail="2026-12-08T22:00:00Z", seen="2026-12-08T22:00:00Z", target=90.0)],
                "notes": [rec("SAA:n1", avail="2026-12-10T15:00:00Z", seen="2026-12-10T16:00:00Z", title="old news")]}

    def test_late_record_with_early_publish_time_never_enters(self):
        v1, m1, _ = self.freeze(self.base_archive())
        later = self.base_archive()
        later["notes"].append(rec("SAA:n2", avail="2026-12-10T14:00:00Z", seen="2026-12-11T09:00:00Z", title="backfill"))
        v2, m2, rep = self.freeze(later)
        self.assertEqual(m1["archives"]["notes"]["sha256"], m2["archives"]["notes"]["sha256"])
        self.assertEqual(v1, v2)                                         # the version id ignores post-cutoff arrivals
        self.assertEqual(rep["archives"]["notes"]["late_observed"], 1)   # ... the host's report counts them

    def test_rewritten_record_cannot_reach_a_frozen_version(self):
        v1, *_ = self.freeze(self.base_archive())
        rewritten = self.base_archive()
        rewritten["notes"][0]["content"]["title"] = "edited after the cutoff"
        self.freeze(rewritten)
        view = sn.SnapshotView(self.store, v1)
        self.assertEqual([r["content"]["title"] for r in view.records("notes")], ["old news"])

    def test_statistics_only_record_does_not_move_a_frozen_statistic(self):
        v1, *_ = self.freeze(self.base_archive())
        q1 = sn.SnapshotView(self.store, v1).query("target_median", target_median, ticker="SAA")
        more = self.base_archive()
        more["estimates"].append(rec("SAA:2026-12-11", avail="2026-12-11T22:00:00Z", seen="2026-12-11T22:00:00Z",
                                     target=500.0))
        self.freeze(more)
        q2 = sn.SnapshotView(self.store, v1).query("target_median", target_median, ticker="SAA")
        self.assertEqual(q1["result"], 100.0)
        self.assertEqual(q1["result_sha256"], q2["result_sha256"])

    def test_same_query_an_hour_apart_and_no_side_effects(self):
        v1, *_ = self.freeze(self.base_archive())
        writes = []
        real_open = builtins.open

        def guarded_open(file, mode="r", *a, **k):
            if any(ch in mode for ch in "wax+"):
                writes.append(str(file))
            return real_open(file, mode, *a, **k)

        def no_net(*a, **k):
            raise AssertionError("network access during a snapshot query")
        with mock.patch.object(builtins, "open", guarded_open), mock.patch.object(socket.socket, "connect", no_net):
            view = sn.SnapshotView(self.store, v1)
            a = view.query("target_median", target_median, ticker="SAA")
            with mock.patch("time.time", return_value=3600.0 + 1.7e9):
                b = sn.SnapshotView(self.store, v1).query("target_median", target_median, ticker="SAA")
            with self.assertRaises(sn.Unavailable) as ctx:
                view.records("community")                       # not frozen into this version: no fetch, no cache
            self.assertEqual(ctx.exception.code, sn.UNAVAILABLE)
            self.assertEqual(view.panel().fingerprint(), PANEL.fingerprint())
        self.assertEqual(a["evidence_sha256"], b["evidence_sha256"])
        self.assertEqual(writes, [])

    def test_date_only_same_day_is_deferred_to_the_next_version(self):
        arch = {"estimates": [rec("SAA:d", date=DAY, seen="2026-12-10T20:00:00Z", target=1.0)]}
        v1, m1, rep = self.freeze(arch)
        self.assertEqual(sn.SnapshotView(self.store, v1).records("estimates"), [])
        self.assertEqual(rep["archives"]["estimates"], {"deferred": 1})
        nxt = "2026-12-11"
        p2 = synthetic_panel(n_stocks=4, seed=3, start="2026-09-01", end=nxt)
        v2, *_ = self.freeze(arch, day=nxt, panel=p2)
        self.assertEqual(len(sn.SnapshotView(self.store, v2).records("estimates")), 1)

    def test_untimed_records_expose_no_content(self):
        arch = {"news": [rec("SAA:u", seen="2026-12-10T20:00:00Z", title="SECRET-TITLE-123")]}
        v1, *_ = self.freeze(arch)
        view = sn.SnapshotView(self.store, v1)
        self.assertEqual(view.records("news"), [])
        self.assertEqual(view.withheld("news"), [{"source": "news", "status": "missing",
                                                  "reason": "time_unverifiable", "count": 1}])
        blob = b"".join(p.read_bytes() for p in (self.root / "store").rglob("*") if p.is_file())
        self.assertNotIn(b"SECRET-TITLE-123", blob)
        self.assertNotIn(b"SAA:u", blob)                                    # not even the business key

    def test_unobserved_records_leave_no_trace_in_the_version(self):
        v_base, *_ = self.freeze({"news": []})
        v, m, rep = self.freeze({"news": [rec("AAA:\u76c8\u5229\u9884\u8b66", avail="2026-12-10T10:00:00Z")]})
        self.assertEqual(v, v_base)                       # the version is the one without the record
        self.assertEqual(m["archives"]["news"]["n"], 0)
        self.assertEqual(m["archives"]["news"]["withheld"], 0)
        self.assertEqual(rep["archives"]["news"], {"unobserved": 1})
        self.assertEqual(sn.SnapshotView(self.store, v).withheld("news"), [])

    def test_nested_news_items_are_filtered_item_by_item(self):
        line = rec("SAA:2026-12-10:t", avail="2026-12-10T23:00:00Z", seen="2026-12-10T23:00:00Z",
                   items=[{"news_id": "1", "publish_time": {"utc": "2026-12-10T20:00:00Z"}},
                          {"news_id": "2", "publish_time": {"utc": "2026-12-11T05:00:00Z"}},
                          {"news_id": "3", "publish_time": {"raw": "1797000000"}}])
        v, m, rep = self.freeze({"news": [line]})
        got = sn.SnapshotView(self.store, v).records("news")[0]["content"]["items"]
        self.assertEqual([i["news_id"] for i in got], ["1"])
        self.assertEqual(rep["archives"]["news"]["items_dropped"], {"item_future": 1, "item_malformed": 1})

    def test_malformed_content_of_a_filtered_source_is_withheld(self):
        """quick check K1: a filtered source's content that the filter cannot check item by item is never stored."""
        bad_feed = rec("SAA:feed", avail="2026-12-10T23:00:00Z", seen="2026-12-10T23:00:00Z")
        bad_feed["content"] = [{"publish_time": "2000000000", "text": "FUTURE-POST-XYZ", "mentions": ["account-1"]}]
        bad_news = rec("SAA:n", avail="2026-12-10T23:00:00Z", seen="2026-12-10T23:00:00Z", items="NOT-A-LIST-XYZ")
        odd_items = rec("SAB:n", avail="2026-12-10T23:00:00Z", seen="2026-12-10T23:00:00Z",
                        items=["STRING-ITEM-XYZ", {"news_id": "1", "publish_time": "2026-12-10T20:00:00Z"},
                               {"news_id": "2", "publish_time": {"utc": "2026-12-10T20:00:00Z"}, "domain": {"nested": "NESTED-XYZ"}}])
        v, m, rep = self.freeze({"community": [bad_feed], "news": [bad_news, odd_items]})
        view = sn.SnapshotView(self.store, v)
        self.assertEqual(view.records("community"), [])
        self.assertEqual(view.withheld("community"), [{"source": "community", "status": "missing",
                                                       "reason": "content_unverifiable", "count": 1}])
        items = view.records("news")[0]["content"]["items"]
        self.assertEqual([i["news_id"] for i in items], ["2"])
        self.assertNotIn("domain", items[0])                      # a nested value is not a plain allowed field
        self.assertEqual(rep["archives"]["news"]["items_dropped"], {"item_malformed": 2})
        blob = b"".join(p.read_bytes() for p in (self.root / "store").rglob("*") if p.is_file())
        for marker in (b"FUTURE-POST-XYZ", b"account-1", b"NOT-A-LIST-XYZ", b"STRING-ITEM-XYZ", b"NESTED-XYZ"):
            self.assertNotIn(marker, blob)

    def test_derived_fields_are_dropped_and_community_posts_filtered(self):
        """astra impl r2 N1: the source's rank (computed over items that include later ones), raw hashes and spans
        never enter a version; community posts are filtered by their own Unix publish time."""
        news = rec("SAA:l", avail="2026-12-10T23:00:00Z", seen="2026-12-10T23:00:00Z",
                   items=[{"rank": 2, "news_id": "1", "title_raw": "<em>x</em>", "title_clean": "x",
                           "publish_time": {"utc": "2026-12-10T20:00:00Z"}}])
        cut = int(sn.parse_ts(CUT).timestamp())
        feed = rec("SAA:f", avail="2026-12-10T23:00:00Z", seen="2026-12-10T23:00:00Z", raw_content_hash="h",
                   span={"latest": cut + 50}, posts=[{"id": "a", "publish_time": str(cut - 10), "text": "ok",
                                                      "mentions": ["u1"], "extra_fields": {"user": "u1"}},
                                                     {"id": "b", "publish_time": str(cut + 1), "text": "later"},
                                                     {"id": "c", "publish_time": "soon", "text": "?"}])
        v, m, rep = self.freeze({"news": [news], "community": [feed]})
        view = sn.SnapshotView(self.store, v)
        item = view.records("news")[0]["content"]["items"][0]
        self.assertNotIn("rank", item)
        self.assertNotIn("title_raw", item)
        c = view.records("community")[0]["content"]
        self.assertEqual([p["id"] for p in c["posts"]], ["a"])
        self.assertNotIn("mentions", c["posts"][0])
        self.assertFalse({"span", "raw_content_hash", "key"} & set(c))
        self.assertEqual(rep["archives"]["community"]["items_dropped"], {"post_future": 1, "post_untimed": 1})

    def test_more_than_microsecond_precision_is_refused(self):
        self.assertIsNone(sn.parse_ts("2026-12-11T03:00:00.0000001Z"))
        self.assertEqual(sn.classify(rec("a", avail="2026-12-11T03:00:00.0000001Z", seen="2026-12-10T22:00:00Z"),
                                     DAY, CUT), "untimed")


class PanelBytes(Base):
    def test_deterministic_round_trip(self):
        a, b = sn.panel_bytes(PANEL), sn.panel_bytes(PANEL)
        self.assertEqual(a, b)
        back = sn.panel_from_bytes(a)
        self.assertEqual(back.fingerprint(), PANEL.fingerprint())
        v1, *_ = self.freeze({})
        v2, *_ = self.freeze({})
        self.assertEqual(v1, v2)

    def test_panel_must_end_on_the_decision_day(self):
        with self.assertRaises(sn.SnapshotError):
            self.freeze({}, day="2026-12-09")


class AvailabilityLevel(Base):
    """astra impl r1 B2: a rebuilt version is labelled retroactive and a formal reader refuses it."""

    def test_regime_rows_after_the_decision_day_are_refused(self):
        with self.assertRaises(sn.SnapshotError):
            sn.freeze_day(self.store, decision_day=DAY, panel=PANEL, regime_rows={"2026-12-11": {"vix": 1.0}},
                          tapes={}, nodes={"kept": []}, questions=[], archives={}, meta={})

    def test_default_is_retroactive_and_formal_reader_refuses_it(self):
        v, m, _ = self.freeze({})
        self.assertEqual((m["availability"], m["nodes"]["receipt"]["mode"]), ("retroactive", "detected_at_only"))
        with self.assertRaises(sn.SnapshotError):
            sn.SnapshotView(self.store, v, formal=True)
        sn.SnapshotView(self.store, v)                                   # warm-up use stays possible

    def test_no_contemporaneous_version_and_no_formal_reading_yet(self):
        """astra impl r2 N1 minimal safe fix: neither a declared level nor a forged receipt nor an edited label is
        accepted until the host issuance chain exists."""
        kw = dict(decision_day=DAY, panel=PANEL, regime_rows={}, tapes={}, questions=[], archives={}, meta={})
        forged = {"kept": [], "receipt": {"mode": "file_prefix_at_freeze", "bytes": 10, "sha256": "x" * 64}}
        for avail, nodes in (("contemporaneous", forged), ("contemporaneous", {"kept": []}), ("retroactive", forged)):
            with self.assertRaises(sn.SnapshotError):
                sn.freeze_day(self.store, nodes=nodes, availability=avail, purpose="formal", **kw)
        v, m, _ = sn.freeze_day(self.store, nodes={"kept": []}, **kw)
        relabelled = self.store.put_json(dict(m, availability="contemporaneous", purpose="formal"))
        for version in (v, relabelled):
            with self.assertRaises(sn.SnapshotError):
                sn.SnapshotView(self.store, version, formal=True)

    def test_regime_rows_inner_date_must_match(self):
        with self.assertRaises(sn.SnapshotError):
            sn.freeze_day(self.store, decision_day=DAY, panel=PANEL, regime_rows={DAY: {"date": "2026-12-11", "vix": 1.0}},
                          tapes={}, nodes={"kept": []}, questions=[], archives={}, meta={})
        with self.assertRaises(sn.SnapshotError):
            sn.freeze_day(self.store, decision_day=DAY, panel=PANEL, regime_rows={"2026-02-31": {}},
                          tapes={}, nodes={"kept": []}, questions=[], archives={}, meta={})


class Archives(Base):
    def test_local_archive_adapters(self):
        h = self.root / "history"
        for k in ("estimates", "community", "news"):
            (h / k).mkdir(parents=True)
        (h / "estimates" / "2026-12-10.jsonl").write_text(json.dumps(
            {"snapshot_date": DAY, "ticker": "SAA", "retrieved_at": "2026-12-10T22:39:07.236890Z", "price": 1}) + "\n")
        (h / "news" / "first-seen.jsonl").write_text(json.dumps({"news_id": "7", "ticker": "SAA"}) + "\n")
        (h / "news" / "2026-12-10.jsonl").write_text(json.dumps(
            {"ticker": "SAA", "retrieved_at": "2026-12-11T01:08:37Z",
             "items": [{"news_id": "7", "title_clean": "t7", "publish_time": {"utc": "2026-12-08T10:00:00Z"}}]})
            + "\n" + json.dumps({"ticker": "SAB", "retrieved_at": "2026-12-11T04:00:00Z", "items": []}) + "\n")
        est = sn.archive_records("estimates", h)
        self.assertEqual(est[0]["first_observed_at"], est[0]["available_at"])
        news = sn.archive_records("news", h)
        self.assertEqual(len(news), 2)                                  # first-seen.jsonl is not an archive line
        v, m, rep = self.freeze({"estimates": est, "news": news})
        self.assertEqual(m["archives"]["estimates"]["n"], 1)            # 22:39Z < 03:00Z next day
        self.assertEqual(m["archives"]["news"]["n"], 1)                 # the 04:00Z line came after the cutoff
        self.assertEqual(rep["archives"]["news"], {"late_observed": 1, "visible": 1})
        got = sn.SnapshotView(self.store, v).records("news", "SAA")
        self.assertEqual(got[0]["content"]["items"][0]["title_clean"], "t7")

    def test_records_are_shared_across_versions(self):
        arch = {"estimates": [rec("SAA:1", avail="2026-12-09T22:00:00Z", seen="2026-12-09T22:00:00Z", target=1.0)]}
        v1, *_ = self.freeze(arch)
        n1 = sum(1 for p in (self.root / "store").rglob("*") if p.is_file())
        p2 = synthetic_panel(n_stocks=4, seed=3, start="2026-09-01", end="2026-12-11")
        v2, *_ = self.freeze(arch, day="2026-12-11", panel=p2)
        n2 = sum(1 for p in (self.root / "store").rglob("*") if p.is_file())
        self.assertEqual(n2 - n1, 4)          # panel, regime rows, the source's record index, manifest; content shared
        r1 = sn.SnapshotView(self.store, v1).records("estimates")[0]
        r2 = sn.SnapshotView(self.store, v2).records("estimates")[0]
        self.assertEqual(r1["record_version"], r2["record_version"])


if __name__ == "__main__":
    unittest.main()


class PanelDeltas(Base):
    """A version's panel is the previous version's plus one stored session; anything else is a fresh base."""

    def test_chain_of_deltas_rebuilds_every_version(self):
        k0 = PANEL.index["2026-12-01"]
        prev, spec, specs = None, None, []
        for k in range(k0, PANEL.T):
            p = PANEL.truncated(k)
            spec = sn.put_panel(self.store, p, spec, prev)
            specs.append((spec, p.fingerprint()))
            prev = p
        self.assertEqual(len(specs[-1][0]["deltas"]), PANEL.T - 1 - k0)
        self.assertEqual(len({s["base"] for s, _ in specs}), 1)
        for spec_k, fp in specs:
            self.assertEqual(sn.load_panel(self.store, spec_k).fingerprint(), fp)
        sizes = [len(self.store.get_bytes(x)) for x in specs[-1][0]["deltas"]]
        self.assertLess(max(sizes), 20_000)                     # one session of a small panel, not a copy

    def test_revised_history_or_a_skipped_session_starts_a_new_base(self):
        k = PANEL.index["2026-12-08"]
        a, b = PANEL.truncated(k), PANEL.truncated(k + 1)
        spec = sn.put_panel(self.store, a)
        revised = copy.deepcopy(b)
        revised.data["SAA"]["c"][k - 3] *= 1.01
        revised._derive()
        s2 = sn.put_panel(self.store, revised, spec, a)
        self.assertNotEqual(s2["base"], spec["base"])
        self.assertEqual(s2["deltas"], [])
        s3 = sn.put_panel(self.store, PANEL.truncated(k + 2), spec, a)        # two sessions later: not one append
        self.assertEqual(s3["deltas"], [])
        self.assertEqual(sn.load_panel(self.store, s2).fingerprint(), revised.fingerprint())

    def test_new_ticker_appears_with_an_empty_history(self):
        k = PANEL.index["2026-12-08"]
        a = PANEL.truncated(k)
        b = copy.deepcopy(PANEL.truncated(k + 1))
        new = {f: np.full(b.T, np.nan) for f in ("o", "h", "l", "c", "adj", "v")}
        new.update({"div": np.zeros(b.T), "split": np.ones(b.T)})
        for f in ("o", "h", "l", "c", "adj"):
            new[f][-1] = 10.0
        new["v"][-1] = 1e6
        b.data["SNEW"] = new
        b.sector["SNEW"] = "XLK"
        b._derive()
        spec = sn.put_panel(self.store, b, sn.put_panel(self.store, a), a)
        self.assertEqual(len(spec["deltas"]), 1)
        self.assertEqual(sn.load_panel(self.store, spec).fingerprint(), b.fingerprint())

    def test_continuation_rules(self):
        """astra impl r2 N6: an existing stock turned ETF, a filing visible on a recorded session, a session that is
        not the next XNYS session, a lost unparsed corporate action - none is a one-session continuation."""
        k = PANEL.index["2026-12-08"]
        a, b = PANEL.truncated(k), PANEL.truncated(k + 1)
        self.assertIsNotNone(sn.panel_delta(a, b))
        etf = copy.deepcopy(b)
        etf.etfs = set(etf.etfs) | {"SAA"}
        self.assertIsNone(sn.panel_delta(a, etf))
        late = copy.deepcopy(b)
        late.filings = dict(late.filings, SAA=sorted(list(late.filings.get("SAA", [])) + [f"{PANEL.calendar[k - 3]}T07:30"]))
        late._derive()
        self.assertIsNone(sn.panel_delta(a, late))
        ok_new = copy.deepcopy(b)                               # accepted after the new session's close: fine
        ok_new.filings = dict(ok_new.filings, SAA=sorted(list(ok_new.filings.get("SAA", [])) + [f"{PANEL.calendar[k + 1]}T16:05"]))
        ok_new._derive()
        self.assertIsNotNone(sn.panel_delta(a, ok_new))
        skip = PANEL.truncated(k + 2)
        skip_cal = copy.deepcopy(skip)
        self.assertIsNone(sn.panel_delta(a, skip_cal))
        gone = copy.deepcopy(a)
        gone.meta = dict(gone.meta, corporate_action_unparsed=["SAB"])
        gone.unparsed = {"SAB"}
        self.assertIsNone(sn.panel_delta(gone, b))

    def test_continues(self):
        k = PANEL.index["2026-12-07"]
        s1 = sn.put_panel(self.store, PANEL.truncated(k))
        s2 = sn.put_panel(self.store, PANEL.truncated(k + 1), s1, PANEL.truncated(k))
        self.assertTrue(sn.continues(s1, s2))
        rebased = sn.put_panel(self.store, PANEL.truncated(k + 1))
        self.assertFalse(sn.continues(s1, rebased))



class ChainVerification(Base):
    """quick check K6: the stored deltas themselves are re-checked, not only the spec's prefix structure."""

    def chain(self):
        k0 = PANEL.index["2026-12-03"]
        prev, spec = None, None
        for k in range(k0, k0 + 4):
            p = PANEL.truncated(k)
            spec = sn.put_panel(self.store, p, spec, prev)
            prev = p
        days = PANEL.calendar[k0 + 1:k0 + 4]
        return spec, days

    def forged(self, spec, edit):
        d = self.store.get_json(spec["deltas"][-1])
        edit(d)
        return dict(spec, deltas=list(spec["deltas"][:-1]) + [self.store.put_json(d)])

    def test_lawful_chain_passes(self):
        spec, days = self.chain()
        sn.verify_chain(self.store, spec, days)

    def test_forged_or_missing_deltas_are_refused(self):
        spec, days = self.chain()
        nxt = sn.next_session(days[-1])
        cases = {
            "wrong day": self.forged(spec, lambda d: d.__setitem__("day", nxt)),
            "existing stock becomes an ETF": self.forged(spec, lambda d: d.__setitem__("etfs_added", ["SAA"])),
            "existing name re-added": self.forged(spec, lambda d: d.__setitem__("new_tickers", {"SAA": "XLK"})),
            "unparsed action added later": self.forged(spec, lambda d: d.__setitem__(
                "meta", dict(d["meta"], corporate_action_unparsed=["SAA"]))),
            "filing visible on a recorded session": self.forged(spec, lambda d: d["filings"].__setitem__(
                "SAA", sorted(list(PANEL.filings.get("SAA", [])) + [f"{days[0]}T07:30"]))),
        }
        for name, bad in cases.items():
            with self.subTest(name):
                with self.assertRaises(sn.SnapshotError):
                    sn.verify_chain(self.store, bad, days)
        with self.assertRaises(sn.SnapshotError):                 # a delta for a day that is not the expected one
            sn.verify_chain(self.store, spec, days[:-1] + [nxt])
        missing = dict(spec, deltas=list(spec["deltas"]) + ["a" * 64], last_session=nxt)
        with self.assertRaises(Exception):
            sn.verify_chain(self.store, missing, days + [nxt])

    def test_one_longer_but_not_the_next_session(self):
        """A panel exactly one session longer whose new date skips a session is not a continuation (quick check A1)."""
        k = PANEL.index["2026-12-03"]
        a = PANEL.truncated(k)
        b = copy.deepcopy(PANEL.truncated(k + 1))
        b.calendar = a.calendar + [PANEL.calendar[k + 2]]
        b.index = {d: i for i, d in enumerate(b.calendar)}
        self.assertIsNone(sn.panel_delta(a, b))

    def test_unparsed_added_later_is_not_a_continuation(self):
        """quick check K6: an unparsed corporate action added afterwards for an existing name, or any metadata change
        other than the end markers, is refused."""
        k = PANEL.index["2026-12-03"]
        a = PANEL.truncated(k)
        meta_changed = copy.deepcopy(PANEL.truncated(k + 1))
        meta_changed.meta = dict(meta_changed.meta, corporate_action_unparsed=["SAA"])
        meta_changed.unparsed = {"SAA"}
        self.assertIsNone(sn.panel_delta(a, meta_changed))
        other = copy.deepcopy(PANEL.truncated(k + 1))
        other.meta = dict(other.meta, missing_prices={"SAB": "x"})
        self.assertIsNone(sn.panel_delta(a, other))


class MetadataBytes(unittest.TestCase):
    def test_only_the_end_markers_may_change(self):
        """confirmation check K6: compared as canonical bytes, keys and types included."""
        old = {"missing_prices": {}, "flag": False, "tape_end": "2026-12-08"}
        self.assertEqual(sn.meta_changes(old, dict(old, tape_end="2026-12-09")), {"tape_end": "2026-12-09"})
        for new in (dict(old, extra=None), {k: v for k, v in old.items() if k != "missing_prices"},
                    dict(old, flag=0), dict(old, missing_prices={"SAA": "x"})):
            self.assertIsNone(sn.meta_changes(old, new), new)
        self.assertIsNone(sn.meta_changes(dict(old, gone=None), old))

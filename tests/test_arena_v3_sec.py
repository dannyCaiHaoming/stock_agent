"""SEC collection and frozen reading over a fake EDGAR (design harness-v3-mission.md §1; first-round B1, B2;
second-round N1, A1): strict acceptance times (seven fractional digits, no zone), a filing one second after the
cutoff, a history page, XBRL rows whose accession is outside the index (filed-date fallback trap) or isolated,
Form 4 and 13F through the frozen client only, zero online clients in the session, URL conflicts."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

from product.arena_v3.sec import collect as col, frozen as fz
from product.arena_v3.store import Store
from product.mcp.live.cache import SnapshotCache
from product.mcp.live.sec_client import Response, SecClient

REPO = Path(__file__).resolve().parents[1]
CUT = "2026-12-01T03:00:00Z"
NOW = datetime(2026, 12, 1, 5, 0, tzinfo=UTC)               # a retroactive collection after the cutoff
A = "https://www.sec.gov/Archives/edgar/data/1/"


def acc(n: int, yy: int = 26) -> str:
    return f"0000000001-{yy}-{n:06d}"


def folder(a: str, cik: int = 1) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{cik}/{a.replace('-', '')}/"


def index_html(rows: list[tuple[str, str, str]]) -> bytes:
    body = "".join(f"<tr><td>{i}</td><td>{desc}</td><td><a href=\"{href}\">{href.rsplit('/', 1)[-1]}</a></td>"
                   f"<td>{typ}</td><td>100</td></tr>" for i, (desc, href, typ) in enumerate(rows, 1))
    return f"<table><tr><th>Seq</th><th>Description</th><th>Document</th><th>Type</th><th>Size</th></tr>{body}</table>".encode()


def edgar() -> dict[str, bytes]:
    recent = [
        (acc(1), "2026-11-20T21:05:00.000Z", "8-K", "a8k.htm", "2.02"),
        (acc(2), "2026-11-30T21:30:00.000Z", "10-Q", "q.htm", ""),
        (acc(3), "2026-12-01T03:00:01.000Z", "8-K", "late.htm", "8.01"),            # one second after the cutoff
        (acc(4), "2026-11-25T21:00:00.0000001Z", "8-K", "seven.htm", ""),           # seven fractional digits
        (acc(5), "2026-11-24T16:00:00", "8-K", "naive.htm", ""),                    # no zone
        (acc(6), "2026-11-22T22:00:00.000Z", "4", "xslF345X05/form4.xml", ""),
    ]
    cols = {"accessionNumber": [r[0] for r in recent], "acceptanceDateTime": [r[1] for r in recent],
            "form": [r[2] for r in recent], "primaryDocument": [r[3] for r in recent],
            "reportDate": ["2026-09-30" if r[2] == "10-Q" else "" for r in recent], "items": [r[4] for r in recent]}
    page = {"accessionNumber": [acc(7, 25)], "acceptanceDateTime": ["2025-03-01T21:00:00.000Z"], "form": ["10-K"],
            "primaryDocument": ["k.htm"], "reportDate": ["2024-12-31"], "items": [""]}
    fact = lambda a, form, val, start, end: {"accn": a, "form": form, "val": val, "start": start, "end": end,
                                             "filed": "2024-01-01", "fy": 2026, "fp": "Q3"}
    facts = {"cik": 1, "facts": {"us-gaap": {"Revenues": {"units": {"USD": [
        fact(acc(2), "10-Q", 100, "2026-07-01", "2026-09-30"),
        fact(acc(7, 25), "10-K", 400, "2024-01-01", "2024-12-31"),
        fact(acc(3), "8-K", 999, "2026-07-01", "2026-09-30"),
        fact("0000000001-24-000099", "10-Q", 777, "2023-07-01", "2023-09-30"),       # outside the index: no fallback
        fact(acc(4), "8-K", 555, "2026-07-01", "2026-09-30")]}}}}}
    fund = {"cik": 9, "filings": {"recent": {
        "accessionNumber": ["0000000009-26-000001", "0000000009-26-000002"],
        "acceptanceDateTime": ["2026-11-14T20:00:00.000Z", "2026-08-14T20:00:00.000Z"],
        "form": ["13F-HR", "13F-HR"], "primaryDocument": ["primary_doc.xml", "primary_doc.xml"],
        "reportDate": ["2026-09-30", "2026-06-30"], "items": ["", ""]}, "files": []}}
    info = lambda n: (f"<informationTable><infoTable><nameOfIssuer>AAA INC</nameOfIssuer><titleOfClass>COM</titleOfClass>"
                      f"<cusip>000000001</cusip><value>1</value><shrsOrPrnAmt><sshPrnamt>{n}</sshPrnamt></shrsOrPrnAmt>"
                      f"</infoTable></informationTable>").encode()
    form4 = (b"<ownershipDocument><reportingOwner><reportingOwnerId><rptOwnerName>Jane</rptOwnerName></reportingOwnerId>"
             b"<reportingOwnerRelationship><isOfficer>1</isOfficer></reportingOwnerRelationship></reportingOwner>"
             b"<nonDerivativeTable><nonDerivativeTransaction><transactionDate><value>2026-11-20</value></transactionDate>"
             b"<transactionCoding><transactionCode>P</transactionCode></transactionCoding><transactionAmounts>"
             b"<transactionShares><value>10</value></transactionShares><transactionPricePerShare><value>5</value>"
             b"</transactionPricePerShare><transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode>"
             b"</transactionAmounts><postTransactionAmounts><sharesOwnedFollowingTransaction><value>110</value>"
             b"</sharesOwnedFollowingTransaction></postTransactionAmounts></nonDerivativeTransaction></nonDerivativeTable>"
             b"</ownershipDocument>")
    f9 = lambda a: f"https://www.sec.gov/Archives/edgar/data/9/{a.replace('-', '')}/"
    return {
        "https://www.sec.gov/files/company_tickers_exchange.json": json.dumps(
            {"fields": ["cik", "name", "ticker", "exchange"], "data": [[1, "AAA Inc", "AAA", "NYSE"]]}).encode(),
        "https://data.sec.gov/submissions/CIK0000000001.json": json.dumps(
            {"cik": "1", "filings": {"recent": cols, "files": [
                {"name": "CIK0000000001-submissions-001.json", "filingFrom": "2020-01-01", "filingTo": "2025-12-31"}]}}).encode(),
        "https://data.sec.gov/submissions/CIK0000000001-submissions-001.json": json.dumps(page).encode(),
        "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json": json.dumps(facts).encode(),
        folder(acc(1)) + "a8k.htm": b"<html><body><p>Item 2.02 Results. Revenue rose.</p></body></html>",
        folder(acc(1)) + f"{acc(1)}-index.html": index_html([("8-K", f"/Archives/edgar/data/1/{acc(1).replace('-', '')}/a8k.htm", "8-K"),
                                                            ("Press release", f"/Archives/edgar/data/1/{acc(1).replace('-', '')}/ex991.htm", "EX-99.1")]),
        folder(acc(1)) + "ex991.htm": b"<html><body><p>Press release: record quarter.</p></body></html>",
        folder(acc(2)) + "q.htm": b"<html><body><p>Quarterly report text.</p></body></html>",
        folder(acc(2)) + f"{acc(2)}-index.html": index_html([("10-Q", "q.htm", "10-Q")]),
        folder(acc(7, 25)) + "k.htm": b"<html><body><p>Annual report.</p></body></html>",
        folder(acc(7, 25)) + f"{acc(7, 25)}-index.html": index_html([("10-K", "k.htm", "10-K")]),
        folder(acc(6)) + "form4.xml": form4,
        "https://data.sec.gov/submissions/CIK0000000009.json": json.dumps(fund).encode(),
        f9("0000000009-26-000001") + "0000000009-26-000001-index.html": index_html(
            [("INFORMATION TABLE", "/Archives/edgar/data/9/000000000926000001/info.xml", "INFORMATION TABLE")]),
        "https://www.sec.gov/Archives/edgar/data/9/000000000926000001/info.xml": info(200),
        f9("0000000009-26-000002") + "0000000009-26-000002-index.html": index_html(
            [("INFORMATION TABLE", "/Archives/edgar/data/9/000000000926000002/info.xml", "INFORMATION TABLE")]),
        "https://www.sec.gov/Archives/edgar/data/9/000000000926000002/info.xml": info(150),
    }


class Base(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))
        self.store = Store(self.tmp / "store")
        self.pages = edgar()
        self.funds = mock.patch.dict("product.mcp.ownership_tools.TRACKED_13F", {"Fund X": "0000000009"}, clear=True)
        self.funds.start()

    def tearDown(self):
        self.funds.stop()
        for p in self.tmp.rglob("*"):
            if p.is_file():
                p.chmod(0o644)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def transport(self, url, ua):
        body = self.pages.get(url)
        return Response(200, body) if body is not None else Response(404, b"")

    def run_collect(self):
        def make(rec):
            return col.RecordingSecClient(SnapshotCache(self.tmp / "cache"), user_agent="t t@example.com",
                                          request_budget=10_000, transport=self.transport, now=lambda: NOW,
                                          sleep=lambda s: None, recorder=rec)
        return col.collect(self.store, ["AAA"], cutoff_utc=CUT, make_client=make, now=lambda: NOW, workers=1)

    def frozen(self):
        out = self.run_collect()
        return fz.Frozen(self.store, out["urls"], CUT), out


class Collection(Base):
    def test_plan_reads_what_the_reader_needs(self):
        out = self.run_collect()
        urls = set(out["urls"])
        self.assertIn(folder(acc(1)) + "ex991.htm", urls)                 # EX-99 of a recent 8-K
        self.assertIn(folder(acc(7, 25)) + "k.htm", urls)                 # the latest 10-K from the history page
        self.assertIn(folder(acc(6)) + "form4.xml", urls)                  # raw Form 4 XML, not the XSL view
        self.assertNotIn(folder(acc(3)) + "late.htm", urls)                # accepted after the cutoff
        self.assertNotIn(folder(acc(4)) + "seven.htm", urls)               # unverifiable acceptance time
        self.assertIn("https://www.sec.gov/Archives/edgar/data/9/000000000926000001/info.xml", urls)
        self.assertTrue(out["ready"], out)
        self.assertEqual(out["failures"], {})

    def test_same_url_different_bytes_is_a_conflict(self):
        rec = col.Recorder(self.store, lambda: NOW)
        rec.note("u", b"a", "2026-12-01T00:00:00Z")
        rec.note("u", b"a", "2026-12-01T00:00:01Z")
        with self.assertRaises(col.Conflict):
            rec.note("u", b"b", "2026-12-01T00:00:02Z")
        self.assertEqual(rec.urls["u"]["retrieved_at"], "2026-12-01T00:00:00Z")   # never overwritten

    def test_identity_failure_counts_unless_registered(self):
        def make(rec):
            return col.RecordingSecClient(SnapshotCache(self.tmp / "cache2"), user_agent="t t@example.com",
                                          request_budget=10_000, transport=self.transport, now=lambda: NOW,
                                          sleep=lambda s: None, recorder=rec)
        tickers = ["AAA"] + [f"Z{i:03d}" for i in range(99)]
        out = col.collect(self.store, tickers, cutoff_utc=CUT, make_client=make, now=lambda: NOW, workers=1)
        self.assertFalse(out["ready"])                                     # 99 unmapped names > 1%
        out2 = col.collect(self.store, tickers, cutoff_utc=CUT, make_client=make, now=lambda: NOW, workers=1,
                           structural={f"Z{i:03d}": {"identity": {"kind": "identity", "reason": "registered"}}
                                       for i in range(99)})
        self.assertTrue(out2["ready"])
        # a registration covers only its own (source, kind): the wrong kind exempts nothing (audit r1 B5)
        out3 = col.collect(self.store, tickers, cutoff_utc=CUT, make_client=make, now=lambda: NOW, workers=1,
                           structural={f"Z{i:03d}": {"identity": {"kind": "no_filer", "reason": "x"}}
                                       for i in range(99)})
        self.assertFalse(out3["ready"])
        # the 1% limit is taken over the registered pool size
        out4 = col.collect(self.store, ["AAA"], cutoff_utc=CUT, make_client=make, now=lambda: NOW, workers=1,
                           expected_count=611)
        self.assertFalse(out4["ready"])
        self.assertIn("POOL_SIZE: 1 != 611", out4["verdict"]["problems"])

    def test_unregistered_no_filer_and_fund_failures_count(self):
        """A 404 that nobody registered is not a structural gap; a tracked fund that fails makes the collection not
        ready (implementation audit r1 B5)."""
        fails = {f"T{i:03d}": {"companyfacts": "no_filer: SEC_HTTP_404"} for i in range(7)}
        pool = [f"T{i:03d}" for i in range(611)]
        v = col.readiness(fails, {}, [], tickers=pool, expected_count=611, structural={})
        self.assertFalse(v["ready"])
        self.assertEqual(len(v["unready"]), 7)
        reg = {t: {"companyfacts": {"kind": "no_filer", "reason": "r"}} for t in fails}
        self.assertTrue(col.readiness(fails, {}, [], tickers=pool, expected_count=611, structural=reg)["ready"])
        both = dict(fails, T000={"companyfacts": "no_filer: SEC_HTTP_404", "submissions": "temporary: x"})
        self.assertEqual(col.readiness(both, {}, [], tickers=pool, expected_count=611, structural=reg)["unready"],
                         ["T000"])                                       # the exemption does not cover submissions
        self.assertFalse(col.readiness({}, {"Fund X": "temporary: y"}, [], tickers=pool, expected_count=611,
                                       structural={})["ready"])
        self.assertEqual(col.load_structural()["GAB"]["companyfacts"]["kind"], "no_filer")


    def test_share_classes_are_collected_once_per_cik(self):
        self.pages["https://www.sec.gov/files/company_tickers_exchange.json"] = json.dumps(
            {"fields": ["cik", "name", "ticker", "exchange"],
             "data": [[1, "AAA Inc", "AAA", "NYSE"], [1, "AAA Inc", "AAAB", "NYSE"]]}).encode()
        calls = []
        real = col.collect_ticker

        def spy(client, ident, cutoff, since=None):
            calls.append(ident["ticker"])
            out = real(client, ident, cutoff, since)
            return dict(out, companyfacts="temporary: injected")

        def make(rec):
            return col.RecordingSecClient(SnapshotCache(self.tmp / "cache3"), user_agent="t t@example.com",
                                          request_budget=10_000, transport=self.transport, now=lambda: NOW,
                                          sleep=lambda s: None, recorder=rec)
        with mock.patch.object(col, "collect_ticker", spy):
            out = col.collect(self.store, ["AAA", "AAAB"], cutoff_utc=CUT, make_client=make, now=lambda: NOW,
                              workers=4)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(out["failures"]), ["AAA", "AAAB"])          # charged to both share classes
        self.assertEqual(out["conflicts"], [])

    def test_map_readiness_and_the_registered_companyfacts_gap(self):
        """Confirmation-3 AD2 (minimal-check advisory): with the real registered gaps, GAB without companyfacts is
        ready only when the report records its `companyfacts: no_filer` failure; no failure record, or a temporary
        failure, is not ready."""
        pool = ["GAB"] + [f"T{i:03d}" for i in range(610)]
        tmap = {"fields": ["cik", "name", "ticker", "exchange"],
                "data": [[i + 1, t, t, "NYSE"] for i, t in enumerate(pool)]}
        urls = {col.TICKER_MAP: {"sha256": self.store.put_bytes(json.dumps(tmap).encode())}}
        for i, t in enumerate(pool):
            urls[f"https://data.sec.gov/submissions/CIK{i + 1:010d}.json"] = {"sha256": self.store.put_bytes(b"{}")}
            if t != "GAB":
                urls[f"https://data.sec.gov/api/xbrl/companyfacts/CIK{i + 1:010d}.json"] = {
                    "sha256": self.store.put_bytes(b"{}")}

        def ready(failures):
            return col.map_readiness(self.store, urls, {"failures": failures, "funds": {}, "conflicts": []},
                                     tickers=pool, expected_count=611, structural=col.load_structural())
        ok = ready({"GAB": {"companyfacts": "no_filer: SEC_HTTP_404"}})
        self.assertEqual((ok["ready"], ok["verdict"]["exempt_failures"]), (True, 1), ok)
        self.assertIn("SEC_COMPANYFACTS_MISSING: 1: ['GAB']", ready({})["problems"])
        self.assertEqual(ready({"GAB": {"companyfacts": "temporary: err"}})["verdict"]["unready"], ["GAB"])


class Reading(Base):
    def test_strict_acceptance_index(self):
        f, _ = self.frozen()
        ix = f.index("AAA")
        self.assertEqual(sorted(ix["filings"]), sorted([acc(1), acc(2), acc(6), acc(7, 25)]))
        reasons = {i["accession"]: i["reason"] for i in ix["isolated"]}
        self.assertEqual(reasons[acc(4)], "ACCEPTANCE_TIME_UNVERIFIABLE")
        self.assertEqual(reasons[acc(5)], "ACCEPTANCE_TIME_UNVERIFIABLE")
        self.assertTrue(ix["coverage"]["complete"])

    def test_xbrl_strict_join(self):
        f, _ = self.frozen()
        ident, data = f.company("AAA")
        vals = sorted(x["value"] for x in data["evidence"] if x["tag"] == "Revenues")
        self.assertEqual(vals, ["100", "400"])                              # no 999 (late), 777 (fallback), 555
        self.assertEqual(data["strict_join_dropped"], {"not_in_index": 3, "form_mismatch": 0, "after_cutoff": 0})
        out = f.concept("AAA", "Revenues", "us-gaap", 12)
        self.assertEqual([r[3] for r in out["rows"]], ["400", "100"])
        # when the host fetched the bytes is not the model's business (first real sessions, 2026-12-24)
        st = f.financial_statements("AAA", "annual", 4)
        for x in (out, st):
            self.assertEqual(x["provenance"]["source_locator"][:28], "https://data.sec.gov/api/xbr")
            self.assertNotIn("retrieved_at", json.dumps(x))

    def test_filings_text_and_documents(self):
        f, _ = self.frozen()
        lf = f.list_filings("AAA", ["8-K"])
        self.assertEqual([x["accession"] for x in lf["filings"]], [acc(1)])
        self.assertEqual({d["document"] for d in lf["filings"][0]["documents"]}, {"a8k.htm", "ex991.htm"})
        t = f.filing_text("AAA", acc(1), "ex991.htm", "full_text", None, 0, 5000)
        self.assertIn("record quarter", t["text"])
        with self.assertRaises(fz.SecUnavailable):
            f.filing_text("AAA", acc(3), None, "full_text", None, 0, 5000)  # after the cutoff
        with self.assertRaises(fz.SecUnavailable):
            f.filing_text("AAA", acc(1), "other.htm", "full_text", None, 0, 5000)

    def test_insider_and_funds(self):
        f, _ = self.frozen()
        ins = f.insider("AAA", 180)
        # the fixture's index has isolated rows (7-digit and zone-less times): they could be Form 4 filings, so the
        # window cannot be called complete (implementation audit r1 B5)
        self.assertEqual((ins["status"], ins["incomplete_reasons"], len(ins["rows"]), ins["rows"][0]["type"]),
                         ("incomplete", ["ISOLATED_INDEX_ROWS"], 1, "open_market_purchase"))
        fh = f.fund_holdings("AAA")
        self.assertEqual([p["shares"] for p in fh["funds"][0]["reports"]], ["200", "150"])

    def test_sibling_row_isolates_the_accession(self):
        """A second row of a verified accession with an unverifiable time isolates the accession; the parser never
        sees the bad sibling (implementation audit r1 B5)."""
        url = "https://data.sec.gov/submissions/CIK0000000001.json"
        body = json.loads(self.pages[url])
        rec = body["filings"]["recent"]
        for k, v in (("accessionNumber", acc(1)), ("acceptanceDateTime", "2026-11-20T21:05:00.0000001Z"),
                     ("form", "8-K"), ("primaryDocument", "a8k.htm"), ("reportDate", ""), ("items", "2.02")):
            rec[k].append(v)
        self.pages[url] = json.dumps(body).encode()
        f, _ = self.frozen()
        ix = f.index("AAA")
        self.assertNotIn(acc(1), ix["filings"])
        self.assertIn(acc(2), ix["filings"])
        self.assertIn("ACCESSION_HAS_AN_ISOLATED_ROW", {x["reason"] for x in ix["isolated"]})

    def test_13f_name_not_found_is_not_zero_and_fund_pages_count(self):
        """A name matching no row is not zero shares; a fund's earlier report that sits only in a history page is
        collected and read (implementation audit r1 B5)."""
        url = "https://data.sec.gov/submissions/CIK0000000009.json"
        body = json.loads(self.pages[url])
        rec = body["filings"]["recent"]
        moved = {k: [v[1]] for k, v in rec.items()}
        body["filings"]["recent"] = {k: [v[0]] for k, v in rec.items()}
        body["filings"]["files"] = [{"name": "CIK0000000009-submissions-001.json", "filingFrom": "2026-01-01",
                                     "filingTo": "2026-09-30"}]
        self.pages[url] = json.dumps(body).encode()
        self.pages["https://data.sec.gov/submissions/CIK0000000009-submissions-001.json"] = json.dumps(moved).encode()
        f, _ = self.frozen()
        self.assertEqual([p["shares"] for p in f.fund_holdings("AAA")["funds"][0]["reports"]], ["200", "150"])
        info = "https://www.sec.gov/Archives/edgar/data/9/000000000926000001/info.xml"
        self.pages[info] = self.pages[info].replace(b"AAA INC", b"ZETA INDUSTRIES")
        shutil.rmtree(self.tmp / "cache")                                   # a new collection reads the new table
        f2, _ = self.frozen()
        got = f2.fund_holdings("AAA")["funds"][0]["reports"][0]
        self.assertEqual((got["status"], got["shares"]), ("not_found_by_name", None))

    def test_missing_form4_is_not_zero(self):
        f, out = self.frozen()
        urls = {k: v for k, v in out["urls"].items() if not k.endswith("form4.xml")}
        ins = fz.Frozen(self.store, urls, CUT).insider("AAA", 180)
        self.assertEqual((ins["status"], ins["missing"][0]["reason"]), ("incomplete", "NOT_COLLECTED"))

    def test_no_online_client_and_no_cache(self):
        """Counted, not only forbidden (implementation audit r1 A1): a forbidden call inside a broad `except` would
        hide an AssertionError, a counter cannot hide. Online client construction, the settings cache, cache reads,
        writes and lookups, the SEC transport and the curl session: all zero across every SEC tool."""
        f, _ = self.frozen()
        from product.mcp import settings
        from product.mcp.live import sec_client
        calls: dict[str, int] = {}

        def count(name, real=None):
            def f_(*a, **k):
                calls[name] = calls.get(name, 0) + 1
                if real is not None:
                    return real(*a, **k)
                raise AssertionError(name)
            return f_
        targets = [(SecClient, "__init__"), (settings, "cache"), (sec_client, "http_get"),
                   (SnapshotCache, "read"), (SnapshotCache, "store"), (SnapshotCache, "lookup"),
                   (SnapshotCache, "repair_verified")]
        patches = [mock.patch.object(obj, name, count(f"{getattr(obj, '__name__', obj)}.{name}"))
                   for obj, name in targets]
        try:
            import curl_cffi.requests as cr
            patches.append(mock.patch.object(cr.Session, "request", count("curl_cffi.Session.request")))
        except ImportError:
            pass
        for p in patches:
            p.start()
        try:
            f2 = fz.Frozen(self.store, f.client.urls, CUT)
            for call in (lambda: f2.list_filings("AAA"), lambda: f2.financial_statements("AAA", "quarterly", 4),
                         lambda: f2.concept("AAA", "Revenues", "us-gaap", 4),
                         lambda: f2.filing_text("AAA", acc(2), None, "full_text", None, 0, 2000),
                         lambda: f2.insider("AAA", 90), lambda: f2.fund_holdings("AAA")):
                try:
                    call()
                except Exception:  # noqa: BLE001 - the counters decide, not the tool's own error handling
                    pass
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(calls, {})

    def test_shared_cache_with_other_values_is_ignored(self):
        """A shared cache holding a different companyfacts for the same URL changes nothing."""
        f, _ = self.frozen()
        before = f.concept("AAA", "Revenues", "us-gaap", 12)
        other = SnapshotCache(self.tmp / "shared")
        other.store({"provider": "sec", "url": "https://data.sec.gov/api/xbrl/companyfacts/CIK0000000001.json"},
                    b'{"cik":1,"facts":{}}', retrieved_at="2026-11-30T00:00:00Z")
        from product.mcp import settings
        with mock.patch.object(settings, "cache", lambda: other):
            after = fz.Frozen(self.store, f.client.urls, CUT).concept("AAA", "Revenues", "us-gaap", 12)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()

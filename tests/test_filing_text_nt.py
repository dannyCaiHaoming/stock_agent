"""NT 10-Q／NT 10-K（12b-25 逾期申报通知）可经 get_filing_text 读取全文；只用 fake transport 与临时目录。"""
from datetime import UTC, datetime
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from product.mcp import data_tools
from product.mcp.live.cache import SnapshotCache
from product.mcp.live.sec_client import FetchError, Response, SecClient

ACCESSION = "0000000001-26-000095"
PREFIX = "https://www.sec.gov/Archives/edgar/data/1/000000000126000095"
NOTICE = (b"<html><body><p>PART III - NARRATIVE</p><p>The Company is unable to file its Quarterly Report"
          b" because the Board commenced an independent investigation.</p></body></html>")


def _filing(form="NT 10-Q"):
    return {"accession": ACCESSION, "cik": "0000000001", "form": form, "report_date": "2026-12-04",
            "document_url": f"{PREFIX}/notice.htm", "published_at": "2026-12-04T21:45:13Z",
            "published_at_policy": "submission_acceptance_datetime"}


class NtFilingTextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cache = SnapshotCache(Path(temp.name))

    def client(self, responses):
        iterator = iter(responses)
        return SecClient(self.cache, user_agent="synthetic-test contact@example.invalid",
                         transport=lambda url, user_agent: next(iterator),
                         now=lambda: datetime(2026, 12, 7, tzinfo=UTC),
                         monotonic=lambda: 0.0, sleep=lambda seconds: None, request_budget=5)

    def test_read_document_accepts_nt_forms_and_rejects_others(self):
        client = self.client([Response(200, NOTICE), Response(200, NOTICE)])
        for form in ("NT 10-Q", "NT 10-K"):
            document = client.read_document(_filing(form), max_age_seconds=60)
            self.assertEqual(document["form"], form)
        with self.assertRaisesRegex(FetchError, "SEC_FORM_UNSUPPORTED"):
            client.read_document(_filing("S-1"), max_age_seconds=60)

    def test_get_filing_text_reads_nt_notice_as_full_text(self):
        client = self.client([Response(200, NOTICE)])
        identity = {"ticker": "TEST", "cik": "0000000001"}
        with mock.patch.object(data_tools, "_sec", return_value=client), \
                mock.patch.object(data_tools, "resolve_company", return_value=identity), \
                mock.patch.object(data_tools, "_submissions", return_value=({ACCESSION: _filing()}, None)):
            # 默认 section=management_discussion：NT 通知没有分节，应自动改读全文而不是报 SECTION_NOT_FOUND。
            out = data_tools.get_filing_text("TEST", accession=ACCESSION, as_of="2026-12-07")
            latest = data_tools.get_filing_text("TEST", form="NT 10-Q", query="independent investigation",
                                                as_of="2026-12-07")
        self.assertEqual(out["form"], "NT 10-Q")
        self.assertEqual(out["section"], "full_text")
        self.assertIn("independent investigation", out["text"])
        self.assertEqual(out["provenance"]["published_at"], "2026-12-04T21:45:13Z")
        self.assertEqual(latest["total_matches"], 1)
        with mock.patch.object(data_tools, "_sec", return_value=client), \
                mock.patch.object(data_tools, "resolve_company", return_value=identity), \
                mock.patch.object(data_tools, "_submissions", return_value=({ACCESSION: _filing()}, None)):
            with self.assertRaisesRegex(data_tools.DataToolError, "FILING_PUBLISHED_AFTER_AS_OF"):
                data_tools.get_filing_text("TEST", accession=ACCESSION, as_of="2026-12-03")


if __name__ == "__main__":
    unittest.main()

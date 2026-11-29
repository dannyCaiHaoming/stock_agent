"""Offline tests for the stock-data MCP tools (no network)."""
import json
import os
import tempfile
import unittest
from datetime import datetime
from decimal import Decimal
from unittest import mock
from zoneinfo import ZoneInfo

from product.mcp import calc_tools, data_tools, decision_log


def fact(tag, start, end, value, published, accession, unit="USD", form="10-Q"):
    return {"taxonomy": "us-gaap", "tag": tag, "unit": unit, "value": value, "form": form,
            "period_start": start, "period_end": end, "context_type": "duration" if start else "instant",
            "published_at": published, "accession": accession}


def company_data(facts):
    return ({"ticker": "AAA", "cik": "0000000001", "name": "AAA Corp"},
            {"evidence": facts, "raw_content_hash": "h", "coverage": "ALL_LISTED_HISTORY",
             "companyfacts_record": {"retrieved_at": "2026-01-01T00:00:00Z"}})


FACTS = [
    # FY2024 and FY2025 annual revenue; FY2025 later restated in the FY2026-era filing is not needed here.
    fact("Revenues", "2024-01-01", "2024-12-31", "400", "2025-02-01T00:00:00Z", "a-10k-24", form="10-K"),
    fact("Revenues", "2025-01-01", "2025-12-31", "480", "2026-02-01T00:00:00Z", "a-10k-25", form="10-K"),
    # FY2024 restated in the FY2025 10-K
    fact("Revenues", "2024-01-01", "2024-12-31", "410", "2026-02-01T00:00:00Z", "a-10k-25", form="10-K"),
    # FY2025 quarters: Q1-Q3 discrete, plus nine-month YTD
    fact("Revenues", "2025-01-01", "2025-03-31", "100", "2025-04-30T00:00:00Z", "a-q1"),
    fact("Revenues", "2025-04-01", "2025-06-30", "110", "2025-07-30T00:00:00Z", "a-q2"),
    fact("Revenues", "2025-07-01", "2025-09-30", "120", "2025-10-30T00:00:00Z", "a-q3"),
    fact("Revenues", "2025-01-01", "2025-09-30", "330", "2025-10-30T00:00:00Z", "a-q3"),
    fact("Revenues", "2024-10-01", "2024-12-31", "95", "2025-02-01T00:00:00Z", "a-10k-24", form="10-K"),
    fact("Assets", None, "2025-12-31", "900", "2026-02-01T00:00:00Z", "a-10k-25", form="10-K"),
    fact("OperatingIncomeLoss", "2025-07-01", "2025-09-30", "40", "2025-10-30T00:00:00Z", "a-q3"),
    fact("Depreciation", "2025-07-01", "2025-09-30", "7", "2025-10-30T00:00:00Z", "a-q3"),
    fact("AmortizationOfIntangibleAssets", "2025-07-01", "2025-09-30", "3", "2025-10-30T00:00:00Z", "a-q3"),
    fact("PaymentsToAcquirePropertyPlantAndEquipment", "2025-07-01", "2025-09-30", "12", "2025-10-30T00:00:00Z", "a-q3"),
    fact("MinorityInterest", None, "2025-12-31", "25", "2026-02-01T00:00:00Z", "a-10k-25", form="10-K"),
    # cash flow reported only as YTD in 10-Qs
    fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-03-31", "30", "2025-04-30T00:00:00Z", "a-q1"),
    fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-06-30", "70", "2025-07-30T00:00:00Z", "a-q2"),
    fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-09-30", "100", "2025-10-30T00:00:00Z", "a-q3"),
    fact("NetCashProvidedByUsedInOperatingActivities", "2025-01-01", "2025-12-31", "150", "2026-02-01T00:00:00Z", "a-10k-25", form="10-K"),
]


class StatementTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(data_tools, "_company", return_value=company_data(FACTS))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_annual_uses_latest_version_and_reports_restatement(self):
        result = data_tools.get_financial_statements("AAA", period="annual")
        self.assertEqual([p["end"] for p in result["periods"]], ["2024-12-31", "2025-12-31"])
        self.assertEqual(result["lines"]["revenue"], ["410", "480"])
        self.assertEqual(result["lines"]["total_assets"], [None, "900"])  # missing is null, not zero
        self.assertEqual(result["restatements"][0]["period_end"], "2024-12-31")

    def test_quarterly_derives_q4_and_ttm(self):
        result = data_tools.get_financial_statements("AAA", period="quarterly", limit=4)
        self.assertEqual([p["end"] for p in result["periods"]],
                         ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31"])
        self.assertEqual(result["lines"]["revenue"], ["100", "110", "120", "150"])
        self.assertEqual(result["derived_cells"][0]["period_end"], "2025-12-31")
        self.assertEqual(result["ttm"]["values"]["revenue"], "480")
        self.assertEqual(result["lines"]["operating_cash_flow"], ["30", "40", "30", "50"])
        self.assertEqual(result["ttm"]["values"]["operating_cash_flow"], "150")
        q3 = result["periods"].index({"start": "2025-07-01", "end": "2025-09-30"})
        self.assertEqual(result["lines"]["depreciation_amortization"][q3], "10")   # 7 + 3, derived
        self.assertEqual(result["lines"]["ebitda"][q3], "50")                      # 40 + 10
        self.assertEqual(result["lines"]["free_cash_flow"][q3], "18")              # 30 - 12
        self.assertEqual(result["lines"]["noncontrolling_interest"][-1], "25")

    def test_as_of_excludes_later_publications(self):
        result = data_tools.get_financial_statements("AAA", period="annual", as_of="2025-12-31")
        self.assertEqual([p["end"] for p in result["periods"]], ["2024-12-31"])
        self.assertEqual(result["lines"]["revenue"], ["400"])  # original, pre-restatement value


CHART = {"chart": {"result": [{
    "meta": {"currency": "USD", "fullExchangeName": "NasdaqGS", "instrumentType": "EQUITY"},
    "timestamp": [int(datetime(2025, 1, d, 9, 30, tzinfo=ZoneInfo("America/New_York")).timestamp()) for d in (2, 3, 6)],
    "indicators": {"quote": [{"open": [1, 2, 3], "high": [1, 2, 3], "low": [1, 2, 3], "close": [10, None, 12],
                              "volume": [100, 0, 300]}],
                   "adjclose": [{"adjclose": [9.5, None, 11.4]}]},
    "events": {"dividends": {"1735828200": {"amount": 0.5}}},
}]}}


class PriceTests(unittest.TestCase):
    def test_price_rows_skip_missing_close_and_respect_as_of(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": root}), \
                mock.patch.object(data_tools, "_yahoo_get", return_value=json.dumps(CHART).encode()):
            data_tools.settings.cache.cache_clear()
            result = data_tools.get_price_history("AAA", start="2024-12-01", as_of="2025-01-03")
            data_tools.settings.cache.cache_clear()
        self.assertEqual([r[0] for r in result["rows"]], ["2025-01-02"])
        self.assertEqual(result["rows"][0][4:], ["10", "9.5", "100"])
        self.assertEqual(result["provenance"]["source_id"], "yahoo-chart:AAA")

    def test_invalid_ticker_rejected(self):
        with self.assertRaises(data_tools.DataToolError):
            data_tools.get_price_history("aa$")


def _split_payload(day: str, ratio=(2, 1)) -> bytes:
    stamp = int(datetime.fromisoformat(day + "T09:30:00").replace(tzinfo=ZoneInfo("America/New_York")).timestamp())
    return json.dumps({"chart": {"result": [{"events": {"splits": {str(stamp): {
        "date": stamp, "numerator": ratio[0], "denominator": ratio[1], "splitRatio": f"{ratio[0]}:{ratio[1]}"}}}}]}}).encode()


def _open_100_chart() -> bytes:
    chart = json.loads(json.dumps(CHART))
    chart["chart"]["result"][0]["indicators"]["quote"][0]["open"] = [100, 2, 3]
    return json.dumps(chart).encode()


class SplitRestoreTests(unittest.TestCase):
    """as_of reads undo only splits already baked into the cached response (those on/before its retrieval day)."""

    def _read(self, retrieved_at: str, split_day: str, *, via_cache: bool) -> dict:
        chart, splits = _open_100_chart(), _split_payload(split_day)

        def fake_get(url, params, crumb=False):
            return splits if params.get("events") == "splits" else chart

        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_CACHE_DIR": root,
                                                                                "STOCK_AGENT_DATA_DIR": root}):
            data_tools.settings.cache.cache_clear()
            try:
                with mock.patch.object(data_tools, "_yahoo_get", side_effect=fake_get), \
                        mock.patch.object(data_tools, "_now", return_value=retrieved_at):
                    first = data_tools.get_price_history("AAA", start="2024-12-01", as_of="2025-01-03")
                if not via_cache:
                    return first
                # Second read must come from the cache record (no price download); retrieval time is the stored one.
                def only_splits(url, params, crumb=False):
                    if params.get("events") != "splits":
                        raise AssertionError("price response should come from the cache")
                    return splits
                with mock.patch.object(data_tools, "_yahoo_get", side_effect=only_splits), \
                        mock.patch.object(data_tools, "_now", return_value="2026-11-28T00:00:00Z"):
                    return data_tools.get_price_history("AAA", start="2024-12-01", as_of="2025-01-03")
            finally:
                data_tools.settings.cache.cache_clear()

    def test_split_after_retrieval_is_not_undone_again(self):
        for via_cache in (False, True):
            result = self._read("2025-06-01T12:00:00Z", "2025-09-02", via_cache=via_cache)
            self.assertEqual(result["rows"][0][1], "100", via_cache)

    def test_split_before_retrieval_is_undone(self):
        for via_cache in (False, True):
            result = self._read("2025-06-01T12:00:00Z", "2025-05-01", via_cache=via_cache)
            self.assertEqual(result["rows"][0][1], "200", via_cache)
            self.assertEqual(result["rows"][0][6], "50", via_cache)

    def test_split_on_retrieval_day_counts_as_adjusted(self):
        result = self._read("2025-06-02T12:00:00Z", "2025-06-02", via_cache=True)
        self.assertEqual(result["rows"][0][1], "200")

    def test_through_day_none_keeps_old_behaviour(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_CACHE_DIR": root}), \
                mock.patch.object(data_tools, "_yahoo_get", return_value=_split_payload("2025-09-02")):
            data_tools.settings.cache.cache_clear()
            try:
                from datetime import date
                factor, later = data_tools._later_split_factor("AAA", date(2025, 1, 3))
                early, _ = data_tools._later_split_factor("AAA", date(2025, 1, 3), date(2025, 6, 1))
            finally:
                data_tools.settings.cache.cache_clear()
        self.assertEqual(str(factor), "2")
        self.assertEqual(later, [["2025-09-02", "2:1"]])
        self.assertEqual(early, 1)


# ---------------------------------------------------------------- rework 4: split parsing and unfinished cached sessions

NY = ZoneInfo("America/New_York")


def _chart(rows) -> bytes:
    """Yahoo chart body from [(day, open, high, low, close, volume), ...]."""
    stamps = [int(datetime.fromisoformat(r[0] + "T09:30:00").replace(tzinfo=NY).timestamp()) for r in rows]
    return json.dumps({"chart": {"result": [{
        "meta": {"currency": "USD", "fullExchangeName": "NasdaqGS", "instrumentType": "EQUITY"},
        "timestamp": stamps,
        "indicators": {"quote": [{"open": [r[1] for r in rows], "high": [r[2] for r in rows], "low": [r[3] for r in rows],
                                  "close": [r[4] for r in rows], "volume": [r[5] for r in rows]}],
                       "adjclose": [{"adjclose": [r[4] for r in rows]}]},
        "events": {}}]}}).encode()


def _split_events(*events) -> bytes:
    """Split-events body from {"day", "numerator"?, "denominator"?, "splitRatio"?} dicts (missing keys are left out)."""
    out = {}
    for e in events:
        stamp = int(datetime.fromisoformat(e["day"] + "T09:30:00").replace(tzinfo=NY).timestamp())
        out[str(stamp)] = {"date": stamp, **{k: v for k, v in e.items() if k != "day"}}
    return json.dumps({"chart": {"result": [{"events": {"splits": out}}]}}).encode()


NO_SPLITS = _split_events()
# Astra's example (recheck 3 #2): at 12:00 New York the 01-03 bar has low 103 / close 104; the final bar has low 100.
MIDDAY = _chart([("2025-01-02", 100, 101, 99, 100, 1000), ("2025-01-03", 105, 106, 103, 104, 500)])
FINAL = _chart([("2025-01-02", 100, 101, 99, 100, 1000), ("2025-01-03", 105, 106, 100, 101, 2000)])
NOON = "2025-01-03T17:00:00Z"          # 12:00 New York, during the 01-03 session
EVENING = "2025-01-03T22:00:00Z"       # 17:00 New York, after the close
LATER = "2026-11-28T00:00:00Z"


try:
    from curl_cffi.requests.exceptions import ConnectionError as _CurlConnectionError
    _NETWORK_ERROR = _CurlConnectionError("offline")
except Exception:  # pragma: no cover - curl_cffi is a project dependency
    _NETWORK_ERROR = OSError("offline")


class _Feed:
    """Programmable _yahoo_get: `chart` (bytes or an exception) for price requests, `splits` for split lookups;
    counts the price downloads."""

    def __init__(self, chart, splits=NO_SPLITS):
        self.chart, self.splits, self.downloads = chart, splits, 0

    def __call__(self, url, params, crumb=False):
        if params.get("events") == "splits":
            return self.splits
        self.downloads += 1
        if isinstance(self.chart, Exception):
            raise self.chart
        return self.chart


class _CacheDir:
    """Temp STOCK_AGENT_CACHE_DIR / STOCK_AGENT_DATA_DIR for one test, with settings.cache reset around it."""

    def __enter__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {"STOCK_AGENT_CACHE_DIR": self.tmp.name, "STOCK_AGENT_DATA_DIR": self.tmp.name})
        self.env.start()
        data_tools.settings.cache.cache_clear()
        return self

    def __exit__(self, *exc):
        data_tools.settings.cache.cache_clear()
        self.env.stop()
        self.tmp.cleanup()


def _read(module, feed, now, **kw):
    with mock.patch.object(module, "_yahoo_get", side_effect=feed), mock.patch.object(module, "_now", return_value=now):
        return module.get_price_history("AAA", start="2024-12-01", **kw)


def _golden_scenarios(module) -> dict:
    """Common cases (readable split ratios, responses taken after the close) as the module returns them; the test
    compares the current code with the output of the code before rework 4 (GOLDEN_COMMON)."""
    out = {}
    with _CacheDir():
        split = _split_events({"day": "2025-05-01", "numerator": 2, "denominator": 1, "splitRatio": "2:1"})
        out["as_of_fresh_split_undone"] = _read(module, _Feed(_open_100_chart(), split), "2025-06-01T22:00:00Z",
                                                as_of="2025-01-03")
        out["as_of_cached_split_undone"] = _read(module, _Feed(AssertionError("cached"), split), LATER, as_of="2025-01-03")
    with _CacheDir():
        late = _split_events({"day": "2025-09-02", "numerator": 2, "denominator": 1, "splitRatio": "2:1"})
        out["as_of_split_after_retrieval"] = _read(module, _Feed(_open_100_chart(), late), "2025-06-01T22:00:00Z",
                                                   as_of="2025-01-03")
    with _CacheDir():
        out["no_as_of_end"] = _read(module, _Feed(_open_100_chart()), "2025-06-01T22:00:00Z", end="2025-01-06")
    with _CacheDir():
        out["as_of_same_day_after_close"] = _read(module, _Feed(FINAL), EVENING, as_of="2025-01-03")
        out["same_day_after_close_cached"] = _read(module, _Feed(AssertionError("cached")), LATER, as_of="2025-01-03")
    with _CacheDir():
        out["no_as_of_same_day_after_close"] = _read(module, _Feed(FINAL), EVENING, end="2025-01-03")
    return json.loads(json.dumps(out))


# Output of the code BEFORE rework 4 (git show 89d006b:product/mcp/data_tools.py) on _golden_scenarios, generated
# with .local/runs/rework4-20261128/gen_golden.py; the current code must return exactly the same.
GOLDEN_COMMON = json.loads(r'''{"as_of_cached_split_undone": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [["2025-01-02", "0.5"]], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-02", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted. With as_of, prices are as they traded at that time: splits after the cutoff are undone.", "raw_content_hash": "a1970534909ed2249d85e26194745e557e3c9e700811e45c6a281ac0a0628e70", "retrieved_at": "2025-06-01T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "200", "2", "2", "20", "19", "50"]], "splits": [], "ticker": "AAA"}, "as_of_fresh_split_undone": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [["2025-01-02", "0.5"]], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-02", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted. With as_of, prices are as they traded at that time: splits after the cutoff are undone.", "raw_content_hash": "a1970534909ed2249d85e26194745e557e3c9e700811e45c6a281ac0a0628e70", "retrieved_at": "2025-06-01T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "200", "2", "2", "20", "19", "50"]], "splits": [], "ticker": "AAA"}, "as_of_same_day_after_close": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-03", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted. With as_of, prices are as they traded at that time: splits after the cutoff are undone.", "raw_content_hash": "e36d548c1922d1e68bffd7e60ecd699cc9b5c928bf8029edf98f36926e6de0ee", "retrieved_at": "2025-01-03T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "100", "101", "99", "100", "100", "1000"], ["2025-01-03", "105", "106", "100", "101", "101", "2000"]], "splits": [], "ticker": "AAA"}, "as_of_split_after_retrieval": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [["2025-01-02", "0.5"]], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-02", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted. With as_of, prices are as they traded at that time: splits after the cutoff are undone.", "raw_content_hash": "a1970534909ed2249d85e26194745e557e3c9e700811e45c6a281ac0a0628e70", "retrieved_at": "2025-06-01T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "100", "1", "1", "10", "9.5", "100"]], "splits": [], "ticker": "AAA"}, "no_as_of_end": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [["2025-01-02", "0.5"]], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-06", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted.", "raw_content_hash": "a1970534909ed2249d85e26194745e557e3c9e700811e45c6a281ac0a0628e70", "retrieved_at": "2025-06-01T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "100", "1", "1", "10", "9.5", "100"], ["2025-01-06", "3", "3", "3", "12", "11.4", "300"]], "splits": [], "ticker": "AAA"}, "no_as_of_same_day_after_close": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-03", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted.", "raw_content_hash": "e36d548c1922d1e68bffd7e60ecd699cc9b5c928bf8029edf98f36926e6de0ee", "retrieved_at": "2025-01-03T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "100", "101", "99", "100", "100", "1000"], ["2025-01-03", "105", "106", "100", "101", "101", "2000"]], "splits": [], "ticker": "AAA"}, "same_day_after_close_cached": {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "currency": "USD", "dividends": [], "exchange": "NasdaqGS", "instrument_type": "EQUITY", "interval": "1d", "last_row_incomplete_session": false, "provenance": {"as_of": "2025-01-03", "notes": "Unofficial free Yahoo endpoint. close is split-adjusted, adj_close also dividend-adjusted. With as_of, prices are as they traded at that time: splits after the cutoff are undone.", "raw_content_hash": "e36d548c1922d1e68bffd7e60ecd699cc9b5c928bf8029edf98f36926e6de0ee", "retrieved_at": "2025-01-03T22:00:00Z", "source_id": "yahoo-chart:AAA", "source_locator": "https://query1.finance.yahoo.com/v8/finance/chart/AAA"}, "rows": [["2025-01-02", "100", "101", "99", "100", "100", "1000"], ["2025-01-03", "105", "106", "100", "101", "101", "2000"]], "splits": [], "ticker": "AAA"}}''')


class ReworkFourPriceTests(unittest.TestCase):
    """astra recheck 3 #1 (split ratio parsing) and #2 (a cached midday response read later)."""

    def test_common_case_output_is_identical_to_the_code_before_rework_4(self):
        self.assertEqual(_golden_scenarios(data_tools), GOLDEN_COMMON)

    def test_midday_cache_is_downloaded_again_once_the_session_closed(self):
        with _CacheDir():
            first = _read(data_tools, _Feed(MIDDAY), NOON, as_of="2025-01-03")
            self.assertEqual((first["rows"][-1][3], first["last_row_incomplete_session"]), ("103", True))
            feed = _Feed(FINAL)
            later = _read(data_tools, feed, LATER, as_of="2025-01-03")
            self.assertEqual(feed.downloads, 1)
            self.assertEqual((later["rows"][-1][3], later["rows"][-1][4], later["rows"][-1][6]), ("100", "101", "2000"))
            self.assertFalse(later["last_row_incomplete_session"])
            self.assertEqual(later["provenance"]["retrieved_at"], LATER)
            # the final body is now the newest cache record: no further download
            again = _read(data_tools, _Feed(AssertionError("must come from the cache")), LATER, as_of="2025-01-03")
            self.assertEqual(again, later)
            # same without as_of (a past `end` also reads the cache)
            self.assertEqual(_read(data_tools, _Feed(AssertionError("cache")), LATER, end="2025-01-03")["rows"][-1][3], "100")

    def test_the_final_bar_changes_a_limit_fill(self):
        # band [99, 101]: the 01-03 open 105 is above the top; the final low 100 reaches it, the midday low 103 does not
        from product.deterministic import plan_math as pm
        plan = {"frozen_at": "2025-01-02T22:00:00Z", "entry_band": [99, 101], "price_invalidation": 95, "shares_planned": 10,
                "r0": 50, "horizon_cap_days": 30, "entry_valid_sessions": 1}

        def fill(rows):
            bars = pm.Bars([r[0] for r in rows], [r[1] for r in rows], [r[4] for r in rows], [r[5] for r in rows],
                           [r[3] for r in rows])
            return pm.settle(plan, [], [], bars, "2025-01-03")["fill"]

        with _CacheDir():
            midday = _read(data_tools, _Feed(MIDDAY), NOON, as_of="2025-01-03")
            final = _read(data_tools, _Feed(FINAL), LATER, as_of="2025-01-03")
        self.assertEqual(fill(midday["rows"])["status"], "unfilled")
        self.assertEqual((fill(final["rows"])["status"], fill(final["rows"])["price"]), ("filled", 101))

    def test_midday_cache_stays_flagged_when_it_cannot_be_downloaded_again(self):
        with _CacheDir():
            _read(data_tools, _Feed(MIDDAY), NOON, as_of="2025-01-03")
            for broken in (data_tools.DataToolError("YAHOO_HTTP_500"), b"{}", _chart([("2025-01-06", 1, 1, 1, 1, 1)]),
                           OSError("offline"), _NETWORK_ERROR):
                with self.subTest(broken=str(broken)[:30]):
                    got = _read(data_tools, _Feed(broken), LATER, as_of="2025-01-03")
                    self.assertEqual((got["rows"][-1][3], got["last_row_incomplete_session"]), ("103", True))
                    self.assertEqual(got["provenance"]["retrieved_at"], NOON)
            # nothing broken was stored over the cached body: a working download still replaces it
            self.assertEqual(_read(data_tools, _Feed(FINAL), LATER, as_of="2025-01-03")["rows"][-1][3], "100")

    def test_after_close_cache_is_not_downloaded_again(self):
        with _CacheDir():
            first = _read(data_tools, _Feed(FINAL), EVENING, as_of="2025-01-03")
            self.assertFalse(first["last_row_incomplete_session"])
            self.assertEqual(_read(data_tools, _Feed(AssertionError("cache")), LATER, as_of="2025-01-03"), first)

    def test_an_unchanged_body_downloaded_again_is_not_downloaded_on_every_read(self):
        with _CacheDir():
            _read(data_tools, _Feed(MIDDAY), NOON, as_of="2025-01-03")
            feed = _Feed(MIDDAY)                     # Yahoo returns the same bytes after the close
            second = _read(data_tools, feed, LATER, as_of="2025-01-03")
            self.assertEqual((feed.downloads, second["last_row_incomplete_session"]), (1, False))
            third = _read(data_tools, _Feed(AssertionError("checked_at counts as seen")), LATER, as_of="2025-01-03")
            self.assertFalse(third["last_row_incomplete_session"])

    def test_a_download_during_the_session_is_flagged_with_or_without_as_of(self):
        for kw in ({"as_of": "2025-01-03"}, {"end": "2025-01-03"}):
            with self.subTest(**kw), _CacheDir():
                self.assertTrue(_read(data_tools, _Feed(MIDDAY), NOON, **kw)["last_row_incomplete_session"])
            with _CacheDir():
                self.assertFalse(_read(data_tools, _Feed(FINAL), "2025-01-03T21:00:00Z", **kw)["last_row_incomplete_session"])

    def test_unreadable_split_after_the_cutoff_is_reported_without_its_date(self):
        unreadable = {"day": "2025-03-03", "splitRatio": "N/A"}
        with _CacheDir():
            got = _read(data_tools, _Feed(_open_100_chart(), _split_events(unreadable)), "2025-06-01T22:00:00Z",
                        as_of="2025-01-03")
        self.assertEqual(got["rows"][0][1], "100")                        # not undone, not treated as 1:1 silently
        self.assertEqual(got["unparsed_splits_after_cutoff"], 1)
        self.assertIn("WARNING", got["provenance"]["notes"])
        self.assertNotIn("2025-03-03", json.dumps(got))                    # the date lies after the cutoff
        self.assertNotIn("N/A", json.dumps(got))
        # with a readable split too: that one is undone as usual
        with _CacheDir():
            both = _read(data_tools, _Feed(_open_100_chart(), _split_events(
                unreadable, {"day": "2025-02-03", "numerator": 2, "denominator": 1, "splitRatio": "2:1"})),
                "2025-06-01T22:00:00Z", as_of="2025-01-03")
        self.assertEqual((both["rows"][0][1], both["unparsed_splits_after_cutoff"]), ("200", 1))
        # an unreadable split after the retrieval day is not in the response at all: filtered by date first
        with _CacheDir():
            after = _read(data_tools, _Feed(_open_100_chart(), _split_events({"day": "2025-09-02", "splitRatio": "N/A"})),
                          "2025-06-01T22:00:00Z", as_of="2025-01-03")
        self.assertNotIn("unparsed_splits_after_cutoff", after)

    def test_ratio_text_is_used_when_numerator_and_denominator_are_missing(self):
        with _CacheDir():
            got = _read(data_tools, _Feed(_open_100_chart(), _split_events({"day": "2025-03-03", "splitRatio": "2:1"})),
                        "2025-06-01T22:00:00Z", as_of="2025-01-03")
        self.assertEqual((got["rows"][0][1], got["rows"][0][6]), ("200", "50"))
        self.assertNotIn("unparsed_splits_after_cutoff", got)
        ratio = data_tools._split_ratio
        self.assertEqual(ratio({"numerator": 4, "denominator": 1, "splitRatio": "4:1"}), 4)
        self.assertEqual(ratio({"numerator": 0, "denominator": 1, "splitRatio": "1:10"}), Decimal("0.1"))
        for bad in ({"splitRatio": "N/A"}, {}, {"numerator": "nan", "denominator": 1}, {"splitRatio": "2:0"},
                    {"numerator": None, "denominator": None, "splitRatio": None}, {"splitRatio": "1:2:3"}):
            self.assertIsNone(ratio(bad), bad)


# ---------------------------------------------------------------- rework 5: windows cached before their last close

PREOPEN = "2025-01-03T13:00:00Z"       # 08:00 New York on 01-03: the 01-03 row does not exist yet
PREOPEN_BODY = _chart([("2025-01-02", 100, 101, 99, 100, 1000)])
WEEKLY_MIDWEEK = _chart([("2024-12-30", 100, 106, 99, 104, 3000)])
WEEKLY_FINAL = _chart([("2024-12-30", 100, 106, 98, 101, 4000)])


def _price_key(start="2024-12-01", end="2025-01-03", interval="1d"):
    from datetime import date, time, timedelta
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    return {"provider": "yahoo-chart", "ticker": "AAA", "interval": interval,
            "period1": int(datetime.combine(first, time(0, 0), NY).timestamp()),
            "period2": int(datetime.combine(last + timedelta(days=1), time(0, 0), NY).timestamp())}


BROKEN_DOWNLOADS = (data_tools.DataToolError("YAHOO_HTTP_500"), b"{}", OSError("offline"), _NETWORK_ERROR)


class ReworkFivePriceTests(unittest.TestCase):
    """Opus review 4 #2 (a window cached before its last day's close) and #9 (bodies parsed before they are cached)."""

    def test_pre_open_cache_is_downloaded_again_once(self):
        # the review's counterexample: cached at 08:00 New York on 01-03, read later with end=01-03
        for kw in ({"end": "2025-01-03"}, {"as_of": "2025-01-03"}):
            with self.subTest(**kw), _CacheDir():
                first = _read(data_tools, _Feed(PREOPEN_BODY), PREOPEN, **kw)
                self.assertEqual([r[0] for r in first["rows"]], ["2025-01-02"])
                self.assertNotIn("last_session_missing", first)          # a fresh download is never flagged
                feed = _Feed(FINAL)
                later = _read(data_tools, feed, LATER, **kw)
                self.assertEqual(feed.downloads, 1)
                self.assertEqual([r[0] for r in later["rows"]], ["2025-01-02", "2025-01-03"])
                self.assertEqual(later["rows"][-1][3:5], ["100", "101"])
                self.assertFalse(later["last_row_incomplete_session"])
                self.assertNotIn("last_session_missing", later)
                self.assertEqual(later["provenance"]["retrieved_at"], LATER)
                # seen after the close now: at most one extra download per key
                self.assertEqual(_read(data_tools, _Feed(AssertionError("cache")), LATER, **kw), later)

    def test_pre_open_cache_that_cannot_be_downloaded_again_is_flagged_missing(self):
        with _CacheDir():
            _read(data_tools, _Feed(PREOPEN_BODY), PREOPEN, end="2025-01-03")
            for broken in BROKEN_DOWNLOADS + (_chart([("2025-01-06", 1, 1, 1, 1, 1)]),):
                with self.subTest(broken=str(broken)[:30]):
                    got = _read(data_tools, _Feed(broken), LATER, end="2025-01-03")
                    self.assertEqual([r[0] for r in got["rows"]], ["2025-01-02"])
                    self.assertIs(got["last_session_missing"], True)
                    self.assertFalse(got["last_row_incomplete_session"])
                    self.assertIn("2025-01-03 close", got["provenance"]["notes"])
                    self.assertEqual(got["provenance"]["retrieved_at"], PREOPEN)
            recovered = _read(data_tools, _Feed(FINAL), LATER, end="2025-01-03")
            self.assertEqual(recovered["rows"][-1][0], "2025-01-03")
            self.assertNotIn("last_session_missing", recovered)

    def test_midday_fallback_is_incomplete_not_missing(self):
        with _CacheDir():
            _read(data_tools, _Feed(MIDDAY), NOON, as_of="2025-01-03")
            got = _read(data_tools, _Feed(OSError("offline")), LATER, as_of="2025-01-03")
        self.assertTrue(got["last_row_incomplete_session"])
        self.assertNotIn("last_session_missing", got)

    def test_cache_seen_on_an_earlier_day_than_the_window_end(self):
        # cached on Saturday 01-04 for a window ending Monday 01-06: the 01-06 session came later
        monday = _chart([("2025-01-02", 100, 101, 99, 100, 1000), ("2025-01-03", 105, 106, 100, 101, 2000),
                         ("2025-01-06", 101, 103, 100, 102, 1500)])
        with _CacheDir():
            _read(data_tools, _Feed(FINAL), "2025-01-04T15:00:00Z", end="2025-01-06")
            feed = _Feed(monday)
            got = _read(data_tools, feed, LATER, end="2025-01-06")
        self.assertEqual((feed.downloads, got["rows"][-1][0]), (1, "2025-01-06"))

    def test_weekly_and_monthly_bars_are_downloaded_again_too(self):
        for interval in ("1wk", "1mo"):
            with self.subTest(interval=interval), _CacheDir():
                _read(data_tools, _Feed(WEEKLY_MIDWEEK), NOON, end="2025-01-03", interval=interval)
                failed = _read(data_tools, _Feed(OSError("offline")), LATER, end="2025-01-03", interval=interval)
                self.assertEqual((failed["rows"][-1][3], failed["last_session_missing"]), ("99", True))
                self.assertFalse(failed["last_row_incomplete_session"])
                feed = _Feed(WEEKLY_FINAL)
                got = _read(data_tools, feed, LATER, end="2025-01-03", interval=interval)
                self.assertEqual((feed.downloads, got["rows"][-1][3], got["rows"][-1][4]), (1, "98", "101"))
                self.assertNotIn("last_session_missing", got)
                self.assertEqual(_read(data_tools, _Feed(AssertionError("cache")), LATER, end="2025-01-03",
                                       interval=interval), got)

    def test_common_case_is_not_downloaded_again_and_unchanged(self):
        # seen after the window's last close (any interval, with or without as_of): served from the cache, no new key
        cases = [({"end": "2025-01-03"}, FINAL), ({"as_of": "2025-01-03"}, FINAL),
                 ({"end": "2025-01-03", "interval": "1wk"}, WEEKLY_FINAL),
                 ({"end": "2025-01-03", "interval": "1mo"}, WEEKLY_FINAL)]
        for kw, body in cases:
            with self.subTest(**kw), _CacheDir():
                first = _read(data_tools, _Feed(body), EVENING, **kw)
                self.assertNotIn("last_session_missing", first)
                self.assertEqual(_read(data_tools, _Feed(AssertionError("cache")), LATER, **kw), first)

    def test_an_invalid_body_is_not_cached(self):
        with _CacheDir():
            with self.assertRaisesRegex(data_tools.DataToolError, "YAHOO_CHART_INVALID"):
                _read(data_tools, _Feed(b"{}"), LATER, end="2025-01-03")
            self.assertIsNone(data_tools.settings.cache().lookup(_price_key()))
            feed = _Feed(FINAL)
            self.assertEqual(_read(data_tools, feed, LATER, end="2025-01-03")["rows"][-1][0], "2025-01-03")
            self.assertEqual(feed.downloads, 1)

    def test_an_unreadable_cached_body_is_downloaded_again(self):
        # a body cached by older code (stored before it was parsed)
        with _CacheDir():
            data_tools.settings.cache().store(_price_key(), b"{}", retrieved_at=EVENING)
            for broken in BROKEN_DOWNLOADS:
                with self.subTest(broken=str(broken)[:30]):
                    with self.assertRaisesRegex(data_tools.DataToolError, "YAHOO_CHART_INVALID"):
                        _read(data_tools, _Feed(broken), LATER, end="2025-01-03")
            feed = _Feed(FINAL)
            got = _read(data_tools, feed, LATER, end="2025-01-03")
            self.assertEqual((feed.downloads, got["rows"][-1][0]), (1, "2025-01-03"))
            self.assertEqual(_read(data_tools, _Feed(AssertionError("cache")), LATER, end="2025-01-03"), got)


def _gap_prices(opens, closes, incomplete=False):
    from datetime import date, timedelta
    days = [(date(2025, 2, 1) + timedelta(days=k)).isoformat() for k in range(len(opens))]
    return {"ticker": "AAA", "columns": ["date", "open", "high", "low", "close", "adj_close", "volume"],
            "rows": [[d, None if o is None else str(o), str(c), str(c), str(c), str(c), "1000"]
                     for d, o, c in zip(days, opens, closes)],
            "last_row_incomplete_session": incomplete,
            "provenance": {"source_id": "yahoo-chart:AAA", "as_of": days[-1]}}


class OvernightGapTests(unittest.TestCase):
    """Rework 5 #2: technical_stats.overnight_gap = |open - previous close| / previous close over 20 completed sessions."""

    def test_hand_calculation_uses_only_the_last_20_completed_sessions(self):
        # 23 bars, closes 100. Gaps of sessions 2..23: session 2 = 50% (outside the last 20), sessions 3..20 = 1%,
        # sessions 21, 22 = 5% (opens 105, 95), session 23 is unfinished (open 130) and left out.
        opens = [100, 150] + [101, 99] * 9 + [105, 95, 130]
        got = calc_tools._overnight_gap(_gap_prices(opens, [100] * 23, incomplete=True))
        # mean = (18 x 1 + 2 x 5) / 20 = 1.40; median = 1.00; suggested = 2 x 1.40 = 2.80
        self.assertEqual((got["sessions"], got["first_date"], got["last_date"]), (20, "2025-02-03", "2025-02-22"))
        self.assertEqual((got["mean_pct"], got["median_pct"], got["suggested_min_band_half_width_pct"]),
                         ("1.40", "1.00", "2.80"))
        self.assertNotIn("note", got)

    def test_gap_is_relative_to_the_previous_close_and_rounded_half_up(self):
        # closes 100, 200, 100, ...; each open is 1% above a previous close of 100 or 0.5% below one of 200
        closes = [100, 200] * 5 + [100]
        opens = [100] + [101 if c == 100 else 199 for c in closes[:-1]]
        got = calc_tools._overnight_gap(_gap_prices(opens, closes))
        self.assertEqual((got["sessions"], got["mean_pct"], got["median_pct"]), (10, "0.75", "0.75"))
        # nine 1% gaps and one 1.05% gap: mean 1.005 -> 1.01 (half up), suggested = 2 x 1.01 = 2.02
        got = calc_tools._overnight_gap(_gap_prices([100] + [101] * 9 + ["101.05"], [100] * 11))
        self.assertEqual((got["mean_pct"], got["median_pct"], got["suggested_min_band_half_width_pct"]),
                         ("1.01", "1.00", "2.02"))

    def test_fewer_than_10_sessions_is_null_with_a_note(self):
        got = calc_tools._overnight_gap(_gap_prices([100] * 10, [100] * 10))       # 9 gaps
        self.assertEqual(got["sessions"], 9)
        self.assertEqual((got["mean_pct"], got["median_pct"], got["suggested_min_band_half_width_pct"]), (None,) * 3)
        self.assertIn("need 10", got["note"])
        ten = calc_tools._overnight_gap(_gap_prices([100] * 11, [100] * 11))
        self.assertEqual((ten["sessions"], ten["mean_pct"], ten["suggested_min_band_half_width_pct"]), (10, "0.00", "0.00"))
        # a missing open removes that session; the unfinished last row does not count
        holes = calc_tools._overnight_gap(_gap_prices([100, None] + [100] * 9, [100] * 11))
        self.assertEqual((holes["sessions"], holes["mean_pct"]), (9, None))
        cut = calc_tools._overnight_gap(_gap_prices([100] * 11, [100] * 11, incomplete=True))
        self.assertEqual((cut["sessions"], cut["mean_pct"]), (9, None))

    def test_technical_stats_only_adds_the_field_and_passes_the_cutoff(self):
        calls = []
        opens = [100, 102] * 15

        def prices(ticker, start=None, as_of=None, **_):
            calls.append((ticker, as_of))
            return dict(_gap_prices(opens, [100 + (i % 3) for i in range(30)]), ticker=ticker)

        with mock.patch.object(data_tools, "get_price_history", side_effect=prices):
            got = calc_tools.technical_stats("AAA", as_of="2025-03-03")
        self.assertEqual(list(got), ["ticker", "benchmark", "last_date", "statistics", "moving_averages_adjusted_close",
                                     "overnight_gap", "provenance", "notes"])
        self.assertEqual(calls, [("AAA", "2025-03-03"), ("SPY", "2025-03-03")])
        self.assertEqual(got["overnight_gap"], calc_tools._overnight_gap(prices("AAA")))
        self.assertEqual(got["overnight_gap"]["sessions"], 20)


class SearchTests(unittest.TestCase):
    def test_phrase_then_word_fallback_and_front_matter_last(self):
        text = "Cover: convertible preferred. " + "x" * 7000 + " The Preferred Stock will convert on the mandatory conversion date. "
        exact = data_tools._search(text, "mandatory conversion date", window=50, match_offset=0)
        self.assertEqual((exact["match_mode"], exact["total_matches"]), ("exact_phrase", 1))
        fuzzy = data_tools._search(text, "preferred convert date", window=50, match_offset=0)
        self.assertEqual(fuzzy["match_mode"], "all_words_within_400_chars")
        both = data_tools._search(text, "preferred", window=10, match_offset=0)
        self.assertEqual([m["in_front_matter"] for m in both["matches"]], [False, True])


class ContextToolTests(unittest.TestCase):
    def test_bls_series_only_show_months_released_by_cutoff(self):
        from decimal import Decimal
        from product.mcp import context_tools
        closes = [(f"d{i}", Decimal(v)) for i, v in enumerate([100, 101, 102, 103, 104, 110])]
        self.assertEqual(context_tools._returns(closes, 5), "10.00")
        self.assertIsNone(context_tools._returns(closes, 20))
        csv_body = b"observation_date,CPIAUCNS\n2023-01-01,100\n2023-11-01,103\n2023-12-01,104\n2024-01-01,104.03\n"
        with mock.patch.object(context_tools, "_fetch", return_value=(csv_body, {"retrieved_at": "x"})):
            # 2024-01-10: December CPI (released mid-January) is not known yet; November is.
            result = context_tools._bls(datetime(2024, 1, 10, tzinfo=ZoneInfo("UTC")))
        rows = result["series"]["cpi_all_items"]["rows"]
        self.assertEqual(rows[-1][0], "2023-11")
        with mock.patch.object(context_tools, "_fetch", return_value=(csv_body, {"retrieved_at": "x"})):
            result = context_tools._bls(datetime(2025, 2, 20, tzinfo=ZoneInfo("UTC")))
        self.assertEqual(result["series"]["cpi_all_items"]["rows"][-1], ["2024-01", "104.03", "4.03"])

    def test_forward_and_excess_returns(self):
        def prices(symbol, start=None, interval="1d", as_of=None, max_rows=None):
            closes = [100, 110, 121] if symbol == "AAA" else [100, 100, 105]
            rows = [[f"2025-01-0{i + 2}", None, None, None, str(c), str(c), "1"] for i, c in enumerate(closes)]
            return {"columns": ["date", "open", "high", "low", "close", "adj_close", "volume"], "rows": rows,
                    "provenance": {"source_id": f"yahoo-chart:{symbol}"}}
        with mock.patch.object(calc_tools.data_tools, "get_price_history", side_effect=prices):
            result = calc_tools.forward_returns("AAA", ["2025-01-01"], [1, 2, 5])
        row = result["rows"][0]
        self.assertEqual(row["base_date"], "2025-01-02")
        self.assertEqual((row["ret_1d_pct"], row["excess_1d_pct"]), ("10.00", "10.00"))
        self.assertEqual((row["ret_2d_pct"], row["excess_2d_pct"]), ("21.00", "16.00"))
        self.assertIsNone(row["ret_5d_pct"])


class CutoffAndRetryTests(unittest.TestCase):
    def test_today_as_of_means_now_but_future_is_rejected(self):
        today = datetime.now(ZoneInfo("America/New_York")).date()
        self.assertLessEqual(data_tools._cutoff(today.isoformat()), datetime.now(ZoneInfo("UTC")))
        with self.assertRaises(data_tools.DataToolError):
            data_tools._cutoff((today.replace(year=today.year + 1)).isoformat())

    def test_asia_today_is_now_while_new_york_is_still_yesterday(self):
        # 2026-10-14T03:05Z is 23:05 on 10-13 in New York but already 10-14 in Asia.
        fixed = datetime(2026, 10, 14, 3, 5, tzinfo=ZoneInfo("UTC"))
        with mock.patch.object(data_tools, "datetime", wraps=datetime) as fake:
            fake.now.return_value = fixed
            self.assertEqual(data_tools._cutoff("2026-10-14"), fixed)
            with self.assertRaises(data_tools.DataToolError):
                data_tools._cutoff("2026-10-16")

    def test_yahoo_401_refreshes_crumb_and_retries_once(self):
        calls = []
        def once(url, params, *, crumb=False):
            calls.append(crumb)
            if len(calls) == 1:
                raise data_tools.DataToolError("YAHOO_HTTP_401")
            return b"ok"
        with mock.patch.object(data_tools, "_yahoo_get_once", side_effect=once):
            self.assertEqual(data_tools._yahoo_get("u", {}, crumb=True), b"ok")
        self.assertEqual(len(calls), 2)


class CalcTests(unittest.TestCase):
    def test_calculations_require_evidence_refs(self):
        with self.assertRaises(calc_tools.CalcToolError):
            calc_tools.percent_change("1", "2", "a", "b", "USD", [])

    def test_valuation_multiples_do_not_zero_fill_ev(self):
        result = calc_tools.valuation_multiples("100", "10", "2025-01-02", "FY2024", ["src"], ttm_eps="5")
        metrics = {m["name"]: m for m in result["metrics"]}
        self.assertEqual(metrics["trailing_pe"]["value"], "20")
        self.assertEqual(metrics["enterprise_value"]["status"], "INPUT_MISSING")


class ServerErrorTests(unittest.TestCase):
    def test_tool_errors_reach_the_model(self):
        from mcp.server.mcpserver.exceptions import ToolError
        from product.mcp import server
        with self.assertRaises(ToolError) as caught:
            server.percent_change("1", "2", "a", "b", "USD", [])
        self.assertIn("EVIDENCE_REFS_REQUIRED", str(caught.exception))


class DecisionLogTests(unittest.TestCase):
    def save(self, **overrides):
        args = dict(ticker="AAA", action="HOLD", confidence="medium", horizon="12 months", thesis="t",
                    key_evidence=["e"], risks=["r"], invalidation=["i"], data_as_of="2025-01-02",
                    report_markdown="\n".join(f"## {name}\n内容" for name in decision_log.REQUIRED_SECTIONS),
                    price_at_decision="10",
                    forecasts=[{"target": "revenue_growth", "direction": "accelerate", "probability": "0.6", "basis": "b"},
                               {"target": "operating_margin", "direction": "flat", "probability": "55", "basis": "b"},
                               {"target": "relative_return_60d", "direction": "outperform", "probability": "0.55",
                                "basis": "b"},
                               {"target": "relative_return_126d", "direction": "outperform", "probability": "0.55",
                                "basis": "b"}])
        args.update(overrides)
        return decision_log.save_decision(**args)

    def test_writes_report_and_appends_record(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": root}):
            first, second = self.save(), self.save(action="NO_TRADE", no_trade_reason="data gap",
                                                    price_at_decision=None)
            with open(os.path.join(root, "decisions.jsonl")) as handle:
                lines = handle.read().splitlines()
            self.assertEqual(len(lines), 2)
            self.assertTrue(os.path.exists(first["report_path"]))
            self.assertEqual(json.loads(lines[1])["action"], "NO_TRADE")
            self.assertNotEqual(first["decision_id"], second["decision_id"])
            self.assertEqual(json.loads(lines[0])["forecasts"][1]["probability"], "0.55")

    def test_rejects_invalid_records(self):
        for overrides in ({"action": "SELL"}, {"confidence": "0.8"}, {"risks": []},
                          {"action": "NO_TRADE", "price_at_decision": None},
                          {"price_at_decision": None}, {"price_at_decision": "541.15（收盘）"},
                          {"data_as_of": "2026-10-12（价格）；财务截至 FY2026"},
                          {"report_markdown": "## 一、核心结论\n## 二、估值"},
                          {"forecasts": None}, {"forecasts": [{"target": "revenue_growth", "direction": "up",
                                                               "probability": "0.6", "basis": "b"}]}):
            with self.subTest(overrides=overrides), self.assertRaises(decision_log.DecisionLogError):
                self.save(**overrides)

    def test_relative_return_allows_no_edge_but_not_below_half(self):
        def forecasts(p126):
            return [{"target": "revenue_growth", "direction": "flat", "probability": "0.6", "basis": "b"},
                    {"target": "operating_margin", "direction": "flat", "probability": "0.6", "basis": "b"},
                    {"target": "relative_return_60d", "direction": "underperform", "probability": "0.55", "basis": "b"},
                    {"target": "relative_return_126d", "direction": "underperform", "probability": p126, "basis": "b"}]
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": root}):
            self.save(forecasts=forecasts("50"))  # 0.5 = no edge, accepted
            with self.assertRaises(decision_log.DecisionLogError) as caught:
                self.save(forecasts=forecasts("0.45"))
        self.assertIn("FORECAST_NO_LEAN", str(caught.exception))

    def test_group_forecasts_need_every_field_and_a_spread(self):
        rows = [{"ticker": t, "probability": p, "basis": "b"} for t, p in zip("ABCD", ("0.6", "45", "0.55", "0.4"))]
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": root}):
            saved = decision_log.save_group_forecasts("storage", "2026-05-01", rows)
            with open(os.path.join(root, "group_forecasts.jsonl")) as handle:
                record = json.loads(handle.read().splitlines()[-1])
            self.assertEqual(saved["tickers"], 4)
            self.assertEqual(record["forecasts"][1]["probability"], "0.45")
            for bad in ([dict(r, probability="0.5") for r in rows], rows[:3], rows + [rows[0]],
                        [dict(r, basis="") for r in rows]):
                with self.subTest(bad=bad), self.assertRaises(decision_log.DecisionLogError):
                    decision_log.save_group_forecasts("storage", "2026-05-01", bad)

    def test_moment_review_is_written_without_hindsight(self):
        item = {"date": "2023-09-21", "kind": "web", "source": "Reuters", "claim": "Fed holds, signals higher",
                "timing": "same_day"}
        args = dict(ticker="SBUX", moment="platform_breakdown", moment_date="2023-09-21",
                    primary_cause="macro_market", summary="Market-wide selloff.", items=[item],
                    cause_public_by_close=True, confidence="medium", holder_action="HOLD", p_outperform_60d=0.45,
                    lesson="跟随大盘的跌破，看指数是否同步企稳再决定加减仓。")
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": root}):
            self.assertTrue(decision_log.save_moment_review(**args)["saved"])
            bad = [{"holder_action": "BUY"}, {"p_outperform_60d": 1.0}, {"lesson": "事后20日上涨"}, {"lesson": "之后 20 日跑赢板块"},
                   {"lesson": "这次 60 日下跌 5.9% 说明要减仓"},
                   {"items": [{**item, "date": "2023-10-02"}]}, {"items": [{**item, "timing": "after"}]}]
            for change in bad:
                with self.subTest(change=change), self.assertRaises(decision_log.DecisionLogError):
                    decision_log.save_moment_review(**{**args, **change})

    def test_headings_match_ignoring_spaces(self):
        report = "\n".join(f"## {name.replace(' ', '')}\n内容" for name in decision_log.REQUIRED_SECTIONS)
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"STOCK_AGENT_DATA_DIR": root}):
            self.assertTrue(self.save(report_markdown=report)["decision_id"])





class ImpliedAssumptionTest(unittest.TestCase):
    def test_inverts_scenario_value(self):
        from decimal import Decimal

        forward = calc_tools.scenario_value("6330000000", "0.30", "40", "1101000000", "90580000", "FY2027",
                                           ["neutral"], ["test"])
        price = forward["outputs"]["value_per_share"]
        multiple = calc_tools.implied_assumption(price, "90580000", "1101000000", "6330000000", "FY2027",
                                                 ["test"], operating_margin="0.30")
        self.assertEqual(Decimal(multiple["outputs"]["implied_valuation_multiple"]).quantize(Decimal("0.001")),
                         Decimal("40.000"))
        margin = calc_tools.implied_assumption(price, "90580000", "1101000000", "6330000000", "FY2027",
                                               ["test"], valuation_multiple="40")
        self.assertEqual(Decimal(margin["outputs"]["implied_operating_margin"]).quantize(Decimal("0.0001")),
                         Decimal("0.3000"))
        with self.assertRaises(ValueError):
            calc_tools.implied_assumption(price, "90580000", "0", "6330000000", "FY2027", ["test"])


class ReplayModeTests(unittest.TestCase):
    def test_replay_pins_as_of_and_refuses_current_only_tools(self):
        from mcp.server.mcpserver.exceptions import ToolError
        from product.mcp import server

        with mock.patch.dict(os.environ, {"STOCK_AGENT_REPLAY_AS_OF": "2025-01-02"}), \
                mock.patch.object(calc_tools, "pe_history", return_value={}) as pe:
            server.pe_history("ADBE")
            self.assertEqual(pe.call_args.kwargs["as_of"], "2025-01-02")
            server.pe_history("ADBE", as_of="2024-06-30")
            self.assertEqual(pe.call_args.kwargs["as_of"], "2024-06-30")
            with self.assertRaisesRegex(ToolError, "REPLAY_AS_OF_EXCEEDED"):
                server.pe_history("ADBE", as_of="2026-10-14")
            with self.assertRaisesRegex(ToolError, "NOT_POINT_IN_TIME"):
                server.get_analyst_snapshot("ADBE")
        with mock.patch.object(calc_tools, "pe_history", return_value={}) as pe:
            server.pe_history("ADBE")
            self.assertIsNone(pe.call_args.kwargs["as_of"])


class PeHistorySplitTests(unittest.TestCase):
    def test_eps_filed_before_split_is_put_on_split_adjusted_basis(self):
        statements = {"ticker": "XYZ", "periods": [{"start": "2022-01-01", "end": "2022-12-31"},
                                                   {"start": "2023-01-01", "end": "2023-12-31"}],
                      "lines": {"eps_diluted": ["10", "1.2"]},
                      "per_share_published_at": {"eps_diluted": ["2023-02-20", "2024-02-20"]},
                      "provenance": {}}
        prices = {"rows": [["2023-06-30", "1", "1", "1", "20", "20", "1"],
                           ["2024-03-28", "1", "1", "1", "24", "24", "1"]],
                  "splits": [["2023-08-01", "10:1"]], "provenance": {}}
        with mock.patch.object(data_tools, "get_financial_statements", return_value=statements), \
                mock.patch.object(data_tools, "get_price_history", return_value=prices):
            result = calc_tools.pe_history("XYZ", as_of="2024-04-01")
        # FY2022 EPS 10 was filed before the 10:1 split -> 1.0 on the adjusted basis; P/E 20.
        self.assertEqual(result["rows"][0][2:], ["1", "20.00"])
        self.assertEqual(result["rows"][1][2:], ["1.2", "20.00"])


class ProbabilityWeightedTests(unittest.TestCase):
    def test_weighted_value_and_expected_return(self):
        from decimal import Decimal
        result = calc_tools.probability_weighted_value(["80", "110", "150"], ["25", "50", "25"], "100")
        self.assertEqual(Decimal(result["weighted_value"]), Decimal("112.5"))
        self.assertEqual(Decimal(result["expected_return_pct"]), Decimal("12.5"))
        self.assertEqual(Decimal(result["downside_probability"]), Decimal("0.25"))
        with self.assertRaises(calc_tools.CalcToolError):
            calc_tools.probability_weighted_value(["80", "110"], ["0.5", "0.4"], "100")


class ReferenceToolsTests(unittest.TestCase):
    def test_signal_stats_only_count_outcomes_known_before_as_of(self):
        from product.mcp import reference_tools

        def ev(signal, ticker, entry, exit_date, excess):
            return {"signal": signal, "ticker": ticker, "signal_date": entry, "entry_date": entry,
                    "benchmark": "XLK", "excess": {"60": excess}, "exit_dates": {"60": exit_date}, "detail": {}}
        controls = [ev("baseline_days", f"C{i}", "2024-01-02", "2024-04-01", 0.01) for i in range(10)]
        events = {"trend_stage2_entry": [ev("trend_stage2_entry", "AAA", "2024-01-03", "2024-04-02", 0.10),
                                         ev("trend_stage2_entry", "BBB", "2024-01-04", "2024-09-01", -0.20)]}
        with mock.patch.object(reference_tools, "_events",
                               return_value=(events, reference_tools._controls_of(controls), {})):
            early = reference_tools.get_signal_stats("trend_stage2_entry", 60, as_of="2024-06-30")
            late = reference_tools.get_signal_stats("trend_stage2_entry", 60, as_of="2024-12-31")
        self.assertEqual(early["summary"]["n"], 1)
        self.assertEqual(early["status"], "需要验证")
        self.assertEqual(early["summary"]["mean_percentile_minus_50"], 50.0)  # 10% 超额高于全部 1% 的对照
        self.assertEqual(late["summary"]["n"], 2)

    def test_cases_hidden_until_outcome_known(self):
        from product.mcp import reference_tools
        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "X.md")
            with open(path, "w") as handle:
                handle.write("---\nid: X\nticker: AAA\ncase_date: 2024-01-02\noutcome_known_at: 2025-01-03\n"
                             "methods: [trend-stage]\nresult: failure\n---\n# t\nbody\n")
            with mock.patch.object(reference_tools, "CASES_DIR", __import__("pathlib").Path(root)):
                self.assertEqual(len(reference_tools.get_reference_cases(as_of="2025-01-03")["cases"]), 0)
                self.assertEqual(len(reference_tools.get_reference_cases("trend-stage", as_of="2025-01-04")["cases"]), 1)
                self.assertEqual(len(reference_tools.get_reference_cases("quality", as_of="2026-01-01")["cases"]), 0)


if __name__ == "__main__":
    unittest.main()

"""SEC collection before the cutoff (design harness-v3-mission.md §1.1; first-round A8, A10; second-round A6).

A `RecordingSecClient` (an online `SecClient` over this run's own cache directory, never the shared one) stores the
bytes of every URL it reads in the content store and keeps `{url: sha256, retrieved_at, host_read_at}`. One URL is
read once per collection; reading it again with different bytes marks the URL as conflicting (the owner's sources
become not ready) instead of overwriting. Share classes of one issuer are collected once per CIK. The plan per ticker
is fixed: identity, submissions and the history pages
reaching three years back, companyfacts, the index page, primary document and EX-99 exhibits of every listed form
accepted in the last 120 days, the latest 10-K and 10-Q, and the raw XML of the most recent Form 4 / 4/A filings of
the last 180 days; plus, once, the tracked 13F funds' submissions and their latest two 13F-HR index pages and
information tables. Failures are counted per ticker and per source in four kinds.
"""

from __future__ import annotations

import json
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from product.arena_v3 import snapshot as sn
from product.arena_v3.store import Store
from product.mcp.live import sec as secp
from product.mcp.live.sec_client import FetchError, SecClient

TEXT_FORMS = ("8-K", "8-K/A", "10-Q", "10-Q/A", "10-K", "10-K/A", "NT 10-K", "NT 10-Q", "6-K", "S-1", "DEF 14A")
TEXT_DAYS, FORM4_DAYS, FORM4_MAX, HISTORY_YEARS = 120, 180, 60, 3
KINDS = ("identity", "no_filer", "unsupported", "temporary")
TICKER_MAP = "https://www.sec.gov/files/company_tickers_exchange.json"


class Conflict(RuntimeError):
    pass


class Recorder:
    """The URL map of one collection, shared by every client of the run."""

    def __init__(self, store: Store, now: Callable[[], datetime]):
        self.store, self.now = store, now
        self.urls: dict[str, dict] = {}
        self.conflicts: set[str] = set()
        self._lock = threading.Lock()

    def note(self, url: str, raw: bytes, retrieved_at: str) -> None:
        sha = self.store.put_bytes(raw)
        with self._lock:
            old = self.urls.get(url)
            if old is not None and old["sha256"] != sha:
                self.conflicts.add(url)
                raise Conflict(f"SEC_URL_CONFLICT: {url}")
            if old is None:
                self.urls[url] = {"sha256": sha, "retrieved_at": retrieved_at,
                                  "host_read_at": self.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")}


class RecordingSecClient(SecClient):
    def __init__(self, *a: Any, recorder: Recorder, **k: Any):
        super().__init__(*a, **k)
        self.recorder = recorder

    def fetch(self, url: str, **policy: Any) -> dict:
        rec = super().fetch(url, **policy)
        self.recorder.note(url, self.cache.read(rec), rec["retrieved_at"])
        return rec


def _kind(exc: Exception) -> str:
    text = str(exc)
    if "HTTP_404" in text:
        return "no_filer"
    if "UNSUPPORTED" in text:
        return "unsupported"
    return "temporary"


def _strict_recent(raw: bytes) -> dict[str, dict]:
    """accession -> {accepted, form, document} for rows with a verifiable acceptance time (the collector decides
    which documents to read from the same strict view the frozen reader uses)."""
    body = json.loads(raw)
    rows = body.get("filings", {}).get("recent", body)
    out = {}
    for a, t, f, d in zip(rows.get("accessionNumber", []), rows.get("acceptanceDateTime", []), rows.get("form", []),
                          rows.get("primaryDocument", [])):
        ts = sn.parse_ts(t)
        if ts is not None:
            out[a] = {"accepted": ts, "form": f, "document": d}
    return out


def _doc_url(cik: str, accession: str, document: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"


def collect_ticker(client: RecordingSecClient, ident: Mapping[str, Any], cutoff: datetime,
                   since: datetime | None = None) -> dict[str, Any]:
    """Every URL the frozen reader may need for one ticker; returns per-source failures."""
    from product.mcp import ownership_tools as ot
    from product.mcp.live.attachments import _Rows
    cik = secp.normalize_cik(ident["cik"])
    fails: dict[str, str] = {}
    pol = {"max_age_seconds": 0, "refresh": True}
    try:
        rec = client.submissions(cik, **pol)
    except Exception as exc:  # noqa: BLE001
        return {"submissions": _kind(exc) + ": " + str(exc)[:80]}
    raw = client.cache.read(rec)
    body = json.loads(raw)
    rows = _strict_recent(raw)
    window = (cutoff - timedelta(days=365 * HISTORY_YEARS)).date().isoformat()
    for page in body["filings"].get("files", []):
        if page.get("filingTo", "9999") < window:
            continue
        try:
            prec = client.fetch(f"https://data.sec.gov/submissions/{page['name']}", max_age_seconds=30 * 86400,
                                stable_document=False)
            rows.update({a: r for a, r in _strict_recent(client.cache.read(prec)).items() if a not in rows})
        except Exception as exc:  # noqa: BLE001
            fails[f"page {page.get('name')}"] = _kind(exc)
    try:
        client.companyfacts(cik, **pol)
    except Exception as exc:  # noqa: BLE001
        fails["companyfacts"] = _kind(exc) + ": " + str(exc)[:80]
    visible = {a: r for a, r in rows.items() if r["accepted"] <= cutoff}
    text_from = since or cutoff - timedelta(days=TEXT_DAYS)
    wanted = [a for a, r in visible.items() if r["form"] in TEXT_FORMS and r["accepted"] >= text_from]
    for form in ("10-K", "10-Q"):
        latest = sorted((a for a, r in visible.items() if r["form"] == form), key=lambda a: visible[a]["accepted"])
        if latest and latest[-1] not in wanted:
            wanted.append(latest[-1])
    for a in wanted:
        r = visible[a]
        try:
            if r["document"]:
                client.fetch(_doc_url(cik, a, r["document"]), max_age_seconds=365 * 86400, stable_document=True)
            idx = client.fetch(_doc_url(cik, a, f"{a}-index.html"), max_age_seconds=365 * 86400, stable_document=True)
            parser = _Rows()
            parser.feed(client.cache.read(idx).decode("utf-8", errors="replace"))
            parser.close()
            for cells, links in parser.rows:
                if len(cells) == 5 and cells[0] != "Seq" and links and (cells[3] or "").upper().startswith("EX-99"):
                    name = links[0].rsplit("/", 1)[-1]
                    if re.fullmatch(r"[A-Za-z0-9_.-]+\.html?", name, re.I):
                        client.fetch(_doc_url(cik, a, name), max_age_seconds=365 * 86400, stable_document=True)
        except Exception as exc:  # noqa: BLE001
            fails[f"text {a}"] = _kind(exc)
    f4_from = (since or cutoff) - timedelta(days=FORM4_DAYS - TEXT_DAYS) if since else cutoff - timedelta(days=FORM4_DAYS)
    form4 = sorted((a for a, r in visible.items() if r["form"] in ("4", "4/A") and r["accepted"] >= f4_from),
                   key=lambda a: visible[a]["accepted"], reverse=True)[:FORM4_MAX]
    for a in form4:
        try:
            client.fetch(ot._raw_xml_url(_doc_url(cik, a, visible[a]["document"])), max_age_seconds=365 * 86400,
                         stable_document=True)
        except Exception as exc:  # noqa: BLE001
            fails[f"form4 {a}"] = _kind(exc)
    return fails


def collect_funds(client: RecordingSecClient, cutoff: datetime) -> dict[str, str]:
    """Each tracked fund's submissions with its history pages (implementation audit r1 B5: the earlier of the two
    latest reports may sit only in a page) and, for the two latest 13F-HR accepted before the cutoff, the index page
    and the information table chosen by the very rule the frozen reader uses (`ownership_tools._info_table`)."""
    from product.mcp import ownership_tools as ot
    fails = {}
    for fund, cik in ot.TRACKED_13F.items():
        try:
            rec = client.submissions(cik, max_age_seconds=0, refresh=True)
            raw = client.cache.read(rec)
            rows = _strict_recent(raw)
            window = (cutoff - timedelta(days=365 * 2)).date().isoformat()
            for page in json.loads(raw)["filings"].get("files", []):
                if page.get("filingTo", "9999") < window:
                    continue
                prec = client.fetch(f"https://data.sec.gov/submissions/{page['name']}", max_age_seconds=30 * 86400,
                                    stable_document=False)
                rows.update({a: r for a, r in _strict_recent(client.cache.read(prec)).items() if a not in rows})
            reports = sorted((a for a, r in rows.items() if r["form"] == "13F-HR" and r["accepted"] <= cutoff),
                             key=lambda a: rows[a]["accepted"], reverse=True)[:2]
            for a in reports:
                ot._info_table(client, cik, {"accession": a, "document_url": _doc_url(cik, a, rows[a]["document"])})
        except Exception as exc:  # noqa: BLE001
            fails[fund] = _kind(exc) + ": " + str(exc)[:80]
    return fails


def load_structural(path: Path | None = None) -> dict[str, dict[str, dict[str, str]]]:
    """The registered structural gaps: ticker -> source -> {"kind", "reason"} (design §1.1: only a registered gap is
    exempt, and only for that source and failure kind)."""
    p = path or Path(__file__).with_name("structural.json")
    body = json.loads(p.read_text())
    return {t.upper(): v for t, v in body.get("gaps", {}).items()}


def readiness(failures: Mapping[str, Mapping[str, str]], funds: Mapping[str, str], conflicts: Iterable[str], *,
              tickers: Iterable[str], expected_count: int | None,
              structural: Mapping[str, Mapping[str, Mapping[str, str]]]) -> dict[str, Any]:
    """The collection verdict, recomputable from the report alone (implementation audit r1 B5): a ticker is unready
    when any of its failures is not a registered (ticker, source, kind) gap; the 1% limit is taken over the unique
    pool; a fund failure, a conflict or a pool of the wrong size makes the collection not ready."""
    pool = sorted({t.upper() for t in tickers})
    unready, exempt = [], []
    for t in pool:
        f = failures.get(t) or {}
        bad = []
        for k, v in f.items():
            src, kind = k.split(" ")[0], v.split(":")[0]
            reg = (structural.get(t) or {}).get(src)
            (exempt if reg and reg.get("kind") == kind else bad).append(k)
        if bad:
            unready.append(t)
    problems = []
    limit = int(len(pool) * 0.01)
    if len(unready) > limit:
        problems.append(f"UNREADY_TICKERS: {len(unready)} > {limit}")
    if expected_count is not None and len(pool) != expected_count:
        problems.append(f"POOL_SIZE: {len(pool)} != {expected_count}")
    if funds:
        problems.append(f"FUNDS_FAILED: {sorted(funds)}")
    conflicts = sorted(conflicts)
    if conflicts:
        problems.append(f"URL_CONFLICTS: {len(conflicts)}")
    return {"ready": not problems, "problems": problems, "unready": unready, "limit": limit,
            "exempt_failures": len(exempt), "pool": len(pool)}


RULE = ("sec-readiness/v3: registered pool, registered structural gaps, ticker map identity, submissions and "
        "companyfacts per name")


def map_readiness(store: Store, urls: Mapping[str, Any], report: Mapping[str, Any], *, tickers: Iterable[str],
                  expected_count: int | None, structural: Mapping[str, Mapping[str, Mapping[str, str]]]
                  ) -> dict[str, Any]:
    """Readiness of a collected SEC map, recomputed from the map's own objects and the failure report (implementation
    audit r1 B4, r2 B4, confirmation-2 D4; shared by the live receipt and the rehearsal plan): the report must hold
    its three parts; a pool name absent from the map's ticker map is an identity failure whatever the report says;
    the verdict follows `readiness`; and every ready, mapped name must have its submissions index in the map, and
    its companyfacts unless the report records a companyfacts failure for it (confirmation-3 AD2). An empty map is
    never ready."""
    problems: list[str] = []
    if not isinstance(report.get("failures"), Mapping) or not isinstance(report.get("funds"), Mapping) \
            or not isinstance(report.get("conflicts"), list):
        problems.append("SEC_REPORT_INCOMPLETE")
    failures = {k: dict(v) for k, v in (report.get("failures") or {}).items()}
    pool_u = sorted({str(x).upper() for x in tickers})
    ids: dict[str, str] = {}
    if TICKER_MAP not in urls:
        problems.append("SEC_TICKER_MAP_MISSING")
    else:
        body = json.loads(store.get_bytes(urls[TICKER_MAP]["sha256"]))
        f = body["fields"]
        ids = {str(r[f.index("ticker")]).upper(): secp.normalize_cik(r[f.index("cik")]) for r in body["data"]}
    for t in pool_u:
        if t not in ids:
            failures.setdefault(t, {})["identity"] = "identity: not in the collected ticker map"
    verdict = readiness(failures, report.get("funds") or {}, report.get("conflicts") or [], tickers=pool_u,
                        expected_count=expected_count, structural=structural)
    problems += [f"SEC: {x}" for x in verdict["problems"]]
    gaps = [t for t in pool_u if t in ids and t not in verdict["unready"]
            and f"https://data.sec.gov/submissions/CIK{ids[t]}.json" not in urls]
    if gaps:
        problems.append(f"SEC_SUBMISSIONS_MISSING: {len(gaps)}: {gaps[:5]}")
    facts = [t for t in pool_u if t in ids and t not in verdict["unready"] and "companyfacts" not in failures.get(t, {})
             and f"https://data.sec.gov/api/xbrl/companyfacts/CIK{ids[t]}.json" not in urls]
    if facts:
        problems.append(f"SEC_COMPANYFACTS_MISSING: {len(facts)}: {facts[:5]}")
    return {"ready": not problems, "problems": problems, "verdict": verdict, "rule": RULE}


def collect(store: Store, tickers: Iterable[str], *, cutoff_utc: str, make_client: Callable[[Recorder], RecordingSecClient],
            now: Callable[[], datetime] = lambda: datetime.now(UTC), workers: int = 4,
            structural: Mapping[str, Mapping[str, Mapping[str, str]]] | None = None, since_utc: str | None = None,
            expected_count: int | None = None) -> dict[str, Any]:
    """Run the plan; returns the URL map, failures by ticker and kind, conflicts and the ready verdict."""
    cutoff = sn.parse_ts(cutoff_utc)
    rec = Recorder(store, now)
    started = rec.now()
    base = make_client(rec)
    ids = {r["ticker"].upper(): r for r in base.read_ticker_map(max_age_seconds=0, refresh=True)["mapping"]}
    tickers = sorted(set(tickers))
    failures: dict[str, dict[str, str]] = {}
    structural = {k.upper(): dict(v) for k, v in (structural or {}).items()}

    # share classes of one issuer (GOOG/GOOGL, FOX/FOXA, NWS/NWSA) read the same URLs: one collection per CIK, its
    # failures charged to every ticker of that CIK (concurrent reads of one URL produced conflicts and failures)
    by_cik: dict[str, list[str]] = {}
    for t in tickers:
        if t not in ids:
            failures[t] = {"identity": "identity: not in the SEC ticker map"}
        else:
            by_cik.setdefault(secp.normalize_cik(ids[t]["cik"]), []).append(t)

    def one(group: list[str]) -> tuple[list[str], dict]:
        return group, collect_ticker(make_client(rec), ids[group[0]], cutoff,
                                     sn.parse_ts(since_utc) if since_utc else None)
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for group, f in ex.map(one, list(by_cik.values())):
            for t in group:
                if f:
                    failures[t] = dict(f)
    funds = collect_funds(make_client(rec), cutoff)
    verdict = readiness(failures, funds, rec.conflicts, tickers=tickers, expected_count=expected_count,
                        structural=structural)
    by_source: dict[str, dict[str, int]] = {}
    for f in failures.values():
        for k, v in f.items():
            src = k.split(" ")[0]
            by_source.setdefault(src, {}).setdefault(v.split(":")[0], 0)
            by_source[src][v.split(":")[0]] += 1
    return {"urls": rec.urls, "conflicts": sorted(rec.conflicts), "failures": failures, "funds": funds,
            "by_source": by_source, "temporary": verdict["unready"], "ready": verdict["ready"], "verdict": verdict,
            "expected_count": expected_count,
            "started_at": started.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "finished_at": rec.now().astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "tickers": len(tickers), "structural": structural}

"""Candidate frame frame-v1 (frozen, Gatekeeper side). Design: harness-core.md section 4.2.

Issuers (SEC CIK) listed in the US with a positive common-stock listing title, market cap >= $1B, price >= $5,
minus the dev pool issuers and every issuer touched before (local caches, run artifacts, archives, docs, evals).
The frame is public; it does not reveal which issuers the secret holdout sample took.
"""

from __future__ import annotations

import csv
import io
import json
import re
import tarfile
from datetime import datetime
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO = Path(__file__).resolve().parents[2]
SOURCE_DIR = REPO / ".local" / "harness" / "frame-source"
GICS_TO_ETF = {"Information Technology": "XLK", "Communication Services": "XLC", "Consumer Discretionary": "XLY",
               "Consumer Staples": "XLP", "Health Care": "XLV", "Financials": "XLF", "Industrials": "XLI",
               "Energy": "XLE", "Materials": "XLB", "Utilities": "XLU", "Real Estate": "XLRE"}
NASDAQ_TO_ETF = {"Technology": "XLK", "Telecommunications": "XLC", "Health Care": "XLV", "Finance": "XLF",
                 "Real Estate": "XLRE", "Consumer Discretionary": "XLY", "Consumer Staples": "XLP",
                 "Industrials": "XLI", "Energy": "XLE", "Utilities": "XLU", "Basic Materials": "XLB"}
POSITIVE = re.compile(r"\b(common stock|common shares|ordinary shares|class [a-z0-9]+ common)\b", re.I)
NEGATIVE = re.compile(r"depositary|depository|preferred|preference|\bunits?\b|warrants?|\brights?\b|\bnotes\b|"
                      r"debentures?|\betf\b|\bfund\b|acquisition corp", re.I)
TICKER = re.compile(r"^[A-Z]{1,5}$")
EXCHANGES = {"Nasdaq", "NYSE"}
TOKEN = re.compile(rb"(?<![A-Za-z0-9])([A-Z]{1,5})(?![A-Za-z0-9])")
CIK_PATTERNS = (re.compile(rb"CIK(\d{10})"), re.compile(rb"/edgar/data/(\d{1,10})/"))
# research write-ups: any mention of a frame ticker counts as subject-level contact
TEXT_DIRS = ("evals", "docs", "archive", "product/references", "product/skills", "fucxxx-codex-spec", ".handoff")
TEXT_SUFFIXES = (".md", ".txt", ".json", ".jsonl", ".py", ".toml", ".csv", ".sh", ".yaml", ".yml")
# run artifacts, private ledgers and archives: the subject fields (top-level "ticker"/"symbol") of JSON records count;
# tickers that only appear inside tool outputs or transcripts are counted as mention-level and reported, not excluded
RECORD_DIRS = (".local/runs", ".local/data", ".local/scratch", "evals")
ARCHIVE_DIR = ".local/archive"
SUBJECT_KEYS = ("ticker", "symbol")
# the Harness's own universe definitions and frame-build outputs list every frame ticker; they are not research
SKIP_PREFIXES = ("evals/harness/universes/", ".local/runs/harness-frame-build")


def _skipped(path: Path, repo: Path) -> bool:
    rel = path.relative_to(repo).as_posix()
    return rel.startswith(SKIP_PREFIXES)


def tier_of(cap: float) -> str:
    return "L" if cap >= 20e9 else "M" if cap >= 5e9 else "S"


def num(x: Any) -> float:
    try:
        return float(str(x).replace("$", "").replace(",", ""))
    except (TypeError, ValueError):
        return 0.0


def norm_name(name: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", str(name).lower())
    drop = {"inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc", "holdings",
            "holding", "group", "the", "class", "common", "stock", "shares", "ordinary", "a", "b", "c", "n", "v",
            "sa", "ag", "nv", "lp", "llc", "trust"}
    return " ".join(w for w in s.split() if w not in drop)


def gics_map(source: Path) -> dict[str, str]:
    import openpyxl
    out: dict[str, str] = {}
    for f in sorted(source.glob("holdings-daily-us-en-*.xlsx")):
        ws = openpyxl.load_workbook(f, read_only=True).active
        rows = list(ws.iter_rows(values_only=True))
        head = next((i for i, r in enumerate(rows) if r and "Ticker" in [str(x) for x in r]), None)
        if head is None:
            continue
        h = [str(x) for x in rows[head]]
        etf = f.stem.split("-")[-1].upper()
        for r in rows[head + 1:]:
            if not r or r[h.index("Ticker")] in (None, "", "-"):
                continue
            tk = str(r[h.index("Ticker")]).strip().replace(".", "-")
            sec = r[h.index("Sector")] if "Sector" in h else None
            if etf.startswith("XL"):
                out.setdefault(tk, etf)
            elif sec in GICS_TO_ETF:
                out.setdefault(tk, GICS_TO_ETF[sec])
    return out


def sec_map(source: Path) -> dict[str, tuple[int, str, str]]:
    d = json.loads((source / "company_tickers_exchange.json").read_text())
    f = d["fields"]
    out = {}
    for row in d["data"]:
        r = dict(zip(f, row))
        if r.get("ticker"):
            out[str(r["ticker"]).upper()] = (int(r["cik"]), str(r.get("name") or ""), str(r.get("exchange") or ""))
    return out


def dev_tickers() -> dict[str, str]:
    out: dict[str, str] = {}
    for line in (REPO / "evals/replay/universe.txt").read_text().splitlines():
        if not line.startswith("#"):
            for tk in line.split():
                out.setdefault(tk, "SPY")
    for line in (REPO / "evals/forward/node-watch/universe-v2.txt").read_text().splitlines():
        parts = line.split()
        if parts and not line.startswith("#"):
            out[parts[0]] = parts[1] if len(parts) > 1 else "SPY"
    return out


def _subjects(raw: bytes, json_file: bool) -> set[str]:
    out: set[str] = set()
    chunks = [raw] if json_file else raw.splitlines()
    for chunk in chunks:
        chunk = chunk.strip()
        if not chunk.startswith((b"{", b"[")):
            continue
        try:
            obj = json.loads(chunk)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        for item in (obj if isinstance(obj, list) else [obj]):      # top-level arrays of records count too
            if isinstance(item, dict):
                for k in SUBJECT_KEYS:
                    v = item.get(k)
                    if isinstance(v, str):
                        out.add(v.upper())
    return out


def scan_touched(tokens_wanted: set[bytes], repo: Path = REPO) -> tuple[set[str], set[int], dict[str, Any]]:
    """Subject-level contact: (tickers, CIKs, report). Report includes mention-level counts (not excluded)."""
    tickers: set[str] = set()
    ciks: set[int] = set()
    mention: set[str] = set()
    oldest = [float("inf")]           # earliest modification time of anything scanned (files and archive members)

    def seen(ts: float) -> None:
        oldest[0] = min(oldest[0], ts)
    files: Counter = Counter()

    def ciks_in(raw: bytes) -> None:
        for pat in CIK_PATTERNS:
            for m in pat.finditer(raw):
                ciks.add(int(m.group(1)))

    for rel in TEXT_DIRS:
        root = repo / rel
        if root.exists():
            for path in root.rglob("*"):
                if path.is_file() and not path.is_symlink() and path.suffix.lower() in TEXT_SUFFIXES \
                        and not _skipped(path, repo):
                    raw = path.read_bytes()
                    tickers.update(m.group(1).decode() for m in TOKEN.finditer(raw) if m.group(1) in tokens_wanted)
                    ciks_in(raw)
                    files["text:" + rel] += 1
                    seen(path.stat().st_mtime)
    for rel in RECORD_DIRS:
        root = repo / rel
        if root.exists():
            for path in root.rglob("*"):
                if not path.is_file() or path.is_symlink() or _skipped(path, repo):
                    continue
                if path.suffix in (".json", ".jsonl"):
                    raw = path.read_bytes()
                    tickers.update(_subjects(raw, path.suffix == ".json"))
                    files["records:" + rel] += 1
                    seen(path.stat().st_mtime)
                    mention.update(m.group(1).decode() for m in TOKEN.finditer(raw) if m.group(1) in tokens_wanted)
                elif path.suffix.lower() in TEXT_SUFFIXES + (".log",):
                    raw = path.read_bytes()
                    mention.update(m.group(1).decode() for m in TOKEN.finditer(raw) if m.group(1) in tokens_wanted)
    arch = repo / ARCHIVE_DIR
    if arch.exists():
        for path in sorted(arch.rglob("*")):
            if path.is_file() and path.name.endswith((".tar.gz", ".tgz", ".tar")):
                try:
                    with tarfile.open(path, "r:*") as tar:
                        for member in tar:
                            if member.isfile() and member.size < 200_000_000 and member.name.endswith((".json", ".jsonl")):
                                fh = tar.extractfile(member)
                                if fh is not None:
                                    raw = fh.read()
                                    tickers.update(_subjects(raw, member.name.endswith(".json")))
                                    ciks_in(raw)
                                    files["archive_records"] += 1
                                    seen(float(member.mtime))
                except (tarfile.TarError, OSError):
                    files["archive_unreadable"] += 1
            elif path.is_file() and path.suffix in (".list", ".txt", ".json", ".jsonl"):
                raw = path.read_bytes()
                tickers.update(_subjects(raw, path.suffix == ".json"))
                files["archive_files"] += 1
                seen(path.stat().st_mtime)
    return tickers, ciks, {"files": dict(files), "mention_only": sorted(mention - tickers), "oldest_mtime": oldest[0]}


def cache_touched(repo: Path = REPO) -> tuple[set[str], set[int], set[str]]:
    """From the shared cache records: tickers and CIKs named in keys, and Yahoo company names (meta)."""
    tickers, ciks, names = set(), set(), set()
    rec_dir = repo / ".local" / "cache" / "records"
    obj_dir = repo / ".local" / "cache" / "objects"
    if not rec_dir.exists():
        return tickers, ciks, names
    for path in rec_dir.iterdir():
        try:
            rec = json.loads(path.read_bytes())
        except (OSError, json.JSONDecodeError):
            continue
        key = rec.get("key") or {}
        for k, v in key.items():
            if isinstance(v, str):
                if k in ("ticker", "symbol", "security_id", "code") and TICKER.match(v.upper().replace("-", "")[:5]):
                    tickers.add(v.upper())
                for pat in (re.compile(r"CIK(\d{10})"), re.compile(r"/edgar/data/(\d{1,10})/"),
                            re.compile(r"submissions/CIK(\d{10})")):
                    for m in pat.finditer(v):
                        ciks.add(int(m.group(1)))
            if k == "cik" and str(v).isdigit():
                ciks.add(int(v))
        if key.get("provider") == "yahoo-chart":
            obj = obj_dir / str(rec.get("raw_content_hash", ""))
            try:
                meta = json.loads(obj.read_bytes())["chart"]["result"][0]["meta"]
                for nk in ("longName", "shortName"):
                    if meta.get(nk):
                        names.add(norm_name(meta[nk]))
            except (OSError, KeyError, IndexError, TypeError, json.JSONDecodeError):
                pass
    return tickers, ciks, names


class FrameError(RuntimeError):
    pass


IDENTITY_PATH = REPO / "evals" / "harness" / "universes" / "frame-v1.identity.json"


def read_identity(path: Path) -> dict[str, str]:
    """Reviewed classification of subject tokens that are not issuers (ETFs, indices, labels)."""
    if not path.exists():
        return {}
    data = json.loads(path.read_text())
    return {str(k).upper(): str(v) for k, v in data.get("non_issuer", {}).items()}


HISTORY_FILE = "sec-ticker-history.json"
HISTORY_MAX_GAP_DAYS = 120
HISTORY_START_BY = "2018-01-01"


def ticker_history(source: Path, change_start: Any) -> tuple[dict[str, set[int]], dict[str, Any]]:
    """Every (ticker, CIK) pair in the archived snapshots of SEC company_tickers.json (design section 4.2). Coverage
    must start by HISTORY_START_BY, reach the start of the Nasdaq rename snapshot, and have no gap over
    HISTORY_MAX_GAP_DAYS; otherwise the frame cannot be confirmed."""
    path = source / HISTORY_FILE
    if not path.exists():
        raise FrameError(f"FRAME_IDENTITY_HISTORY: {HISTORY_FILE} missing")
    data = json.loads(path.read_text())
    days = sorted(datetime.strptime(x["date"], "%Y-%m-%d").date() for x in data["snapshots"])
    gap = max(((b - a).days for a, b in zip(days, days[1:])), default=10**6)
    if not days or days[0].isoformat() > HISTORY_START_BY or days[-1] < change_start or gap > HISTORY_MAX_GAP_DAYS:
        raise FrameError(f"FRAME_IDENTITY_HISTORY: snapshots {days[0] if days else None}..{days[-1] if days else None}, "
                         f"largest gap {gap} days")
    hist = {t.upper(): {int(c) for c in held} for t, held in data["tickers"].items()}
    return hist, {"history_snapshots": len(days), "history_from": days[0].isoformat(),
                  "history_to": days[-1].isoformat(), "history_max_gap_days": gap}


def identity_check(subject_tokens: Iterable[str], oldest_mtime: float, known: Iterable[str], history_start: Any,
                   classified: Mapping[str, str]) -> list[str]:
    """Identity of research subjects (design section 4.2). A recorded ticker is matched to every issuer that held it
    in any archived SEC snapshot since history_start, in the current SEC file or in the Nasdaq rename table, so a
    ticker later reused by another issuer touches both. Records must postdate history_start; a subject token known
    nowhere must be classified as a non-issuer in the reviewed identity file. Otherwise the frame cannot be confirmed.
    Returns the (classified) unresolved tokens."""
    if oldest_mtime != float("inf") and datetime.fromtimestamp(oldest_mtime).date() < history_start:
        raise FrameError(f"FRAME_IDENTITY_COVERAGE: records from {datetime.fromtimestamp(oldest_mtime).date()} "
                         f"predate the ticker history ({history_start})")
    known = set(known)
    unresolved = sorted(t for t in set(subject_tokens) if t not in known)
    unknown = [t for t in unresolved if t not in classified]
    if unknown:
        raise FrameError(f"FRAME_IDENTITY_UNRESOLVED: {len(unknown)} subject token(s) map to no issuer: {unknown}")
    return unresolved


def rename_holders(renames: Iterable[tuple[str, str, Any]], current: Mapping[str, set[int]]) -> dict[str, set[int]]:
    """Issuers behind each pre-rename ticker: every event old -> new is followed forward through later renames
    (X -> Y, then Y -> Z on the same day or later), and the old ticker gets the current holder of every ticker
    reached. Each event is kept separately, so an old ticker with several records keeps every possible holder."""
    events = [(o, n, d) for o, n, d in renames if o and n and o != n]
    out: dict[str, set[int]] = defaultdict(set)
    for old, new, day in events:
        # earliest date each ticker can be reached; an earlier arrival re-expands it, so the result does not depend
        # on the order of the input rows
        best = {new: day}
        stack = [new]
        while stack:
            t = stack.pop()
            since = best[t]
            for o2, n2, d2 in events:
                if o2 == t and d2 >= since and (n2 not in best or d2 < best[n2]):
                    best[n2] = d2
                    stack.append(n2)
        for t in best:
            out[old] |= current.get(t, set())
    return dict(out)


def touched_issuers(tokens: Iterable[str], ciks: Iterable[int], holders: Mapping[str, set[int]]) -> set[int]:
    """Issuers touched by research subjects: the CIKs named directly, plus every issuer that ever held a recorded
    ticker (a reused ticker touches the old and the new holder)."""
    out = set(ciks)
    for t in tokens:
        out |= holders.get(t, set())
    return out


def build_frame(source: Path = SOURCE_DIR, repo: Path = REPO,
                identity_path: Path = IDENTITY_PATH) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    screener = json.loads((source / "nasdaq-screener.json").read_text())["data"]["rows"]
    sec = sec_map(source)
    gics = gics_map(source)
    changes = json.loads((source / "nasdaq-symbol-changes.json").read_text())["data"]["symbolChangeHistoryTable"]["rows"]
    old_to_new = {str(r["oldSymbol"]).upper(): str(r["newSymbol"]).upper() for r in changes}
    renames = [(str(r["oldSymbol"]).upper(), str(r["newSymbol"]).upper(),
                datetime.strptime(str(r["effective"]), "%m/%d/%Y").date()) for r in changes]
    change_start = min(datetime.strptime(str(r["effective"]), "%m/%d/%Y").date() for r in changes)
    excl: Counter = Counter()
    cands: dict[int, dict[str, Any]] = {}
    for r in screener:
        sym = str(r.get("symbol", "")).strip().upper()
        name = str(r.get("name", ""))
        if r.get("country") != "United States":
            excl["not_us"] += 1
            continue
        if not TICKER.match(sym):
            excl["symbol_format"] += 1
            continue
        cap, price = num(r.get("marketCap")), num(r.get("lastsale"))
        if cap < 1e9 or price < 5:
            excl["size_or_price"] += 1
            continue
        if not POSITIVE.search(name) or NEGATIVE.search(name):
            excl["identity_unconfirmed_title"] += 1
            continue
        hit = sec.get(sym)
        if hit is None or hit[2] not in EXCHANGES:
            excl["identity_unconfirmed_sec"] += 1
            continue
        cik = hit[0]
        dollar = price * num(r.get("volume"))
        row = {"ticker": sym, "cik": cik, "name": name, "sec_name": hit[1], "cap": cap, "dollar_volume": dollar,
               "nasdaq_sector": r.get("sector") or ""}
        if cik not in cands or dollar > cands[cik]["dollar_volume"]:
            if cik in cands:
                excl["other_share_class"] += 1
            cands[cik] = row
        else:
            excl["other_share_class"] += 1
    dev = dev_tickers()
    dev_ciks = {sec[t.replace(".", "-")][0] for t in dev if t.replace(".", "-") in sec}
    excl["dev_pool_issuer"] = sum(1 for c in cands if c in dev_ciks)
    # every ticker each issuer has held: archived SEC snapshots, the current SEC file, the recent Nasdaq renames
    hist, hist_meta = ticker_history(source, change_start)
    holders: dict[str, set[int]] = defaultdict(set)
    for t, held in hist.items():
        holders[t] |= held
    for t, hit in sec.items():
        holders[t].add(hit[0])
    current = {t: {hit[0]} for t, hit in sec.items()}
    for old, extra in rename_holders(renames, current).items():
        holders[old] |= extra
    cand_tokens = {t for t, held in holders.items() if held & set(cands) and TICKER.match(t)}
    wanted = {t.encode() for t in cand_tokens}
    tok_tickers, tok_ciks, scan_report = scan_touched(wanted, repo)
    history_start = datetime.strptime(hist_meta["history_from"], "%Y-%m-%d").date()
    unresolved = identity_check(tok_tickers, scan_report["oldest_mtime"], holders.keys(), history_start,
                                read_identity(identity_path))
    oldest = scan_report["oldest_mtime"]
    c_tickers, c_ciks, c_names = cache_touched(repo)
    touched_cik = touched_issuers(tok_tickers, tok_ciks, holders)
    cand_ciks = set(cands)
    # informational only (not excluded); current holders, comparable with the 3.1 report
    mention_ciks = ({sec[old_to_new.get(t, t)][0] for t in set(scan_report["mention_only"]) | c_tickers
                     if old_to_new.get(t, t) in sec} | c_ciks) & cand_ciks
    frame = []
    touched_n = 0
    for cik, row in sorted(cands.items()):
        if cik in dev_ciks:
            continue
        if cik in touched_cik:
            touched_n += 1
            continue
        etf = gics.get(row["ticker"])
        src = "gics"
        if etf is None:
            etf = NASDAQ_TO_ETF.get(row["nasdaq_sector"], "SPY")
            src = "nasdaq"
        frame.append({"ticker": row["ticker"], "cik": cik, "sector_etf": etf, "sector_source": src,
                      "tier": tier_of(row["cap"])})
    excl["touched_before_subject"] = touched_n
    # sparse strata: < 8 issuers -> OTHER-<tier>; still < 8 -> OTHER
    by = defaultdict(list)
    for f in frame:
        by[(f["sector_etf"], f["tier"])].append(f)
    for (etf, tier), members in by.items():
        for f in members:
            f["stratum"] = f"{etf}-{tier}" if len(members) >= 8 else f"OTHER-{tier}"
    counts = Counter(f["stratum"] for f in frame)
    for f in frame:
        if f["stratum"].startswith("OTHER-") and counts[f["stratum"]] < 8:
            f["stratum"] = "OTHER"
    meta = {"frame_size": len(frame), "candidates": len(cands), "exclusions": dict(excl),
            "touched_tokens_unresolved": len(unresolved), "touched_tokens_classified_non_issuer": len(unresolved),
            "symbol_changes_since": change_start.isoformat(), **hist_meta,
            "records_oldest": datetime.fromtimestamp(oldest).date().isoformat() if oldest != float("inf") else None,
            "mention_level_in_frame": len(mention_ciks & {f["cik"] for f in frame}),
            "scan_files": scan_report["files"], "strata": dict(sorted(Counter(f["stratum"] for f in frame).items()))}
    return sorted(frame, key=lambda f: f["ticker"]), meta


def write_frame(frame: list[dict[str, Any]], meta: Mapping[str, Any], out_dir: Path) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=["ticker", "cik", "sector_etf", "sector_source", "tier", "stratum"],
                       lineterminator="\n")
    w.writeheader()
    for f in frame:
        w.writerow(f)
    p1 = out_dir / "frame-v1.csv"
    p1.write_text(buf.getvalue())
    p2 = out_dir / "frame-v1.exclusions.json"
    p2.write_text(json.dumps({k: v for k, v in meta.items() if k != "scan_files"}, indent=1, sort_keys=True) + "\n")
    return p1, p2


def read_frame(path: Path) -> list[dict[str, Any]]:
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["cik"] = int(r["cik"])
    return rows

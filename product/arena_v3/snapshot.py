"""Frozen data versions of Harness V3 (design harness-v3.md 3.3).

At each decision day's cutoff (22:00 New York) the host freezes one read-only data version: the forward panel through
the decision day, the day's market-state rows, the raw-signal tapes, the forward v2 nodes, the common questions and the
local archives (consensus, news, community), each as an immutable object in the content-addressed store, bound by one
manifest whose digest is the version id. A Mission session only reads a version (SnapshotView): no network, no shared
cache, no other version; a source the version lacks is SOURCE_UNAVAILABLE_AT_CUTOFF.

Availability of a timed record (all must hold, checked when freezing, so a version never holds anything else; times
are compared as zoned datetimes with their microseconds, never as truncated strings):
  first_observed_at <= cutoff      the host held it before the cutoff (archives: retrieved_at); a record the host
                                   cannot place in time at all is not in the version (only counted in the host report)
  source time <= cutoff            available_at (exact) ... or available_date (a valid calendar date): a date before the
                                   decision day is visible, the decision day itself is deferred to the next version
  record_version                   the frozen content's own digest; a later rewrite of the archive cannot reach it
A record held before the cutoff whose source time cannot be verified is withheld: the version keeps only a count per
(source, reason) - no key, no content - and no derived number may use it. Nested items with their own source time
(news items in an archived search result) are filtered item by item before the record is frozen.

Every version states how its availability is known. `retroactive`: rebuilt later (the warm-up and the rehearsal:
prices, macro rows and node receipt are the later fetch's view). `contemporaneous`: frozen by the host between the
cutoff and the next open from objects bound by collection receipts proven before the cutoff (the host issuance chain,
product/arena_v3/mission/issuance.py); freezing refuses it without the issuer and its receipts, and a formal reader
accepts only a version the issuer accepted (astra impl r2 N1: a level declared by the caller, or a label inside a
content object, proves nothing).
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import struct
import zlib
from collections import Counter
from datetime import UTC, date, datetime, time as dtime
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

from product.arena_v3.store import Store, canonical, sha256_hex
from product.arena.clock import next_session
from product.harness.data import FIELDS, Panel, compute_events

NY = ZoneInfo("America/New_York")
CUTOFF_NY = dtime(22, 0)
UNAVAILABLE = "SOURCE_UNAVAILABLE_AT_CUTOFF"
SCHEMA = "v3_snapshot/v1"
AVAILABILITY = ("contemporaneous", "retroactive")
REPO = Path(__file__).resolve().parents[2]
HISTORY = REPO / ".local" / "data" / "history"


class Unavailable(RuntimeError):
    def __init__(self, source: str, why: str = ""):
        super().__init__(f"{UNAVAILABLE}: {source}{': ' + why if why else ''}")
        self.source, self.code = source, UNAVAILABLE


class SnapshotError(RuntimeError):
    pass


def cutoff_utc(day: str) -> str:
    local = datetime.combine(date.fromisoformat(day), CUTOFF_NY, tzinfo=NY)
    return fmt_ts(local)


_FRACTION = re.compile(r"[.,](\d+)")


def parse_ts(x: Any) -> datetime | None:
    """A zoned ISO timestamp (Z or offset) -> aware UTC datetime with its microseconds; anything else -> None (a
    naive time cannot be placed against the cutoff). More than six fractional digits is refused, not truncated
    (astra impl r2 A19): a time 100 ns after the cutoff must not compare equal to it."""
    if isinstance(x, datetime):
        return x.astimezone(UTC) if x.tzinfo is not None else None
    if not isinstance(x, str) or "T" not in x:
        return None
    frac = _FRACTION.search(x.split("T", 1)[1])
    if frac and len(frac.group(1)) > 6:
        return None
    try:
        d = datetime.fromisoformat(x.replace("Z", "+00:00"))
    except ValueError:
        return None
    return d.astimezone(UTC) if d.tzinfo is not None else None


def parse_epoch(x: Any) -> datetime | None:
    """Unix seconds (an int or a string of digits, as the community archive stores post times) -> UTC datetime."""
    if isinstance(x, bool):
        return None
    if isinstance(x, int) or (isinstance(x, str) and x.isdigit()):
        try:
            return datetime.fromtimestamp(int(x), UTC)
        except (OverflowError, OSError, ValueError):
            return None
    return None


def fmt_ts(d: datetime) -> str:
    d = d.astimezone(UTC)
    return d.strftime("%Y-%m-%dT%H:%M:%S") + (f".{d.microsecond:06d}" if d.microsecond else "") + "Z"


def norm_ts(x: Any) -> str | None:
    d = parse_ts(x)
    return fmt_ts(d) if d is not None else None


def valid_date(x: Any) -> str | None:
    """A real calendar date in canonical YYYY-MM-DD form, else None."""
    if not isinstance(x, str):
        return None
    try:
        return x if date.fromisoformat(x).isoformat() == x else None
    except ValueError:
        return None


def at_or_before(ts: Any, cutoff: str) -> bool | None:
    """True / False against the cutoff; None when `ts` cannot be placed in time."""
    a, c = parse_ts(ts), parse_ts(cutoff)
    if a is None or c is None:
        return None
    return a <= c


def classify(rec: Mapping[str, Any], decision_day: str, cutoff: str) -> str:
    """visible | late_observed | unobserved | future | deferred | untimed (see the module docstring)."""
    seen = at_or_before(rec.get("first_observed_at"), cutoff)
    if seen is None:
        return "unobserved"
    if not seen:
        return "late_observed"
    if "available_at" in rec and rec.get("available_at") is not None:
        ok = at_or_before(rec["available_at"], cutoff)
        if ok is None:
            return "untimed"
        return "visible" if ok else "future"
    if "available_date" in rec and rec.get("available_date") is not None:
        day = valid_date(rec["available_date"])
        if day is None:
            return "untimed"
        if day < decision_day:
            return "visible"
        return "deferred" if day == decision_day else "future"
    return "untimed"


NEWS_LINE = ("ticker", "retrieved_at", "source_id")
NEWS_ITEM = ("news_id", "news_type", "title_clean", "url", "domain")
COMMUNITY_LINE = ("snapshot_date", "ticker", "retrieved_at", "source")
COMMUNITY_POST = ("id", "title", "text")
SCALAR = (str, int, float, bool, type(None))


class Malformed(ValueError):
    """Content of a filtered source that does not have the structure its filter can check item by item."""


def _scalars(obj: Mapping[str, Any], keys: Sequence[str]) -> dict[str, Any]:
    """Only the allowed keys, and only plain values (nothing nested can carry unchecked fields)."""
    return {k: obj[k] for k in keys if k in obj and isinstance(obj[k], SCALAR)}


def news_items(content: Any, cutoff: str) -> tuple[dict[str, Any], dict[str, int]]:
    """An archived search result reduced to the allowed plain fields, with only the items whose own publish time
    (`publish_time.utc`) is at or before the cutoff. The source's rank and raw title are dropped: a rank computed over
    items that include later ones is not a fact available at the cutoff (astra impl r2 N1); a malformed item is
    dropped, a malformed result is withheld whole (quick check K1)."""
    if not isinstance(content, Mapping) or not isinstance(content.get("items", []), list):
        raise Malformed("news")
    keep, dropped = [], Counter()
    for it in content.get("items") or []:
        pt = it.get("publish_time") if isinstance(it, Mapping) else None
        utc = pt.get("utc") if isinstance(pt, Mapping) else None
        if not isinstance(utc, str):
            dropped["item_malformed"] += 1
            continue
        ok = at_or_before(utc, cutoff)
        if ok:
            keep.append(_scalars(it, NEWS_ITEM) | {"publish_time": {"utc": utc}})
        else:
            dropped["item_untimed" if ok is None else "item_future"] += 1
    return _scalars(content, NEWS_LINE) | {"items": keep}, dict(dropped)


def community_posts(content: Any, cutoff: str) -> tuple[dict[str, Any], dict[str, int]]:
    """An archived feed snapshot reduced to the allowed plain fields (no account data, no raw hash, no span computed
    over all posts), with only the posts whose own Unix publish time is at or before the cutoff."""
    if not isinstance(content, Mapping) or not isinstance(content.get("posts", []), list):
        raise Malformed("community")
    c = parse_ts(cutoff)
    keep, dropped = [], Counter()
    for post in content.get("posts") or []:
        if not isinstance(post, Mapping):
            dropped["post_malformed"] += 1
            continue
        t = parse_epoch(post.get("publish_time"))
        if t is not None and t <= c:
            keep.append(_scalars(post, COMMUNITY_POST) | {"publish_time": str(post["publish_time"])})
        else:
            dropped["post_untimed" if t is None else "post_future"] += 1
    return _scalars(content, COMMUNITY_LINE) | {"posts": keep}, dict(dropped)


CONTENT_FILTERS: dict[str, Callable[[Any, str], tuple[dict[str, Any], dict[str, int]]]] = {
    "news": news_items, "community": community_posts}


def freeze_records(store: Store, source: str, records: Iterable[Mapping[str, Any]], decision_day: str,
                   cutoff: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """One source's frozen object: references to the visible records (each record's content, after the source's
    item filter, is its own immutable object, record_version = its digest, shared by every version that sees it) and a
    count of withheld records per reason (no key, no content): untimed, or content of a filtered source that its filter
    cannot check. Late, unobserved, future and deferred records are not in the version at all; they and the withheld
    keys are reported to the host only (not part of the version: a count of late arrivals is itself post-cutoff
    information)."""
    refs, counts, dropped, withheld_keys = [], Counter(), Counter(), []
    filt = CONTENT_FILTERS.get(source)
    for r in records:
        cls = classify(r, decision_day, cutoff)
        content = r.get("content")
        if cls == "visible" and filt is not None:
            try:
                content, d = filt(content, cutoff)
                dropped.update(d)
            except Malformed:
                cls = "malformed"
        counts[cls] += 1
        if cls == "visible":
            refs.append({"source": source, "key": str(r["key"]), "available_at": norm_ts(r.get("available_at")),
                         "available_date": valid_date(r.get("available_date")),
                         "first_observed_at": norm_ts(r.get("first_observed_at")),
                         "record_version": store.put_json(content)})
        elif cls in ("untimed", "malformed"):
            withheld_keys.append(str(r.get("key")))
    refs.sort(key=lambda x: (x["key"], x["record_version"]))
    withheld = [{"source": source, "status": "missing", "reason": reason, "count": counts[cls]}
                for cls, reason in (("untimed", "time_unverifiable"), ("malformed", "content_unverifiable"))
                if counts[cls]]
    sha = store.put_json({"schema": "v3_records/v1", "source": source, "decision_day": decision_day,
                          "cutoff_utc": cutoff, "records": refs, "withheld": withheld})
    report = dict(sorted(counts.items())) | ({"items_dropped": dict(sorted(dropped.items()))} if dropped else {}) \
        | ({"withheld_keys": sorted(withheld_keys)} if withheld_keys else {})
    return {"sha256": sha, "n": len(refs), "withheld": counts["untimed"] + counts["malformed"]}, report


# ---------------------------------------------------------------- deterministic panel bytes

_MAGIC = b"V3PANEL1"


def panel_bytes(panel: Panel) -> bytes:
    """Same content for the same panel on every run (np.savez stamps zip times; this does not)."""
    header = {"calendar": panel.calendar, "sector": dict(sorted(panel.sector.items())), "etfs": sorted(panel.etfs),
              "filings": {k: v for k, v in sorted(panel.filings.items())}, "early_closes": sorted(panel.early_closes),
              "role": panel.role, "meta": panel.meta, "tickers": sorted(panel.data), "fields": list(FIELDS)}
    h = canonical(header)
    parts = [_MAGIC, struct.pack(">Q", len(h)), h]
    for t in sorted(panel.data):
        for f in FIELDS:
            parts.append(np.ascontiguousarray(panel.data[t][f], dtype="<f8").tobytes())
    return b"".join(parts)


def panel_from_bytes(raw: bytes) -> Panel:
    if raw[:8] != _MAGIC:
        raise SnapshotError("PANEL_BYTES_MAGIC")
    n = struct.unpack(">Q", raw[8:16])[0]
    header = json.loads(raw[16:16 + n])
    T, off, data = len(header["calendar"]), 16 + n, {}
    for t in header["tickers"]:
        data[t] = {}
        for f in header["fields"]:
            data[t][f] = np.frombuffer(raw, dtype="<f8", count=T, offset=off).astype(np.float64)
            off += 8 * T
    if off != len(raw):
        raise SnapshotError("PANEL_BYTES_LENGTH")
    return Panel(header["calendar"], data, header["sector"], set(header["etfs"]), header["filings"],
                 set(header["early_closes"]), header["role"], header["meta"])


# ---------------------------------------------------------------- panel storage: a base plus one-session deltas

def _enc(x: float) -> float | None:
    return float(x) if math.isfinite(x) else None


def _dec(x: Any) -> float:
    return float("nan") if x is None else float(x)


def panel_delta(prev: Panel, new: Panel) -> dict[str, Any] | None:
    """`new` as `prev` plus exactly one session, every recorded bar, sector, ETF flag, filing and early close of
    `prev` unchanged; else None (the version then stores `new` as a fresh base)."""
    n = prev.T
    if new.T != n + 1 or new.calendar[:n] != prev.calendar or new.role != prev.role:
        return None
    if n and next_session(prev.calendar[-1]) != new.calendar[-1]:          # the strict next XNYS session
        return None
    if any(new.sector.get(t) != s for t, s in prev.sector.items()):
        return None
    added_etfs = new.etfs - prev.etfs
    if not prev.etfs <= new.etfs or added_etfs & set(prev.data):          # an existing stock never becomes an ETF
        return None
    if not prev.early_closes <= new.early_closes or new.early_closes - prev.early_closes - {new.calendar[-1]}:
        return None
    if new.unparsed != prev.unparsed or meta_changes(prev.meta, new.meta) is None:
        return None                                    # history-relevant metadata never changes (quick check K6)
    for t, a in prev.data.items():
        b = new.data.get(t)
        if b is None or any(not np.array_equal(a[f], b[f][:n], equal_nan=True) for f in FIELDS):
            return None
    new_t = sorted(set(new.data) - set(prev.data))
    for t in new_t:                                  # a new name has no history before the appended session
        b = new.data[t]
        if not (all(np.all(np.isnan(b[f][:n])) for f in ("o", "h", "l", "c", "adj", "v"))
                and np.all(b["div"][:n] == 0.0) and np.all(b["split"][:n] == 1.0)):
            return None
    added = {}
    for t in sorted(set(prev.filings) | set(new.filings)):
        old, cur = list(prev.filings.get(t, [])), list(new.filings.get(t, []))
        if not set(old) <= set(cur):
            return None
        for stamp in set(cur) - set(old):                                  # never visible on a recorded session
            ev = compute_events(new.calendar, [stamp], new.early_closes)
            if ev and ev[0][3] < n:
                return None
        if cur != old:
            added[t] = cur
    return {"schema": "v3_panel_delta/v1", "day": new.calendar[-1], "early": new.calendar[-1] in new.early_closes,
            "row": {t: [_enc(float(new.data[t][f][n])) for f in FIELDS] for t in sorted(new.data)},
            "new_tickers": {t: new.sector.get(t) for t in new_t}, "etfs_added": sorted(new.etfs - prev.etfs),
            "filings": added, "meta": new.meta}


META_MAY_CHANGE = ("tape_end", "truncated_at")        # where the tape / truncation ends; nothing else


def meta_changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict | None:
    """The changed end markers if nothing else in the metadata changed, else None. Everything but the end markers is
    compared as canonical bytes, so a key added with `null`, a key removed, or `false` turned into `0` is a change
    (confirmation check K6)."""
    rest = lambda m: canonical({k: v for k, v in m.items() if k not in META_MAY_CHANGE})  # noqa: E731
    if rest(old) != rest(new):
        return None
    return {k: new.get(k) for k in META_MAY_CHANGE if canonical(old.get(k)) != canonical(new.get(k))}


def _base_header(store: Store, spec: Mapping[str, Any]) -> dict[str, Any]:
    """The base panel's header (calendar, names, ETFs, sectors, filings, early closes, meta) without its arrays."""
    d = zlib.decompressobj()
    raw = store.get_bytes(spec["base"])
    head = d.decompress(raw, 16)
    if head[:8] != _MAGIC:
        raise SnapshotError("PANEL_BYTES_MAGIC")
    n = struct.unpack(">Q", head[8:16])[0]
    body = head[16:]
    while len(body) < n:
        more = d.decompress(d.unconsumed_tail, n - len(body))
        if not more:
            raise SnapshotError("PANEL_BYTES_LENGTH")
        body += more
    return json.loads(body[:n])


def verify_chain(store: Store, spec: Mapping[str, Any], delta_days: Sequence[str]) -> None:
    """Re-check every stored delta of a panel spec as a lawful one-session continuation, from the objects themselves
    (quick check K6): each delta object exists with its digest; its day is the strict next XNYS session and the
    expected decision day; no new name was known before; added ETFs are new names; no added filing is visible on an
    already recorded session; only the end markers of the metadata change; `last_session` is the last delta's day."""
    h = _base_header(store, spec)
    cal, names, etfs = list(h["calendar"]), set(h["tickers"]), set(h["etfs"])
    filings, early, meta = {t: list(v) for t, v in h["filings"].items()}, set(h["early_closes"]), dict(h["meta"])
    if len(spec["deltas"]) != len(delta_days):
        raise SnapshotError(f"PANEL_CHAIN_LENGTH: {len(spec['deltas'])} deltas for {len(delta_days)} days")
    for sha, day in zip(spec["deltas"], delta_days):
        d = store.get_json(sha)
        n = len(cal)
        if d.get("day") != day or next_session(cal[-1]) != day:
            raise SnapshotError(f"PANEL_CHAIN_DAY: {d.get('day')} for {day}")
        new = set(d["new_tickers"])
        if new & names or not set(d["etfs_added"]) <= new or set(d["row"]) != names | new:
            raise SnapshotError(f"PANEL_CHAIN_NAMES: {day}")
        cal.append(day)
        for t, cur in d["filings"].items():
            old = filings.get(t, [])
            if not set(old) <= set(cur):
                raise SnapshotError(f"PANEL_CHAIN_FILINGS: {day} {t}")
            for stamp in set(cur) - set(old):
                ev = compute_events(cal, [stamp], early | ({day} if d["early"] else set()))
                if ev and ev[0][3] < n:
                    raise SnapshotError(f"PANEL_CHAIN_FILING_VISIBLE_EARLIER: {day} {t}")
            filings[t] = list(cur)
        if meta_changes(meta, d["meta"]) is None:
            raise SnapshotError(f"PANEL_CHAIN_META: {day}")
        names |= new
        etfs |= set(d["etfs_added"])
        early |= {day} if d["early"] else set()
        meta = dict(d["meta"])
    if spec.get("last_session") != cal[-1]:
        raise SnapshotError(f"PANEL_CHAIN_LAST: {spec.get('last_session')} != {cal[-1]}")


def assemble(base: Panel, deltas: Sequence[Mapping[str, Any]]) -> Panel:
    """The panel after applying the deltas in order (one Panel construction at the end)."""
    if not deltas:
        return base
    n0, k = base.T, len(deltas)
    names = set(base.data) | {t for d in deltas for t in d["row"]}
    data = {}
    for t in names:
        a = base.data.get(t)
        arrs = {}
        for f in FIELDS:
            fill = 0.0 if f == "div" else (1.0 if f == "split" else float("nan"))
            x = np.full(n0 + k, fill)
            if a is not None:
                x[:n0] = a[f]
            arrs[f] = x
        data[t] = arrs
    sector, etfs, filings = dict(base.sector), set(base.etfs), {t: list(v) for t, v in base.filings.items()}
    early, cal, meta = set(base.early_closes), list(base.calendar), dict(base.meta)
    for j, d in enumerate(deltas):
        i = n0 + j
        for t, vals in d["row"].items():
            for f, v in zip(FIELDS, vals):
                data[t][f][i] = _dec(v)
        sector.update(d["new_tickers"])
        etfs |= set(d["etfs_added"])
        filings.update({t: list(v) for t, v in d["filings"].items()})
        if d["early"]:
            early.add(d["day"])
        cal.append(d["day"])
        meta = dict(d["meta"])
    return Panel(cal, data, sector, etfs, filings, early, base.role, meta)


def put_panel(store: Store, panel: Panel, prev_spec: Mapping[str, Any] | None = None,
              prev_panel: Panel | None = None) -> dict[str, Any]:
    """Store a version's panel: one delta object on top of the previous version's spec when `panel` is that panel
    plus one session (checked by rebuilding and comparing fingerprints), otherwise a fresh compressed base."""
    fp, full = panel.fingerprint(), sha256_hex(panel_bytes(panel))
    if prev_spec is not None and prev_panel is not None:
        d = panel_delta(prev_panel, panel)
        if d is not None and sha256_hex(panel_bytes(assemble(prev_panel, [d]))) == full:
            return {"base": prev_spec["base"], "base_raw_sha256": prev_spec["base_raw_sha256"],
                    "deltas": list(prev_spec["deltas"]) + [store.put_json(d)], "fingerprint": fp,
                    "bytes_sha256": full, "last_session": panel.calendar[-1]}
    raw = panel_bytes(panel)
    return {"base": store.put_bytes(zlib.compress(raw, 6)), "base_raw_sha256": sha256_hex(raw), "deltas": [],
            "fingerprint": fp, "bytes_sha256": full, "last_session": panel.calendar[-1]}


def continues(prev_spec: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    """`spec` is `prev_spec` plus exactly one stored session on the same base (an experiment's history is never
    re-based: astra impl r2 N6)."""
    return (spec["base"] == prev_spec["base"] and spec["base_raw_sha256"] == prev_spec["base_raw_sha256"]
            and list(spec["deltas"][:-1]) == list(prev_spec["deltas"]) and len(spec["deltas"]) == len(prev_spec["deltas"]) + 1)


def load_panel(store: Store, spec: Mapping[str, Any]) -> Panel:
    raw = zlib.decompress(store.get_bytes(spec["base"]))
    if sha256_hex(raw) != spec["base_raw_sha256"]:
        raise SnapshotError("PANEL_BASE_CORRUPT")
    if not isinstance(spec.get("bytes_sha256"), str):
        raise SnapshotError("PANEL_SPEC: no full-bytes digest")           # required, never optional (K6)
    p = assemble(panel_from_bytes(raw), [store.get_json(x) for x in spec["deltas"]])
    if p.fingerprint() != spec["fingerprint"] or sha256_hex(panel_bytes(p)) != spec["bytes_sha256"]:
        raise SnapshotError("PANEL_REBUILD: the rebuilt panel (data, filings, meta) is not the frozen one")
    return p


# ---------------------------------------------------------------- local archives -> records

def archive_records(kind: str, root: Path = HISTORY, *, through: str | None = None) -> list[dict[str, Any]]:
    """Normalised records of one local archive, one per archived line. estimates / community: a snapshot of a
    source's current state; news: one ticker's search result (items published no later than the retrieval). In all
    three the line exists from its retrieval time on, so source time = first observation = retrieved_at (an item's
    earlier first-seen time is not used: the conservative choice)."""
    if kind not in ("estimates", "community", "news"):
        raise ValueError(f"ARCHIVE_KIND: {kind}")
    files = {p.stem: p.read_bytes() for p in sorted((root / kind).glob("20*.jsonl"))
             if not (through and p.stem > through)}
    return archive_records_from(kind, files)


def archive_files(kind: str, root: Path = HISTORY) -> list[Path]:
    """The archive files `archive_records` reads (the live collection stores their full bytes)."""
    if kind not in ("estimates", "community", "news"):
        raise ValueError(f"ARCHIVE_KIND: {kind}")
    return sorted((root / kind).glob("20*.jsonl"))


def archive_records_from(kind: str, files: Mapping[str, bytes]) -> list[dict[str, Any]]:
    """`archive_records` over file bytes captured earlier (stem -> bytes), in stem order."""
    if kind not in ("estimates", "community", "news"):
        raise ValueError(f"ARCHIVE_KIND: {kind}")
    out: list[dict[str, Any]] = []
    for stem in sorted(files):
        for line in files[stem].decode("utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            ts = r.get("retrieved_at")
            day = r.get("snapshot_date") or stem
            out.append({"key": f"{r.get('ticker')}:{day}:{ts}", "available_at": ts, "first_observed_at": ts,
                        "content": r})
    return out


# ---------------------------------------------------------------- the day's version

def freeze_day(store: Store, *, decision_day: str, panel: Panel, regime_rows: Mapping[str, Any],
               tapes: Mapping[str, Any], nodes: Mapping[str, Any], questions: Sequence[Mapping[str, Any]],
               archives: Mapping[str, Iterable[Mapping[str, Any]]], meta: Mapping[str, Any],
               availability: str = "retroactive", purpose: str = "warmup",
               prev_panel_spec: Mapping[str, Any] | None = None,
               prev_panel: Panel | None = None, issuer: Any = None,
               receipts: Sequence[str] = ()) -> tuple[str, dict, dict]:
    """Store every object, then the manifest; returns (version id = manifest digest, manifest, freeze report). The
    manifest holds only what was available at the cutoff; the report (counts of late, unobserved, future, deferred
    and untimed records, withheld keys, dropped items) stays with the host.

    `availability` is `retroactive` unless the host issuance chain is given: `contemporaneous` needs the issuer and
    the receipt rows the version is frozen from, each proven before the cutoff (design harness-v3-mission.md 2); the
    version still becomes formal only after `issuer.issue` accepts it.
    """
    if availability not in AVAILABILITY:
        raise SnapshotError(f"AVAILABILITY: {availability}")
    if availability == "contemporaneous":
        # a caller-declared level proves nothing (astra impl r2 N1): only the host issuance chain can say it
        if issuer is None or not receipts:
            raise SnapshotError("CONTEMPORANEOUS_NOT_AVAILABLE: needs the host issuer and proven receipts")
        for r in receipts:
            issuer.check_receipt(r, decision_day, cutoff_utc(decision_day))
    if panel.calendar[-1] != decision_day:
        raise SnapshotError(f"SNAPSHOT_PANEL_END: {panel.calendar[-1]} != {decision_day}")
    bad_rows = sorted(str(d) for d, row in regime_rows.items()
                      if valid_date(str(d)) is None or str(d) > decision_day
                      or (isinstance(row, Mapping) and row.get("date") not in (None, str(d))))
    if bad_rows:
        raise SnapshotError(f"REGIME_ROWS: invalid, later than the decision day or inconsistent: {bad_rows[:3]}")
    cutoff = cutoff_utc(decision_day)
    receipt = dict(nodes.get("receipt") or {"mode": "detected_at_only"})
    if receipt.get("mode") != "detected_at_only":
        raise SnapshotError("NODE_RECEIPT: only detected_at_only receipts exist before the host issuance chain")
    frozen = {k: freeze_records(store, k, recs, decision_day, cutoff) for k, recs in sorted(archives.items())}
    m = {"schema": SCHEMA, "decision_day": decision_day, "cutoff_utc": cutoff, "availability": availability,
         "purpose": purpose,
         "panel": put_panel(store, panel, prev_panel_spec, prev_panel),
         "regime": {"sha256": store.put_json(dict(regime_rows))},
         "tapes": {sid: {"sha256": store.put_json(v), "n": len(v.get("signals", [])) if isinstance(v, Mapping) else None}
                   for sid, v in sorted(tapes.items())},
         "nodes": {"sha256": store.put_json({"kept": list(nodes.get("kept", []))}), "kept": len(nodes.get("kept", [])),
                   "receipt": receipt},
         "questions": {"sha256": store.put_json(list(questions)), "n": len(questions)},
         "archives": {k: v[0] for k, v in frozen.items()},
         "meta": dict(meta)}
    if availability == "contemporaneous":
        m["receipts"] = list(receipts)
    return store.put_json(m), m, {"archives": {k: v[1] for k, v in frozen.items()}}


def object_closure(store: Store, version: str, *, strategies: Iterable[str] | None = None,
                   seen: dict[str, set[str]] | None = None) -> dict:
    """Every object a version references exists with its digest (quick check K2): the manifest, the panel base and
    deltas, macro rows, the tapes (one per configured strategy when `strategies` is given), nodes, questions, each
    archive index and every record it lists. `seen` keeps two different facts apart (confirmation check K2): objects
    whose bytes were verified, and archive indexes whose records were all verified - the same bytes can be both a
    record and an index, and having read them as a record says nothing about the records they list."""
    seen = seen if seen is not None else {"objects": set(), "indexes": set()}
    objs, idx = seen.setdefault("objects", set()), seen.setdefault("indexes", set())

    def get(sha: str) -> None:
        if sha not in objs:
            store.get_bytes(sha)                        # StoreError on a missing or corrupt object
            objs.add(sha)
    m = store.get_json(version)
    objs.add(version)
    spec = m["panel"]
    if not (isinstance(spec.get("bytes_sha256"), str) and re.fullmatch(r"[0-9a-f]{64}", spec["bytes_sha256"])):
        raise SnapshotError(f"VERSION_INCOMPLETE: {m['decision_day']}: no full panel digest")
    get(spec["base"])
    for x in spec["deltas"]:
        get(x)
    get(m["regime"]["sha256"])
    if strategies is not None and set(strategies) - set(m["tapes"]):
        raise SnapshotError(f"VERSION_INCOMPLETE: {m['decision_day']}: no tape for "
                            f"{sorted(set(strategies) - set(m['tapes']))}")
    for t in m["tapes"].values():
        get(t["sha256"])
    get(m["nodes"]["sha256"])
    get(m["questions"]["sha256"])
    for a in m["archives"].values():
        if a["sha256"] not in idx:
            for r in store.get_json(a["sha256"])["records"]:
                get(r["record_version"])
            objs.add(a["sha256"])
            idx.add(a["sha256"])                        # only after every listed record was verified
    return m


def derived_bindings(store: Store, manifest: Mapping[str, Any], inputs: Mapping[str, str]) -> dict[str, dict]:
    """The derived objects of a contemporaneous version and the raw inputs each was computed from (`inputs`: raw
    category -> digest of its receipt map; design harness-v3-mission.md §2). Computed from the manifest itself, so
    the issuer and a formal reader bind the same set and nothing can be left out by a caller."""
    raw = lambda *names: sorted(inputs[n] for n in names if n in inputs)      # noqa: E731
    out = {"panel": {"sha256": store.put_json(dict(manifest["panel"])), "inputs": raw("panel")},
           "regime": {"sha256": manifest["regime"]["sha256"], "inputs": raw("regime")},
           "nodes": {"sha256": manifest["nodes"]["sha256"], "inputs": raw("nodes")},
           "questions": {"sha256": manifest["questions"]["sha256"],
                         "inputs": raw("panel", "regime", "nodes")}}
    for k, v in manifest["tapes"].items():
        out[f"tape:{k}"] = {"sha256": v["sha256"], "inputs": raw("panel", "regime")}
    for k, v in manifest["archives"].items():
        out[f"archive:{k}"] = {"sha256": v["sha256"], "inputs": raw("archives")}
    return out


class SnapshotView:
    """Read-only access to one frozen version: everything comes from the store, nothing else is consulted."""

    def __init__(self, store: Store, version: str, *, formal: bool = False, issuer: Any = None,
                 expected: Mapping[str, str] | None = None):
        self.store, self.version = store, version
        self.manifest = store.get_json(version)
        if self.manifest.get("schema") != SCHEMA:
            raise SnapshotError("SNAPSHOT_SCHEMA")
        if formal:
            # labels inside a content object prove nothing (a copied manifest with edited labels has a valid digest
            # of its own): a formal read checks the host issuance ledger for this exact version (design
            # harness-v3-mission.md 2; astra impl r2 N1)
            if issuer is None or not expected:
                raise SnapshotError("FORMAL_NOT_AVAILABLE: a formal read needs the host issuer and the expected identity")
            if self.manifest.get("availability") != "contemporaneous":
                raise SnapshotError("FORMAL_NOT_AVAILABLE: the version is not contemporaneous")
            try:
                issuer.verify(version, expected=expected)
            except Exception as exc:  # noqa: BLE001 - every issuance failure refuses the read
                raise SnapshotError(f"FORMAL_REFUSED: {exc}") from None
        self._panel: Panel | None = None

    @property
    def decision_day(self) -> str:
        return self.manifest["decision_day"]

    def panel(self) -> Panel:
        if self._panel is None:
            self._panel = load_panel(self.store, self.manifest["panel"])
        return self._panel

    def _obj(self, section: str, name: str | None = None) -> Any:
        sec = self.manifest.get(section)
        entry = sec if name is None else (sec or {}).get(name)
        if not entry or "sha256" not in entry:
            raise Unavailable(f"{section}/{name}" if name else section, "not in this version")
        return self.store.get_json(entry["sha256"])

    def records(self, source: str, ticker: str | None = None) -> list[dict[str, Any]]:
        """Visible records of a source (optionally one ticker) with their frozen content."""
        refs = self._obj("archives", source)["records"]
        if ticker is not None:
            refs = [r for r in refs if r["key"].split(":", 1)[0] == ticker]
        return [dict(r, content=self.store.get_json(r["record_version"])) for r in refs]

    def withheld(self, source: str) -> list[dict[str, Any]]:
        return self._obj("archives", source)["withheld"]

    def questions(self) -> list[dict[str, Any]]:
        return self._obj("questions")

    def tape(self, strategy: str) -> Any:
        return self._obj("tapes", strategy)

    def regime(self) -> Mapping[str, Any]:
        return self._obj("regime")

    def query(self, name: str, fn: Callable[..., Any], **params: Any) -> dict[str, Any]:
        """A pure computation over this version; the same version, query and parameters always give the same
        result digest (evidence binds version, parameters and result)."""
        result = fn(self, **params)
        body = {"version": self.version, "query": name, "params": params, "result": result}
        return body | {"result_sha256": sha256_hex(canonical(result)), "evidence_sha256": sha256_hex(canonical(body))}


def finite(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and math.isfinite(x) else None

"""Names delisted after the frozen inputs end (design harness-v3-mission.md §9.2).

Such a name (IRDM: acquired, last session 2026-12-16) has its whole history in the frozen dev panel, so leaving it out
would change what the frozen strategies saw; the provider's answers for it come and go. Its history is therefore
pinned - the frozen panel's own values through its last session, then registered rows through the name's last session -
and never requested again. Eligibility is decided by machine conditions only: the registered strategies' single
fingerprint is the frozen inputs' own; the name is in the pool, not registered as never priced, and trades on the
frozen panel's last session; the registered rows repeat the frozen panel's last sessions exactly and continue it over
exactly the sessions up to the last one, each with a real bar and no split; and every registered row is the one in the
raw provider response stored beside the registry. The last session itself, the terms and the 8-K index are registered
from public filings: that is the trust boundary.
"""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence
from zoneinfo import ZoneInfo

import numpy as np

from product.arena_v3.store import sha256_hex
from product.mcp.provenance import parse_timestamp

REGISTRY = Path(__file__).with_name("delisted.json")
SCHEMA = "v3_delisted/v1"
COLUMNS = ["date", "open", "high", "low", "close", "adj_close", "volume", "dividend", "split"]
MIN_OVERLAP = 20
ADJ_TOLERANCE = 1e-5                    # adj_close is rounded to 4 decimals; a later dividend scales it by one factor
NY = ZoneInfo("America/New_York")


class DelistedError(RuntimeError):
    pass


def load(path: Path | None = None) -> dict[str, Any]:
    """The registry and the digest of its bytes; the rows become numbers, each checked against the raw response."""
    path = Path(path or REGISTRY)
    raw = path.read_bytes()
    body = json.loads(raw)
    if body.get("schema") != SCHEMA or body.get("columns") != COLUMNS or not isinstance(body.get("names"), dict):
        raise DelistedError("DELISTED_SCHEMA")
    names = {}
    for t, v in body["names"].items():
        if not v.get("reason") or not v.get("rows") or not (v.get("source") or {}).get("file") or \
                not isinstance((v.get("filings_8k") or {}).get("rows"), list):
            raise DelistedError(f"DELISTED_SCHEMA: {t}")
        try:
            rows = [(str(r[0]), *(float(x) for x in r[1:])) for r in v["rows"]]
        except (TypeError, ValueError, IndexError) as exc:
            raise DelistedError(f"DELISTED_SCHEMA: {t}: {type(exc).__name__}") from None
        if any(len(r) != len(COLUMNS) or not all(math.isfinite(x) for x in r[1:]) for r in rows):
            raise DelistedError(f"DELISTED_SCHEMA: {t}: a row is incomplete")
        body_ = (path.parent / v["source"]["file"]).read_bytes()
        if sha256_hex(body_) != v["source"].get("raw_content_sha256"):
            raise DelistedError(f"DELISTED_SOURCE_BYTES: {t}")
        check_source(t, body_, rows, str(v["last_session"]))
        idx = v["filings_8k"]
        names[str(t).upper()] = {"last_session": str(v["last_session"]), "reason": v["reason"], "rows": rows,
                                 "filings_window": (idx["after"], idx["through"]),
                                 "filings_202": filings_202(t, idx["rows"], idx["after"], idx["through"])}
    return {"names": names, "sha256": sha256_hex(raw)}


def check_source(ticker: str, raw: bytes, rows: Sequence[Sequence[Any]], last: str) -> None:
    """The registered rows are the raw response's own, session by session through `last`; the response holds no traded
    session after it (design audit r1 B1: a digest alone does not say the rows came from those bytes)."""
    from product.mcp.data_tools import _num            # the data layer's own rounding: one raw value, one row value
    try:
        res = json.loads(raw)["chart"]["result"][0]
        q, adj = res["indicators"]["quote"][0], res["indicators"]["adjclose"][0]["adjclose"]
        days = [datetime.fromtimestamp(s, NY).date().isoformat() for s in res["timestamp"]]
        symbol, events = res["meta"]["symbol"], res.get("events") or {}
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise DelistedError(f"DELISTED_SOURCE: {ticker}: {type(exc).__name__}") from None
    divs: dict[str, float] = {}                         # each payment rounded, then added up, as the panel does
    for k, e in (events.get("dividends") or {}).items():
        d, x = datetime.fromtimestamp(int(k), NY).date().isoformat(), _num(e.get("amount"))
        if x is None or not math.isfinite(float(x)):
            raise DelistedError(f"DELISTED_SOURCE: {ticker} {d}: unreadable dividend")
        divs[d] = divs.get(d, 0.0) + float(x)
    if symbol != ticker or events.get("splits"):
        raise DelistedError(f"DELISTED_SOURCE: {ticker}: another symbol or a split")
    if any((q["volume"][i] or 0) > 0 for i, d in enumerate(days) if d > last):
        raise DelistedError(f"DELISTED_SOURCE: {ticker}: the response has a traded session after {last}")
    at = {d: i for i, d in enumerate(days)}
    if [r[0] for r in rows] != [d for d in days if d <= last]:
        raise DelistedError(f"DELISTED_SOURCE: {ticker}: the rows are not the response's sessions through {last}")
    for r in rows:
        i = at[r[0]]
        src = [_num(x) for x in (q["open"][i], q["high"][i], q["low"][i], q["close"][i], adj[i])]
        if any(x is None or float(x) != y for x, y in zip(src, r[1:6])) or q["volume"][i] != r[6] or \
                divs.get(r[0], 0.0) != r[7] or r[8] != 1:
            raise DelistedError(f"DELISTED_SOURCE: {ticker} {r[0]}: the row is not the response's")


def filings_202(ticker: str, index: Sequence[Sequence[str]], after: str, through: str) -> list[str]:
    """New York acceptance times ('YYYY-MM-DDTHH:MM') of the Item 2.02 rows of a registered 8-K index
    [accession, form, accepted (UTC), items] of (after, through], the format of the panel's own filings."""
    out = []
    for acc, form, accepted, items in index:
        at = parse_timestamp(accepted).astimezone(NY).strftime("%Y-%m-%dT%H:%M")
        if form not in ("8-K", "8-K/A") or not after < at[:10] <= through:
            raise DelistedError(f"DELISTED_FILINGS: {ticker}: {acc}")
        if "2.02" in [x.strip() for x in items.split(",")]:
            out.append(at)
    if len({r[0] for r in index}) != len(index):
        raise DelistedError(f"DELISTED_FILINGS: {ticker}: a repeated accession")
    return sorted(out)


def verify(registry: Mapping[str, Any], *, pool: Iterable[str], unavailable: Iterable[str], frozen: Any,
           frozen_fingerprint: str, registered_fingerprints: Mapping[str, str],
           sessions: Callable[[str, str], Sequence[str]]) -> dict[str, Any]:
    """`D`: each name's last session, its verified rows after the frozen end, the frozen series they continue and the
    registry digest - or a refusal. `frozen`: the frozen dev panel; `sessions(a, b)`: the XNYS sessions of [a, b]."""
    fps = set(registered_fingerprints.values())
    if not registered_fingerprints or len(fps) != 1 or frozen_fingerprint not in fps:
        raise DelistedError(f"DELISTED_FINGERPRINT: registered {sorted(map(str, fps))} vs frozen {frozen_fingerprint}")
    members, never, end = {str(t).upper() for t in pool}, {str(t).upper() for t in unavailable}, frozen.calendar[-1]
    out = {}
    for t, v in sorted(registry["names"].items()):
        if t not in members:
            raise DelistedError(f"DELISTED_NOT_IN_POOL: {t}")
        if t in never:
            raise DelistedError(f"DELISTED_ALSO_UNAVAILABLE: {t}")
        a = frozen.data.get(t)
        if a is None or not all(math.isfinite(float(a[f][-1])) and float(a[f][-1]) > 0 for f in ("o", "h", "l", "c", "v")):
            raise DelistedError(f"DELISTED_NOT_TRADING_AT_THE_FROZEN_END: {t}")
        rows, last = v["rows"], v["last_session"]
        overlap, tail = [r for r in rows if r[0] <= end], [r for r in rows if r[0] > end]
        if len({r[0] for r in rows}) != len(rows) or [r[0] for r in rows] != sorted(r[0] for r in rows):
            raise DelistedError(f"DELISTED_ROWS_ORDER: {t}")
        if last <= end or [r[0] for r in tail] != [d for d in sessions(end, last) if d > end] or tail[-1][0] != last:
            raise DelistedError(f"DELISTED_SESSIONS: {t}: the rows after {end} are not exactly the sessions to {last}")
        if len(overlap) < MIN_OVERLAP or [r[0] for r in overlap] != frozen.calendar[-len(overlap):]:
            raise DelistedError(f"DELISTED_OVERLAP: {t}: fewer than {MIN_OVERLAP} last frozen sessions repeated")
        n = len(frozen.calendar)
        ratios = []
        for k, r in enumerate(overlap):
            i = n - len(overlap) + k
            for f, x in zip(("o", "h", "l", "c", "v", "div", "split"), (*r[1:5], *r[6:9])):
                if not float(a[f][i]) == x:
                    raise DelistedError(f"DELISTED_HISTORY_DIFFERS: {t} {r[0]} {f}: {x} vs frozen {float(a[f][i])}")
            ratios.append(r[5] / float(a["adj"][i]))
        if not all(math.isfinite(x) and x > 0 for x in ratios) or max(ratios) / min(ratios) - 1 > ADJ_TOLERANCE:
            raise DelistedError(f"DELISTED_ADJ_BASIS: {t}")
        for r in tail:
            if not all(x > 0 for x in r[1:7]) or r[7] < 0 or r[8] != 1 or not r[3] <= min(r[1], r[4]) <= max(r[1], r[4]) <= r[2]:
                raise DelistedError(f"DELISTED_BAR: {t} {r[0]}")
        if v["filings_window"] != (end, last) or any(not end < x[:10] <= last for x in v["filings_202"]):
            raise DelistedError(f"DELISTED_FILINGS: {t}: the 8-K index must cover ({end}, {last}]")
        out[t] = {"last_session": last, "tail": tail, "adj_scale": float(a["adj"][-1]) / overlap[-1][5],
                  "frozen": a, "frozen_calendar": frozen.calendar,
                  "filings": sorted([*frozen.filings.get(t, []), *v["filings_202"]])}
    return {"names": {t: v["last_session"] for t, v in out.items()}, "registry_sha256": registry["sha256"],
            "pinned": out, "frozen": frozen, "frozen_fingerprint": frozen_fingerprint}


def series(pin: Mapping[str, Any], calendar: Sequence[str]) -> dict[str, np.ndarray]:
    """The pinned arrays on `calendar`: the frozen panel's own values through its end, the registered rows after it
    (adj_close carried onto the frozen scale), an empty row (no dividend, no split) wherever the name has no bar."""
    where = {d: i for i, d in enumerate(pin["frozen_calendar"])}
    tail = {r[0]: r for r in pin["tail"]}
    out = {f: np.full(len(calendar), np.nan) for f in pin["frozen"]}
    out["div"][:], out["split"][:] = 0.0, 1.0
    for j, d in enumerate(calendar):
        if d in where:
            for f in out:
                out[f][j] = pin["frozen"][f][where[d]]
        elif d in tail:
            _, o, h, l, c, adj, v, div, split = tail[d]
            for f, x in (("o", o), ("h", h), ("l", l), ("c", c), ("adj", adj * pin["adj_scale"]), ("v", v),
                         ("div", div), ("split", split)):
                out[f][j] = x
    return out


def gone_by(names: Mapping[str, str], day: str) -> set[str]:
    """The registered names whose last session is before `day`: from that decision day on they take part in nothing
    (questions, Mission stock set, the missing-share denominator). Held or queued names are still checked."""
    return {t for t, last in names.items() if last < day}

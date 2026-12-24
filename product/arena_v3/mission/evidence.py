"""Call log and citable evidence (design harness-v3-mission.md §3.3, §3.4; second-round A2).

Every tool call is one host row in `calls.jsonl` (hash-chained). Only successful research data and derived results
with a valid source chain become citable evidence (`evidence.jsonl`). The evidence id is the digest of what the
evidence says — version, tool, normalized parameters, result digest, category, ticker scope and sources — and never
of operational metadata (time, sequence, session), so the same public query in B, C and D has the same id.

Categories: `single` (facts about the tickers in scope), `batch` (rows keyed by ticker under `/rows/<TICKER>`; a field
path under one row is a fact about that ticker only), `public` (market-wide facts), `derived` (a calculation whose
inputs are all facts; scope = the union of the inputs' scopes), `assumption` (a calculation with at least one
assumed input, at any depth; never satisfies a fact requirement).
"""

from __future__ import annotations

import math
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Mapping, Sequence

from product.arena_v3.status import ChainLedger
from product.arena_v3.store import Store, canonical, sha256_hex

CATEGORIES = ("single", "batch", "public", "derived", "assumption")
# operational metadata of any tool result: never a fact
OPERATIONAL_KEYS = {"offset", "limit", "next_offset", "max_chars", "page", "retrieved_at", "as_of", "computed_at",
                    "window_days", "window", "match_offset", "total_chars", "bars", "png_bytes", "sessions"}
# keys under which a calculation result repeats text or numbers the model supplied rather than computed values
ECHO_KEYS = {"label", "labels", "period", "earlier_period", "later_period", "numerator_period", "denominator_period",
             "unit", "numerator_unit", "denominator_unit", "assumptions", "assumption", "why", "formula", "name",
             "reason", "status", "computed_at", "financial_period", "forward_period", "forward_basis", "inputs",
             "evidence_refs", "assumption_ids", "evidence_fact_ids", "currency", "as_of"}


class EvidenceError(ValueError):
    """A reference the host cannot resolve; message starts with a code."""


# the host's own identities in the two mission inputs: checked at the start and kept in the stored objects, but never
# shown, not even by name - an experiment called "rehearsal" tells the model that the day is a replay (2026-12-24)
HOST_ONLY = ("experiment_version", "data_version", "b_state_sha256")
PATH_HELP = ("write a JSON pointer that starts with / inside that evidence's `result`, for example /rows/24/4 or "
             "/ttm/values/revenue")


def pointer(doc: Any, path: str) -> Any:
    """RFC 6901 JSON pointer ("/rows/BRK.B/ret_20d"); dots in tickers need no escaping. A refusal says how a path is
    written, or what there is at the last level reached: the first real sessions could only guess (2026-12-24)."""
    if not isinstance(path, str) or not path.startswith("/"):
        raise EvidenceError(f"PATH_INVALID: {str(path)[:120]!r}: {PATH_HELP}")
    cur, at = doc, ""
    for raw in path[1:].split("/"):
        key = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(cur, dict) and key in cur and key not in HOST_ONLY:
            cur = cur[key]
        elif isinstance(cur, list) and key.isdigit() and int(key) < len(cur):
            cur = cur[int(key)]
        else:
            here = f"the fields {', '.join([str(k) for k in cur if k not in HOST_ONLY][:40])}" if isinstance(cur, dict) else \
                f"a list of {len(cur)}, numbered from 0" if isinstance(cur, list) else "a single value"
            raise EvidenceError(f"PATH_NOT_FOUND: {path[:120]}: {at or 'the result'} is {here}")
        at += "/" + raw
    return cur


def number_of(value: Any, path: str) -> tuple[str, str | None]:
    """A finite number (or numeric string) at the path, or a {"value", "unit"} cell; returns (decimal text, unit)."""
    unit = None
    if isinstance(value, dict) and "value" in value:
        unit = value.get("unit")
        value = value["value"]
    if isinstance(value, bool) or value is None:
        raise EvidenceError(f"PATH_NOT_NUMERIC: {path}")
    try:
        d = Decimal(str(value))
    except InvalidOperation:
        raise EvidenceError(f"PATH_NOT_NUMERIC: {path}") from None
    if not d.is_finite() or (isinstance(value, float) and not math.isfinite(value)):
        raise EvidenceError(f"PATH_NOT_NUMERIC: {path}")
    return format(d, "f"), unit if isinstance(unit, str) else None


class Registry:
    """Per-attempt call log and evidence registry in the attempt's run directory."""

    def __init__(self, rundir: Path, version: str) -> None:
        self.root = Path(rundir)
        self.version = version
        self.calls = ChainLedger(self.root / "calls.jsonl")
        self.ledger = ChainLedger(self.root / "evidence.jsonl")
        self.objects = Store(self.root / "objects")
        self._bodies: dict[str, dict] = {r["evidence_id"]: r["body"] for r in self.ledger.records()}

    # ------------------------------------------------------------ log
    def record_call(self, tool: str, params: Mapping[str, Any], *, ok: bool, at: str,
                    result: Any = None, error: str | None = None, evidence_id: str | None = None) -> dict:
        row = {"schema": "call/v1", "tool": tool, "params": dict(params), "ok": ok, "at": at,
               "result_sha256": sha256_hex(canonical(result)) if ok else None,
               "error": error, "evidence_id": evidence_id}
        return self.calls.append(row)

    def log_head(self) -> tuple[int, str]:
        return self.calls.head()

    # ------------------------------------------------------------ evidence
    def add(self, tool: str, params: Mapping[str, Any], result: Any, *, category: str,
                 tickers: Sequence[str] = (), sources: Sequence[Mapping[str, Any]] = ()) -> str:
        if category not in CATEGORIES:
            raise EvidenceError(f"CATEGORY_INVALID: {category}")
        result_sha = self.objects.put_json(result)
        body = {"schema": "evidence/v1", "version": self.version, "tool": tool, "params": dict(params),
                "result_sha256": result_sha, "category": category, "tickers": sorted(set(tickers)),
                "sources": [dict(s) for s in sources]}
        eid = sha256_hex(canonical(body))
        if eid not in self._bodies:
            self.ledger.append({"evidence_id": eid, "body": body})
            self._bodies[eid] = body
        return eid

    def body(self, eid: str) -> dict:
        if eid not in self._bodies:
            raise EvidenceError(f"EVIDENCE_UNKNOWN: {eid}")
        return self._bodies[eid]

    def result(self, eid: str) -> Any:
        return self.objects.get_json(self.body(eid)["result_sha256"])

    def resolve(self, ref: str) -> str:
        if ref in self._bodies:
            return ref
        hits = [e for e in self._bodies if isinstance(ref, str) and len(ref) >= 10 and e.startswith(ref)]
        if len(hits) != 1:
            raise EvidenceError(("EVIDENCE_AMBIGUOUS: " if hits else "EVIDENCE_UNKNOWN: ") + str(ref))
        return hits[0]

    def field(self, ref: str, path: str) -> dict[str, Any]:
        """Resolve one numeric input: value, unit, the evidence it came from and the ticker scope it speaks for.
        A calculation's own echoes of what the model supplied (labels, periods, units, assumption text, formulas,
        the inputs list) are never citable numbers, and a batch path must name one row (implementation audit r1
        B13)."""
        eid = self.resolve(ref)
        body = self.body(eid)
        parts = path[1:].split("/") if isinstance(path, str) and path.startswith("/") else []
        # for every tool: a field named like one of the call's own parameters echoes what the model asked for (a
        # page offset, a window, a limit), operational metadata is not a fact, and a calculation's echoes are its
        # inputs (implementation audit r2 B13)
        params = [str(p) for p in (body.get("params") or {})]
        banned = set(params) | OPERATIONAL_KEYS | (ECHO_KEYS if body.get("sources") else set())

        def echo(seg: str) -> bool:                       # a renamed echo: `window_days` for `days` (audit confirm B13)
            return seg in banned or any(len(p) >= 3 and (seg.startswith(p + "_") or seg.endswith("_" + p))
                                        for p in params)
        if any(echo(seg) for seg in parts):
            raise EvidenceError(f"PATH_NOT_CITABLE: {path}")
        value, unit = number_of(pointer(self.result(eid), path), path)
        scope = list(body["tickers"])
        if body["category"] == "batch":
            if not (len(parts) >= 3 and parts[0] == "rows" and parts[1] in body["tickers"]):
                raise EvidenceError(f"BATCH_PATH_NOT_A_ROW: {path}: in a result about many stocks a path is "
                                    "/rows/<TICKER>/<field>; for one stock's price use get_price_history")
            scope = [parts[1]]
        return {"evidence_id": eid, "path": path, "value": value, "unit": unit, "category": body["category"],
                "tickers": scope}

    def derived(self, tool: str, params: Mapping[str, Any], result: Any, inputs: Sequence[Mapping[str, Any]]) -> str:
        """Register a calculation. Any assumed input (directly or through a source) keeps the result an assumption;
        only facts give it a ticker scope."""
        assumed = any(i.get("category") == "assumption" or "assumption" in i for i in inputs)
        tickers = sorted({t for i in inputs if "evidence_id" in i for t in i.get("tickers", [])})
        facts = [i for i in inputs if "evidence_id" in i]
        category = "assumption" if assumed else ("derived" if tickers else ("public" if facts else "assumption"))
        sources = [{k: i[k] for k in ("evidence_id", "path", "value", "unit") if k in i} if "evidence_id" in i
                   else {"assumption": i["assumption"], "why": i.get("why")} for i in inputs]
        return self.add(tool, params, result, category=category, tickers=tickers, sources=sources)

    def context_upto(self, n: int) -> dict[str, dict]:
        """The citable evidence of the first `n` evidence rows only (the frozen prefix of a submission)."""
        return {r["evidence_id"]: {"category": r["body"]["category"], "tickers": r["body"]["tickers"]}
                for r in self.ledger.records()[:n]}

    def context(self, extra: Mapping[str, Mapping[str, Any]] | None = None) -> dict[str, dict]:
        """{evidence_id: {"category", "tickers"}} for validate.Context (this session plus public input evidence)."""
        out = {e: {"category": b["category"], "tickers": b["tickers"]} for e, b in self._bodies.items()}
        out.update({k: dict(v) for k, v in (extra or {}).items()})
        return out

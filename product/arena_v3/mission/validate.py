"""`mission_decision/v1` validation (design harness-v3-mission.md §7; upstream harness-v3.md §5.3).

Pure: the host passes everything the check needs in a `Context`. The result is `ok` or a list of
`{"path", "code"}` errors; a final submission is accepted only when `ok`. The normalized decision expands evidence
references to full ids and appends the system HOLD for every position the model left out (kept apart from the model's
own intents, which are never counted as its judgment).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

SCHEMA = "mission_decision/v1"
ROUTES = ("B", "C", "D")
TOP_KEYS = {"B": {"schema", "scores", "research", "take"},
            "C": {"schema", "scores", "research", "market_view", "positions", "actions"},
            "D": {"schema", "scores", "research", "market_view", "positions", "actions"}}
FORBIDDEN = {"action_id", "route", "route_version", "decision_day", "committed_at", "budget", "attempt_id",
             "experiment_version", "model", "order_id", "reservation_id", "fill_id", "shares", "public_sha256",
             "private_sha256", "prompt_sha256", "usage", "cost"}
STATUSES = ("selected", "rejected", "waiting", "researched_no_decision")
INTENTS = ("HOLD", "REDUCE", "EXIT", "REPLACE", "ADD")
ENTRY_KEYS = {"ticker", "entry_band", "entry_valid_sessions", "valid_until", "price_invalidation", "abandon_facts",
              "horizon_sessions", "risk_fraction", "priority", "reason", "evidence"}
ACTION_KEYS = {
    "BUY": {"ref", "type", "resolves_wait"} | ENTRY_KEYS,
    "ADD": {"ref", "type", "position_id", "resolves_wait"} | ENTRY_KEYS,
    "HEDGE": {"ref", "type", "resolves_wait"} | ENTRY_KEYS,
    "REDUCE": {"ref", "type", "position_id", "reason", "evidence"},
    "EXIT": {"ref", "type", "position_id", "reason", "evidence"},
    "REPLACE": {"ref", "type", "exit_position_id", "buy", "reason", "evidence", "resolves_wait"},
    "WAIT": {"ref", "type", "ticker", "condition", "recheck_on", "resolves_wait"},
    "WAIT_CANCEL": {"ref", "type", "wait_id", "reason"},
    "NO_TRADE": {"ref", "type", "reason"},
}
NEW_RISK = ("BUY", "ADD", "HEDGE", "REPLACE")
FACT = ("single", "batch", "derived", "public")
MAX_TEXT = 2000
MIN_PREFIX = 10


@dataclass(frozen=True)
class Context:
    route: str
    decision_day: str
    sessions_after: Sequence[str]                         # the XNYS sessions after decision_day, at least 10
    questions: Mapping[str, str]                          # question_id -> ticker
    universe: frozenset[str]                              # every ticker a tool may name
    long_ok: frozenset[str]                               # stocks + menu ETFs
    hedge_ok: frozenset[str]                              # menu ETFs
    evidence: Mapping[str, Mapping[str, Any]]             # full id -> {"category", "tickers"}
    candidates: Sequence[str] = ()                        # T0006 cand_ids (route B)
    positions: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)   # id -> {"ticker", "exit_pending"}
    waits: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)       # open WAIT id -> {"ticker", "recheck_on"}


class _Check:
    def __init__(self, ctx: Context):
        self.ctx, self.errors = ctx, []
        self.full = sorted(ctx.evidence)

    def err(self, path: str, code: str) -> None:
        self.errors.append({"path": path, "code": code})

    # ------------------------------------------------------------ scalars
    def text(self, obj: Mapping, key: str, path: str, required: bool = True) -> str | None:
        v = obj.get(key)
        if v is None:
            if required:
                self.err(f"{path}.{key}", "MISSING")
            return None
        if not isinstance(v, str) or not v.strip() or len(v) > MAX_TEXT:
            self.err(f"{path}.{key}", "TEXT_INVALID")
            return None
        return v

    def number(self, obj: Mapping, key: str, path: str, lo: float | None = None, hi: float | None = None,
               lo_open: bool = False, positive: bool = False) -> float | None:
        v = obj.get(key)
        if v is None:
            self.err(f"{path}.{key}", "MISSING")
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            self.err(f"{path}.{key}", "NUMBER_INVALID")
            return None
        if positive and v <= 0:
            self.err(f"{path}.{key}", "NOT_POSITIVE")
            return None
        if lo is not None and (v < lo or (lo_open and v == lo)) or hi is not None and v > hi:
            self.err(f"{path}.{key}", "OUT_OF_RANGE")
            return None
        return float(v)

    def integer(self, obj: Mapping, key: str, path: str, lo: int, hi: int) -> int | None:
        v = obj.get(key)
        if isinstance(v, bool) or not isinstance(v, int):
            self.err(f"{path}.{key}", "MISSING" if v is None else "INTEGER_INVALID")
            return None
        if not lo <= v <= hi:
            self.err(f"{path}.{key}", "OUT_OF_RANGE")
            return None
        return v

    def session(self, obj: Mapping, key: str, path: str, within: int) -> str | None:
        v = obj.get(key)
        if not isinstance(v, str):
            self.err(f"{path}.{key}", "MISSING" if v is None else "DATE_INVALID")
            return None
        if v not in list(self.ctx.sessions_after)[:within]:
            self.err(f"{path}.{key}", "NOT_A_SESSION_IN_RANGE")
            return None
        return v

    def keys(self, obj: Any, allowed: set[str], path: str) -> bool:
        if not isinstance(obj, dict):
            self.err(path, "NOT_AN_OBJECT")
            return False
        for k in obj:
            if k in FORBIDDEN:
                self.err(f"{path}.{k}", "FIELD_FORBIDDEN")
            elif k not in allowed:
                self.err(f"{path}.{k}", "FIELD_UNKNOWN")
        return True

    def listed(self, obj: Mapping, key: str, path: str, required: bool = True) -> list:
        v = obj.get(key)
        if v is None:
            if required:
                self.err(f"{path}.{key}" if path else key, "MISSING")
            return []
        if not isinstance(v, list):
            self.err(f"{path}.{key}" if path else key, "NOT_A_LIST")
            return []
        return v

    # ------------------------------------------------------------ evidence
    def resolve(self, ref: Any, path: str) -> str | None:
        if not isinstance(ref, str) or len(ref) < MIN_PREFIX:
            self.err(path, "EVIDENCE_INVALID")
            return None
        if ref in self.ctx.evidence:
            return ref
        hits = [f for f in self.full if f.startswith(ref)]
        if not hits:
            self.err(path, "EVIDENCE_UNKNOWN")
            return None
        if len(hits) > 1:
            self.err(path, "EVIDENCE_AMBIGUOUS")
            return None
        return hits[0]

    def evidence(self, obj: dict, path: str, ticker: str | None, required: bool = True) -> None:
        refs = self.listed(obj, "evidence", path, required)
        if required and obj.get("evidence") is not None and not refs:
            self.err(f"{path}.evidence", "EVIDENCE_EMPTY")
        full = []
        for j, ref in enumerate(refs):
            f = self.resolve(ref, f"{path}.evidence[{j}]")
            if f:
                full.append(f)
        if "evidence" in obj and isinstance(obj["evidence"], list):
            obj["evidence"] = full if len(full) == len(refs) else obj["evidence"]
        if full and ticker is not None:
            facts = [f for f in full if self.ctx.evidence[f].get("category") in FACT and (
                self.ctx.evidence[f].get("category") == "public" or ticker in self.ctx.evidence[f].get("tickers", ()))]
            if not facts:
                self.err(f"{path}.evidence", "NO_FACT_FOR_TICKER")

    # ------------------------------------------------------------ sections
    def scores(self, d: dict) -> None:
        seen: set[str] = set()
        for i, s in enumerate(self.listed(d, "scores", "")):
            path = f"scores[{i}]"
            if not self.keys(s, {"question_id", "p", "reason", "evidence"}, path):
                continue
            q = s.get("question_id")
            if q not in self.ctx.questions:
                self.err(f"{path}.question_id", "QUESTION_UNKNOWN")
                q = None
            elif q in seen:
                self.err(f"{path}.question_id", "QUESTION_DUPLICATE")
            seen.add(q) if q else None
            self.number(s, "p", path, 0.0, 1.0)
            self.text(s, "reason", path)
            self.evidence(s, path, self.ctx.questions.get(q) if q else None)
        for q in sorted(set(self.ctx.questions) - seen):
            self.err("scores", f"QUESTION_MISSING: {q}")

    def research(self, d: dict) -> None:
        seen: set[str] = set()
        for i, r in enumerate(self.listed(d, "research", "", required=False)):
            path = f"research[{i}]"
            if not self.keys(r, {"ticker", "p", "status"}, path):
                continue
            t = r.get("ticker")
            if t not in self.ctx.universe:
                self.err(f"{path}.ticker", "OUT_OF_UNIVERSE")
            elif t in seen:
                self.err(f"{path}.ticker", "TICKER_DUPLICATE")
            seen.add(t)
            if r.get("p") is not None:
                self.number(r, "p", path, 0.0, 1.0)
            if r.get("status") not in STATUSES:
                self.err(f"{path}.status", "STATUS_INVALID")

    def take(self, d: dict) -> None:
        seen: set[str] = set()
        for i, t in enumerate(self.listed(d, "take", "")):
            path = f"take[{i}]"
            if not self.keys(t, {"cand_id", "take", "reason", "evidence"}, path):
                continue
            c = t.get("cand_id")
            if c not in self.ctx.candidates:
                self.err(f"{path}.cand_id", "CANDIDATE_UNKNOWN")
            elif c in seen:
                self.err(f"{path}.cand_id", "CANDIDATE_DUPLICATE")
            seen.add(c)
            if not isinstance(t.get("take"), bool):
                self.err(f"{path}.take", "BOOL_INVALID")
            self.text(t, "reason", path)
            if t.get("evidence") is not None:
                self.evidence(t, path, None, required=False)
        for c in sorted(set(self.ctx.candidates) - seen):
            self.err("take", f"CANDIDATE_MISSING: {c}")

    def entry(self, a: dict, path: str, kind: str) -> None:
        t = a.get("ticker")
        if kind == "ADD":
            pos = self.ctx.positions.get(a.get("position_id"))
            if pos is None:
                self.err(f"{path}.position_id", "POSITION_UNKNOWN")
            elif t != pos.get("ticker"):
                self.err(f"{path}.ticker", "TICKER_NOT_THE_POSITION")
        allowed = self.ctx.hedge_ok if kind == "HEDGE" else self.ctx.long_ok
        if t not in allowed:
            self.err(f"{path}.ticker", "OUT_OF_UNIVERSE" if t not in self.ctx.universe else "TICKER_NOT_ALLOWED")
        band = a.get("entry_band")
        lo = hi = None
        if (not isinstance(band, list) or len(band) != 2
                or any(isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x) or x <= 0
                       for x in band)):
            self.err(f"{path}.entry_band", "BAND_INVALID")
        elif band[0] > band[1]:
            self.err(f"{path}.entry_band", "BAND_INVERTED")
        else:
            lo, hi = float(band[0]), float(band[1])
        self.integer(a, "entry_valid_sessions", path, 1, 5)
        self.session(a, "valid_until", path, 5)
        inv = self.number(a, "price_invalidation", path, positive=True)
        if inv is not None and lo is not None:
            if kind == "HEDGE" and not inv > hi:
                self.err(f"{path}.price_invalidation", "INVALIDATION_WRONG_SIDE")
            if kind != "HEDGE" and not inv < lo:
                self.err(f"{path}.price_invalidation", "INVALIDATION_WRONG_SIDE")
        facts = self.listed(a, "abandon_facts", path)
        if facts and not all(isinstance(x, str) and x.strip() and len(x) <= MAX_TEXT for x in facts):
            self.err(f"{path}.abandon_facts", "TEXT_INVALID")
        self.integer(a, "horizon_sessions", path, 1, 120)
        self.number(a, "risk_fraction", path, 0.0, 0.015, lo_open=True)
        self.number(a, "priority", path)
        self.text(a, "reason", path)
        self.evidence(a, path, t if isinstance(t, str) else None)

    def actions(self, d: dict) -> list[dict]:
        acts = self.listed(d, "actions", "", required=False)
        refs: set[str] = set()
        out = []
        for i, a in enumerate(acts):
            path = f"actions[{i}]"
            kind = a.get("type") if isinstance(a, dict) else None
            if kind not in ACTION_KEYS:
                self.err(f"{path}.type", "ACTION_TYPE_INVALID")
                continue
            if not self.keys(a, ACTION_KEYS[kind], path):
                continue
            ref = a.get("ref")
            if not isinstance(ref, str) or not ref.strip() or len(ref) > 40:
                self.err(f"{path}.ref", "REF_INVALID")
            elif ref in refs:
                self.err(f"{path}.ref", "REF_DUPLICATE")
            refs.add(ref)
            if kind in ("BUY", "ADD", "HEDGE"):
                self.entry(a, path, kind)
            elif kind in ("REDUCE", "EXIT"):
                pos = self.ctx.positions.get(a.get("position_id"))
                if pos is None:
                    self.err(f"{path}.position_id", "POSITION_UNKNOWN")
                self.text(a, "reason", path)
                self.evidence(a, path, pos.get("ticker") if pos else None)
            elif kind == "REPLACE":
                if a.get("exit_position_id") not in self.ctx.positions:
                    self.err(f"{path}.exit_position_id", "POSITION_UNKNOWN")
                buy = a.get("buy")
                if self.keys(buy, ENTRY_KEYS, f"{path}.buy"):
                    self.entry(buy, f"{path}.buy", "BUY")
                self.text(a, "reason", path)
                self.evidence(a, path, None, required=False)
            elif kind == "WAIT":
                if a.get("ticker") not in self.ctx.universe:
                    self.err(f"{path}.ticker", "OUT_OF_UNIVERSE")
                self.text(a, "condition", path)
                self.session(a, "recheck_on", path, 10)
            elif kind == "WAIT_CANCEL":
                if a.get("wait_id") not in self.ctx.waits:
                    self.err(f"{path}.wait_id", "WAIT_UNKNOWN")
                self.text(a, "reason", path)
            else:
                self.text(a, "reason", path)
            w = a.get("resolves_wait")
            if w is not None and w not in self.ctx.waits:
                self.err(f"{path}.resolves_wait", "WAIT_UNKNOWN")
            out.append(a)
        return out

    def conflicts(self, d: dict, acts: list[dict]) -> list[dict]:
        kinds = [a["type"] for a in acts]
        if "NO_TRADE" in kinds and any(k in NEW_RISK for k in kinds):
            self.err("actions", "NO_TRADE_WITH_NEW_ORDERS")
        if kinds.count("NO_TRADE") > 1:
            self.err("actions", "NO_TRADE_DUPLICATE")
        active: dict[str, list[str]] = {}
        for a in acts:
            pid = a.get("exit_position_id") if a["type"] == "REPLACE" else a.get("position_id")
            if a["type"] in ("REDUCE", "EXIT", "ADD", "REPLACE") and pid in self.ctx.positions:
                active.setdefault(pid, []).append(a["type"])
        for pid, ks in sorted(active.items()):
            if len(ks) > 1:
                self.err("actions", f"POSITION_CONFLICT: {pid}")
            if self.ctx.positions[pid].get("exit_pending") and set(ks) & {"REDUCE", "EXIT", "REPLACE"}:
                self.err("actions", f"EXIT_ALREADY_PENDING: {pid}")
        resolved: dict[str, int] = {}
        for a in acts:
            if a.get("resolves_wait"):
                resolved[a["resolves_wait"]] = resolved.get(a["resolves_wait"], 0) + 1
            if a["type"] == "WAIT_CANCEL" and a.get("wait_id") in self.ctx.waits:
                resolved[a["wait_id"]] = resolved.get(a["wait_id"], 0) + 1
        for w, n in sorted(resolved.items()):
            if n > 1:
                self.err("actions", f"WAIT_RESOLVED_TWICE: {w}")
        open_by_ticker = {}
        for w, info in self.ctx.waits.items():
            open_by_ticker.setdefault(info.get("ticker"), []).append(w)
        for i, a in enumerate(acts):
            if a["type"] == "WAIT" and a.get("ticker") in open_by_ticker and not a.get("resolves_wait"):
                self.err(f"actions[{i}]", "WAIT_UNLINKED")          # a new record may not erase an open one
        # positions[]: one intent each, consistent with the actions; missing ones get a system HOLD
        intents: dict[str, str] = {}
        for i, p in enumerate(self.listed(d, "positions", "", required=False)):
            path = f"positions[{i}]"
            if not self.keys(p, {"position_id", "intent", "reason", "evidence", "next_check"}, path):
                continue
            pid = p.get("position_id")
            if pid not in self.ctx.positions:
                self.err(f"{path}.position_id", "POSITION_UNKNOWN")
                continue
            if pid in intents:
                self.err(f"{path}.position_id", "POSITION_DUPLICATE")
                continue
            if p.get("intent") not in INTENTS:
                self.err(f"{path}.intent", "INTENT_INVALID")
                continue
            intents[pid] = p["intent"]
            self.text(p, "reason", path)
            self.evidence(p, path, self.ctx.positions[pid].get("ticker"))
            if p.get("next_check") is not None:
                self.session(p, "next_check", path, 120)
        for pid in sorted(set(intents) | set(active)):
            want = intents.get(pid, "HOLD")
            got = active.get(pid, [])
            if (want == "HOLD" and got) or (want != "HOLD" and got != [want]):
                self.err("positions", f"INTENT_ACTION_MISMATCH: {pid}")
        return [{"position_id": pid, "intent": "HOLD", "system": True}
                for pid in sorted(set(self.ctx.positions) - set(intents))]


def validate(decision: Any, ctx: Context) -> dict[str, Any]:
    """{"ok", "errors", "normalized"}; the input is not modified."""
    import copy
    if ctx.route not in ROUTES:
        raise ValueError(f"ROUTE_INVALID: {ctx.route}")
    c = _Check(ctx)
    d = copy.deepcopy(decision)
    if not c.keys(d, TOP_KEYS[ctx.route], "decision"):
        return {"ok": False, "errors": c.errors, "normalized": None}
    if d.get("schema") != SCHEMA:
        c.err("schema", "SCHEMA_INVALID")
    system_holds: list[dict] = []
    try:
        c.scores(d)
        c.research(d)
        if ctx.route == "B":
            c.take(d)
        else:
            if ctx.route == "C":
                c.text(d, "market_view", "decision")
            elif d.get("market_view") is not None:
                c.text(d, "market_view", "decision")
            acts = c.actions(d)
            system_holds = c.conflicts(d, acts)
    except (TypeError, AttributeError, KeyError) as exc:
        # a value of the wrong type (an unhashable id, a list where a mapping belongs) is a field error the model
        # can fix, never a crash of the validator (implementation audit r1 A3)
        c.err("decision", f"TYPE_INVALID: {type(exc).__name__}")
    ok = not c.errors
    normalized = None
    if ok:
        normalized = dict(d, system_holds=system_holds) if ctx.route != "B" else d
    return {"ok": ok, "errors": c.errors, "normalized": normalized}

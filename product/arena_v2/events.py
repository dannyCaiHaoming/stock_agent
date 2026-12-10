"""Deterministic event detection and the position input package (design harness-v2-llm-events.md 2.1-2.2).

Only information strictly before the decision session's actual close, and new since the previous session's close,
can trigger a model call. No trigger -> no call (the shadow keeps the mechanical action).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Mapping, Protocol, Sequence

from product.arena import clock

NEGATIVE_FORMS = ("NT 10-Q", "NT 10-K", "NT 10-Q/A", "NT 10-K/A")
NEGATIVE_ITEMS = ("4.01", "4.02", "1.03", "3.01", "2.06")
GUIDANCE_ITEMS = ("2.02", "7.01")
TEXT_CHARS = 8000
WINNER_R = 1.5


class Fetch(Protocol):
    def filings(self, ticker: str, as_of: str) -> list[dict]: ...      # accession, form, items_8k, published_at
    def filing_text(self, ticker: str, accession: str, form: str, as_of: str) -> dict: ...   # text, published_at
    def estimate_down(self, ticker: str, since: str, as_of: str) -> dict | None: ...   # {eps_pct, before, after}
    def news(self, ticker: str, as_of: str) -> list[dict]: ...


class LiveFetch:
    """Point-in-time data through the stock-data layer (`as_of` = the decision close)."""

    def filings(self, ticker: str, as_of: str) -> list[dict]:
        from product.mcp import data_tools
        r = data_tools.list_filings(ticker, forms=["8-K", "8-K/A", "NT 10-Q", "NT 10-K", "NT 10-Q/A", "NT 10-K/A"],
                                    limit=20, as_of=as_of)
        return [dict(zip(r["columns"], row)) for row in r["rows"]]

    def filing_text(self, ticker: str, accession: str, form: str, as_of: str) -> dict:
        """Main document; for an 8-K, the EX-99.1 exhibit (where results and guidance usually are) comes first."""
        from product.mcp import data_tools
        r = data_tools.get_filing_text(ticker, accession=accession, form=form, section="full_text",
                                       max_chars=TEXT_CHARS, as_of=as_of)
        text, when = r.get("text", ""), r["provenance"]["published_at"]
        if form.upper().startswith("8-K"):
            try:
                docs = data_tools.list_filing_documents(ticker, accession=accession, as_of=as_of)
                ex = [row for row in docs["rows"] if row[0] == "EX-99.1" and row[4]]
                if ex:
                    e = data_tools.get_filing_text(ticker, accession=accession, form=form, section="full_text",
                                                   document=ex[0][2], max_chars=TEXT_CHARS * 2, as_of=as_of)
                    text = "[EX-99.1] " + e.get("text", "") + "\n[8-K main document] " + text
            except Exception:                         # noqa: BLE001 - the main document stays
                pass
        return {"text": text, "published_at": when}

    def estimate_down(self, ticker: str, since: str, as_of: str) -> dict | None:
        return None                                   # archive covers too few names before 2026-12; see design 2.1

    def news(self, ticker: str, as_of: str) -> list[dict]:
        from product.mcp import context_tools
        r = context_tools.get_news_history(ticker, days=10, as_of=as_of)
        return [dict(zip(r["columns"], row)) for row in r["rows"]]


def _items(row: Mapping[str, Any]) -> list[str]:
    return [x.strip() for x in str(row.get("items_8k") or row.get("items") or "").split(",") if x.strip()]


def _when(text: Any) -> datetime | None:
    """A verifiable instant: clock time and explicit zone required (a bare date would read as midnight UTC)."""
    from product.arena_v2.engine import explicit_utc
    if not text or not explicit_utc(str(text)):
        return None
    return clock.parse_utc(str(text))


def classify_filing(row: Mapping[str, Any]) -> str | None:
    form = str(row.get("form") or "").upper()
    if form in NEGATIVE_FORMS:
        return "NEGATIVE_FILING"
    items = _items(row)
    if any(i in NEGATIVE_ITEMS for i in items):
        return "NEGATIVE_FILING"
    if form.startswith("8-K") and any(i in GUIDANCE_ITEMS for i in items):
        return "EARNINGS_OR_GUIDANCE"
    return None


def detect(position: Mapping[str, Any], prev_close: datetime, close_at: datetime, fetch: Fetch) -> dict[str, Any]:
    """Triggers for one held position at a decision close (design 2.1, version 2). `position` is a shadow
    day-record position plus unrealized_R, pending and is_etf. Mutually exclusive, in this order:
    a forced (or any non-protectable) pending exit -> nothing; a pending close stop / plugin exit -> FOLLOW without a
    call when a negative trigger is present, else WINNER_AT_RISK if up >= 1.5R and never protected, else nothing;
    no pending exit -> negative / earnings triggers with HOLD, REDUCE, EXIT (default HOLD)."""
    pending = position.get("pending") or ""
    if pending and not (pending == "stop_close" or pending.startswith("manage:")):
        return {"triggers": [], "allowed": [], "default": None, "skip": "pending_hard", "data_errors": []}
    tk = position["ticker"]
    as_of = clock.to_ms(close_at)
    found, errors = [], []
    if not position.get("is_etf"):
        try:
            rows = fetch.filings(tk, as_of)
        except Exception as exc:                      # noqa: BLE001 - a data gap is recorded, not fatal
            rows, errors = [], [f"filings: {type(exc).__name__}"]
        for r in rows:
            when = r.get("published_at")
            t = _when(when)
            if t is None or not (prev_close <= t < close_at):
                continue
            kind = classify_filing(r)
            if kind:
                found.append({"trigger": kind, "accession": r.get("accession"), "form": r.get("form"),
                              "items": _items(r), "available_at": when})
        try:
            est = fetch.estimate_down(tk, clock.to_ms(prev_close), as_of)
        except Exception as exc:                      # noqa: BLE001
            est, errors = None, errors + [f"estimates: {type(exc).__name__}"]
        if est:
            found.append({"trigger": "ESTIMATE_DOWN", **est})
    negative = [f for f in found if f["trigger"] in ("NEGATIVE_FILING", "ESTIMATE_DOWN")]
    if pending:
        if negative:
            return {"triggers": found, "allowed": [], "default": "FOLLOW", "skip": "negative_with_pending_exit",
                    "data_errors": errors}
        if (position.get("unrealized_R") or 0.0) >= WINNER_R and not position.get("protected"):
            # same-day earnings / guidance filings stay in the fact area so the model sees positive facts too
            ctx_facts = [f for f in found if f["trigger"] == "EARNINGS_OR_GUIDANCE"]
            return {"triggers": [{"trigger": "WINNER_AT_RISK", "pending": pending}] + ctx_facts,
                    "allowed": ["FOLLOW", "PROTECT_WINNER"], "default": "FOLLOW", "skip": None, "data_errors": errors}
        return {"triggers": [], "allowed": [], "default": None, "skip": "pending_exit", "data_errors": errors}
    if found:
        return {"triggers": found, "allowed": ["HOLD", "REDUCE", "EXIT"], "default": "HOLD", "skip": None,
                "data_errors": errors}
    return {"triggers": [], "allowed": [], "default": None, "skip": "no_new_fact", "data_errors": errors}


def build_package(position: Mapping[str, Any], det: Mapping[str, Any], market: Mapping[str, Any],
                  close_at: datetime, fetch: Fetch, decision_day: str) -> dict[str, Any]:
    """Step 1: non-price facts (filing texts, estimate changes, news titles before the close). Step 2: position and
    price. Every external item must be strictly before the close."""
    as_of = clock.to_ms(close_at)
    facts, rejected, errors = [], 0, list(det.get("data_errors") or [])
    for f in det["triggers"]:
        if f["trigger"] in ("NEGATIVE_FILING", "EARNINGS_OR_GUIDANCE"):
            try:
                t = fetch.filing_text(position["ticker"], f["accession"], f["form"], as_of)
            except Exception as exc:                  # noqa: BLE001 - the listing's own (checked) time still stands
                errors.append(f"filing_text: {type(exc).__name__}")
                facts.append({"kind": f["form"], "items": f["items"], "available_at": f["available_at"],
                              "text": None})
                continue
            when = t.get("published_at")
            tw = _when(when)
            if tw is None or not tw < close_at:
                rejected += 1                         # unverifiable or after the close: never a fact
                continue
            text = str(t.get("text", ""))
            facts.append({"kind": f["form"], "items": f["items"], "available_at": when,
                          "text": text[:TEXT_CHARS], "truncated": len(text) > TEXT_CHARS})
        elif f["trigger"] == "ESTIMATE_DOWN":
            facts.append({"kind": "estimate_change", **{k: v for k, v in f.items() if k != "trigger"}})
    try:
        news = fetch.news(position["ticker"], as_of)
    except Exception as exc:                          # noqa: BLE001
        news, errors = [], errors + [f"news: {type(exc).__name__}"]
    for n in news[:15]:
        when = n.get("seen_at")
        tw = _when(when)
        if tw is not None and tw < close_at:
            facts.append({"kind": "news", "available_at": when, "domain": n.get("domain"), "title": n.get("title")})
        else:
            rejected += 1
    pkg = {"position_id": position["signal_id"], "decision_day": decision_day, "close_utc": as_of,
           "triggers": [f["trigger"] for f in det["triggers"]], "allowed": det["allowed"], "default": det["default"],
           "facts": facts,
           "position": {k: position.get(k) for k in ("ticker", "side", "shares", "open_px", "entry_day", "stop",
                                                    "hard", "held", "last_px", "unrealized_R", "mfe_R", "pending",
                                                    "sector")},
           "market": dict(market), "rejected_after_decision": rejected, "data_errors": errors}
    pkg["input_sha256"] = sha(pkg)
    return pkg


def sha(pkg: Mapping[str, Any]) -> str:
    body = {k: v for k, v in pkg.items() if k != "input_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def render(pkg: Mapping[str, Any]) -> str:
    return json.dumps({"decision_day": pkg["decision_day"], "decision_close_utc": pkg["close_utc"],
                       "allowed_actions": pkg["allowed"], "triggers": pkg["triggers"],
                       "step1_non_price_facts": pkg["facts"],
                       "step2_position_and_price": {"position": pkg["position"], "market": pkg["market"]},
                       "data_gaps": pkg["data_errors"]}, ensure_ascii=False, indent=1, default=str)

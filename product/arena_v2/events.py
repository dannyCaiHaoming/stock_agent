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
ESTIMATE_DROP = 0.03                 # next fiscal year EPS consensus down >= 3% against the baseline (design 2.1)


class Fetch(Protocol):
    def filings(self, ticker: str, as_of: str) -> list[dict]: ...      # accession, form, items_8k, published_at
    def filing_text(self, ticker: str, accession: str, form: str, as_of: str) -> dict: ...   # text, published_at
    def estimates(self, ticker: str, as_of: str) -> list[dict]: ...   # archive snapshots retrieved before as_of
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

    def estimates(self, ticker: str, as_of: str) -> list[dict]:
        """Snapshots of the local consensus archive retrieved strictly before `as_of`: retrieved_at and, per fiscal
        period, (period label, end date, EPS average). Matching later uses (kind, end date), never the label."""
        from product.mcp import context_state_tools as cst
        cut = clock.parse_utc(as_of)
        root = cst._history_dir() / "estimates"
        out = []
        for path in sorted(root.glob("*.jsonl")) if root.is_dir() else []:
            rows, bad = cst._read_jsonl_counting(path)
            if bad:                               # a damaged source is unknown, never "no downgrade" (D9)
                raise RuntimeError(f"ESTIMATES_ARCHIVE_CORRUPT: {path.name} has {bad} unreadable rows")
            for row in rows:
                if row.get("ticker") != ticker.upper() or not isinstance(row.get("estimates"), list):
                    continue
                t = _when(row.get("retrieved_at"))
                if t is None or not t < cut:
                    continue
                out.append({"retrieved_at": row["retrieved_at"], "raw_content_hash": row.get("raw_content_hash"),
                            "periods": [{"period": e.get("period"), "end_date": e.get("end_date"),
                                         "eps_avg": (e.get("eps_estimate") or {}).get("avg")}
                                        for e in row["estimates"] if isinstance(e, dict)]})
        return sorted(out, key=lambda x: clock.parse_utc(x["retrieved_at"]))

    def news(self, ticker: str, as_of: str) -> list[dict]:
        """GDELT seen_at is a UTC minute without a zone by construction (product/mcp/context_tools.py): mark it."""
        from product.mcp import context_tools
        r = context_tools.get_news_history(ticker, days=10, as_of=as_of)
        return [utc_seen(dict(zip(r["columns"], row))) for row in r["rows"]]


def utc_seen(item: dict) -> dict:
    v = item.get("seen_at")
    if isinstance(v, str) and len(v) == 16 and v[10] == "T":
        item = dict(item, seen_at=v + ":00Z")
    return item


def _eps(snap: Mapping[str, Any], end_date: str) -> float | None:
    for p in snap.get("periods") or []:
        if str(p.get("period", "")).endswith("y") and p.get("end_date") == end_date and \
                isinstance(p.get("eps_avg"), (int, float)):
            return float(p["eps_avg"])
    return None


def _plus1y(snap: Mapping[str, Any]) -> str | None:
    return next((p.get("end_date") for p in snap.get("periods") or [] if p.get("period") == "+1y"), None)


def estimate_trigger(snaps: Sequence[Mapping[str, Any]], *, entry_close: datetime, prev_close: datetime,
                     close_at: datetime, baseline: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """ESTIMATE_DOWN (design 2.1, hardening D9). The tracked period is the next fiscal year (+1y) of the newest
    snapshot. Baseline = the last trigger's snapshot of this position (restored from the action ledger) while it is
    for that period, else the first snapshot for that period retrieved at or after the entry decision close (and
    after the old baseline: a fiscal-year roll starts a new baseline). Only a snapshot retrieved in [previous decision
    close, this close) can trigger; the drop of >= 3% of |baseline| is compared in decimal (no float edge)."""
    from decimal import Decimal
    seen = sorted(((t, s) for s in snaps if (t := _when(s.get("retrieved_at"))) is not None and t < close_at),
                  key=lambda x: x[0])
    new = [(t, s) for t, s in seen if prev_close <= t]
    if not new:
        return None
    t_new, latest = new[-1]
    target = _plus1y(latest)
    if not target:
        return None
    base = dict(baseline, source="last_trigger") if baseline and baseline.get("end_date") == target else None
    if base is None:
        floor = entry_close
        if baseline and _when(baseline.get("retrieved_at")) is not None:
            floor = max(floor, _when(baseline.get("retrieved_at")))
        first = next(((t, s) for t, s in seen if t >= floor and _plus1y(s) == target and
                      _eps(s, target) is not None), None)
        if first is None or first[0] >= t_new:
            return None
        base = {"retrieved_at": first[1]["retrieved_at"], "end_date": target, "eps_avg": _eps(first[1], target),
                "source": "entry" if not baseline else "fiscal_roll"}
    bt = _when(base.get("retrieved_at"))
    if bt is None or not isinstance(base.get("eps_avg"), (int, float)) or base["eps_avg"] == 0 or t_new <= bt:
        return None
    eps = _eps(latest, target)
    if eps is None:
        return None
    b, a = Decimal(str(base["eps_avg"])), Decimal(str(eps))
    if (a - b) > -Decimal(str(ESTIMATE_DROP)) * abs(b):
        return None
    return {"trigger": "ESTIMATE_DOWN", "eps_pct": float(round((a - b) / abs(b) * 100, 4)), "before": base,
            "after": {"retrieved_at": latest["retrieved_at"], "end_date": target, "eps_avg": eps},
            "available_at": latest["retrieved_at"]}


def entry_close(entry_day: str) -> datetime:
    """The close of the decision session before the entry fill (the position exists from that decision on)."""
    from datetime import date, timedelta
    cal, early = clock.sessions((date.fromisoformat(entry_day) - timedelta(days=12)).isoformat(), entry_day)
    prev = cal[-2] if len(cal) >= 2 and cal[-1] == entry_day else cal[-1]
    return clock.close_utc(prev, early)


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
        est = None
        if position.get("entry_day") or position.get("estimate_baseline"):
            try:
                snaps = fetch.estimates(tk, as_of)
            except Exception as exc:                  # noqa: BLE001
                snaps, errors = [], errors + [f"estimates: {type(exc).__name__}"]
            entry = position.get("entry_day")
            est = estimate_trigger(snaps, entry_close=entry_close(entry) if entry else close_at,
                                   prev_close=prev_close, close_at=close_at,
                                   baseline=position.get("estimate_baseline"))
        if est:
            found.append(est)
    if errors:                                        # a negative source is unknown: no call; retried before the
        return {"triggers": found, "allowed": [], "default": "FOLLOW" if pending else "HOLD",
                "skip": "negative_source_unavailable",
                "data_errors": errors}                # open, MISSED (mechanical action) after it (hardening D9)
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


class StrictVetoFetch:
    """The v1 entry-veto package reads times with clock.parse_utc, which takes a bare date as midnight UTC and a time
    without a zone as UTC. In front of it (hardening D9): GDELT minutes are marked UTC, and every filing, filing text or
    news item whose time has no clock time and explicit zone is replaced by an unverifiable time, which the package
    counts as rejected instead of using it."""

    def __init__(self, inner: Any):
        self.inner = inner

    @staticmethod
    def _checked(item: dict, key: str) -> dict:
        return item if _when(item.get(key)) is not None else dict(item, **{key: None})

    def filings(self, ticker: str, as_of: str) -> list[dict]:
        return [self._checked(dict(r), "published_at") for r in self.inner.filings(ticker, as_of)]

    def filing_text(self, ticker: str, accession: str, as_of: str) -> dict:
        return self._checked(dict(self.inner.filing_text(ticker, accession, as_of)), "published_at")

    def news(self, ticker: str, as_of: str) -> list[dict]:
        return [self._checked(utc_seen(dict(n)), "seen_at") for n in self.inner.news(ticker, as_of)]

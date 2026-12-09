"""LLM input package (design harness-llm.md 2.4).

Built by code only; the model sees nothing else. Two kinds of content, two rules:
- external disclosures and news versions: kept only if their availability time is strictly before the session's
  actual XNYS close (an 8-K accepted exactly at the close belongs to the next session, as in the frozen data layer);
  every item carries its source and availability time, items without a verifiable time are dropped;
- market data and the order: taken only from the readiness-checked panel of that session and the shadow account's
  queue built from it, stamped with the trading day (they form at or after the close by construction).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Any, Mapping, Protocol

from product.arena import clock
from product.harness.data import Panel

MAX_NEWS = 20
TEXT_CHARS = 3000


class Fetch(Protocol):
    def filings(self, ticker: str, as_of: str) -> list[dict]: ...      # {accession, form, items, published_at}
    def filing_text(self, ticker: str, accession: str, as_of: str) -> dict: ...   # {text, published_at}
    def news(self, ticker: str, as_of: str) -> list[dict]: ...         # {seen_at, domain, title}


class LiveFetch:
    """Point-in-time data through the stock-data layer (`as_of` = the decision close)."""

    def filings(self, ticker: str, as_of: str) -> list[dict]:
        from product.mcp import data_tools
        r = data_tools.list_filings(ticker, forms=["8-K", "8-K/A"], limit=20, as_of=as_of)
        cols = r["columns"]
        return [dict(zip(cols, row)) for row in r["rows"]]

    def filing_text(self, ticker: str, accession: str, as_of: str) -> dict:
        from product.mcp import data_tools
        r = data_tools.get_filing_text(ticker, accession=accession, form="8-K", section="full_text",
                                       max_chars=TEXT_CHARS, as_of=as_of)
        return {"text": r.get("text", ""), "published_at": r["provenance"]["published_at"]}

    def news(self, ticker: str, as_of: str) -> list[dict]:
        from product.mcp import context_tools
        r = context_tools.get_news_history(ticker, days=30, as_of=as_of)
        return [dict(zip(r["columns"], row)) for row in r["rows"]]


def _closes(panel: Panel, ticker: str, i: int, n: int = 21) -> list[float] | None:
    a = panel.data.get(ticker)
    if a is None:
        return None
    lo = max(0, i - n + 1)
    return [round(float(x), 4) for x in a["c"][lo:i + 1]]


def build(order: Mapping[str, Any], panel: Panel, i: int, close_at: datetime, fetch: Fetch) -> dict[str, Any]:
    """Input package for one pending opening order decided on session i (panel.calendar[i])."""
    day = panel.calendar[i]
    ticker = order["ticker"]
    is_etf = ticker in panel.etfs
    as_of = clock.to_ms(close_at)
    external, rejected, errors = [], 0, []

    def keep(item: dict) -> None:
        nonlocal rejected
        when = item.get("available_at")
        try:
            ok = when is not None and clock.parse_utc(when) < close_at
        except ValueError:
            ok = False
        if ok:
            external.append(item)
        else:
            rejected += 1                  # INPUT_AFTER_DECISION (or no verifiable time)

    if not is_etf:
        try:
            rows = fetch.filings(ticker, as_of)
        except Exception as exc:          # noqa: BLE001 - a data gap is recorded, not fatal
            rows, errors = [], errors + [f"filings: {type(exc).__name__}"]
        for r in rows[:10]:
            keep({"kind": "8-K", "accession": r.get("accession"), "items": r.get("items_8k") or r.get("items"),
                  "available_at": r.get("published_at")})
        earnings = [r for r in rows if "2.02" in str(r.get("items_8k") or r.get("items") or "")]
        if earnings:
            acc = earnings[0].get("accession")
            try:
                t = fetch.filing_text(ticker, acc, as_of)
                keep({"kind": "8-K text", "accession": acc, "available_at": t.get("published_at"),
                      "text": str(t.get("text", ""))[:TEXT_CHARS]})
            except Exception as exc:      # noqa: BLE001
                errors.append(f"filing_text: {type(exc).__name__}")
        try:
            news = fetch.news(ticker, as_of)
        except Exception as exc:          # noqa: BLE001
            news, errors = [], errors + [f"news: {type(exc).__name__}"]
        for n in news[:MAX_NEWS]:
            keep({"kind": "news", "available_at": n.get("seen_at"), "domain": n.get("domain"),
                  "title": n.get("title")})
    sector = panel.sector.get(ticker, "SPY")
    market = {"trading_day": day, "ticker_closes_21d": _closes(panel, ticker, i),
              "sector_etf": sector, "sector_closes_21d": _closes(panel, sector, i),
              "spy_closes_21d": _closes(panel, "SPY", i)}
    pkg = {"signal_id": order["signal_id"], "decision_day": day, "close_utc": clock.to_ms(close_at),
           "order": {"ticker": ticker, "side": "long" if order["side"] > 0 else "short", "shares": order["shares"],
                     "ref_close": order["ref"], "tag": order.get("tag", ""), "trading_day": day},
           "external": external, "market": market, "rejected_after_decision": rejected, "data_errors": errors}
    pkg["input_sha256"] = sha(pkg)
    return pkg


def sha(pkg: Mapping[str, Any]) -> str:
    body = {k: v for k, v in pkg.items() if k != "input_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def render(pkg: Mapping[str, Any]) -> str:
    """The only user message the model receives: step 1 non-price facts, step 2 price and order."""
    facts = [i for i in pkg["external"]]
    return json.dumps({"decision_day": pkg["decision_day"], "decision_close_utc": pkg["close_utc"],
                       "step1_non_price_facts": facts,
                       "step2_price_and_order": {"order": pkg["order"], "market": pkg["market"]},
                       "data_gaps": pkg["data_errors"]}, ensure_ascii=False, indent=1)

"""Research reconciliation (design harness-v3-mission.md §3.3; first-round B7; implementation audit r1 B13).

The host - never the model - classifies each researched ticker from the call log and the decision itself:
- a ticker with a successful single-ticker research call (deep tools, SEC tools) must appear in `research[]` or be
  covered by a score or an action;
- a listed status must agree with what the decision does: `selected` needs a taken candidate (B) or a new-risk
  action on the ticker (C, D); `rejected` must have neither; `waiting` needs a WAIT action (C, D only);
- a listed ticker without any single-ticker research call is `invalid_or_missing`.
The server computes it when the submission is frozen and the host recomputes it from the frozen call-log prefix.
"""

from __future__ import annotations

from typing import Any, Iterable, Mapping, Sequence

NEW_RISK = ("BUY", "ADD", "HEDGE", "REPLACE")
SEC_TOOLS = ("list_filings", "get_filing_text", "get_financial_statements", "get_sec_concept",
             "get_insider_transactions", "get_fund_holdings")


def reconcile(calls: Iterable[Mapping[str, Any]], norm: Mapping[str, Any], *, route: str,
              question_tickers: Iterable[str], candidates: Mapping[str, str], deep_tools: Sequence[str],
              batch_tools: Sequence[str]) -> dict:
    """`calls`: the call-log rows up to the frozen prefix; `candidates`: cand_id -> ticker (route B)."""
    deep: set[str] = set()
    batch: set[str] = set()
    def u(x: Any) -> Any:                                      # one spelling per ticker (audit r2 A4)
        return str(x).strip().upper() if isinstance(x, str) else x
    for r in calls:
        if not r.get("ok") or not r.get("evidence_id"):
            continue
        t = u((r.get("params") or {}).get("ticker"))
        if r["tool"] in deep_tools:
            deep.add(t)
        elif r["tool"] in batch_tools:
            batch.add(r["tool"])
    listed = {u(x.get("ticker")): x.get("status") for x in norm.get("research", [])}
    scored = {u(t) for t in question_tickers}
    taken = {u(candidates.get(x.get("cand_id"))) for x in norm.get("take", []) if x.get("take") is True}
    new_risk, waiting, acted = set(), set(), set()
    for a in norm.get("actions", []):
        tks = {u(a.get("ticker")), u((a.get("buy") or {}).get("ticker"))} - {None}
        acted |= tks
        if a.get("type") in NEW_RISK:
            new_risk |= tks
        if a.get("type") == "WAIT":
            waiting |= tks
    selected_ok = taken if route == "B" else new_risk

    def agrees(t: str, status: str | None) -> bool:
        if status == "selected":
            return t in selected_ok
        if status == "rejected":
            return t not in selected_ok
        if status == "waiting":
            return route != "B" and t in waiting
        return status == "researched_no_decision" and t not in selected_ok and t not in waiting
    rows = {}
    for t in sorted(x for x in deep if x):
        if t in listed:
            rows[t] = listed[t] if agrees(t, listed[t]) else "contradicts_decision"
        elif t in scored or t in acted:
            rows[t] = "covered_by_score_or_action"
        else:
            rows[t] = "invalid_or_missing"
    for t in sorted(set(listed) - deep):
        rows[t] = "invalid_or_missing"                       # listed without any single-ticker research call
    return {"deep": rows, "batch_tools": sorted(batch)}

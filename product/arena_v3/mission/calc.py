"""Calculation tools with source chains (design harness-v3-mission.md §3.4; second-round A2, A8).

Seven tools, each registered by name with its parameter list (nothing is imported wholesale from the general MCP
server). Every numeric input is either `{"evidence_id", "path"}` — the host reads the number from that evidence
(JSON pointer) — or `{"assumption": <number>, "why": <text>}`. The computation time is the version's cutoff, never
the wall clock, so the same inputs give the same bytes at any host time.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Mapping

from product.deterministic import valuation
from product.deterministic.equity_valuation import calculate_financial_ratios, derive_current_valuation, derive_forward_pe
from product.mcp.calc_tools import _artifact, _tidy

from product.arena_v3.mission.evidence import EvidenceError, Registry

SOURCE_ID = "stock-mission:calculation"
# tool -> (numeric scalar params, numeric list params, required numeric params)
NUMERIC = {
    "percent_change": (("earlier_value", "later_value"), (), ("earlier_value", "later_value")),
    "ratio": (("numerator", "denominator"), (), ("numerator", "denominator")),
    "scenario_value": (("revenue", "operating_margin", "valuation_multiple", "net_cash", "shares"), (),
                       ("revenue", "operating_margin", "valuation_multiple", "net_cash", "shares")),
    "implied_assumption": (("price", "shares", "net_cash", "revenue", "operating_margin", "valuation_multiple"), (),
                           ("price", "shares", "net_cash", "revenue")),
    "probability_weighted_value": (("price",), ("values", "probabilities"), ("price",)),
    "valuation_multiples": (("price", "shares_outstanding", "ttm_eps", "ttm_revenue", "common_equity",
                             "ttm_operating_cash_flow", "ttm_capex", "debt", "cash", "preferred_stock",
                             "noncontrolling_interest", "ttm_ebitda", "forward_eps"), (),
                            ("price", "shares_outstanding")),
    "financial_ratios": (("ttm_net_income", "ending_equity", "ending_assets", "current_assets", "current_liabilities",
                          "cash_and_equivalents", "marketable_securities", "net_receivables", "restricted_cash",
                          "interest_bearing_debt", "ttm_ebit", "ttm_operating_cash_flow", "ttm_sbc", "ttm_revenue",
                          "beginning_equity", "beginning_assets", "ttm_interest_expense"), (),
                         ("ttm_net_income", "ending_equity", "ending_assets", "current_assets", "current_liabilities",
                          "cash_and_equivalents", "marketable_securities", "net_receivables", "restricted_cash",
                          "interest_bearing_debt", "ttm_ebit", "ttm_operating_cash_flow", "ttm_sbc", "ttm_revenue")),
}
TEXT = {
    "percent_change": ("earlier_period", "later_period", "unit"),
    "ratio": ("numerator_period", "denominator_period", "numerator_unit", "denominator_unit"),
    "scenario_value": ("period",),
    "implied_assumption": ("period",),
    "probability_weighted_value": (),
    "valuation_multiples": ("financial_period", "forward_period", "forward_basis"),
    "financial_ratios": (),
}
TEXT_LISTS = {"scenario_value": ("assumptions",), "probability_weighted_value": ("labels",)}


class CalcError(ValueError):
    pass


def _input(reg: Registry, v: Any, name: str) -> dict[str, Any]:
    if isinstance(v, dict) and set(v) == {"evidence_id", "path"}:
        try:
            return reg.field(v["evidence_id"], v["path"])
        except EvidenceError as exc:
            raise CalcError(f"{exc} ({name})") from None
    if isinstance(v, dict) and set(v) <= {"assumption", "why"} and "assumption" in v:
        try:
            d = Decimal(str(v["assumption"]))
        except InvalidOperation:
            raise CalcError(f"ASSUMPTION_NOT_NUMERIC: {name}") from None
        if isinstance(v["assumption"], bool) or not d.is_finite():
            raise CalcError(f"ASSUMPTION_NOT_NUMERIC: {name}")
        if not isinstance(v.get("why"), str) or not v["why"].strip():
            raise CalcError(f"ASSUMPTION_NEEDS_WHY: {name}")
        return {"assumption": format(d, "f"), "why": v["why"], "name": name}
    raise CalcError(f"INPUT_NEEDS_SOURCE: {name} must be {{evidence_id, path}} or {{assumption, why}}")


def inputs_read(reg: Registry, tool: str, params: Mapping[str, Any], eid: str) -> dict[str, str]:
    """What the host read at each cited path, by parameter: shown beside the result, so a wrong row is noticed. Not
    part of the evidence."""
    scalars, lists, _ = NUMERIC[tool]
    names = [n for n in scalars if params.get(n) is not None] + \
        [f"{n}[{k}]" for n in lists for k in range(len(params.get(n) or []))]
    return {n: s["value"] for n, s in zip(names, reg.body(eid)["sources"], strict=True) if "evidence_id" in s}


def run(reg: Registry, tool: str, params: Mapping[str, Any], *, cutoff_utc: str) -> tuple[dict, str]:
    """Resolve inputs, compute at the cutoff, register the derived evidence; returns (result, evidence_id)."""
    if tool not in NUMERIC:
        raise CalcError(f"TOOL_UNKNOWN: {tool}")
    scalars, lists, required = NUMERIC[tool]
    allowed = set(scalars) | set(lists) | set(TEXT[tool]) | set(TEXT_LISTS.get(tool, ()))
    extra = set(params) - allowed
    if extra:
        raise CalcError(f"PARAM_UNKNOWN: {sorted(extra)}")
    for r in required + lists:
        if params.get(r) is None:
            raise CalcError(f"PARAM_MISSING: {r}")
    inputs: list[dict[str, Any]] = []
    values: dict[str, Any] = {}
    for name in scalars:
        if params.get(name) is not None:
            i = _input(reg, params[name], name)
            inputs.append(i | {"name": name})
            values[name] = i.get("value", i.get("assumption"))
    for name in lists:
        seq = params[name]
        if not isinstance(seq, list) or not seq:
            raise CalcError(f"PARAM_NOT_A_LIST: {name}")
        resolved = [_input(reg, x, f"{name}[{k}]") for k, x in enumerate(seq)]
        inputs.extend(i | {"name": f"{name}[{k}]"} for k, i in enumerate(resolved))
        values[name] = [i.get("value", i.get("assumption")) for i in resolved]
    for name in TEXT[tool]:
        if params.get(name) is not None:
            if not isinstance(params[name], str):
                raise CalcError(f"PARAM_NOT_TEXT: {name}")
            values[name] = params[name]
    for name in TEXT_LISTS.get(tool, ()):
        if params.get(name) is not None:
            if not isinstance(params[name], list) or not all(isinstance(x, str) for x in params[name]):
                raise CalcError(f"PARAM_NOT_TEXT_LIST: {name}")
            values[name] = params[name]
    facts = tuple(sorted({i["evidence_id"] for i in inputs if "evidence_id" in i}))
    assumed = tuple(f"assumption:{i['name']}" for i in inputs if "assumption" in i)
    try:
        result = _COMPUTE[tool](values, cutoff_utc, facts, assumed)
    except (ValueError, ArithmeticError, TypeError) as exc:
        raise CalcError(f"CALCULATION_FAILED: {type(exc).__name__}: {exc}") from None
    result = _tidy(result) | {"computed_at": cutoff_utc}
    eid = reg.derived(tool, params, result, inputs)
    return result, eid


def _pc(v, at, facts, assumed):
    return _artifact(valuation.comparable_period_change(
        earlier_value=v["earlier_value"], later_value=v["later_value"], earlier_period=v.get("earlier_period", ""),
        later_period=v.get("later_period", ""), unit=v.get("unit", ""), as_of=at, assumption_ids=assumed,
        evidence_fact_ids=facts))


def _ratio(v, at, facts, assumed):
    return _artifact(valuation.financial_ratio(
        numerator=v["numerator"], denominator=v["denominator"], numerator_period=v.get("numerator_period", ""),
        denominator_period=v.get("denominator_period", ""), numerator_unit=v.get("numerator_unit", ""),
        denominator_unit=v.get("denominator_unit", ""), as_of=at, assumption_ids=assumed, evidence_fact_ids=facts))


def _scenario(v, at, facts, assumed):
    if not v.get("assumptions"):
        raise ValueError("ASSUMPTIONS_REQUIRED: state each scenario assumption in words")
    res = valuation.operating_scenario_value_per_share(
        revenue=v["revenue"], operating_margin=v["operating_margin"], valuation_multiple=v["valuation_multiple"],
        net_cash=v["net_cash"], shares=v["shares"], period=v.get("period", ""), currency="USD", as_of=at,
        assumption_ids=assumed or ("assumption:scenario",), evidence_fact_ids=facts)
    return {**_artifact(res), "assumptions": v["assumptions"]}


def _implied(v, at, facts, assumed):
    return _artifact(valuation.price_implied_operating_assumption(
        price=v["price"], shares=v["shares"], net_cash=v["net_cash"], revenue=v["revenue"],
        operating_margin=v.get("operating_margin"), valuation_multiple=v.get("valuation_multiple"),
        period=v.get("period", ""), currency="USD", as_of=at, evidence_fact_ids=facts + assumed))


def _pwv(v, at, facts, assumed):
    vals = [Decimal(x) for x in v["values"]]
    probs = [Decimal(x) for x in v["probabilities"]]
    if len(vals) != len(probs):
        raise ValueError("VALUES_AND_PROBABILITIES_REQUIRED: same length")
    if any(p < 0 or p > 1 for p in probs) or abs(sum(probs, Decimal(0)) - 1) > Decimal("0.001"):
        raise ValueError("PROBABILITIES_MUST_BE_0_TO_1_AND_SUM_TO_1")
    price = Decimal(v["price"])
    if price <= 0:
        raise ValueError("PRICE_MUST_BE_POSITIVE")
    weighted = sum((a * b for a, b in zip(vals, probs)), Decimal(0))
    labels = v.get("labels") if v.get("labels") and len(v["labels"]) == len(vals) else \
        [f"scenario_{i + 1}" for i in range(len(vals))]
    return {"formula": "sum(probability_i * value_i); expected_return = weighted / price - 1",
            "scenarios": [{"label": n, "value": format(a, "f"), "probability": format(b, "f"),
                           "return_pct": format((a / price - 1) * 100, "f")} for n, a, b in zip(labels, vals, probs)],
            "weighted_value": format(weighted, "f"), "expected_return_pct": format((weighted / price - 1) * 100, "f"),
            "downside_probability": format(sum((b for a, b in zip(vals, probs) if a < price), Decimal(0)), "f")}


def _vm(v, at, facts, assumed):
    refs = list(facts + assumed)
    metrics = derive_current_valuation(
        price=v["price"], shares_outstanding=v["shares_outstanding"], ttm_eps=v.get("ttm_eps"),
        ttm_revenue=v.get("ttm_revenue"), common_equity=v.get("common_equity"),
        ttm_operating_cash_flow=v.get("ttm_operating_cash_flow"), ttm_capex=v.get("ttm_capex"), debt=v.get("debt"),
        cash=v.get("cash"), preferred_stock=v.get("preferred_stock"),
        noncontrolling_interest=v.get("noncontrolling_interest"), ttm_ebitda=v.get("ttm_ebitda"), security_id="input",
        valuation_at=at, financial_period=v.get("financial_period", ""), currency="USD", source_id=SOURCE_ID,
        retrieved_at=at, evidence_refs=refs)
    if v.get("forward_eps") is not None:
        metrics.append(derive_forward_pe(price=v["price"], forecast_eps=v["forward_eps"],
                                         forecast_period=v.get("forward_period"), accounting_basis=v.get("forward_basis"),
                                         source_id=SOURCE_ID, valuation_at=at, retrieved_at=at, evidence_refs=refs,
                                         currency="USD"))
    return {"market_cap": format(Decimal(v["price"]) * Decimal(v["shares_outstanding"]), "f"),
            "metrics": [{"name": m["name"], "value": m["value"], "status": m["status"], "reason": m["reason"],
                         "formula": m["formula"]} for m in metrics]}


def _fr(v, at, facts, assumed):
    keys = NUMERIC["financial_ratios"][0]
    return {"ratios": calculate_financial_ratios(**{k: v.get(k) for k in keys}, evidence_refs=list(facts + assumed))}


_COMPUTE: dict[str, Callable[..., dict]] = {
    "percent_change": _pc, "ratio": _ratio, "scenario_value": _scenario, "implied_assumption": _implied,
    "probability_weighted_value": _pwv, "valuation_multiples": _vm, "financial_ratios": _fr}

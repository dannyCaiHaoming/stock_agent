"""Gate v2 decisions. Design: harness-v2-core.md section 3.8; numbers from evals/harness/gate-v2.json.

This module is the authority for comparison semantics (strict / non-strict), undecidable cases, tiers, and the
current promotion state; every boundary has a test. Undecidable fails. All checks use unrounded values.
"""

from __future__ import annotations

import math
from typing import Any, Iterable, Mapping, Sequence

from product.harness import promotion_gate as v1g


def _chk(ok: bool | None, value: Any, threshold: Any) -> dict[str, Any]:
    return v1g._chk(ok, value, threshold)


def d3_p_max(cfg: Mapping[str, Any]) -> float:
    return float(cfg["dev_gate"]["D3_family_alpha_per_sleeve"]) / float(cfg["budget"]["per_sleeve"])


def trimmed_mean(active: Sequence[float], months: int, trim: int) -> float | None:
    """Mean of the complete monthly series after dropping the `trim` largest and `trim` smallest values."""
    xs = [float(x) for x in active]
    if len(xs) != months or not all(math.isfinite(x) for x in xs) or months - 2 * trim <= 0:
        return None
    ys = sorted(xs)[trim:months - trim]
    return sum(ys) / len(ys)


def calmar(cagr: float | None, max_dd: float | None) -> float | None:
    if cagr is None or max_dd is None or not math.isfinite(cagr) or not math.isfinite(max_dd) or max_dd <= 0:
        return None
    return cagr / max_dd


def year_concentration(excess: Sequence[float | None], n_years: int, share_max: float) -> tuple[bool | None, dict]:
    """(pass, detail): all years present and finite, S = sum > 0 and best year M <= share_max x S."""
    if len(excess) != n_years or any(e is None or not math.isfinite(e) for e in excess):
        return None, {"years": len(excess)}
    s = sum(excess)
    m = max(excess)
    detail = {"sum": s, "best": m, "share": (m / s) if s > 0 else None}
    return (s > 0 and m <= share_max * s), detail


def pair_ok(c: Mapping[str, Any], p_max: float, coverage_min: float, min_months: int) -> bool | None:
    if c.get("p") is None or c.get("coverage") is None or c.get("active_months", 0) < min_months:
        return None
    return c["coverage"] >= coverage_min and (c.get("mean_diff") or 0) > 0 and c["p"] <= p_max


def dev_gate(res: Mapping[str, Any], cfg: Mapping[str, Any], *, probe: Mapping[str, Any] | None) -> dict[str, Any]:
    g = cfg["dev_gate"]
    m = res["metrics"]
    r = res["r_all"]                      # D5, D6: every trade of the account (stocks and ETF trades), as frozen in v1
    years = [str(y) for y in cfg["gate_years"]]
    out: dict[str, Any] = {}
    excess = [(m["per_year"].get(y) or {}).get("excess_spy") for y in years]
    complete = all(e is not None and math.isfinite(e) for e in excess) and len(excess) == len(years)
    me = (sum(excess) / len(excess)) if complete else None
    wins = sum(1 for e in excess if e is not None and e > 0)
    out["D1"] = _chk(None if not complete else (me > 0 and wins >= g["D1_min_years_beating_spy"]),
                     {"mean_excess_spy": me, "years_beating_spy": wins}, {"mean": "> 0", "years": g["D1_min_years_beating_spy"]})
    months = int(cfg["stats"]["T"])
    tm = trimmed_mean(m["active_monthly"], months, int(cfg["stats"]["trim_months_each_side"]))
    cs, cb = res["calmar"]["strategy"], res["calmar"]["spy"]
    ok2 = None if tm is None or cs is None or cb is None else (tm > 0 and cs >= cb)
    out["D2"] = _chk(ok2, {"trimmed_mean": tm, "calmar": cs, "calmar_spy": cb},
                     {"trimmed_mean": "> 0", "calmar": ">= SPY"})
    p_max = d3_p_max(cfg)
    min_m = int(cfg["stats"]["min_active_months_dev"])
    c = res["control"]
    out["D3"] = _chk(pair_ok(c, p_max, float(cfg["controls"]["coverage_min"]), min_m),
                     {k: c.get(k) for k in ("mean_diff", "t", "p", "coverage", "active_months", "paired")},
                     {"p": p_max, "coverage": cfg["controls"]["coverage_min"], "active_months": min_m})
    hold = res["hold"].get("mean_return")
    mr = m.get("mean_return")
    out["D4"] = _chk(None if hold is None or mr is None else mr > hold, {"mean_return": mr, "hold_mean_return": hold},
                     "strategy > hold")
    ok5 = None if r.get("n", 0) == 0 or r.get("payoff") is None else (r["mean_R"] > 0 and r["payoff"] >= g["D5_payoff_min"])
    out["D5"] = _chk(ok5, {"mean_R": r.get("mean_R"), "payoff": r.get("payoff")}, g["D5_payoff_min"])
    ok6 = None if r.get("n", 0) == 0 or m.get("max_drawdown") is None else (
        r["beyond_minus2R"] <= g["D6_beyond_2R_max"] and m["max_drawdown"] <= g["D6_max_drawdown"]
        and r["worst_loss_pct_equity"] <= g["D6_single_loss_max"])
    out["D6"] = _chk(ok6, {"beyond_minus2R": r.get("beyond_minus2R"), "max_drawdown": m.get("max_drawdown"),
                           "worst_loss_pct_equity": r.get("worst_loss_pct_equity")},
                     {"beyond_minus2R": g["D6_beyond_2R_max"], "max_drawdown": g["D6_max_drawdown"],
                      "single_loss": g["D6_single_loss_max"]})
    ok7, d7 = year_concentration(excess, len(years), float(g["D7_best_year_share_max"]))
    out["D7"] = _chk(ok7, d7, {"sum": "> 0", "best_share_max": g["D7_best_year_share_max"]})
    se = res["stress"].get("mean_excess_spy")
    out["D8"] = _chk(None if se is None else se > 0, se, "> 0")
    per_year = res["stock_trades_per_year"]
    total = sum(per_year.values())
    out["D9"] = _chk(len(per_year) == len(years) and total >= g["D9_stock_trades_min"]
                     and min(per_year.values() or [0]) >= g["D9_stock_trades_per_year_min"],
                     {"total": total, "per_year": per_year}, {"total": g["D9_stock_trades_min"],
                                                                "per_year": g["D9_stock_trades_per_year_min"]})
    probe_ok = None if probe is None else (probe.get("mismatches") == 0 and probe.get("checked", 0) > 0)
    clean = not res.get("unsettled") and not res.get("corporate_action_unparsed") and not res.get("hedge_invariant")
    out["D10"] = _chk(None if probe_ok is None else (probe_ok and clean),
                      {"probe": probe, "unsettled": res.get("unsettled"), "hedge_invariant": res.get("hedge_invariant"),
                       "corporate_action_unparsed": res.get("corporate_action_unparsed")}, "0 mismatches, clean")
    out["passed"] = all(v["pass"] for k, v in out.items() if k.startswith("D"))
    out["tier"] = tier(out, c, cfg)
    return out


def tier(gate: Mapping[str, Any], control: Mapping[str, Any], cfg: Mapping[str, Any]) -> str:
    if all(gate[k]["pass"] for k in gate if k.startswith("D")):
        return "dev_qualified"
    t = cfg["tiers"]["arena_candidate"]
    core = all(gate[k]["pass"] for k in t["requires"])
    pair = pair_ok(control, float(t["pair_p_max"]), float(t["coverage_min"]), int(cfg["stats"]["min_active_months_dev"]))
    return "arena_candidate" if core and pair else "dev"


def holdout_gate(h: Mapping[str, Any], dev_mean_R: float | None, cfg: Mapping[str, Any]) -> dict[str, Any]:
    """v1 H0-H5 logic on v2 numbers; H5 counts stock-issuer trades only (the holdout run passes the half-pool
    issuers as stock_only, so ETFs never enter r); a broken hedge check makes the run unsettled (H0)."""
    hg = cfg["holdout_gate"]
    v1cfg = {"gate_years": cfg["gate_years"], "stats": cfg["stats"], "controls": cfg["controls"],
             "holdout_gate": {"H1_min_years_beating_spy": hg["H1_min_years_beating_spy"], "H2_decay_min": hg["H2_decay_min"],
                              "H3_p_max": hg["H3_p_max"], "H4_beyond_2R_max": hg["H4_beyond_2R_max"],
                              "H4_max_drawdown": hg["H4_max_drawdown"], "H4_payoff_min": hg["H4_payoff_min"],
                              "H5_trades_min": hg["H5_stock_trades_min"]}}
    hv = dict(h)
    hv["unsettled"] = bool(h.get("unsettled") or h.get("hedge_invariant"))
    return v1g.holdout_gate(hv, {"r": {"mean_R": dev_mean_R}}, v1cfg)


def current_status(entries: Iterable[Mapping[str, Any]], trial_id: str, gate_version: str) -> dict[str, Any] | None:
    """The latest promotion/demotion event of a trial under one gate version (None = never promoted)."""
    last = None
    for e in entries:
        if e.get("gate_version") == gate_version and e.get("trial_id") == trial_id and e["kind"] in ("promotion", "demotion"):
            last = e
    return last


def promoted_now(entries: Sequence[Mapping[str, Any]], gate_version: str) -> list[dict[str, Any]]:
    ids = sorted({e["trial_id"] for e in entries if e["kind"] == "promotion" and e.get("gate_version") == gate_version})
    out = []
    for tid in ids:
        st = current_status(entries, tid, gate_version)
        if st is not None and st["kind"] == "promotion":
            out.append(st)
    return out

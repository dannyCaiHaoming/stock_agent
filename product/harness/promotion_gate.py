"""Gate v1 decisions (frozen). Design: harness-core.md section 5. Thresholds come from evals/harness/gate-v1.json.

Each check returns {"pass": bool, "value": ..., "threshold": ..., "undecidable": bool}; undecidable fails.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

from product.harness import stats


def _chk(ok: bool | None, value: Any, threshold: Any) -> dict[str, Any]:
    undecidable = ok is None
    return {"pass": bool(ok) and not undecidable, "value": value, "threshold": threshold, "undecidable": undecidable}


def dev_gate(res: Mapping[str, Any], cfg: Mapping[str, Any], *, n_trials: int,
             trial_srs: Sequence[float], probe: Mapping[str, Any] | None) -> dict[str, Any]:
    g = cfg["dev_gate"]
    m = res["metrics"]
    r = res["r"]
    out: dict[str, Any] = {}
    me, wins, n_years = m.get("mean_excess_spy"), m.get("years_beating_spy"), m.get("n_years")
    out["D1"] = _chk(None if me is None or n_years != len(cfg["gate_years"]) else
                     (me > 0 and wins >= g["D1_min_years_beating_spy"]),
                     {"mean_excess_spy": me, "years_beating_spy": wins}, {"mean": "> 0", "years": g["D1_min_years_beating_spy"]})
    dsr = stats.deflated_sharpe(m["active_monthly"], n_trials, trial_srs, min_months=int(cfg["stats"]["min_months_dsr"]))
    out["D2"] = _chk(None if dsr.get("dsr") is None else dsr["dsr"] >= g["D2_dsr_min"], dsr, g["D2_dsr_min"])
    c = res["control"]
    min_m = int(cfg["stats"]["min_active_months_dev"])
    ok3 = None
    if c.get("p") is not None and c.get("coverage") is not None and c.get("active_months", 0) >= min_m:
        ok3 = c["coverage"] >= cfg["controls"]["coverage_min"] and (c.get("mean_diff") or 0) > 0 and c["p"] <= g["D3_p_max"]
    out["D3"] = _chk(ok3, {k: c.get(k) for k in ("mean_diff", "t", "p", "coverage", "active_months", "paired")},
                     {"p": g["D3_p_max"], "coverage": cfg["controls"]["coverage_min"], "active_months": min_m})
    hold = res["hold"].get("mean_return")
    out["D4"] = _chk(None if hold is None or m.get("mean_return") is None else m["mean_return"] > hold,
                     {"mean_return": m.get("mean_return"), "hold_mean_return": hold}, "strategy > hold")
    ok5 = None if r.get("n", 0) == 0 or r.get("payoff") is None else (r["mean_R"] > 0 and r["payoff"] >= g["D5_payoff_min"])
    out["D5"] = _chk(ok5, {"mean_R": r.get("mean_R"), "payoff": r.get("payoff")}, g["D5_payoff_min"])
    ok6 = None if r.get("n", 0) == 0 else (r["beyond_minus2R"] <= g["D6_beyond_2R_max"]
                                          and m["max_drawdown"] <= g["D6_max_drawdown"]
                                          and r["worst_loss_pct_equity"] <= g["D6_single_loss_max"])
    out["D6"] = _chk(ok6, {"beyond_minus2R": r.get("beyond_minus2R"), "max_drawdown": m.get("max_drawdown"),
                           "worst_loss_pct_equity": r.get("worst_loss_pct_equity")},
                     {"beyond_minus2R": g["D6_beyond_2R_max"], "max_drawdown": g["D6_max_drawdown"],
                      "single_loss": g["D6_single_loss_max"]})
    wo = m.get("excess_without_best")
    out["D7"] = _chk(None if wo is None else wo > 0, wo, "> 0")
    se = res["stress"].get("mean_excess_spy")
    out["D8"] = _chk(None if se is None else se > 0, se, "> 0")
    per_year = res["trades_per_year"]
    total = sum(per_year.values())
    out["D9"] = _chk(total >= g["D9_trades_min"] and min(per_year.values() or [0]) >= g["D9_trades_per_year_min"],
                     {"total": total, "per_year": per_year}, {"total": g["D9_trades_min"],
                                                                "per_year": g["D9_trades_per_year_min"]})
    probe_ok = None if probe is None else (probe.get("mismatches") == 0 and probe.get("checked", 0) > 0)
    clean = not res.get("unsettled") and not res.get("corporate_action_unparsed")
    out["D10"] = _chk(None if probe_ok is None else (probe_ok and clean),
                      {"probe": probe, "unsettled": res.get("unsettled"),
                       "corporate_action_unparsed": res.get("corporate_action_unparsed")}, "0 mismatches, clean")
    out["passed"] = all(v["pass"] for k, v in out.items() if k.startswith("D"))
    return out


def holdout_gate(h: Mapping[str, Any], dev: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    g = cfg["holdout_gate"]
    m, r, c = h["metrics"], h["r"], h["control"]
    out: dict[str, Any] = {}
    me, wins, n_years = m.get("mean_excess_spy"), m.get("years_beating_spy"), m.get("n_years")
    out["H1"] = _chk(None if me is None or n_years != len(cfg["gate_years"]) else
                     (me > 0 and wins >= g["H1_min_years_beating_spy"]),
                     {"mean_excess_spy": me, "years_beating_spy": wins}, g["H1_min_years_beating_spy"])
    # dev_mean: mean net R of the development account's stock-issuer trades (marked included); a missing base is
    # undecidable, a non-positive base fails (nothing to retain)
    dev_mean = dev["r"].get("mean_R")
    ok2 = None if r.get("n", 0) == 0 or dev_mean is None else (
        dev_mean > 0 and r["mean_R"] > 0 and r["mean_R"] >= g["H2_decay_min"] * dev_mean)
    out["H2"] = _chk(ok2, {"mean_R": r.get("mean_R"), "dev_mean_R": dev_mean}, g["H2_decay_min"])
    min_m = int(cfg["stats"]["min_active_months_holdout"])
    ok3 = None
    if c.get("p") is not None and c.get("coverage") is not None and c.get("active_months", 0) >= min_m:
        ok3 = c["coverage"] >= cfg["controls"]["coverage_min"] and (c.get("mean_diff") or 0) > 0 and c["p"] <= g["H3_p_max"]
    out["H3"] = _chk(ok3, {k: c.get(k) for k in ("mean_diff", "t", "p", "coverage", "active_months", "paired")},
                     g["H3_p_max"])
    ok4 = None if r.get("n", 0) == 0 or r.get("payoff") is None else (
        r["beyond_minus2R"] <= g["H4_beyond_2R_max"] and m["max_drawdown"] <= g["H4_max_drawdown"]
        and r["payoff"] >= g["H4_payoff_min"])
    out["H4"] = _chk(ok4, {"beyond_minus2R": r.get("beyond_minus2R"), "max_drawdown": m.get("max_drawdown"),
                           "payoff": r.get("payoff")}, {"beyond_minus2R": g["H4_beyond_2R_max"],
                                                         "max_drawdown": g["H4_max_drawdown"], "payoff": g["H4_payoff_min"]})
    n = r.get("n", 0)
    out["H5"] = _chk(n >= g["H5_trades_min"], n, g["H5_trades_min"])
    # design sections 3.4-3.5 and 5: an unsettled position or an unparsed split makes the evaluation undecidable,
    # and undecidable fails
    clean = not h.get("unsettled") and not h.get("corporate_action_unparsed")
    out["H0"] = _chk(True if clean else None, {"unsettled": bool(h.get("unsettled")),
                                                "corporate_action_unparsed": len(h.get("corporate_action_unparsed") or [])},
                     "settled, parsed")
    out["passed"] = all(v["pass"] for k, v in out.items() if k.startswith("H"))
    return out

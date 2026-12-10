"""Evaluation driver of Harness v2. Design: harness-v2-core.md section 3.7.

Same periods, walk-forward, truncated gate panel, report continuation, trade statistics, hold control and attribution
as v1 (re-used from product.harness.harness_eval); v2 runs the Engine2 account, replays every order's queue_state and
fill_state in the same-day replacement control (stock issuers only, dev and holdout alike), and adds the gate v2
metrics (trimmed monthly mean, Calmar against SPY, per-year excess for D7, stock trades per year, hedge checks,
market_state coverage).
"""

from __future__ import annotations

import math
import random
from collections import defaultdict
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from product.harness import harness_eval as he
from product.harness import stats
from product.harness.api import StopClipOpen, StopLevel
from product.harness.data import Panel
from product.harness.engine import Order, Position, fill_shares, queue_shares, scale_stop, trade_record
from product.harness_v2.data import Eligibility2, day_payload2, market_states
from product.harness_v2.engine import Costs2, Engine2, Policy2, ShadowHedgeEngine, occupancy_block
from product.harness_v2.spec import grid_combos


def make_elig(panel: Panel, spec: Mapping[str, Any], cfg: Mapping[str, Any]) -> Eligibility2:
    us = spec["universe_scope"]
    em = cfg["etf_menu"]
    return Eligibility2(panel, min_price=float(us["min_price"]), min_adv=float(us["min_adv_usd"]),
                        min_history=int(us["min_history"]), etf_trades=us.get("etf_trades") or (),
                        etf_min_adv=float(em["min_adv_usd"]), etf_min_adv_short=float(em["min_adv_short_usd"]))


def state_elig(panel: Panel) -> Eligibility2:
    """Fixed universe for market_state (independent of the strategy): price >= 5, 20-day median dollar volume >= 5M,
    history >= 60 sessions, stocks only."""
    return Eligibility2(panel, min_price=5.0, min_adv=5e6, min_history=60)


def v1_cost_view(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The v1 hold control reads v1 cost keys; it trades stocks only, so the scalar ETF fields are never used."""
    return {**cfg, "costs": {**cfg["costs"], "etf_bps": 10.0, "etf_borrow_annual": 0.005}}


def states_for(panel: Panel, snap: Mapping[str, Any] | None) -> list[dict[str, Any]]:
    return market_states(panel, state_elig(panel), snap)


def run_account(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any], *,
                params_by_version: Mapping[int, Mapping[str, Any]], schedule: Sequence[tuple[int, int]],
                start: int, end: int, decider_factory: Callable, states: Sequence[Mapping[str, Any]],
                cost_multiplier: float = 1.0, mode: str = "backtest", engine_cls: type = Engine2) -> Engine2:
    elig = make_elig(panel, spec, cfg)
    decider = decider_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    try:
        eng = engine_cls(panel, elig, Policy2.from_spec(spec, cfg), Costs2.from_config(cfg, cost_multiplier), decider,
                      strategy_id=spec["strategy_id"], version=int(spec["version"]),
                      params_by_version=params_by_version, schedule=schedule,
                      initial_equity=float(cfg["initial_equity"]), mode=mode,
                      payload_fn=lambda t: day_payload2(panel, elig, t, states))
        eng.run(start, end)
    finally:
        decider.close()
    eng.elig = elig
    eng.states = states
    return eng


def select_params(panel_cut: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any],
                  decider_factory: Callable, years: Sequence[int], states: Sequence[Mapping[str, Any]]) -> dict:
    combos = grid_combos(spec)
    if len(combos) == 1:
        return {"combos": combos, "table": {str(y): 0 for y in years}, "shadow": {}}
    t_start = he.first_index_of_year(panel_cut, int(cfg["training_year"]))
    shadow = {}
    for k, combo in enumerate(combos):
        eng = run_account(panel_cut, spec, source, cfg, params_by_version={k: combo}, schedule=[(0, k)],
                          start=t_start, end=panel_cut.T - 1, decider_factory=decider_factory, states=states)
        shadow[k] = {"equity": he.equity_points(eng)}
    table = {str(y): he.choose_combo(shadow, panel_cut, cfg, y) for y in years}
    return {"combos": combos, "table": table, "shadow": shadow}


def trades_of(eng: Engine2, panel: Panel, end_idx: int, first_idx: int) -> list[dict[str, Any]]:
    recs = he.trades_of(eng, panel, end_idx, first_idx)
    for r in recs:
        r["mfe_R"] = eng.mfe.get(r["pid"], 0.0)
        r["mfe_close_R"] = eng.mfe_close.get(r["pid"], 0.0)
        r["mae_R"] = eng.mae.get(r["pid"], 0.0)
    return recs


# ---------------------------------------------------------------- Calmar against SPY

def calmar_pair(eng: Engine2, panel: Panel, cfg: Mapping[str, Any], years: Sequence[int],
                metrics: Mapping[str, Any]) -> dict[str, float | None]:
    """Strategy: CAGR over the gate years / max drawdown of the daily equity from the prior year-end (initial
    equity). SPY: the same on the total-return close series from the same start."""
    from product.harness_v2.gate import calmar
    init = float(cfg["initial_equity"])
    first, last = f"{min(years)}-01-01", f"{max(years)}-12-31"
    vals = [init] + [row["equity"] for row in eng.daily if first <= row["date"] <= last]
    yrs = [metrics["per_year"].get(str(y)) for y in years]
    if any(y is None or y.get("return") is None or y.get("spy") is None for y in yrs):
        return {"strategy": None, "spy": None}
    n = len(yrs)
    cagr = math.prod(1 + y["return"] for y in yrs) ** (1 / n) - 1
    cagr_spy = math.prod(1 + y["spy"] for y in yrs) ** (1 / n) - 1
    spy = he.bench_close(panel, cfg["benchmarks"]["spy"])
    start = he.year_end_before(panel, min(years))
    svals = [spy[d] for d in sorted(spy) if (start or "") <= d <= last]
    return {"strategy": calmar(cagr, stats.max_drawdown(vals)), "spy": calmar(cagr_spy, stats.max_drawdown(svals)),
            "cagr": cagr, "cagr_spy": cagr_spy, "max_dd": stats.max_drawdown(vals), "max_dd_spy": stats.max_drawdown(svals)}


# ---------------------------------------------------------------- same-day replacement controls (v2)

class ControlEngine2(Engine2):
    def __init__(self, *args: Any, equity_path: Mapping[int, float], **kw: Any):
        super().__init__(*args, **kw)
        self.equity_path = equity_path

    def _decide(self, t: int) -> None:
        self._decide_risk(t, self.equity_path.get(t, self.equity))

    def _send(self, t: int, decide: Any) -> dict:
        self.fed = t
        return {}


def same_day_controls(panel: Panel, eng: Engine2, spec: Mapping[str, Any], cfg: Mapping[str, Any], *,
                      first_idx: int, end_idx: int, trades: Sequence[Mapping[str, Any]], stock_set: set[str],
                      manage_factory: Callable, source: str) -> dict[str, Any]:
    """Every stock-issuer entry order decided in [first_idx, end_idx) against 5 same-day stock replacements drawn
    from the same side's tradable list, excluding every code already taken (both sides) and the full sectors of that
    side; each replacement is sized against the order's own queue_state and filled against its fill_state."""
    pol = Policy2.from_spec(spec, cfg)
    costs = Costs2.from_config(cfg)
    elig = eng.elig
    draws = int(cfg["controls"]["draws"])
    label = cfg["controls"]["seed_label"]
    r_by_signal = {t["signal_id"]: t["R"] for t in trades}
    equity_path = {row["t"]: row["equity"] for row in eng.daily}
    pairs, slots = [], []
    for od in eng.order_log:
        d = od["decided_idx"]
        if not (first_idx <= d < end_idx) or od["ticker"] not in stock_set:
            continue
        side = od["side"]
        day = panel.calendar[d]
        qs = od["queue_state"]
        taken = set(qs.get("taken", [])) | {od["ticker"]}
        cap = int(qs.get("sector_cap", pol.max_per_sector))
        full = {s for s, n in qs.get("taken_sectors", {}).items() if n >= cap}
        pool_names = elig.shortable(d) if side < 0 else elig.universe(d)
        pool = sorted(x for x in pool_names if x in stock_set and x not in taken and elig.sector_of(x) not in full)
        orig_R = r_by_signal.get(od["signal_id"], 0.0) if od["status"] == "filled" else 0.0
        if len(pool) < draws:
            pairs.append({"signal_id": od["signal_id"], "decided_idx": d, "paired": False, "orig_R": orig_R})
            continue
        rng = random.Random(he.control_seed(label, day, side, od["ticker"]))
        picks = rng.sample(pool, draws)
        sig_orig = od["stop"]["sigma"] if od["stop"]["type"] == "clip_open" else he._sigma(panel, od["ticker"], d)
        pair = {"signal_id": od["signal_id"], "decided_idx": d, "paired": True, "orig_R": orig_R,
                "control_R": [0.0] * draws}
        for k, c in enumerate(picks):
            ce = _control_open(panel, eng, cfg, pol, costs, od, c, d, end_idx, sig_orig, equity_path)
            if ce is not None:
                slots.append((pair, k, ce, c, d + 1))
        pairs.append(pair)
    if pol.manage:
        _run_managed(panel, eng, slots, end_idx, manage_factory, source)
    else:
        for pair, k, ce, c, start in slots:
            ce.fed = start
            he._step_control(ce, start, end_idx, first_session=True)
            t = start + 1
            while c in ce.positions and t <= end_idx:
                he._step_control(ce, t, end_idx)
                t += 1
    for pair, k, ce, c, start in slots:
        pair["control_R"][k] = he._control_R(ce, c, panel, end_idx)
    for pair in pairs:
        if pair["paired"]:
            pair["diff"] = pair["orig_R"] - sum(pair["control_R"]) / len(pair["control_R"])
    return he._pair_stats(panel, pairs, first_idx, end_idx, pol, cfg) | {"pairs": pairs}


def _control_open(panel, eng, cfg, pol, costs, od, c, d, end_idx, sig_orig, equity_path):
    side = od["side"]
    ref, stop = od["ref"], od["stop"]
    ref_c = float(panel.data[c]["c"][d])
    sig_c = he._sigma(panel, c, d)
    if sig_c is None or sig_orig is None or not (ref_c > 0):
        return None
    if stop["type"] == "level":
        k = (ref - stop["price"]) * side / (sig_orig * ref)
        stop_c = StopLevel(ref_c - side * k * sig_c * ref_c)
    else:
        k = (ref - stop["raw"]) * side / (sig_orig * ref)
        stop_c = StopClipOpen(ref_c - side * k * sig_c * ref_c, sig_c, stop["lo"], stop["hi"])
    shares, _ = queue_shares(stop_c, side, ref_c, od["queue_state"], pol, eng.adv(c, d))
    if shares <= 0 or d + 1 > end_idx:
        return None
    o = float(panel.data[c]["o"][d + 1])
    if not (math.isfinite(o) and o > 0):          # the same open-only rule as the original's fill
        return None
    ratio = float(panel.data[c]["split"][d + 1])
    if ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
        shares, ref_c, stop_c = math.floor(shares * ratio + 1e-9), ref_c / ratio, scale_stop(stop_c, ratio)
        if shares <= 0:
            return None
    order = Order("ctrl", c, side, shares, ref_c, stop_c, 0.0, "control", d, od["params_version"], 0)
    fs = od.get("fill_state") or {}
    if occupancy_block(c, side, eng.elig.sector_of(c), fs):
        return None                      # the same occupancy rule the original faced at that open: 0 R
    shares, init_stop, _ = fill_shares(order, o, fs, pol, costs, eng.adv(c, d), c in panel.etfs)
    if shares <= 0:
        return None
    ce = ControlEngine2(panel, eng.elig, pol, costs, None, strategy_id="ctrl", version=0, params_by_version=eng.params,
                        schedule=eng.schedule, initial_equity=float(cfg["initial_equity"]), equity_path=equity_path)
    bps = costs.entry_bps(eng.adv(c, d), c in panel.etfs)
    rps = abs(o - init_stop)
    hard = o - side * pol.hard_stop_R * rps if (pol.stop_mode == "hybrid" and pol.hard_stop_R) else None
    ce.positions[c] = Position(1, c, side, shares, "trade", d, d + 1, o, init_stop, init_stop, hard, rps, rps * shares,
                               od["params_version"], eng.elig.sector_of(c), "control", "ctrl",
                               entry_cost=shares * o * bps / 1e4, last_px=o, equity_at_entry=equity_path.get(d, 0.0))
    return ce


def _run_managed(panel: Panel, eng: Engine2, slots: list, end_idx: int, manage_factory: Callable, source: str) -> None:
    """One plugin host fed the same session stream; manage() sees only the position it manages (v2 host), so
    controls batched into one request are each managed alone."""
    host = manage_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    by_start: dict[int, list] = defaultdict(list)
    for slot in slots:
        by_start[slot[4]].append(slot)
    active: list = []
    try:
        for t in range(0, end_idx + 1):
            for slot in by_start.get(t, []):
                slot[2].fed = t
                he._step_control(slot[2], t, end_idx, first_session=True)
                active.append(slot)
            for slot in [s for s in active if s[4] < t]:
                ce, c = slot[2], slot[3]
                if c in ce.positions:
                    he._step_control(ce, t, end_idx)
            host.day(day_payload2(panel, eng.elig, t, eng.states), None)
            live = [s for s in active if s[3] in s[2].positions and not s[2].positions[s[3]].pending]
            while live:
                batch, seen, rest = [], set(), []
                for s in live:
                    (rest if s[3] in seen else batch).append(s)
                    seen.add(s[3])
                version = eng.version_at(t)
                needed = {version} | {s[2].positions[s[3]].params_version for s in batch}
                req = {"version": version, "params": {str(v): eng.params[v] for v in sorted(needed)},
                       "positions": [s[2].view(s[2].positions[s[3]]) for s in batch], "manage": True,
                       "candidates": False, "hedge": False}
                res = host.decide_only(req)
                for s in batch:
                    act = (res.get("manage") or {}).get(s[3])
                    if act:
                        s[2].apply_manage({s[3]: act})
                live = rest
            active = [s for s in active if s[3] in s[2].positions]
    finally:
        host.close()


# ---------------------------------------------------------------- one evaluation

def account_block(eng: Engine2, panel: Panel, cfg: Mapping[str, Any], years: Sequence[int], first: int, end: int,
                  stock_set: set[str]) -> dict[str, Any]:
    trades = trades_of(eng, panel, end, first)
    m = he.account_metrics(eng, panel, cfg, years, trades)
    stock_trades = [t for t in trades if t["ticker"] in stock_set]
    return {"trades": trades, "metrics": m, "stock_trades": stock_trades}


def coverage_of_states(states: Sequence[Mapping[str, Any]], panel: Panel, first: int, end: int) -> dict[str, int]:
    keys = ("vix", "vix_term", "credit_chg20", "sector_above50", "stock_above50", "stock_up20")
    return {k: sum(1 for t in range(first, end + 1) if states[t].get(k) is not None) for k in keys} | {
        "sessions": end - first + 1}


def evaluate(spec: Mapping[str, Any], source: str, panel: Panel, cfg: Mapping[str, Any], *,
             decider_factory: Callable, snap: Mapping[str, Any] | None, report: bool = True,
             table: Mapping[str, int] | None = None, stock_only: set[str] | None = None,
             mode: str = "backtest") -> dict[str, Any]:
    years = [int(y) for y in cfg["gate_years"]]
    cut = he.last_index_on_or_before(panel, cfg["gate_cut"])
    pcut = panel.truncated(cut)
    states_cut = states_for(pcut, snap)
    stock_set = set(stock_only) if stock_only is not None else {t for t in pcut.data if t not in pcut.etfs}
    combos = grid_combos(spec)
    if table is None:
        sel = select_params(pcut, spec, source, cfg, decider_factory, years, states_cut)
        table, shadow = sel["table"], sel["shadow"]
    else:
        shadow = {}
    params = {k: combos[k] for k in range(len(combos))}
    first = he.first_index_of_year(pcut, int(cfg["account_start_year"]))
    sched = he.schedule_from_table(pcut, table)
    main = run_account(pcut, spec, source, cfg, params_by_version=params, schedule=sched, start=first, end=cut,
                       decider_factory=decider_factory, states=states_cut, mode=mode)
    stress = run_account(pcut, spec, source, cfg, params_by_version=params, schedule=sched, start=first, end=cut,
                         decider_factory=decider_factory, states=states_cut,
                         cost_multiplier=float(cfg["costs"]["stress_multiplier"]), mode=mode)
    blk = account_block(main, pcut, cfg, years, first, cut, stock_set)
    sblk = account_block(stress, pcut, cfg, years, first, cut, stock_set)
    m, trades, stock_trades = blk["metrics"], blk["trades"], blk["stock_trades"]
    ctrl = same_day_controls(pcut, main, spec, cfg, first_idx=first, end_idx=cut, trades=trades, stock_set=stock_set,
                             manage_factory=decider_factory, source=source)
    hold = he.hold_account(pcut, main.elig, v1_cost_view(cfg), years, stock_only=None)
    combo_active, combo_srs = {}, {}
    for k, sh in shadow.items():
        pts = sh["equity"]
        months = he.month_ends(pcut, f"{min(years)}-01-01", f"{max(years)}-12-31")
        spy = he.bench_close(pcut, cfg["benchmarks"]["spy"])
        prev = he.year_end_before(pcut, min(years))
        act, pv, ps = [], pts.get(prev), spy.get(prev)
        for mth in months:
            v, s = pts.get(mth), spy.get(mth)
            if None in (v, s, pv, ps):
                continue
            act.append((v / pv - 1) - (s / ps - 1))
            pv, ps = v, s
        combo_active[k], combo_srs[k] = act, stats.monthly_sr(act)
    if not shadow:
        combo_active[0], combo_srs[0] = m["active_monthly"], m["monthly_sr"]
    unparsed = sorted(t for t in pcut.unparsed if main.elig.ever_eligible(t, first, cut))
    r_stock = he.r_stats([t for t in stock_trades if t["ticker"] not in pcut.etfs])
    out = {"strategy_id": spec["strategy_id"], "version": spec["version"], "sleeve": spec.get("sleeve"),
           "panel_fingerprint": pcut.fingerprint(), "gate_cut": pcut.calendar[cut], "params_table": dict(table),
           "combos": combos, "metrics": m,
           "stress": {"mean_excess_spy": sblk["metrics"]["mean_excess_spy"],
                      "per_year": {y: r["excess_spy"] for y, r in sblk["metrics"]["per_year"].items()}},
           "r_all": he.r_stats(trades), "r_stock": r_stock, "r": he.r_stats(stock_trades), "trades": trades,
           "stock_trades_per_year": {str(y): sum(1 for t in stock_trades if t["entry"][:4] == str(y)) for y in years},
           "control": {k: v for k, v in ctrl.items() if k != "pairs"}, "control_pairs": ctrl["pairs"], "hold": hold,
           "attribution": he.attribution(pcut, main, m, trades, cfg),
           "calmar": calmar_pair(main, pcut, cfg, years, m),
           "dsr_info": stats.deflated_sharpe(m["active_monthly"], 1, [], min_months=int(cfg["stats"]["min_months_dsr"])),
           "combo_monthly_sr": [combo_srs[k] for k in sorted(combo_srs)],
           "combo_active_monthly": {str(k): v for k, v in combo_active.items()},
           "unsettled": he.account_unsettled(main) or he.account_unsettled(stress),
           "hedge_invariant": bool(main.hedge_invariant_broken or stress.hedge_invariant_broken),
           "hedge_drift_max": max(main.hedge_drift_max, stress.hedge_drift_max),
           "hedge_residual_marks": main.hedge_residual_marks,
           "corporate_action_unparsed": unparsed, "engine_notes": main.notes, "decisions": main.decisions,
           "requests": main.requests, "issuers": sorted({t["ticker"] for t in stock_trades}),
           "state_coverage": coverage_of_states(states_cut, pcut, first, cut), "sent_states": main.sent_states}
    if report and cfg.get("report_years"):
        try:                         # the report years never reach the Researcher, not even as an error
            sel_years = [int(y) for y in cfg["report_years"]]
            full_table = dict(table)
            for y in sel_years:
                if str(y) not in full_table:
                    full_table[str(y)] = he.choose_combo(shadow, pcut, cfg, y)
            states_full = states_for(panel, snap)
            full = run_account(panel, spec, source, cfg, params_by_version=params,
                               schedule=he.schedule_from_table(panel, full_table), start=first, end=panel.T - 1,
                               decider_factory=decider_factory, states=states_full, mode=mode)
            ftr = trades_of(full, panel, panel.T - 1, first)
            fm = he.account_metrics(full, panel, cfg, years + sel_years, ftr)
            rep_first = he.first_index_of_year(panel, min(sel_years))
            out["report"] = {"params_table": full_table, "per_year": {str(y): fm["per_year"].get(str(y)) for y in sel_years},
                             "end": panel.calendar[-1], "hedge_invariant": bool(full.hedge_invariant_broken),
                             "state_coverage": coverage_of_states(states_full, panel, rep_first, panel.T - 1)}
            out["report_trades"] = [t for t in ftr if t["entry"][:4] in {str(y) for y in sel_years}]
        except Exception:                                  # noqa: BLE001 (astra hardening r1 #1)
            out["report"] = {"error": "REPORT_RUN_FAILED"}
            out["report_trades"] = []
    return out


# ---------------------------------------------------------------- Sleeve C ablation (design v2 3.9)

def _trade_key(t: Mapping[str, Any]) -> tuple:
    return (t["ticker"], t["side"], t["entry_idx"], t["exit_idx"], t["shares"], round(float(t["open_px"]), 9),
            round(float(t["exit_px"]), 9), t["status"])


def _ablation_pair(panel: Panel, spec_c: Mapping[str, Any], source_c: str, spec_base: Mapping[str, Any],
                   source_base: str, cfg: Mapping[str, Any], table: Mapping[str, int], decider_factory: Callable,
                   snap: Mapping[str, Any] | None) -> tuple[Engine2, ShadowHedgeEngine, int]:
    states = states_for(panel, snap)
    first = he.first_index_of_year(panel, int(cfg["account_start_year"]))
    sched = he.schedule_from_table(panel, table)
    pb = {k: c for k, c in enumerate(grid_combos(spec_base))}
    pc = {k: c for k, c in enumerate(grid_combos(spec_c))}
    base = run_account(panel, spec_base, source_base, cfg, params_by_version=pb, schedule=sched, start=first,
                       end=panel.T - 1, decider_factory=decider_factory, states=states)
    shadow = run_account(panel, spec_c, source_c, cfg, params_by_version=pc, schedule=sched, start=first,
                         end=panel.T - 1, decider_factory=decider_factory, states=states, engine_cls=ShadowHedgeEngine)
    return base, shadow, first


def _ablation_years(base: Engine2, shadow: ShadowHedgeEngine, panel: Panel, cfg: Mapping[str, Any],
                    years: list[int]) -> dict[str, dict[str, Any]]:
    gate_years = [int(y) for y in cfg["gate_years"]]
    init = float(cfg["initial_equity"])
    base_eq = {r["date"]: r["equity"] for r in base.daily}
    over_eq = {r["date"]: r["base_equity"] + r["shadow_equity"] for r in shadow.shadow_daily}
    spy = he.bench_close(panel, cfg["benchmarks"]["spy"])

    def year_row(y: int) -> dict[str, Any] | None:
        start = he.year_end_before(panel, y)
        ends = [d for d in base_eq if d[:4] == str(y)]
        if not ends:
            return None
        end = max(ends)
        sv_b = init if y == gate_years[0] else base_eq.get(start)
        sv_o = init if y == gate_years[0] else over_eq.get(start)
        rb = he.period_return(base_eq, start, end, start_value=sv_b)
        ro = he.period_return(over_eq, start, end, start_value=sv_o)
        days = [d for d in sorted(base_eq) if d[:4] == str(y)]
        return {"base": rb, "overlay": ro, "diff": (ro - rb) if None not in (ro, rb) else None,
                "spy": he.period_return(spy, start, end),
                "dd_base": stats.max_drawdown([sv_b] + [base_eq[d] for d in days]),
                "dd_overlay": stats.max_drawdown([sv_o] + [over_eq[d] for d in days])}
    return {str(y): r for y in years if (r := year_row(y)) is not None}


def shadow_ablation(spec_c: Mapping[str, Any], source_c: str, spec_base: Mapping[str, Any], source_base: str,
                    panel: Panel, cfg: Mapping[str, Any], *, table: Mapping[str, int], decider_factory: Callable,
                    snap: Mapping[str, Any] | None, report_table: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Base account (base trial) and the same base with C's hedge legs in a sub-ledger, on one params table. The
    development part runs on the panel physically cut at the last gate day (design harness-v2-hardening.md H2), so no
    report-year bar can change its status or any of its numbers; the base trades of the two runs must be identical,
    else confounded. The report years run again on the full panel and sit apart under `report`."""
    gate_years = [int(y) for y in cfg["gate_years"]]
    report_years = [int(y) for y in cfg.get("report_years", [])]
    cut = he.last_index_on_or_before(panel, cfg["gate_cut"])
    dev = panel.truncated(cut) if cut < panel.T - 1 else panel
    base, shadow, first = _ablation_pair(dev, spec_c, source_c, spec_base, source_base, cfg, table, decider_factory,
                                         snap)
    last_gate = f"{max(gate_years)}-12-31"
    tb = [_trade_key(t) for t in trades_of(base, dev, dev.T - 1, first)]
    ts = [_trade_key(t) for t in trades_of(shadow, dev, dev.T - 1, first)]
    confounded = tb != ts
    init = float(cfg["initial_equity"])
    base_eq = {r["date"]: r["equity"] for r in base.daily}
    over_eq = {r["date"]: r["base_equity"] + r["shadow_equity"] for r in shadow.shadow_daily}
    per_year = _ablation_years(base, shadow, dev, cfg, gate_years)
    bear = [y for y, r in per_year.items() if r["spy"] is not None and r["spy"] < 0]
    other = [y for y in per_year if y not in bear]

    def avg(ys: list[str], k: str) -> float | None:
        xs = [per_year[y][k] for y in ys if per_year[y][k] is not None]
        return sum(xs) / len(xs) if xs else None
    gate_rows = [r for r in shadow.shadow_daily if r["date"] <= last_gate]
    gate_flags = {f for d, f in shadow.flag_days if d <= last_gate}
    gate_days = [d for d in sorted(base_eq) if d <= last_gate]
    if confounded:
        status = "ABLATION_CONFOUNDED"
    elif "capacity" in gate_flags:
        status = "ABLATION_CAPACITY"
    elif gate_flags & {"hedge_invariant", "unsettled"}:
        status = "ABLATION_UNDECIDABLE"
    else:
        status = "ok"
    out = {"confounded": confounded, "status": status, "base_trades": len(tb),
           "hedge_invariant": "hedge_invariant" in gate_flags, "capacity": "capacity" in gate_flags,
           "cut_days_gate": len({d for d, _ in shadow.cut_days if d <= last_gate}),
           "hedge_days_share": sum(1 for r in gate_rows if r["hedge_net"] != 0.0) / max(1, len(gate_rows)),
           "hedge_costs_gate": shadow.shadow_costs_by_year_until(max(gate_years)),
           "hedge_borrow_gate": shadow.shadow_borrow_by_year_until(max(gate_years)),
           "hedge_residual_marks": shadow.hedge_residual_marks,
           "per_year": per_year, "bear_years": bear, "mean_diff_bear": avg(bear, "diff"),
           "mean_diff_other": avg(other, "diff"),
           "max_dd_base": stats.max_drawdown([init] + [base_eq[d] for d in gate_days]),
           "max_dd_overlay": stats.max_drawdown([init] + [over_eq[d] for d in gate_days if d in over_eq]),
           "dev_end": dev.calendar[-1]}
    if report_years and dev is not panel:
        try:                                              # never visible to the Researcher, not even as an error
            rb, rs, rfirst = _ablation_pair(panel, spec_c, source_c, spec_base, source_base, cfg,
                                            report_table or table, decider_factory, snap)
            out["report"] = {"per_year": _ablation_years(rb, rs, panel, cfg, report_years),
                             "flags": sorted({f for d, f in rs.flag_days if d > last_gate}),
                             "confounded": [_trade_key(t) for t in trades_of(rb, panel, panel.T - 1, rfirst)] !=
                                           [_trade_key(t) for t in trades_of(rs, panel, panel.T - 1, rfirst)],
                             "hedge_residual_marks": rs.hedge_residual_marks}
        except Exception:                                 # noqa: BLE001
            out["report"] = {"error": "REPORT_RUN_FAILED"}
    return out

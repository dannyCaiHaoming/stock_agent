"""Evaluation driver of the Harness (frozen). Design: harness-core.md sections 3.7-3.8.

evaluate() runs one strategy on one panel:
  - selection: one shadow account per grid combination from the training year (only when there are free params);
    each year's new signals use the combination with the best annualised net excess over SPY up to the prior year-end;
  - the official continuous account from the first session of account_start_year, on a panel truncated at gate_cut
    (gate metrics) and, for dev, again on the full panel (report years);
  - stress costs, same-day replacement controls, an independent equal-weight hold account, attribution.
Nothing here decides promotion: promotion_gate.py reads the result.
"""

from __future__ import annotations

import bisect
import hashlib
import hmac
import json
import math
import random
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from product.harness import stats
from product.harness.api import StopClipOpen, StopLevel
from product.harness.data import Eligibility, Panel
from product.harness.engine import (Costs, Engine, Order, Policy, fill_shares, queue_shares, resolve_stop,
                                    scale_stop, trade_record)
from product.harness.spec import grid_combos

REPO = Path(__file__).resolve().parents[2]
GATE_FILE = REPO / "evals" / "harness" / "gate-v1.json"


def load_config(path: Path | str = GATE_FILE) -> dict[str, Any]:
    return json.loads(Path(path).read_text())


def last_index_on_or_before(panel: Panel, day: str) -> int:
    return bisect.bisect_right(panel.calendar, day) - 1


def first_index_of_year(panel: Panel, year: int) -> int | None:
    i = bisect.bisect_left(panel.calendar, f"{year}-01-01")
    return i if i < panel.T and panel.calendar[i][:4] == str(year) else None


def make_elig(panel: Panel, spec: Mapping[str, Any]) -> Eligibility:
    us = spec["universe_scope"]
    return Eligibility(panel, min_price=float(us["min_price"]), min_adv=float(us["min_adv_usd"]),
                       min_history=int(us["min_history"]), etf_trades=us.get("etf_trades") or ())


def run_account(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any], *,
                params_by_version: Mapping[int, Mapping[str, Any]], schedule: Sequence[tuple[int, int]],
                start: int, end: int, decider_factory: Callable, cost_multiplier: float = 1.0,
                mode: str = "backtest") -> Engine:
    elig = make_elig(panel, spec)
    decider = decider_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    try:
        eng = Engine(panel, elig, Policy.from_spec(spec, cfg), Costs.from_config(cfg, cost_multiplier), decider,
                     strategy_id=spec["strategy_id"], version=int(spec["version"]),
                     params_by_version=params_by_version, schedule=schedule,
                     initial_equity=float(cfg["initial_equity"]), mode=mode)
        eng.run(start, end)
    finally:
        decider.close()
    eng.elig = elig
    return eng


# ---------------------------------------------------------------- series helpers

def equity_points(eng: Engine) -> dict[str, float]:
    return {row["date"]: row["equity"] for row in eng.daily}


def bench_close(panel: Panel, symbol: str) -> dict[str, float]:
    a = panel.data.get(symbol)
    if a is None:
        return {}
    return {d: float(a["adj"][i]) for i, d in enumerate(panel.calendar) if np.isfinite(a["adj"][i])}


def period_return(points: Mapping[str, float], start_day: str | None, end_day: str, start_value: float | None = None) -> float | None:
    days = sorted(points)
    k1 = bisect.bisect_right(days, end_day) - 1
    if k1 < 0:
        return None
    v1 = points[days[k1]]
    if start_value is None:
        k0 = bisect.bisect_right(days, start_day) - 1 if start_day else -1
        if k0 < 0:
            return None
        v0 = points[days[k0]]
    else:
        v0 = start_value
    return v1 / v0 - 1 if v0 else None


def month_ends(panel: Panel, first: str, last: str) -> list[str]:
    out = []
    for i, d in enumerate(panel.calendar):
        if first <= d <= last and (i + 1 == panel.T or panel.calendar[i + 1][:7] != d[:7]):
            out.append(d)
    return out


def year_end_before(panel: Panel, year: int) -> str | None:
    i = bisect.bisect_left(panel.calendar, f"{year}-01-01") - 1
    return panel.calendar[i] if i >= 0 else None


def max_dd(values: Sequence[float]) -> float:
    return stats.max_drawdown(values)


# ---------------------------------------------------------------- walk-forward selection

def select_params(panel_cut: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any],
                  decider_factory: Callable, years: Sequence[int]) -> dict[str, Any]:
    combos = grid_combos(spec)
    if len(combos) == 1:
        return {"combos": combos, "table": {str(y): 0 for y in years}, "shadow": {}}
    t_start = first_index_of_year(panel_cut, int(cfg["training_year"]))
    spy = bench_close(panel_cut, cfg["benchmarks"]["spy"])
    shadow = {}
    for k, combo in enumerate(combos):
        eng = run_account(panel_cut, spec, source, cfg, params_by_version={k: combo}, schedule=[(0, k)],
                          start=t_start, end=panel_cut.T - 1, decider_factory=decider_factory)
        shadow[k] = {"equity": equity_points(eng)}
    table = {str(y): choose_combo(shadow, panel_cut, cfg, y) for y in years}
    return {"combos": combos, "table": table, "shadow": shadow}


def choose_combo(shadow: Mapping[int, Mapping[str, Any]], panel_cut: Panel, cfg: Mapping[str, Any], year: int) -> int:
    """Combination with the best annualised net excess over SPY from the training year to the end of year-1
    (ties: smaller max drawdown, then grid order)."""
    if not shadow:
        return 0
    end_day = year_end_before(panel_cut, year)
    spy = bench_close(panel_cut, cfg["benchmarks"]["spy"])
    s0 = year_end_before(panel_cut, int(cfg["training_year"]))
    best = None
    for k in sorted(shadow):
        pts = shadow[k]["equity"]
        days = sorted(d for d in pts if end_day is None or d <= end_day)
        if not days:
            continue
        r = pts[days[-1]] / float(cfg["initial_equity"]) - 1
        rs = period_return(spy, s0, days[-1]) or 0.0
        n_years = max(len(days) / 252.0, 1e-9)
        ann = (1 + r) ** (1 / n_years) - (1 + rs) ** (1 / n_years)
        dd = max_dd([pts[d] for d in days])
        key = (round(ann, 10), -round(dd, 10), -k)
        if best is None or key > best[0]:
            best = (key, k)
    return best[1] if best else 0


def schedule_from_table(panel: Panel, table: Mapping[str, int]) -> list[tuple[int, int]]:
    out = []
    for y, k in sorted(table.items()):
        i = first_index_of_year(panel, int(y))
        if i is not None:
            out.append((i, int(k)))
    return out or [(0, 0)]


# ---------------------------------------------------------------- metrics

def account_unsettled(eng: Engine) -> bool:
    """UNSETTLED_POSITION (design section 3.5): stale beyond the limit, a fraction without a price, or a position still
    without a price at the end of the evaluated panel."""
    return bool(eng.unsettled or any(p.stale > 0 for p in eng.all_positions()))


def trades_of(eng: Engine, panel: Panel, end_idx: int, first_idx: int) -> list[dict[str, Any]]:
    recs = [trade_record(p, panel) for p in eng.closed if p.kind == "trade" and p.entry_idx >= first_idx]
    recs += [trade_record(p, panel, marked_idx=end_idx) for p in eng.positions.values() if p.entry_idx >= first_idx]
    return sorted(recs, key=lambda r: (r["entry_idx"], r["pid"]))


def r_stats(trades: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    rs = [t["R"] for t in trades if t["R"] is not None and math.isfinite(t["R"])]
    if not rs:
        return {"n": 0}
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    avg_w = sum(wins) / len(wins) if wins else None
    avg_l = sum(losses) / len(losses) if losses else None
    worst_loss = min((t["net"] / t["equity_at_entry"] for t in trades if t["equity_at_entry"]), default=None)
    q = np.quantile(rs, [0.05, 0.25, 0.5, 0.75, 0.95]).tolist()
    return {"n": len(rs), "mean_R": sum(rs) / len(rs), "median_R": float(np.median(rs)), "win_rate": len(wins) / len(rs),
            "avg_win_R": avg_w, "avg_loss_R": avg_l,
            "payoff": (avg_w / abs(avg_l)) if (avg_w is not None and avg_l not in (None, 0)) else None,
            "beyond_minus2R": sum(r < -2 for r in rs) / len(rs), "worst_R": min(rs), "best_R": max(rs),
            "quantiles_R": q, "avg_hold": sum(t["held"] for t in trades) / len(trades),
            "worst_loss_pct_equity": -worst_loss if worst_loss is not None and worst_loss < 0 else 0.0,
            "marked": sum(t["status"] == "marked" for t in trades)}


def account_metrics(eng: Engine, panel: Panel, cfg: Mapping[str, Any], years: Sequence[int],
                    trades: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    eq = equity_points(eng)
    init = float(cfg["initial_equity"])
    b = cfg["benchmarks"]
    closes = {s: bench_close(panel, s) for s in set(b["broad"]) | set(b["sector_theme"]) | {b["spy"], b["qqq"], b["cash"]}}
    per_year = {}
    daily = eng.daily
    first_year = min(years)
    for y in years:
        start_day = year_end_before(panel, y)
        end_candidates = [d for d in eq if d[:4] == str(y)]
        if not end_candidates:
            continue
        end_day = max(end_candidates)
        sv = init if y == first_year else eq.get(start_day)
        r = period_return(eq, start_day, end_day, start_value=sv)
        bench = {s: period_return(closes[s], start_day, end_day) for s in closes}
        rows = [row for row in daily if row["date"][:4] == str(y)]
        vals = [sv] + [row["equity"] for row in rows]
        avg_eq = sum(row["equity"] for row in rows) / len(rows)
        expo = lambda key: sum(row[key] / row["equity"] for row in rows) / len(rows)  # noqa: E731
        prev_rows = [row for row in daily if row["date"] <= (start_day or "")]
        turn0 = prev_rows[-1]["turnover_cum"] if prev_rows else 0.0
        cost0 = prev_rows[-1]["costs_cum"] if prev_rows else 0.0
        y_trades = [t for t in trades if t["entry"][:4] == str(y)]
        broad = {s: bench[s] for s in b["broad"] if bench.get(s) is not None}
        theme = {s: bench[s] for s in b["sector_theme"] if bench.get(s) is not None}
        lead_b = max(broad, key=broad.get) if broad else None
        lead_t = max(theme, key=theme.get) if theme else None
        per_year[str(y)] = {
            "return": r, "spy": bench.get(b["spy"]), "qqq": bench.get(b["qqq"]), "cash": bench.get(b["cash"]),
            "excess_spy": (r - bench[b["spy"]]) if (r is not None and bench.get(b["spy"]) is not None) else None,
            "excess_qqq": (r - bench[b["qqq"]]) if (r is not None and bench.get(b["qqq"]) is not None) else None,
            "leader_broad": lead_b, "leader_broad_return": broad.get(lead_b),
            "leader_theme": lead_t, "leader_theme_return": theme.get(lead_t),
            "capture_theme": (r / theme[lead_t]) if (lead_t and theme[lead_t] > 0 and r is not None) else None,
            "max_drawdown": max_dd(vals),
            "avg_gross": expo("long") + expo("short"), "avg_net": expo("long") - expo("short"),
            "avg_long": expo("long"), "avg_short": expo("short"),
            "turnover": (rows[-1]["turnover_cum"] - turn0) / avg_eq if avg_eq else None,
            "costs_pct": (rows[-1]["costs_cum"] - cost0) / avg_eq if avg_eq else None,
            "trades": len(y_trades), "r": r_stats(y_trades),
            "hedge_pnl_pct": ((rows[-1]["hedge_pnl_cum"] - (prev_rows[-1]["hedge_pnl_cum"] if prev_rows else 0.0))
                              / avg_eq) if avg_eq else None}
    # monthly active returns over the gate years
    first_day = f"{min(years)}-01-01"
    last_day = f"{max(years)}-12-31"
    months = month_ends(panel, first_day, last_day)
    prev_day = year_end_before(panel, min(years))
    active, monthly = [], []
    pv, ps = init, (closes[b["spy"]].get(prev_day) if prev_day else None)
    for m in months:
        v = eq.get(m)
        s = closes[b["spy"]].get(m)
        if v is None or s is None or ps is None:
            continue
        rm, rs = v / pv - 1, s / ps - 1
        monthly.append({"month": m[:7], "return": rm, "spy": rs})
        active.append(rm - rs)
        pv, ps = v, s
    roll = []
    for k in range(11, len(monthly)):
        w = monthly[k - 11:k + 1]
        rr = math.prod(1 + x["return"] for x in w) - 1
        sr = math.prod(1 + x["spy"] for x in w) - 1
        roll.append({"month": monthly[k]["month"], "excess_12m": rr - sr})
    allvals = [init] + [row["equity"] for row in daily if first_day <= row["date"] <= last_day]
    yrs = [per_year[str(y)] for y in years if str(y) in per_year]
    excess = [x["excess_spy"] for x in yrs if x["excess_spy"] is not None]
    wealth = math.prod(1 + x["return"] for x in yrs) if yrs else None
    wealth_spy = math.prod(1 + x["spy"] for x in yrs) if yrs else None
    cash_ret = [x["cash"] or 0.0 for x in yrs]
    rets = [x["return"] for x in yrs]
    return {"per_year": per_year, "monthly": monthly, "active_monthly": active,
            "monthly_sr": stats.monthly_sr(active), "rolling_12m": roll,
            "mean_excess_spy": sum(excess) / len(excess) if excess else None,
            "years_beating_spy": sum(1 for e in excess if e > 0), "n_years": len(excess),
            "excess_without_best": (sum(sorted(excess)[:-1]) / (len(excess) - 1)) if len(excess) > 1 else None,
            "mean_return": sum(rets) / len(rets) if rets else None,
            "relative_wealth_vs_spy": (wealth / wealth_spy) if (wealth and wealth_spy) else None,
            "cagr": (wealth ** (1 / len(yrs)) - 1) if wealth else None,
            "sharpe_vs_cash": _sharpe([x["return"] - c for x, c in zip(yrs, cash_ret)]) if yrs else None,
            "max_drawdown": max_dd(allvals), "info_ratio_annual": (None if stats.monthly_sr(active) is None else stats.monthly_sr(active) * math.sqrt(12))
            if active else None}


def _sharpe(xs: Sequence[float]) -> float | None:
    if len(xs) < 2:
        return None
    m = sum(xs) / len(xs)
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (len(xs) - 1))
    return m / sd if sd > 0 else None


# ---------------------------------------------------------------- same-day replacement controls

class ControlEngine(Engine):
    """One control position on the strategy's event table; forced exits use the original account's equity path."""

    def __init__(self, *args: Any, equity_path: Mapping[int, float], **kw: Any):
        super().__init__(*args, **kw)
        self.equity_path = equity_path

    def _decide(self, t: int) -> None:
        self._decide_risk(t, self.equity_path.get(t, self.equity))

    def _send(self, t: int, decide: Any) -> dict:  # no plugin host inside a control
        self.fed = t
        return {}


def _sigma(panel: Panel, ticker: str, t: int, n: int = 20) -> float | None:
    a = panel.data[ticker]
    tr = panel.tr[ticker]
    idx = [i for i in range(max(0, t - 3 * n), t + 1) if panel.valid[ticker][i]][-(n + 1):]
    if len(idx) < n + 1:
        return None
    r = []
    for i in idx[1:]:
        g = tr[i]
        if not np.isfinite(g):
            return None
        r.append(g - 1.0)
    s = float(np.std(r))
    return s if s > 0 else None


def control_seed(label: str, day: str, side: int, ticker: str) -> int:
    return int(hmac.new(label.encode(), f"{day}|{side}|{ticker}".encode(), hashlib.sha256).hexdigest(), 16)


def same_day_controls(panel: Panel, eng: Engine, spec: Mapping[str, Any], cfg: Mapping[str, Any], *,
                      first_idx: int, end_idx: int, trades: Sequence[Mapping[str, Any]],
                      manage_factory: Callable | None = None, source: str | None = None,
                      stock_only: set[str] | None = None) -> dict[str, Any]:
    """Pairs every entry order decided in [first_idx, end_idx) with 5 same-day replacements (design section 3.7).
    With manage=True in the spec, every control position is managed by the plugin through one plugin host fed the
    same session stream (manage_factory, default: the sandboxed host)."""
    pol = Policy.from_spec(spec, cfg)
    costs = Costs.from_config(cfg)
    elig = eng.elig
    draws = int(cfg["controls"]["draws"])
    label = cfg["controls"]["seed_label"]
    r_by_signal = {t["signal_id"]: t["R"] for t in trades}
    equity_path = {row["t"]: row["equity"] for row in eng.daily}
    pairs, slots = [], []
    for od in eng.order_log:
        d = od["decided_idx"]
        if not (first_idx <= d < end_idx):
            continue
        if stock_only is not None and od["ticker"] not in stock_only:
            continue
        side = od["side"]
        day = panel.calendar[d]
        qs = od["queue_state"]
        taken = set(qs.get("taken", [])) | {od["ticker"]}
        full = {s for s, n in qs.get("taken_sectors", {}).items() if n >= pol.max_per_sector}
        pool_names = elig.shortable(d) if side < 0 else elig.universe(d)
        pool = sorted(x for x in pool_names if x not in taken and elig.sector_of(x) not in full
                      and (stock_only is None or x in stock_only))
        orig_R = r_by_signal.get(od["signal_id"], 0.0) if od["status"] == "filled" else 0.0
        if len(pool) < draws:
            pairs.append({"signal_id": od["signal_id"], "decided_idx": d, "paired": False, "orig_R": orig_R})
            continue
        rng = random.Random(control_seed(label, day, side, od["ticker"]))
        picks = rng.sample(pool, draws)
        sig_orig = od["stop"]["sigma"] if od["stop"]["type"] == "clip_open" else _sigma(panel, od["ticker"], d)
        pair = {"signal_id": od["signal_id"], "decided_idx": d, "paired": True, "orig_R": orig_R,
                "control_R": [0.0] * draws}
        for k, c in enumerate(picks):
            ce = _control_open(panel, eng, cfg, pol, costs, od, c, d, end_idx, sig_orig, equity_path)
            if ce is not None:
                slots.append((pair, k, ce, c, d + 1))
        pairs.append(pair)
    if pol.manage:
        _run_managed(panel, eng, pol, slots, end_idx, manage_factory, source)
    else:
        for pair, k, ce, c, start in slots:
            ce.fed = start
            _step_control(ce, start, end_idx, first_session=True)
            t = start + 1
            while c in ce.positions and t <= end_idx:
                _step_control(ce, t, end_idx)
                t += 1
    for pair, k, ce, c, start in slots:
        pair["control_R"][k] = _control_R(ce, c, panel, end_idx)
    for pair in pairs:
        if pair["paired"]:
            pair["diff"] = pair["orig_R"] - sum(pair["control_R"]) / len(pair["control_R"])
    return _pair_stats(panel, pairs, first_idx, end_idx, pol, cfg) | {"pairs": pairs}


def _control_open(panel, eng, cfg, pol, costs, od, c, d, end_idx, sig_orig, equity_path) -> "ControlEngine | None":
    side = od["side"]
    ref, stop = od["ref"], od["stop"]
    ref_c = float(panel.data[c]["c"][d])
    sig_c = _sigma(panel, c, d)
    if sig_c is None or sig_orig is None or not (ref_c > 0):
        return None
    if stop["type"] == "level":
        k = (ref - stop["price"]) * side / (sig_orig * ref)
        stop_c = StopLevel(ref_c - side * k * sig_c * ref_c)
    else:
        k = (ref - stop["raw"]) * side / (sig_orig * ref)
        stop_c = StopClipOpen(ref_c - side * k * sig_c * ref_c, sig_c, stop["lo"], stop["hi"])
    shares, _ = queue_shares(stop_c, side, ref_c, od["queue_state"], pol, eng.adv(c, d))
    if shares <= 0 or d + 1 > end_idx or not panel.valid[c][d + 1]:
        return None
    o = float(panel.data[c]["o"][d + 1])
    ratio = float(panel.data[c]["split"][d + 1])
    if ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
        # the same pending-order conversion the engine applies before the open (design section 3.4)
        shares, ref_c, stop_c = math.floor(shares * ratio + 1e-9), ref_c / ratio, scale_stop(stop_c, ratio)
        if shares <= 0:
            return None
    order = Order("ctrl", c, side, shares, ref_c, stop_c, 0.0, "control", d, od["params_version"], 0)
    shares, init_stop, _ = fill_shares(order, o, od.get("fill_state") or {}, pol, costs, eng.adv(c, d),
                                       c in panel.etfs)
    if shares <= 0:
        return None
    from product.harness.engine import Position
    ce = ControlEngine(panel, eng.elig, pol, costs, None, strategy_id="ctrl", version=0,
                       params_by_version=eng.params, schedule=eng.schedule,
                       initial_equity=float(cfg["initial_equity"]), equity_path=equity_path)
    bps = costs.entry_bps(eng.adv(c, d), c in panel.etfs)
    rps = abs(o - init_stop)
    hard = o - side * pol.hard_stop_R * rps if (pol.stop_mode == "hybrid" and pol.hard_stop_R) else None
    ce.positions[c] = Position(1, c, side, shares, "trade", d, d + 1, o, init_stop, init_stop, hard, rps,
                               rps * shares, od["params_version"], eng.elig.sector_of(c), "control", "ctrl",
                               entry_cost=shares * o * bps / 1e4, last_px=o,
                               equity_at_entry=equity_path.get(d, 0.0))
    return ce


def _step_control(ce: "ControlEngine", t: int, end_idx: int, first_session: bool = False) -> None:
    """One session of the event table for a control position (the fill session starts at the intraday phase)."""
    if not first_session:
        ce._corporate_actions(t)
        ce._open(t)
    ce._intraday(t)
    ce._closing(t)
    ce._decide(t)


def _control_R(ce: "ControlEngine", c: str, panel: Panel, end_idx: int) -> float:
    rec = trade_record(ce.closed[-1], panel) if ce.closed else trade_record(ce.positions[c], panel, marked_idx=end_idx)
    return float(rec["R"]) if rec["R"] is not None else 0.0


def _run_managed(panel: Panel, eng: Engine, pol: Policy, slots: list, end_idx: int, manage_factory: Callable | None,
                 source: str | None) -> None:
    from product.harness.data import day_payload
    if manage_factory is None:
        from product.harness.runner import HostDecider as manage_factory  # noqa: N813
    host = manage_factory(source, panel.sector, sorted(panel.etfs), panel.T)
    by_start: dict[int, list] = defaultdict(list)
    for slot in slots:
        by_start[slot[4]].append(slot)
    active: list = []
    try:
        for t in range(0, end_idx + 1):
            for slot in by_start.get(t, []):
                slot[2].fed = t
                _step_control(slot[2], t, end_idx, first_session=True)
                active.append(slot)
            for slot in [s for s in active if s[4] < t]:
                ce, c = slot[2], slot[3]
                if c in ce.positions:
                    _step_control(ce, t, end_idx)
            host.day(day_payload(panel, eng.elig, t), None)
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


def _pair_stats(panel: Panel, pairs: Sequence[Mapping[str, Any]], first_idx: int, end_idx: int, pol: Policy,
                cfg: Mapping[str, Any]) -> dict[str, Any]:
    total = len(pairs)
    paired = [p for p in pairs if p["paired"]]
    coverage = len(paired) / total if total else None
    months = sorted({panel.calendar[i][:7] for i in range(first_idx, end_idx + 1)})
    sums = {m: 0.0 for m in months}
    active = set()
    for p in paired:
        m = panel.calendar[p["decided_idx"]][:7]
        sums[m] += p["diff"]
        active.add(m)
    x = [sums[m] for m in months]
    lag = max(3, math.ceil(pol.max_hold / 21))
    test = stats.newey_west_test(x, lags=lag, min_months=1)
    mean_diff = (sum(p["diff"] for p in paired) / len(paired)) if paired else None
    return {"orders": total, "paired": len(paired), "coverage": coverage, "mean_diff": mean_diff,
            "active_months": len(active), "months": len(months), "hac_lag": lag, "t": test.get("t"),
            "p": test.get("p"), "test": test}


# ---------------------------------------------------------------- independent equal-weight hold account

def hold_account(panel: Panel, elig: Eligibility, cfg: Mapping[str, Any], years: Sequence[int],
                 stock_only: set[str] | None = None) -> dict[str, Any]:
    """Independent equal-weight account (design section 3.7). At each rebalance (first session of a year) every holding
    with an open that day is sold; a holding without a price stays frozen (same shares, valued at its last price) and is
    not counted as cash; the cash from the sales buys the names eligible at the previous close, equally. A holding stale
    for more than `stale_sessions`, or still stale at the end, leaves the account unsettled (D4 undecidable)."""
    costs = Costs.from_config(cfg)
    init = float(cfg["initial_equity"])
    stale_limit = int(cfg["limits"].get("stale_sessions", 20))
    cash, shares, last, stale = init, {}, {}, {}
    equity = {}
    unsettled = False
    bil = panel.data.get(cfg["benchmarks"]["cash"])
    rebal_days = [first_index_of_year(panel, y) for y in years]
    rebal = {i for i in rebal_days if i is not None}
    start = min(rebal) if rebal else 0
    prev_cash = None
    end = panel.T - 1
    for t in range(start, end + 1):
        # dividends and splits on held shares
        for tk in list(shares):
            a = panel.data[tk]
            if a["div"][t]:
                cash += shares[tk] * float(a["div"][t])
            r = float(a["split"][t])
            if r != 1.0:
                exact = shares[tk] * r
                whole = math.floor(exact + 1e-9)
                if exact - whole > 1e-9:
                    if panel.valid[tk][t]:
                        cash += (exact - whole) * float(a["o"][t])
                    else:
                        unsettled = True
                shares[tk] = whole
                last[tk] = last[tk] / r
                if whole == 0:
                    shares.pop(tk)
        if t in rebal:
            for tk, n in list(shares.items()):
                if panel.valid[tk][t]:
                    px = float(panel.data[tk]["o"][t])
                    cash += n * px * (1 - costs.exit_bps(panel.adv20[tk][t - 1] if t else 0, False) / 1e4)
                    shares.pop(tk)
            frozen = set(shares)
            names = [x for x in elig.stocks if t and elig.elig[x][t - 1] and x not in frozen
                     and (stock_only is None or x in stock_only)]
            if names and cash > 0:
                each = cash / len(names)
                for tk in names:
                    if not panel.valid[tk][t]:
                        continue
                    o = float(panel.data[tk]["o"][t])
                    bps = costs.entry_bps(float(np.nan_to_num(panel.adv20[tk][t - 1])), False) or 60.0
                    n = math.floor(each / (o * (1 + bps / 1e4)))
                    if n > 0:
                        cash -= n * o * (1 + bps / 1e4)
                        shares[tk] = n
                        last[tk] = o
                        stale[tk] = 0
        if bil is not None and prev_cash is not None and prev_cash > 0 and t > 0:
            c0, c1 = bil["adj"][t - 1], bil["adj"][t]
            if np.isfinite(c0) and np.isfinite(c1) and c0 > 0:
                cash += prev_cash * (c1 / c0 - 1)
        for tk in shares:
            if panel.valid[tk][t]:
                last[tk] = float(panel.data[tk]["c"][t])
                stale[tk] = 0
            else:
                stale[tk] = stale.get(tk, 0) + 1
                if stale[tk] > stale_limit:
                    unsettled = True
        equity[panel.calendar[t]] = cash + sum(n * last[tk] for tk, n in shares.items())
        prev_cash = cash
    if any(stale.get(tk, 0) > 0 for tk in shares):
        unsettled = True
    per_year = {}
    for y in years:
        s = year_end_before(panel, y)
        ends = [d for d in equity if d[:4] == str(y)]
        if ends:
            per_year[str(y)] = period_return(equity, s, max(ends), start_value=init if y == min(years) else None)
    vals = [v for v in per_year.values() if v is not None]
    return {"per_year": per_year, "unsettled": unsettled,
            "mean_return": None if unsettled or not vals else sum(vals) / len(vals)}


# ---------------------------------------------------------------- attribution

def attribution(panel: Panel, eng: Engine, metrics: Mapping[str, Any], trades: Sequence[Mapping[str, Any]],
                cfg: Mapping[str, Any]) -> dict[str, Any]:
    flags = []
    per_year = metrics["per_year"]
    sector_etfs = [s for s in cfg["benchmarks"]["sector_theme"] if s.startswith("XL")]
    for y, row in per_year.items():
        start = year_end_before(panel, int(y))
        ends = [d for d in panel.calendar if d[:4] == y]
        rets = {s: period_return(bench_close(panel, s), start, max(ends)) for s in sector_etfs}
        top = [s for s, _ in sorted(((s, r) for s, r in rets.items() if r is not None), key=lambda x: -x[1])[:3]]
        y_tr = [t for t in trades if t["entry"][:4] == y]
        if y_tr:
            share_top = sum(1 for t in y_tr if t["sector"] in top) / len(y_tr)
            pool = [x for x in eng.elig.stocks if eng.elig.sector_of(x) in top]
            base = len(pool) / max(1, len(eng.elig.stocks))
            if share_top < base:
                flags.append({"code": "SECTOR_CAPTURE_LOW", "year": y, "share_in_top3": share_top, "pool_share": base,
                              "top3": top})
        if row.get("spy") is not None and row["spy"] < 0 and row["return"] is not None and row["return"] < row["spy"]:
            flags.append({"code": "BEAR_UNHEDGED", "year": y, "return": row["return"], "spy": row["spy"]})
        if row.get("avg_gross") is not None and row["avg_gross"] < 0.30:
            flags.append({"code": "LOW_EXPOSURE", "year": y, "avg_gross": row["avg_gross"]})
    gross = sum(t["net"] + t["entry_cost"] + t["exit_cost"] + t["borrow"] for t in trades)
    cost = sum(t["entry_cost"] + t["exit_cost"] + t["borrow"] for t in trades)
    if gross > 0 and cost / gross > 0.30:
        flags.append({"code": "COST_DRAG", "cost_over_gross": cost / gross})
    stopped = [t for t in trades if t["status"] == "closed" and str(t["reason"]).startswith(("stop", "hard_stop"))]
    whip = 0
    for t in stopped:
        a = panel.data[t["ticker"]]
        k = t["exit_idx"]
        after = a["c"][k + 1:k + 21]
        entry = t["open_px"]
        if len(after) and np.any((after - entry) * t["side"] > 0):
            whip += 1
    if stopped and whip / len(stopped) > 0.40:
        flags.append({"code": "STOP_WHIPSAW", "share": whip / len(stopped), "stopped": len(stopped)})
    ex = [(y, r["excess_spy"]) for y, r in per_year.items() if r.get("excess_spy") is not None]
    total = sum(e for _, e in ex)
    if ex and total > 0:
        best = max(ex, key=lambda x: x[1])
        if best[1] > 0.5 * total:
            flags.append({"code": "YEAR_CONCENTRATION", "year": best[0], "share": best[1] / total})
    return {"flags": flags, "whipsaw_share": (whip / len(stopped)) if stopped else None}


# ---------------------------------------------------------------- one evaluation

def evaluate(spec: Mapping[str, Any], source: str, panel: Panel, cfg: Mapping[str, Any], *,
             decider_factory: Callable, report: bool = True, table: Mapping[str, int] | None = None,
             stock_only: set[str] | None = None, mode: str = "backtest") -> dict[str, Any]:
    """Gate metrics on the panel truncated at gate_cut; `table` (year -> combo) given = no selection (holdout)."""
    years = [int(y) for y in cfg["gate_years"]]
    cut = last_index_on_or_before(panel, cfg["gate_cut"])
    pcut = panel.truncated(cut)
    combos = grid_combos(spec)
    if table is None:
        sel = select_params(pcut, spec, source, cfg, decider_factory, years)
        table = sel["table"]
        shadow = sel["shadow"]
    else:
        shadow = {}
    params = {k: combos[k] for k in range(len(combos))}
    first = first_index_of_year(pcut, int(cfg["account_start_year"]))
    sched = schedule_from_table(pcut, table)
    main = run_account(pcut, spec, source, cfg, params_by_version=params, schedule=sched, start=first, end=cut,
                       decider_factory=decider_factory, mode=mode)
    stress = run_account(pcut, spec, source, cfg, params_by_version=params, schedule=sched, start=first, end=cut,
                         decider_factory=decider_factory, cost_multiplier=float(cfg["costs"]["stress_multiplier"]),
                         mode=mode)
    trades = trades_of(main, pcut, cut, first)
    m = account_metrics(main, pcut, cfg, years, trades)
    ms = account_metrics(stress, pcut, cfg, years, trades_of(stress, pcut, cut, first))
    stock_trades = [t for t in trades if (stock_only is None or t["ticker"] in stock_only)]
    ctrl = same_day_controls(pcut, main, spec, cfg, first_idx=first, end_idx=cut, trades=trades,
                             stock_only=stock_only, source=source, manage_factory=decider_factory)
    hold = hold_account(pcut, main.elig, cfg, years, stock_only=None)
    combo_srs = {}
    combo_active = {}
    for k, sh in shadow.items():
        pts = sh["equity"]
        months = month_ends(pcut, f"{min(years)}-01-01", f"{max(years)}-12-31")
        spy = bench_close(pcut, cfg["benchmarks"]["spy"])
        prev = year_end_before(pcut, min(years))
        act = []
        pv, ps = pts.get(prev), spy.get(prev)
        for mth in months:
            v, s = pts.get(mth), spy.get(mth)
            if None in (v, s, pv, ps):
                continue
            act.append((v / pv - 1) - (s / ps - 1))
            pv, ps = v, s
        combo_active[k] = act
        combo_srs[k] = stats.monthly_sr(act)
    if not shadow:
        combo_active[0] = m["active_monthly"]
        combo_srs[0] = m["monthly_sr"]
    unparsed = sorted(t for t in pcut.unparsed if main.elig.ever_eligible(t, first, cut))
    out = {"strategy_id": spec["strategy_id"], "version": spec["version"], "panel_fingerprint": pcut.fingerprint(),
           "gate_cut": pcut.calendar[cut], "params_table": dict(table), "combos": combos,
           "metrics": m, "stress": {"mean_excess_spy": ms["mean_excess_spy"], "per_year": {
               y: r["excess_spy"] for y, r in ms["per_year"].items()}},
           "r": r_stats(stock_trades), "r_all": r_stats(trades),
           # H2's development base: stock issuers only (no ETF trades), same marked convention (design section 5)
           "r_stock": r_stats([t for t in stock_trades if t["ticker"] not in panel.etfs]), "trades": trades,
           "trades_per_year": {str(y): sum(1 for t in stock_trades if t["entry"][:4] == str(y)) for y in years},
           "control": {k: v for k, v in ctrl.items() if k != "pairs"}, "control_pairs": ctrl["pairs"],
           "hold": hold, "attribution": attribution(pcut, main, m, trades, cfg),
           "combo_monthly_sr": [combo_srs[k] for k in sorted(combo_srs)],
           "combo_active_monthly": {str(k): v for k, v in combo_active.items()},
           "unsettled": account_unsettled(main) or account_unsettled(stress), "corporate_action_unparsed": unparsed,
           "engine_notes": main.notes, "decisions": main.decisions, "requests": main.requests, "issuers": sorted({t["ticker"] for t in stock_trades})}
    if report and cfg.get("report_years"):
        sel_years = [int(y) for y in cfg["report_years"]]
        full_table = dict(table)
        for y in sel_years:
            if str(y) not in full_table:
                full_table[str(y)] = choose_combo(shadow, pcut, cfg, y)
        full_sched = schedule_from_table(panel, full_table)
        full = run_account(panel, spec, source, cfg, params_by_version=params, schedule=full_sched, start=first,
                           end=panel.T - 1, decider_factory=decider_factory, mode=mode)
        ftr = trades_of(full, panel, panel.T - 1, first)
        fm = account_metrics(full, panel, cfg, years + sel_years, ftr)
        out["report"] = {"params_table": full_table, "per_year": {y: fm["per_year"].get(str(y)) for y in
                                                                   [str(v) for v in sel_years]},
                         "end": panel.calendar[-1]}
    return out

"""Outcomes of Harness V3 (design harness-v3.md 4.3 result labels, 5.5 outcome/v1).

y_h: from the next regular open after the decision day to the close of the h-th session counting the fill session as
the first: log total return (adjusted, dividends included) minus the benchmark's over the same window (stocks: the
mapped sector SPDR; ETFs: SPY). A missing next open voids the question; an open without an adjustment factor is
unknown; a missing close at the end uses the last close at or before it (one proxy class, fixed at maturity); a window
past the panel is immature.

single_trades: the independent counterfactual of a candidate - the same frozen entry rule (next open, stop resolved
at the open), stops, hard stop, manage() and holding limit as the account, outside the account's slots and rooms.
Shares are sized as if the account had room, so R does not depend on what else was held.
"""

from __future__ import annotations

import math
from typing import Any, Callable, Mapping, Sequence

from product.harness import harness_eval as he
from product.harness.data import Panel
from product.harness.engine import Order, Position, fill_shares, queue_shares, scale_stop
from product.harness.plugin_host import stop_from_json
from product.harness_v2 import evaluate as ev2
from product.harness_v2.engine import Costs2, Policy2

BIG = 1e18                    # "unlimited" room that still floors to a finite share count


def _num(panel: Panel, tk: str, f: str, i: int) -> float | None:
    if tk not in panel.data or not 0 <= i < panel.T:
        return None
    v = float(panel.data[tk][f][i])
    return v if math.isfinite(v) and v > 0 else None


def has_open(panel: Panel, tk: str, i: int) -> bool:
    """The frozen engine fills on the session's own open alone (Engine2._price); so do the labels and replays."""
    return _num(panel, tk, "o", i) is not None


def _leg(panel: Panel, tk: str, t: int, h: int) -> dict[str, Any]:
    """Log total return from the open of t+1 to the close of t+h (astra impl r1 B5: open, close and adjusted close
    are judged separately). Missing next open -> void; an open without a same-session close and adjusted close (no
    adjustment factor) -> unknown; the end is the last session in [t+1, t+h] with a close and an adjusted close
    (its own open is not needed). A proxy end is classified once, at maturity, without looking past t+h."""
    i, e = t + 1, t + h
    if i > panel.T - 1 or e > panel.T - 1:
        return {"status": "immature"}
    o = _num(panel, tk, "o", i)
    if o is None:
        return {"status": "void_no_open"}
    c, adj = _num(panel, tk, "c", i), _num(panel, tk, "adj", i)
    if c is None or adj is None:
        return {"status": "unknown", "why": "no_adjustment_factor_at_entry"}
    start = o * adj / c
    end_idx = next((k for k in range(e, i - 1, -1)
                    if _num(panel, tk, "c", k) is not None and _num(panel, tk, "adj", k) is not None), None)
    if end_idx is None:
        return {"status": "unknown", "why": "no_close"}
    status = "ok" if end_idx == e else "last_close_proxy"
    return {"status": status, "log_return": math.log(float(panel.data[tk]["adj"][end_idx]) / start),
            "end_idx": end_idx}


def y_h(panel: Panel, ticker: str, t: int, h: int, bench: str) -> dict[str, Any]:
    """{"status", "value", "stock", "bench", ...}; value only when both legs settle."""
    s = _leg(panel, ticker, t, h)
    out: dict[str, Any] = {"h": h, "ticker": ticker, "bench": bench, "decision_idx": t, "status": s["status"]}
    if s["status"] in ("immature", "void_no_open", "unknown"):
        if "why" in s:
            out["why"] = s["why"]
        return out
    b = _leg(panel, bench, t, h)
    if b["status"] != "ok":
        out["status"] = "immature" if b["status"] == "immature" else "unknown"
        out["bench_status"] = b["status"]
        return out
    out.update({"stock": s["log_return"], "bench_return": b["log_return"], "value": s["log_return"] - b["log_return"],
                "end_idx": s["end_idx"]})
    return out


# ---------------------------------------------------------------- independent single-trade counterfactuals

class _Host:
    """What ev2._run_managed reads from an account: parameter schedule, eligibility and market states."""

    def __init__(self, params: Mapping[int, Mapping[str, Any]], schedule: Sequence[tuple[int, int]], elig: Any,
                 states: Sequence[Mapping[str, Any]]):
        self.params = {int(k): dict(v) for k, v in params.items()}
        self.schedule = sorted((int(a), int(b)) for a, b in schedule)
        self.elig, self.states = elig, states

    def version_at(self, t: int) -> int:
        v = self.schedule[0][1]
        for start, ver in self.schedule:
            if start <= t:
                v = ver
        return v


def single_trades(panel: Panel, spec: Mapping[str, Any], source: str, cfg: Mapping[str, Any], *,
                  items: Sequence[Mapping[str, Any]], params_by_version: Mapping[int, Mapping[str, Any]],
                  schedule: Sequence[tuple[int, int]], states: Sequence[Mapping[str, Any]],
                  equity_path: Mapping[int, float], end_idx: int, decider_factory: Callable) -> list[dict[str, Any]]:
    """items: {"key", "ticker", "side" ("long"/"short"), "stop" (stop JSON), "decided_idx", "params_version"}.
    Returns one row per item: status filled_closed / filled_marked / not_filled (+reason), R, exit reason, held."""
    elig = ev2.make_elig(panel, spec, cfg)
    pol = Policy2.from_spec(spec, cfg)
    costs = Costs2.from_config(cfg)
    init = float(cfg["initial_equity"])
    rows, slots = [], []
    for it in items:
        tk, d = str(it["ticker"]), int(it["decided_idx"])
        side = 1 if it["side"] == "long" else -1
        row = {"key": it["key"], "ticker": tk, "decided_idx": d, "day": panel.calendar[d]}
        rows.append(row)
        if d + 1 > end_idx:
            row["status"] = "immature"
            continue
        eq = float(equity_path.get(d, init))
        stop = stop_from_json(it["stop"])
        ref = float(panel.data[tk]["c"][d])
        state = {"equity": eq, "long_room": BIG, "short_room": BIG, "gross_room": BIG, "net_up_room": BIG,
                 "net_down_room": BIG}
        shares, why = queue_shares(stop, side, ref, state, pol, panel.adv20[tk][d] if math.isfinite(panel.adv20[tk][d]) else 0.0)
        if shares <= 0:
            row.update(status="not_filled", reason=why)
            continue
        if not has_open(panel, tk, d + 1):                     # the engine's own fill rule: the open alone
            row.update(status="not_filled", reason="no_open")
            continue
        o = float(panel.data[tk]["o"][d + 1])
        ratio = float(panel.data[tk]["split"][d + 1])
        if ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
            shares, ref, stop = math.floor(shares * ratio + 1e-9), ref / ratio, scale_stop(stop, ratio)
        order = Order("cf", tk, side, shares, ref, stop, 0.0, "counterfactual", d, int(it.get("params_version", 0)), 0)
        rooms = {"equity": eq, "long_room": BIG, "short_room": BIG, "gross_room": BIG, "net_up_room": BIG,
                 "net_down_room": BIG, "free_cash": BIG}
        adv = float(panel.adv20[tk][d]) if math.isfinite(panel.adv20[tk][d]) else 0.0
        n, init_stop, why = fill_shares(order, o, rooms, pol, costs, adv, tk in panel.etfs)
        if n <= 0:
            row.update(status="not_filled", reason=why)
            continue
        ce = ev2.ControlEngine2(panel, elig, pol, costs, None, strategy_id="cf", version=0,
                                params_by_version=params_by_version, schedule=schedule, initial_equity=init,
                                equity_path=equity_path)
        bps = costs.entry_bps(adv, tk in panel.etfs)
        rps = abs(o - init_stop)
        hard = o - side * pol.hard_stop_R * rps if (pol.stop_mode == "hybrid" and pol.hard_stop_R) else None
        ce.positions[tk] = Position(1, tk, side, n, "trade", d, d + 1, o, init_stop, init_stop, hard, rps, rps * n,
                                    int(it.get("params_version", 0)), elig.sector_of(tk), "counterfactual", "cf",
                                    entry_cost=n * o * bps / 1e4, last_px=o, equity_at_entry=eq)
        slots.append((row, 0, ce, tk, d + 1))
    if slots:
        if pol.manage:
            ev2._run_managed(panel, _Host(params_by_version, schedule, elig, states), slots, end_idx, decider_factory,
                             source)
        else:
            for _, _, ce, tk, start in slots:
                ce.fed = start
                he._step_control(ce, start, end_idx, first_session=True)
                t = start + 1
                while tk in ce.positions and t <= end_idx:
                    he._step_control(ce, t, end_idx)
                    t += 1
    for row, _, ce, tk, start in slots:
        closed = bool(ce.closed)
        pos = ce.closed[-1] if closed else ce.positions[tk]
        row.update(status="filled_closed" if closed else "filled_marked",
                   R=he._control_R(ce, tk, panel, end_idx), entry=panel.calendar[start], shares=pos.shares,
                   open_px=pos.open_px, initial_stop=pos.initial_stop,
                   exit=panel.calendar[pos.exit_idx] if closed else None, reason=pos.exit_reason if closed else "marked",
                   held=pos.held, mfe_R=ce.mfe.get(pos.pid, 0.0), mfe_close_R=ce.mfe_close.get(pos.pid, 0.0))
    return rows

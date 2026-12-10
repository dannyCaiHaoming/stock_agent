"""v2 Daily Action List: build, publish check, reconcile, render (design harness-v2-daily.md 2.3-2.4).

BUY / SHORT / EXIT / EXPIRE / HOLD follow the v1 list (product/daily/actions.py); v2 adds MFE and unrealized R on HOLD,
the ETF flag on openings, the pre-open hedge orders merged per (ETF, leg side) and rendered as BUY / SELL / SHORT /
COVER / HEDGE_CLOSE, and the post-open checkpoint as a rule (Engine2._plan_post_open: reduce only, no band, today's
time exits excluded). The official JSON carries no research field; its hash excludes only itself.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Callable, Mapping

from product.daily import actions as v1

TOL = 1e-6
POST_OPEN_RULE = ("after the open: base net B at open prices without positions that expire at this close; limit L = "
                  "max_ratio x |B|; B = 0 or a leg on the same side as B -> close that leg at this close; else only if "
                  "the legs' open value exceeds L, cut each leg to floor(shares x L / value) at this close; never adds, "
                  "no band")


SPLIT_NOTE = ("if this ETF splits on the execution day, each pre-open item is converted by the ratio and rounded down "
              "separately (items listed)")


def _hedge_actions(off: Mapping[str, Any]) -> list[dict[str, Any]]:
    merged: dict[tuple[str, int], dict[str, Any]] = {}
    for etf, side, delta in off.get("preopen_orders") or []:
        m = merged.setdefault((etf, int(side)), {"close": False, "delta": 0, "items": []})
        m["items"].append([etf, int(side), None if delta is None else int(delta)])
        if delta is None:
            m["close"] = True
        else:
            m["delta"] += int(delta)
    out = []
    for (etf, side), m in sorted(merged.items()):
        held = int((off.get("hedges") or {}).get(etf, {}).get("shares", 0))
        if m["close"]:
            act, shares = "HEDGE_CLOSE", held
            how = "SELL" if side > 0 else "COVER"
            note = f"{how} every share held at the next open (adjusted for splits)"
        elif m["delta"] == 0:
            continue
        else:
            act = ("BUY" if m["delta"] > 0 else "SELL") if side > 0 else ("SHORT" if m["delta"] > 0 else "COVER")
            shares, note = abs(m["delta"]), "next regular open, market; sized with the decision-day close; " + SPLIT_NOTE
        out.append({"action": act, "kind": "hedge", "ticker": etf, "leg_side": side, "shares": shares,
                    "held_before": held, "execution": note, "items": m["items"]})
    return out


def base_net(off: Mapping[str, Any], *, without_pending: bool = True) -> float:
    return sum(int(p["side"]) * p["shares"] * p["last_px"] for p in off["positions"]
               if p.get("kind", "trade") == "trade" and not (without_pending and p["pending"]))


def build_sleeve(binding: Mapping[str, Any], rec: Mapping[str, Any], exec_day: str, nominal: float,
                 etfs: set[str]) -> dict[str, Any]:
    s = v1.build_sleeve(binding, rec, exec_day, nominal)
    off = rec["official"]
    pos = {p["signal_id"]: p for p in off["positions"]}
    for a in s["actions"]:
        a["kind"] = "trade"
        if a["action"] in ("BUY", "SHORT"):
            a["is_etf"] = a["ticker"] in etfs
        else:
            p = pos.get(a["signal_id"], {})
            a["mfe_R"], a["unrealized_R"] = p.get("mfe_R"), p.get("unrealized_R")
    spec = binding["spec"]
    hedge = spec["position_and_hedge_policy"].get("hedge") or {}
    if hedge.get("instruments"):
        s["actions"] += _hedge_actions(off)
        max_hold = int(spec["exit_and_stop_geometry"]["max_hold_sessions"])
        s["hedge_post_open"] = {"rule": POST_OPEN_RULE, "max_ratio": hedge.get("max_ratio"),
                                "legs": {e: int(h["side"]) * int(h["shares"]) for e, h in (off.get("hedges") or {}).items()},
                                "base_net_close": round(base_net(off), 2),
                                "expiring_next_session": sorted(p["ticker"] for p in off["positions"]
                                                                if p.get("kind", "trade") == "trade" and not p["pending"]
                                                                and int(p["held"]) + 1 >= max_hold)}
    s.update({"sleeve": binding.get("sleeve"), "status": "promoted", "batch_no": binding.get("batch_no"),
              "promoted_at": binding.get("promoted_at"), "forward_start": binding.get("forward_start"),
              "same_signals_as": binding.get("same_signals_as")})
    return s


def check_sleeve(sleeve: Mapping[str, Any], rec: Mapping[str, Any], binding: Mapping[str, Any],
                 sector_of: Mapping[str, str], etfs: set[str]) -> tuple[list[str], list[str]]:
    """(problems that stop this sleeve, warnings)."""
    off = rec["official"]
    spec = binding["spec"]
    problems, warnings = [], []
    if off.get("hedge_invariant"):
        problems.append("HEDGE_INVARIANT")
    if off.get("unsettled"):
        problems.append("UNSETTLED")
    problems += cross_check(sleeve["actions"], off, int(spec["exit_and_stop_geometry"]["max_hold_sessions"]))
    keys = [(a.get("kind"), a.get("signal_id") or a["ticker"], a.get("leg_side")) for a in sleeve["actions"]]
    if len(keys) != len(set(keys)):
        problems.append("DUPLICATE_ACTION")
    pp = spec["position_and_hedge_policy"]
    eq = float(off["equity"])
    trades = [p for p in off["positions"] if p.get("kind", "trade") == "trade"]
    held = [p for p in trades if not p["pending"]]
    slots = {1: int(pp["long_slots"]) - sum(p["side"] > 0 for p in held),
             -1: int(pp["short_slots"]) - sum(p["side"] < 0 for p in held)}
    sec_cap = {1: int(pp["max_per_sector_long"]), -1: int(pp["max_per_sector_short"])}
    sectors: dict[tuple[int, str], int] = {}
    for p in held:
        k = (int(p["side"]), p["sector"])
        sectors[k] = sectors.get(k, 0) + 1
    every = off["positions"]                      # Engine2._queue: exposure of every position, hedge legs included
    long_ = sum(p["shares"] * p["last_px"] for p in every if p["side"] > 0)
    short = sum(p["shares"] * p["last_px"] for p in every if p["side"] < 0)
    for p in trades:
        if p["shares"] * p["last_px"] > float(pp["max_position_weight"]) * eq + TOL:
            warnings.append(f"EXISTING_WEIGHT_DRIFT: {p['ticker']}")
    trade_etfs = set(spec["universe_scope"].get("etf_trades") or ())
    for o in sorted(off["pending"], key=lambda x: x["order_no"]):
        side = int(o["side"])
        if (side > 0 and pp["direction"] == "short") or (side < 0 and pp["direction"] == "long"):
            problems.append(f"DIRECTION: {o['ticker']}")
        if o["ticker"] in etfs and o["ticker"] not in trade_etfs:
            problems.append(f"ETF_NOT_TRADABLE: {o['ticker']}")
        if slots[side] <= 0:
            problems.append(f"NO_SLOT: {o['ticker']}")
        slots[side] -= 1
        k = (side, sector_of.get(o["ticker"], "SPY"))
        if sectors.get(k, 0) >= sec_cap[side]:
            problems.append(f"SECTOR_FULL: {o['ticker']}")
        sectors[k] = sectors.get(k, 0) + 1
        mv = o["shares"] * o["ref"]
        if mv > float(pp["max_position_weight"]) * eq + TOL:
            problems.append(f"WEIGHT: {o['ticker']}")
        long_, short = (long_ + mv, short) if side > 0 else (long_, short + mv)
        if long_ > float(pp["long_cap"]) * eq + TOL or short > float(pp["short_cap"]) * eq + TOL:
            problems.append(f"SIDE_CAP: {o['ticker']}")
        if long_ + short > float(pp["gross_cap"]) * eq + TOL:
            problems.append(f"GROSS_CAP: {o['ticker']}")
        lo, hi = pp["net_range"]
        if not (float(lo) * eq - TOL <= long_ - short <= float(hi) * eq + TOL):
            problems.append(f"NET_RANGE: {o['ticker']}")
    problems += hedge_problems(off, spec)
    return problems, warnings


def hedge_problems(off: Mapping[str, Any], spec: Mapping[str, Any]) -> list[str]:
    """The legs after every pre-open order: opposite to the base, never flipped, within max_ratio x |B| at the close,
    from the menu and disjoint from traded names; a two-sided base carries no hedge; the adds within the account caps
    with every queued entry filled (the adverse case)."""
    hedge = spec["position_and_hedge_policy"].get("hedge") or {}
    orders = off.get("preopen_orders") or []
    legs0 = off.get("hedges") or {}
    if not orders and not legs0:
        return []
    if not hedge.get("instruments"):
        return ["HEDGE_WITHOUT_POLICY"]
    p = []
    trades = [x for x in off["positions"] if x.get("kind", "trade") == "trade"]
    if {int(x["side"]) for x in trades} == {1, -1}:
        p.append("HEDGE_ON_TWO_SIDED_BASE")
    b = base_net(off)
    result = {e: int(h["side"]) * int(h["shares"]) for e, h in legs0.items()}
    px = {e: float(h["last_px"]) for e, h in legs0.items()}
    for h in off.get("hedge_log") or []:                 # a leg opened tonight is priced by the pre-open checkpoint
        if h.get("point") == "preopen":
            for e, v in (h.get("prices") or {}).items():
                if isinstance(v, (int, float)):
                    px.setdefault(e, float(v))
    for etf, side, delta in orders:
        cur = result.get(etf, 0)
        if delta is None:
            result[etf] = 0
        else:
            new = abs(cur) + int(delta) if cur * int(side) >= 0 else None
            if new is None or new < 0:
                p.append(f"HEDGE_FLIP: {etf}")
                continue
            result[etf] = int(side) * new
    names = {x["ticker"] for x in trades} | {o["ticker"] for o in off["pending"]}
    for etf, n in result.items():
        if etf not in hedge["instruments"]:
            p.append(f"HEDGE_OFF_MENU: {etf}")
        if etf in names:
            p.append(f"HEDGE_TRADED_NAME: {etf}")
        if n and (b == 0 or n * b > 0):
            p.append(f"HEDGE_SIDE: {etf}")
    value = sum(abs(n) * px.get(e, 0.0) for e, n in result.items())
    if any(n and e not in px for e, n in result.items()):
        p.append("HEDGE_PRICE_UNKNOWN")
    if value > float(hedge.get("max_ratio", 0.0)) * abs(b) * (1 + 1e-6) + TOL:
        p.append("HEDGE_OVER_RATIO")
    held0 = {e: int(h["side"]) * int(h["shares"]) for e, h in legs0.items()}
    add_long = sum(max(0, n - max(0, held0.get(e, 0))) * px.get(e, 0.0) for e, n in result.items() if n > 0)
    add_short = sum(max(0, -n - max(0, -held0.get(e, 0))) * px.get(e, 0.0) for e, n in result.items() if n < 0)
    if add_long > 0 or add_short > 0:              # Engine2._cap_shares: the bounds the added leg's side can break
        pp = spec["position_and_hedge_policy"]
        eq = float(off["equity"])
        lg = sum(x["shares"] * x["last_px"] for x in trades if x["side"] > 0 and not x["pending"])
        sh = sum(x["shares"] * x["last_px"] for x in trades if x["side"] < 0 and not x["pending"])
        lg += sum(n * px.get(e, 0.0) for e, n in result.items() if n > 0)
        sh += sum(-n * px.get(e, 0.0) for e, n in result.items() if n < 0)
        q_long = sum(o["shares"] * o["ref"] for o in off["pending"] if o["side"] > 0)
        q_short = sum(o["shares"] * o["ref"] for o in off["pending"] if o["side"] < 0)
        lo, hi = pp["net_range"]
        if lg + sh + q_long + q_short > float(pp["gross_cap"]) * eq + TOL:
            p.append("HEDGE_ADD_OVER_CAP: gross")
        if add_long > 0 and (lg + q_long > float(pp["long_cap"]) * eq + TOL or lg + q_long - sh > float(hi) * eq + TOL):
            p.append("HEDGE_ADD_OVER_CAP: long side")
        if add_short > 0 and (sh + q_short > float(pp["short_cap"]) * eq + TOL or
                              lg - sh - q_short < float(lo) * eq - TOL):
            p.append("HEDGE_ADD_OVER_CAP: short side")
        if add_long > 0:                                   # Engine2._projected_bounds cash_lo, before the add
            short0 = sum(x["shares"] * x["last_px"] for x in trades if x["side"] < 0 and not x["pending"]) + \
                sum(-n * px.get(e, 0.0) for e, n in held0.items() if n < 0)
            if not isinstance(off.get("cash"), (int, float)):
                p.append("HEDGE_CASH_UNKNOWN")
            elif add_long * 1.002 > (float(off["cash"]) - q_long - short0 - q_short) * (1 + 1e-6) + TOL:
                p.append("HEDGE_ADD_OVER_CAP: cash")
    return p


def cross_check(acts: list[Mapping[str, Any]], off: Mapping[str, Any], max_hold: int) -> list[str]:
    """Each action against the ledger facts it must come from, both ways (independent of build_sleeve): every queued
    order is one BUY / SHORT with its shares, every trade position is exactly one EXIT (pending exit), EXPIRE (last
    session) or HOLD, every pre-open hedge item sits in the hedge action of its (ETF, leg side)."""
    p: list[str] = []
    want: dict[tuple, tuple] = {}
    for o in off.get("pending") or []:
        want[("trade", o["signal_id"])] = ("BUY" if int(o["side"]) > 0 else "SHORT", o["ticker"], int(o["shares"]))
    for x in off.get("positions") or []:
        if x.get("kind", "trade") != "trade":
            continue
        act = "EXIT" if x["pending"] else ("EXPIRE" if int(x["held"]) + 1 >= max_hold else "HOLD")
        want[("trade", x["signal_id"])] = (act, x["ticker"], int(x["shares"]))
    items: dict[tuple, list] = {}
    for etf, side, delta in off.get("preopen_orders") or []:
        items.setdefault(("hedge", etf, int(side)), []).append([etf, int(side), None if delta is None else int(delta)])
    legs = off.get("hedges") or {}

    def hedge_want(etf: str, side: int, its: list) -> tuple:
        """(action, shares, items) from the ledger alone: any full close -> HEDGE_CLOSE of the leg held at the
        close; else the net change, BUY / SELL on a long leg, SHORT / COVER on a short leg."""
        if any(d is None for _, _, d in its):
            return ("HEDGE_CLOSE", int((legs.get(etf) or {}).get("shares", 0)), its)
        net = sum(d for _, _, d in its)
        act = ("BUY" if net > 0 else "SELL") if side > 0 else ("SHORT" if net > 0 else "COVER")
        return (act, abs(net), its)
    have: dict[tuple, tuple] = {}
    for a in acts:
        if a.get("kind") == "hedge":
            key = ("hedge", a["ticker"], int(a["leg_side"]))
            val = (a["action"], int(a["shares"]), a.get("items"))
        else:
            key = ("trade", a.get("signal_id"))
            val = (a["action"], a["ticker"], int(a["queued_shares"] if a["action"] in ("BUY", "SHORT") else a["shares"]))
        if key in have:
            p.append(f"DUPLICATE_ACTION: {key[1]}")
        have[key] = val
    for k, v in want.items():
        if have.get(k) != v:
            p.append(f"MISMATCH: {k[1]} ledger {v} list {have.get(k)}")
    for k, v in items.items():
        net = sum(0 if d is None else d for _, _, d in v)
        if any(d is None for _, _, d in v) or net != 0:
            exp = hedge_want(k[1], k[2], v)
            if have.get(k) != exp:
                p.append(f"HEDGE_ITEMS: {k[1]} ledger {exp} list {have.get(k)}")
        elif k in have:                                    # items that cancel out publish no action
            p.append(f"NO_SOURCE: {k[1]} (pre-open items net to zero)")
    for k in have:
        if k not in want and k not in items:
            p.append(f"NO_SOURCE: {k[1]}")
    return p


def _conv(n: int, ratio: float) -> int:
    return int(math.copysign(math.floor(abs(n) * ratio + 1e-9), n)) if ratio != 1.0 else int(n)


def reconcile(sleeve: Mapping[str, Any], next_rec: Mapping[str, Any], *,
              split_of: Callable[[str], float] = lambda e: 1.0,
              has_open: Callable[[str], bool] = lambda e: True) -> list[str]:
    """v1 reconciliation for stock and ETF orders, plus the hedge branches of design 2.4. Quantities are converted
    item by item with the execution day's split ratio (Engine2._corporate_actions); an add left unfilled is accepted
    only when the ETF had no open that day."""
    trade = {**sleeve, "actions": [a for a in sleeve["actions"] if a.get("kind") == "trade"]}
    problems = v1.reconcile(trade, next_rec)
    off = next_rec["official"]
    opened = [h for h in off.get("hedge_log") or [] if h.get("point") == "open"]
    legs_open = opened[0]["legs"] if opened else None
    hedge_exits = {x["ticker"] for x in off["exits"]
                   if x.get("kind") == "hedge" and x.get("reason") in ("hedge_rebalance", "cash_in_lieu")}
    legs_now = off.get("hedges") or {}

    def closed(etf: str, held_before: int) -> bool:
        return etf not in legs_now and (held_before == 0 or etf in hedge_exits)
    for a in sleeve["actions"]:
        if a.get("kind") != "hedge":
            continue
        etf = a["ticker"]
        if off.get("hedge_invariant"):
            continue                                       # the official record marks the session undecidable
        if a["action"] == "HEDGE_CLOSE":
            if legs_open is not None and legs_open.get(etf, 0) != 0:
                problems.append(f"HEDGE_CLOSE_UNRECONCILED: {etf}")
            elif legs_open is None and not closed(etf, a["held_before"]):
                problems.append(f"HEDGE_CLOSE_UNRECONCILED: {etf}")
            continue
        ratio = float(split_of(etf))
        held = _conv(int(a["held_before"]), ratio)
        moved = sum(_conv(int(d), ratio) for _, _, d in (a.get("items") or []) if d is not None) \
            if a.get("items") else (a["shares"] if a["action"] not in ("SELL", "COVER") else -a["shares"])
        if a["action"] in ("SELL", "COVER"):
            want = a["leg_side"] * (held + moved)
            if legs_open is None:
                if not (want == 0 and closed(etf, a["held_before"])):
                    problems.append(f"HEDGE_REDUCE_UNRECONCILED: {etf} no open entry")
            elif legs_open.get(etf, 0) != want:
                problems.append(f"HEDGE_REDUCE_UNRECONCILED: {etf} {legs_open.get(etf, 0)} != {want}")
        else:                                              # an add: filled at the open, or skipped without an open
            want = a["leg_side"] * (held + moved)
            got = legs_open.get(etf, 0) if legs_open is not None else 0
            if got == a["leg_side"] * held and got != want:
                if has_open(etf):
                    problems.append(f"HEDGE_ADD_UNRECONCILED: {etf} not filled although it had an open")
            elif got != want:
                problems.append(f"HEDGE_ADD_UNRECONCILED: {etf} {got}")
    for h in opened:
        after = h.get("after_moc") or {}
        for etf, n in after.items():
            leg = (off.get("hedges") or {}).get(etf)
            have = int(leg["side"]) * int(leg["shares"]) if leg else 0
            if have != n and not off.get("hedge_invariant"):
                problems.append(f"HEDGE_MOC_UNRECONCILED: {etf} {have} != {n}")
    return problems


ACTION_KEYS = ("decision_day", "exec_day", "sleeves", "excluded", "bindings_basis", "promotions")


def actions_sha(doc: Mapping[str, Any]) -> str:
    """The decision content only (no generation time, warnings or code digests): stable across reruns of one day."""
    body = {k: doc.get(k) for k in ACTION_KEYS}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def content_sha(doc: Mapping[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k != "content_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def render_md(doc: Mapping[str, Any], appendix_line: str | None = None) -> str:
    lines = [f"# Daily Action List v2 — decision {doc['decision_day']}, execution {doc['exec_day']}", ""]
    if doc.get("historical"):
        lines += ["**HISTORICAL** — generated after the execution day's open; not a current instruction.", ""]
    if doc.get("untrusted"):
        lines += [f"**REGISTRY UNTRUSTED** — no list published today ({doc['untrusted']}). This is not 'zero "
                  f"promotions'.", ""]
    lines += [f"- Promoted v2 strategies: {doc.get('promotions')} (registry lines used: bindings_basis; the full "
              f"snapshot is in receipt.json)", "- Broker access: read only. This file places no orders."]
    lines += [f"- WARNING: {w}" for w in doc.get("warnings", [])]
    lines += [f"- Excluded {x['trial_id']}: {', '.join(x['reasons'])}" for x in doc.get("excluded", [])]
    lines.append("")
    sleeves = doc.get("sleeves") or []
    failed = bool(doc.get("untrusted")) or any(str(w).startswith("RUN_FAILED") for w in doc.get("warnings", []))
    stopped = [(s["trial_id"], s["no_list"]) for s in sleeves if s.get("no_list")]
    stopped += [(x["trial_id"], ", ".join(x.get("reasons", []))) for x in doc.get("excluded", [])
                if x.get("currently_promoted")]                      # promoted but not published (astra r1 #10)
    if failed:
        lines += ["## Actions", "", "**No list published today** (see the warnings above).", ""]
    elif stopped:
        lines += ["## Actions", ""] + [f"- **No list published for {t}**: {why}" for t, why in stopped]
        lines.append("")
    elif not any(s.get("actions") for s in sleeves):
        if not doc.get("promotions"):
            why = "No v2 strategy is promoted"
        elif not sleeves:
            why = "Every promoted v2 strategy was demoted in this run"
        else:
            why = "Every promoted v2 strategy published its list and none has actions"
        lines += ["## Actions", "", why + ": **no actions** today.", ""]
    for name in ("A", "B", "C"):
        group = [s for s in sleeves if s.get("sleeve") == name]
        if not group:
            continue
        lines += [f"## Sleeve {name}", ""]
        for s in group:
            title = (f"### {s['trial_id']} — {s.get('strategy')} ({s.get('mechanism')}), batch {s.get('batch_no')} "
                     f"promoted {s.get('promoted_at')}, forward since {s.get('forward_start')}")
            lines += [title, ""]
            if s.get("same_signals_as"):
                lines += [f"SAME_SIGNALS_AS {s['same_signals_as']}: shares the base entry logic; the hedge changes "
                          f"equity and capacity (and the chosen parameters may differ), so share counts or fills can "
                          f"differ. Execute each official account on its own, or only one of them.", ""]
            if s.get("no_list"):
                lines += [f"No list today: {s['no_list']}", ""]
                continue
            lines += [f"Official equity {s['official_equity']:.2f}; nominal {s['nominal']:.2f}", "",
                      "| action | ticker | official shares | nominal est. | ref | stop / note | MFE R / now R | held/max |",
                      "| --- | --- | --- | --- | --- | --- | --- | --- |"]
            for a in s["actions"]:
                if a.get("kind") == "hedge":
                    its = "; ".join(f"{'close all' if d is None else f'{d:+d}'}" for _, _, d in a.get("items") or [])
                    lines.append(f"| {a['action']} (hedge) | {a['ticker']} | {a['shares']} (items: {its}) | — | — | "
                                 f"{a['execution']} | — | — |")
                elif a["action"] in ("BUY", "SHORT"):
                    lines.append(f"| {a['action']}{' (ETF)' if a.get('is_etf') else ''} | {a['ticker']} | "
                                 f"{a['queued_shares']} | {a['nominal_estimate_shares']} | {a['ref_close']} | "
                                 f"{a['stop_rule']['type']} ≈ {a['est_initial_stop']} | — | 0/{a['max_hold']} |")
                else:
                    r2 = lambda x: round(x, 2) if isinstance(x, (int, float)) else "—"   # noqa: E731
                    note = f"stop {a['stop']}" + (f"; reason {a['reason']}" if a.get("reason") else "")
                    lines.append(f"| {a['action']} | {a['ticker']} | {a['shares']} | — | — | {note} | "
                                 f"{r2(a.get('mfe_R'))} / {r2(a.get('unrealized_R'))} | {a['held']}/{a['max_hold']} |")
            if s.get("hedge_post_open"):
                h = s["hedge_post_open"]
                lines += ["", f"Post-open hedge checkpoint (rule, not a quantity): {h['rule']}. Legs {h['legs']}; "
                              f"base net at the close {h['base_net_close']}; max_ratio {h['max_ratio']}; expiring "
                              f"next session {h['expiring_next_session']}."]
            lines.append("")
    lines.append(f"content_sha256: {doc.get('content_sha256')}")
    if appendix_line:
        lines += ["", appendix_line]
    return "\n".join(lines) + "\n"

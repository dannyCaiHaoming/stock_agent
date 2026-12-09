"""Daily Action List: build, publish check, reconcile, render (design harness-daily.md 2.2-2.4).

Authoritative quantities are the official account's queued shares; the nominal-size figure is an estimate shown
beside them. Execution day = the next regular session after the record's day.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Mapping

from product.harness.engine import resolve_stop
from product.harness.plugin_host import stop_from_json

TOL = 1e-6


def _spec_fields(spec: Mapping[str, Any]) -> dict[str, Any]:
    ex = spec["exit_and_stop_geometry"]
    return {"hard_stop_R": ex.get("hard_stop_R"), "max_hold": int(ex["max_hold_sessions"]),
            "max_gap_pct": spec["entry_mechanism"].get("max_gap_pct"), "mechanism": spec["mechanism_hypothesis"]
            ["mechanism_class"] if "mechanism_hypothesis" in spec else None}


def _exec_note(max_gap_pct: Any) -> str:
    base = "next regular open, market; actual shares, initial stop and hard stop are set at the fill"
    return base + (f"; skipped if |open/ref - 1| > {max_gap_pct}" if max_gap_pct is not None else "")


def build_sleeve(binding: Mapping[str, Any], rec: Mapping[str, Any], exec_day: str, nominal: float) -> dict[str, Any]:
    spec = binding["spec"]
    sf = _spec_fields(spec)
    off = rec["official"]
    equity = float(off["equity"])
    scale = nominal / equity if equity > 0 else 0.0
    actions = []
    for o in sorted(off["pending"], key=lambda x: x["order_no"]):
        side = int(o["side"])
        est = resolve_stop(stop_from_json(o["stop"]), float(o["ref"]), side)
        actions.append({"action": "BUY" if side > 0 else "SHORT", "signal_id": o["signal_id"], "ticker": o["ticker"],
                        "side": side, "queued_shares": int(o["shares"]),
                        "nominal_estimate_shares": int(math.floor(o["shares"] * scale + 1e-9)),
                        "ref_close": o["ref"], "stop_rule": o["stop"],
                        "est_initial_stop": round(est, 4) if est is not None else None,
                        "est_1R": round(abs(o["ref"] - est) * o["shares"], 2) if est is not None else None,
                        "hard_stop_R": sf["hard_stop_R"], "max_hold": sf["max_hold"],
                        "execution": _exec_note(sf["max_gap_pct"]), "tag": o["tag"]})
    for p in off["positions"]:
        if p["kind"] != "trade":
            continue
        base = {"signal_id": p["signal_id"], "ticker": p["ticker"], "side": int(p["side"]), "shares": int(p["shares"]),
                "stop": p["stop"], "hard": p["hard"], "held": int(p["held"]), "max_hold": sf["max_hold"]}
        if p["pending"]:
            actions.append({"action": "EXIT", **base, "reason": p["pending"],
                            "execution": "next open with a valid bar (deferred while there is none)"})
        elif int(p["held"]) + 1 >= sf["max_hold"]:
            actions.append({"action": "EXPIRE", **base,
                            "execution": "close of the next session, if it has a valid bar and the position was not "
                                         "stopped at that open (gap) or intraday (hard stop); no bar defers it"})
        else:
            actions.append({"action": "HOLD", **base})
    return {"trial_id": binding["trial_id"], "strategy": f"{spec['strategy_id']} v{spec['version']}",
            "mechanism": sf["mechanism"], "decision_day": rec["day"], "exec_day": exec_day,
            "official_equity": equity, "nominal": nominal, "actions": actions,
            "later_promotions": binding.get("later_promotions", []),
            "official_record_sha256": hashlib.sha256(json.dumps(off, sort_keys=True).encode()).hexdigest()}


def check_sleeve(sleeve: Mapping[str, Any], rec: Mapping[str, Any], spec: Mapping[str, Any],
                 sector_of: Mapping[str, str]) -> tuple[list[str], list[str]]:
    """(problems that stop this sleeve, warnings). Two-way, field by field, plus new-opening capacity."""
    off = rec["official"]
    sf = _spec_fields(spec)
    problems, warnings = [], []
    acts = sleeve["actions"]
    ids = [a["signal_id"] for a in acts]
    if len(ids) != len(set(ids)):
        problems.append("DUPLICATE_ACTION")
    expected = build_sleeve({"trial_id": sleeve["trial_id"], "spec": spec,
                             "later_promotions": sleeve.get("later_promotions", [])},
                            rec, sleeve["exec_day"], sleeve["nominal"])["actions"]
    by_id = {a["signal_id"]: a for a in acts}
    exp_id = {a["signal_id"]: a for a in expected}
    for sid in set(exp_id) - set(by_id):
        problems.append(f"MISSING: {exp_id[sid]['action']} {exp_id[sid]['ticker']}")
    for sid in set(by_id) - set(exp_id):
        problems.append(f"NO_SOURCE: {by_id[sid]['action']} {by_id[sid]['ticker']}")
    for sid in set(by_id) & set(exp_id):
        if by_id[sid] != exp_id[sid]:
            diff = sorted(k for k in set(by_id[sid]) | set(exp_id[sid]) if by_id[sid].get(k) != exp_id[sid].get(k))
            problems.append(f"FIELD_MISMATCH: {exp_id[sid]['ticker']} {diff}")
    # new-opening capacity, engine _queue semantics: slots and sectors count positions not pending exit;
    # money exposure counts every position (at last close) plus the new orders (at reference price)
    pp = spec["position_and_hedge_policy"]
    eq = float(off["equity"])
    trades = [p for p in off["positions"] if p["kind"] == "trade"]
    held = [p for p in trades if not p["pending"]]
    slots = int(pp["max_positions"]) - len(held)
    sectors: dict[str, int] = {}
    for p in held:
        sectors[p["sector"]] = sectors.get(p["sector"], 0) + 1
    long_ = sum(p["shares"] * p["last_px"] for p in off["positions"] if p["side"] > 0)
    short = sum(p["shares"] * p["last_px"] for p in off["positions"] if p["side"] < 0)
    for p in trades:
        if p["shares"] * p["last_px"] > float(pp["max_position_weight"]) * eq + TOL:
            warnings.append(f"EXISTING_WEIGHT_DRIFT: {p['ticker']}")
    for o in sorted(off["pending"], key=lambda x: x["order_no"]):
        side = int(o["side"])
        if (side > 0 and pp["direction"] == "short") or (side < 0 and pp["direction"] == "long"):
            problems.append(f"DIRECTION: {o['ticker']}")
        if slots <= 0:
            problems.append(f"NO_SLOT: {o['ticker']}")
        slots -= 1
        sec = sector_of.get(o["ticker"], "SPY")
        if sectors.get(sec, 0) >= int(pp["max_per_sector"]):
            problems.append(f"SECTOR_FULL: {o['ticker']}")
        sectors[sec] = sectors.get(sec, 0) + 1
        mv = o["shares"] * o["ref"]
        if mv > float(pp["max_position_weight"]) * eq + TOL:
            problems.append(f"WEIGHT: {o['ticker']}")
        if side > 0:
            long_ += mv
        else:
            short += mv
        if long_ > float(pp["long_cap"]) * eq + TOL or short > float(pp["short_cap"]) * eq + TOL:
            problems.append(f"SIDE_CAP: {o['ticker']}")
        if long_ + short > float(pp["gross_cap"]) * eq + TOL:
            problems.append(f"GROSS_CAP: {o['ticker']}")
        net = long_ - short
        lo, hi = pp["net_range"]
        if not (float(lo) * eq - TOL <= net <= float(hi) * eq + TOL):
            problems.append(f"NET_RANGE: {o['ticker']}")
    return problems, warnings


def reconcile(sleeve: Mapping[str, Any], next_rec: Mapping[str, Any]) -> list[str]:
    """Day d's list against the official record of the execution day, accepting what the engine may legally do."""
    off = next_rec["official"]
    events = {e["signal_id"]: e for e in off["events"]}
    exits = {x["signal_id"]: x for x in off["exits"]}
    pos = {p["signal_id"]: p for p in off["positions"]}
    problems = []
    listed_opens = set()
    for a in sleeve["actions"]:
        sid, tk = a["signal_id"], a["ticker"]
        if a["action"] in ("BUY", "SHORT"):
            listed_opens.add(sid)
            e = events.get(sid)
            if e is None or e["status"] not in ("filled", "unfilled") or e["side"] != a["side"]:
                problems.append(f"OPEN_UNRECONCILED: {tk}")
        elif a["action"] == "EXIT":
            if not (sid in exits or (sid in pos and pos[sid]["pending"])):
                problems.append(f"EXIT_UNRECONCILED: {tk}")
        elif a["action"] == "EXPIRE":
            ok = sid in exits or (sid in pos and pos[sid]["held"] == a["held"])   # any exit; no bar: deferred
            if not ok:
                problems.append(f"EXPIRE_UNRECONCILED: {tk}")
        elif a["action"] == "HOLD":
            if sid in exits and exits[sid]["reason"] == "time":
                problems.append(f"HOLD_EXPIRED: {tk}")
            elif not (sid in pos or sid in exits):
                problems.append(f"HOLD_LOST: {tk}")
    for e in off["events"]:
        if e["status"] == "filled" and e["signal_id"] not in listed_opens:
            problems.append(f"FILL_NOT_LISTED: {e['ticker']}")
    return problems


def content_sha(doc: Mapping[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k not in ("content_sha256", "research_summary")}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def render_md(doc: Mapping[str, Any]) -> str:
    lines = [f"# Daily Action List — decision {doc['decision_day']}, execution {doc['exec_day']}", ""]
    if doc.get("historical"):
        lines += ["**HISTORICAL** — generated after the execution day's open; not a current instruction.", ""]
    lines += [f"- Registry snapshot: {doc['registry']['lines']} lines, sha256 {doc['registry']['sha256'][:12]}…; "
              f"promoted strategies: {doc['promotions']}", f"- Broker access: read only. This file places no orders."]
    for w in doc.get("warnings", []):
        lines.append(f"- WARNING: {w}")
    for x in doc.get("excluded", []):
        lines.append(f"- Excluded {x['trial_id']}: {', '.join(x['reasons'])}")
    lines.append("")
    if not doc["sleeves"]:
        lines += ["## Actions", "", "No promoted strategy: **no actions** today.", ""]
    for s in doc["sleeves"]:
        lines += [f"## Sleeve {s['trial_id']} — {s['strategy']} ({s['mechanism']})", ""]
        if s.get("no_list"):
            lines += [f"No list today: {s['no_list']}", ""]
            continue
        lines += ["| action | ticker | official shares | nominal est. | ref | stop rule / stop | hard R | held/max | "
                  "execution |", "| --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
        for a in s["actions"]:
            if a["action"] in ("BUY", "SHORT"):
                lines.append(f"| {a['action']} | {a['ticker']} | {a['queued_shares']} | {a['nominal_estimate_shares']} | "
                             f"{a['ref_close']} | {a['stop_rule']['type']} ≈ {a['est_initial_stop']} (1R ≈ {a['est_1R']}) | "
                             f"{a['hard_stop_R']} | 0/{a['max_hold']} | {a['execution']} |")
            else:
                lines.append(f"| {a['action']} | {a['ticker']} | {a['shares']} | — | — | {a['stop']} | {a['hard']} | "
                             f"{a['held']}/{a['max_hold']} | {a.get('execution', 'keep')} |")
        lines.append("")
    rs = doc.get("research_summary")
    if rs:
        lines += ["## Internal research status (not advice, not part of the list)", "",
                  "```", json.dumps(rs, ensure_ascii=False, indent=1), "```", ""]
    lines.append(f"content_sha256: {doc.get('content_sha256')}")
    return "\n".join(lines) + "\n"

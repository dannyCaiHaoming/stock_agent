"""One decision close of the shadow account's position events (design harness-v2-llm-events.md 2.1-2.3).

For each held position: deterministic detection; no trigger -> no call; a trigger -> one input package, two isolated
calls, the combined action. If the real (or simulated) clock is already past the next regular open, the record is
MISSED with the default action and the model is never called after the fact.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from product.arena import clock
from product.arena_v2 import events, llm

Caller = Callable[[str, Path, str, list], dict]


def position_inputs(eng: Any) -> list[dict[str, Any]]:
    """The shadow engine's trade positions at its last close, as the detector reads them."""
    out = []
    for p in eng.positions.values():
        out.append({"signal_id": p.signal_id, "ticker": p.ticker, "side": p.side, "shares": p.shares,
                    "open_px": p.open_px, "entry_day": eng.p.calendar[p.entry_idx], "stop": p.stop, "hard": p.hard,
                    "held": p.held, "last_px": p.last_px, "pending": p.pending, "sector": p.sector,
                    "unrealized_R": eng.pnl(p, p.last_px) / p.R0 if p.R0 else 0.0,
                    "mfe_R": eng.mfe.get(p.pid, 0.0), "is_etf": eng.is_etf(p.ticker),
                    "protected": p.signal_id in getattr(eng, "protected", set())})
    return sorted(out, key=lambda x: x["ticker"])


def decide(positions: Sequence[Mapping[str, Any]], *, decision_day: str, prev_close: datetime, close_at: datetime,
           next_open: datetime, exec_day: str, fetch: events.Fetch, caller: Caller, run_dir: Path,
           now: Callable[[], datetime], market_for: Callable[[Mapping[str, Any]], dict]) -> list[dict[str, Any]]:
    records = []
    for pos in positions:
        det = events.detect(pos, prev_close, close_at, fetch)
        base = {"position_id": pos["signal_id"], "ticker": pos["ticker"], "decision_day": decision_day,
                "exec_day": exec_day, "triggers": [t["trigger"] for t in det["triggers"]], "skip": det.get("skip"),
                "data_errors": det.get("data_errors"),
                "estimate": next((t for t in det["triggers"] if t.get("trigger") == "ESTIMATE_DOWN"), None)}
        if not det["allowed"]:
            records.append({**base, "status": "NO_CALL", "action": det.get("default") or "HOLD"})
            continue
        if now() >= next_open:
            records.append({**base, "status": "MISSED", "action": det["default"]})
            continue
        pkg = events.build_package(pos, det, market_for(pos), close_at, fetch, decision_day)
        wd = run_dir / "llm" / f"{pos['signal_id']}-{decision_day}"
        wd.mkdir(parents=True, exist_ok=True)
        (wd / "input.json").write_text(json.dumps(pkg, indent=1, ensure_ascii=False, default=str))
        msg = events.render(pkg)
        r1 = caller(msg, wd, "run1", det["allowed"])
        r2 = caller(msg, wd, "run2", det["allowed"])
        fin = llm.final(r1, r2, det["default"])
        late = clock.parse_utc(fin["decided_at_raw"]) > next_open
        records.append({**base, "status": "DECIDED", "action": fin["action"], "default": det["default"],
                        "allowed": det["allowed"], "decided_at_raw": fin["decided_at_raw"],
                        "decided_at": fin["decided_at"], "late": late, "model": llm.MODEL,
                        "input_sha256": pkg["input_sha256"], "unstable": fin["unstable"],
                        "invalid_runs": fin["invalid_runs"], "runs": fin["runs"],
                        "replies": [r1.get("reply"), r2.get("reply")], "errors": [r1.get("error"), r2.get("error")],
                        "facts": len(pkg["facts"]), "rejected_after_decision": pkg["rejected_after_decision"]})
    return records


def engine_actions(records: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Only decided, non-default actions reach the shadow engine (lateness is judged again by the engine)."""
    return [{"position_id": r["position_id"], "action": r["action"], "decided_at": r["decided_at"],
             "model": r["model"], "input_sha256": r["input_sha256"]}
            for r in records if r.get("status") == "DECIDED" and r["action"] != r.get("default")]

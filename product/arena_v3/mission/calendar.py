"""Formal day status (design harness-v3-mission.md §9; first-round B10; second-round N6).

Pure rules the daily cycle applies:
- one calendar record per expected XNYS session: terminal state per route, optional Mission version, optional
  mechanical catch-up object, whether the account is determinable, the day's question ids and the failure proof;
- prices obtained after a day's cutoff go only into a marked mechanical catch-up object (never into that day's
  contemporaneous version, never into any model input); a later formal version may absorb only history objects that
  were obtained and protected before its own cutoff;
- the duplicate / probe-exclusion window is the previous 20 XNYS sessions by calendar position: a day without
  questions still takes its place and the window is not stretched;
- state priority: a day never started without a verifiable data-failure proof is MISSED; a proven data-check
  failure is DATA_NOT_READY; budget, model, validation and lateness follow the attempt rules; a late event never
  rewrites a terminal.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping, Sequence

from product.arena_v3 import snapshot as sn
from product.arena_v3.store import Store, canonical, sha256_hex

WINDOW = 20
ROUTES = ("A", "B", "C", "D")


class CalendarError(RuntimeError):
    pass


def record(day: str, *, states: Mapping[str, str], version: str | None, catchup: str | None,
           determinable: bool, questions: Sequence[str], failure: Mapping[str, Any] | None) -> dict:
    if version is None and catchup is None and determinable:
        raise CalendarError(f"NO_BASIS: {day} has neither a version nor a catch-up object")
    if version is None and not failure:
        raise CalendarError(f"FAILURE_PROOF_REQUIRED: {day}")
    return {"schema": "calendar_day/v1", "day": day, "states": dict(sorted(states.items())), "version": version,
            "catchup": catchup, "determinable": determinable, "questions": sorted(questions),
            "failure": dict(failure) if failure else None}


def contiguous(rows: Sequence[Mapping[str, Any]], sessions: Sequence[str]) -> None:
    """One record per expected session, in order, none skipped."""
    days = [r["day"] for r in rows]
    if days != list(sessions)[:len(days)]:
        raise CalendarError("CALENDAR_GAP_OR_ORDER")


def window(rows: Sequence[Mapping[str, Any]], day: str, sessions: Sequence[str]) -> list[str]:
    """Question tickers... ids of the previous WINDOW sessions by calendar position (days without questions count)."""
    i = list(sessions).index(day)
    prior = set(list(sessions)[max(0, i - WINDOW):i])
    by_day = {r["day"]: r for r in rows}
    missing = sorted(prior - set(by_day))
    if missing:
        raise CalendarError(f"CALENDAR_MISSING: {missing[0]}")
    return [q for d in sorted(prior) for q in by_day[d]["questions"]]


def catchup_object(store: Store, *, day: str, observed_at: str, cutoff_utc: str, source: str, content_sha256: str,
                   purpose: str, continues: str | None) -> str:
    """A mechanical catch-up record for a session whose execution data arrived after its cutoff."""
    obs, cut = sn.parse_ts(observed_at), sn.parse_ts(cutoff_utc)
    if obs is None or cut is None:
        raise CalendarError("TIME_UNVERIFIABLE")
    if obs <= cut:
        raise CalendarError("NOT_A_CATCHUP: observed before the cutoff belongs to the day's own receipt")
    if purpose not in ("mechanical_execution", "recovery"):
        raise CalendarError(f"PURPOSE_INVALID: {purpose}")
    store.get_bytes(content_sha256)
    return store.put_json({"schema": "catchup/v1", "day": day, "observed_at": observed_at, "cutoff_utc": cutoff_utc,
                           "source": source, "content_sha256": content_sha256, "purpose": purpose,
                           "continues": continues, "label": "after the cutoff: not a decision-time record"})


def may_absorb(obj_obtained_at: str, protected_at: str | None, version_cutoff_utc: str) -> bool:
    """A later formal version may absorb a history object only if it was obtained and protected (receipt proof)
    before that version's own cutoff."""
    o, p, c = sn.parse_ts(obj_obtained_at), sn.parse_ts(protected_at) if protected_at else None, \
        sn.parse_ts(version_cutoff_utc)
    return bool(o and p and c and o < c and p < c)


def model_input_clean(sources: Sequence[Mapping[str, Any]], cutoff_utc: str) -> bool:
    """No direct or derived model input may come from anything observed after the day's cutoff."""
    cut = sn.parse_ts(cutoff_utc)
    for s in sources:
        t = sn.parse_ts(s.get("observed_at"))
        if t is None or t > cut or s.get("schema") == "catchup/v1":
            return False
    return True


def state_of(*, started: bool, data_failure_proof: Mapping[str, Any] | None, attempt_state: str | None) -> str:
    """The terminal a route-day gets at the open."""
    if data_failure_proof:
        return "DATA_NOT_READY"
    if not started:
        return "MISSED"
    if attempt_state is None:
        raise CalendarError("ATTEMPT_STATE_REQUIRED")
    return attempt_state


def research_vs_execution(*, research_ready: bool, execution_ready_by_open: bool) -> dict[str, Any]:
    """§9: research data missing but execution data complete -> B, C, D DATA_NOT_READY, A normal, B finishes its
    queue with no candidates; execution data missing at the open -> every route DATA_NOT_READY, the account day is
    not determinable."""
    if not execution_ready_by_open:
        return {"states": {r: "DATA_NOT_READY" for r in ROUTES}, "determinable": False, "b_queue": None,
                "launch_models": False}
    if not research_ready:
        return {"states": {"A": None, "B": "DATA_NOT_READY", "C": "DATA_NOT_READY", "D": "DATA_NOT_READY"},
                "determinable": True, "b_queue": [], "launch_models": False}
    return {"states": {r: None for r in ROUTES}, "determinable": True, "b_queue": None, "launch_models": True}


def digest(rows: Sequence[Mapping[str, Any]]) -> str:
    return sha256_hex(canonical(list(rows)))


def now_iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%S.%fZ")

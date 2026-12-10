"""Official v2 accounts and the demotion rules (design harness-v2-daily.md 2.2, 2.5).

The official account is a plain Engine2 in `forward` mode (no veto, no position action, no LLM). Its ledger is
evals/harness/arena-v2/official-<T>/: `book.json` (created by the daily list only, when neither it nor `days.jsonl`
exists and the baseline session is ready), `regime-warmup.json` and the append-only `days.jsonl`. The valid prefix of
`days.jsonl` ends before the first unparsable, out-of-order, duplicated or regime-incomplete line; nothing after it is
used. Rule S (stall) is computed on the valid prefix even while publication is stopped; rule D (drawdown) only on a
valid prefix that has just replayed exactly.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import clock, readiness
from product.arena_v2 import accounts, regime
from product.daily import official as v1
from product.harness.data import Panel

STALL_LIMIT = v1.STALL_LIMIT
MDD_CAP = v1.MDD_CAP
MDD_MULTIPLE = v1.MDD_MULTIPLE
BASELINE_MAX_MISSING = 0.01
due_sessions = v1.due_sessions
max_drawdown = v1.max_drawdown


class NotReady(RuntimeError):
    pass


def forward_panel(day: str, cfg: Mapping[str, Any], cache_dir: Path) -> Panel:
    """The dev pool and benchmark ETFs from data_start through `day` (the v1 arena's forward panel rule)."""
    from product.harness import gatekeeper as g1
    from product.harness.data import build_panel
    pool = g1.dev_pool()
    key = hashlib.sha256(json.dumps([sorted(pool.items()), cfg["data_start"], day, cfg["sec_start"]]).encode()
                         ).hexdigest()[:16]
    path = cache_dir / f"forward-{day}-{key}.npz"
    if path.exists():
        return Panel.from_bytes(path.read_bytes())
    panel = build_panel(pool, g1.bench_etfs(cfg), start=cfg["data_start"], end=day, sec_start=cfg["sec_start"],
                        role="forward")
    i = len(panel.calendar) - 1
    if not panel.calendar or panel.calendar[-1] != day or i < 1 or \
            readiness.check(panel, day, readiness.snapshot(panel, i - 1), required_etfs(cfg)):
        return panel                                 # not ready (ETFs or > 1% of stocks): never cached
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(panel.to_bytes())
    tmp.replace(path)
    return panel


def required_etfs(cfg: Mapping[str, Any]) -> list[str]:
    m = cfg["etf_menu"]
    return sorted(set(readiness.required_etfs()) | set(m["trade"]) | set(m["hedge"]) | {"BIL", "SPY"})


def prev_session(day: str) -> str:
    d0 = datetime.fromisoformat(day).date()
    cal, _ = clock.sessions((d0 - timedelta(days=12)).isoformat(), day)
    return cal[-2]


def read_prefix(path: Path) -> tuple[list[dict], str | None]:
    """(valid prefix, the problem that ended it or None)."""
    if not path.exists():
        return [], None
    out: list[dict] = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            return out, f"LEDGER_BAD_LINE: {n}"
        if not isinstance(row, dict) or "day" not in row or "official" not in row:
            return out, f"LEDGER_BAD_LINE: {n}"
        if out and row["day"] <= out[-1]["day"]:
            return out, f"LEDGER_ORDER: line {n}"
        if not regime.complete(row.get("regime")):
            return out, f"LEDGER_REGIME: line {n}"
        try:
            clock.parse_utc(str(row["appended_at"]))
            eq = float(row["official"]["equity"])
        except (KeyError, TypeError, ValueError):
            return out, f"LEDGER_BAD_LINE: {n}"
        if not eq == eq or eq in (float("inf"), float("-inf")):
            return out, f"LEDGER_BAD_LINE: {n}"
        out.append(row)
    return out, None


def _rows(warm: Mapping[str, Any], recorded: list[dict], day: str | None = None,
          fresh: Mapping[str, Any] | None = None) -> dict[str, Any]:
    rows = dict(warm)
    for r in recorded:
        rows[r["day"]] = r["regime"]
    if day is not None and fresh is not None:
        rows[day] = fresh[day]
    return rows


def book_record(binding: Mapping[str, Any], *, impl_sha: str, code: Mapping[str, str], pool: Mapping[str, str],
                panel: Panel, warm_rows: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Everything the snapshot derives for an official book; `panel` ends on the session before the forward start."""
    from product.arena import book as arena_book
    from product.arena_v2 import book as abook
    i = len(panel.calendar) - 1
    snap = readiness.snapshot(panel, i)
    etf_bad = [e for e in required_etfs(cfg) if not readiness._bar_ok(panel, e, i, readiness.FIELDS)]
    missing = [k for k in pool if k not in set(snap)]
    if not snap or etf_bad or len(missing) / max(1, len(pool)) > BASELINE_MAX_MISSING:
        raise NotReady(f"BASELINE_NOT_READY: {panel.calendar[i]} etfs {etf_bad[:5]} missing {len(missing)}/{len(pool)}")
    return {"kind": "promoted", "trial_id": binding["trial_id"], "sleeve": binding["sleeve"],
            "promotion_seq": binding["promotion_seq"], "forward_start": binding["forward_start"],
            "params": binding["params"], "params_table_sha256": binding["params_table_sha256"],
            "spec_sha256": binding["spec_sha256"], "plugin_sha256": binding["plugin_sha256"],
            "pool_sha256": arena_book.pool_digest(pool), "impl_sha256": impl_sha, "code": dict(code),
            "regime_rule": abook.regime_rule(), "warmup": {"day": panel.calendar[i], "snapshot": snap},
            "warmup_regime_sha256": abook.rows_sha(warm_rows)}


def book_problems(binding: Mapping[str, Any], book: Mapping[str, Any], *, impl_sha: str, code: Mapping[str, str],
                  pool: Mapping[str, str], warm_rows: Mapping[str, Any] | None) -> list[str]:
    from product.arena import book as arena_book
    from product.arena_v2 import book as abook
    p = []
    if book.get("kind") != "promoted" or book.get("trial_id") != binding["trial_id"]:
        p.append("BOOK_IDENTITY")
    if book.get("promotion_seq") != binding["promotion_seq"] or book.get("forward_start") != binding["forward_start"]:
        p.append("BOOK_START")
    if book.get("params") != binding["params"] or book.get("params_table_sha256") != binding["params_table_sha256"]:
        p.append("BOOK_PARAMS")
    if (book.get("spec_sha256"), book.get("plugin_sha256")) != (binding["spec_sha256"], binding["plugin_sha256"]):
        p.append("BOOK_STRATEGY")
    if book.get("pool_sha256") != arena_book.pool_digest(pool):
        p.append("POOL_CHANGED")
    if book.get("code") != dict(code):
        p.append("OFFICIAL_CODE_CHANGED")
    if book.get("impl_sha256") != impl_sha:
        p.append("FROZEN_MISMATCH")
    if book.get("regime_rule") != abook.regime_rule():
        p.append("REGIME_RULE_CHANGED")
    if warm_rows is None or abook.rows_sha(warm_rows) != book.get("warmup_regime_sha256"):
        p.append("WARMUP_REGIME_CHANGED")
    return p


def ensure_book(binding: Mapping[str, Any], cfg: Mapping[str, Any], *, ledger_dir: Path, impl_sha: str,
                code: Mapping[str, str], pool: Mapping[str, str], panel_for: Callable[[str], Panel],
                regime_for: Callable[[str], Mapping[str, Any]]) -> tuple[dict | None, dict | None, list[str]]:
    """(book, warm-up rows, problems). Creates the book only when neither book.json nor days.jsonl exists."""
    bpath, dpath, wpath = ledger_dir / "book.json", ledger_dir / "days.jsonl", ledger_dir / "regime-warmup.json"
    if not bpath.exists():
        if dpath.exists():
            return None, None, ["OFFICIAL_BOOK_MISSING"]
        prior = prev_session(binding["forward_start"])
        try:
            panel = panel_for(prior)
            if panel.calendar[-1] != prior:
                raise NotReady(f"CALENDAR_END: {panel.calendar[-1]}")
            fresh = regime_for(prior)
            warm = {d: fresh[d] for d in panel.calendar if d in fresh}
            rec = book_record(binding, impl_sha=impl_sha, code=code, pool=pool, panel=panel, warm_rows=warm, cfg=cfg)
        except NotReady as exc:
            return None, None, [f"DATA_NOT_READY: {exc}"]
        ledger_dir.mkdir(parents=True, exist_ok=True)
        wpath.write_text(json.dumps(warm, sort_keys=True) + "\n")
        bpath.write_text(json.dumps(rec, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    try:
        book = json.loads(bpath.read_text())
        warm = json.loads(wpath.read_text()) if wpath.exists() else None
    except json.JSONDecodeError:
        return None, None, ["OFFICIAL_BOOK_UNREADABLE"]
    probs = book_problems(binding, book, impl_sha=impl_sha, code=code, pool=pool, warm_rows=warm)
    return (book, warm, probs) if not probs else (None, None, probs)


def run(binding: Mapping[str, Any], cfg: Mapping[str, Any], *, ledger_dir: Path, book: Mapping[str, Any],
        warm_rows: Mapping[str, Any], panel_for: Callable[[str], Panel],
        regime_for: Callable[[str], Mapping[str, Any]], decider_factory: Callable,
        now: Callable[[], datetime]) -> dict[str, Any]:
    start_day = binding["forward_start"]
    path = ledger_dir / "days.jsonl"
    recorded, problem = read_prefix(path)
    status: dict[str, Any] = {"stopped": None, "appended": [], "recorded": recorded}
    if problem:
        status["stopped"] = problem
        return status
    due = due_sessions(start_day, now())
    if [r["day"] for r in recorded] != due[:len(recorded)]:
        status["stopped"] = "LEDGER_GAP"
        return status
    for day in due[len(recorded):]:
        panel = panel_for(day)
        prev = recorded[-1]["snapshot"] if recorded else book["warmup"]["snapshot"]
        problems = readiness.check(panel, day, prev, required_etfs(cfg))
        fresh = regime_for(day)
        if not regime.complete(fresh.get(day)):
            problems.append(f"REGIME_NOT_READY: {day}")
        if problems:
            status["stopped"] = f"DATA_NOT_READY: {day}: {'; '.join(problems)[:200]}"
            break
        snap = regime.snapshot(_rows(warm_rows, recorded, day, fresh), panel.calendar)
        s, e = panel.calendar.index(start_day), len(panel.calendar) - 1
        _, rec = accounts.official(panel, binding["spec"], binding["source"], cfg, binding["params"], s, e,
                                   decider_factory, snap)
        bad = [old["day"] for k, old in enumerate(recorded) if old["official"] != rec[k]]
        if bad:
            status["stopped"] = f"REPLAY_MISMATCH: {bad[:5]}"
            break
        t = now()
        arrears = len([d for d in due_sessions(start_day, t) if d >= day])
        row = {"day": day, "official": rec[-1], "regime": {c: fresh[day][c] for c in regime.COLUMNS},
               "snapshot": readiness.snapshot(panel, e), "appended_at": clock.to_ms(t),
               "arrears_before_append": arrears}
        ledger_dir.mkdir(parents=True, exist_ok=True)
        with path.open("a") as f:
            f.write(json.dumps(row, sort_keys=True, ensure_ascii=False) + "\n")
        recorded.append(row)
        status["appended"].append(day)
    return status


def verify_history(binding: Mapping[str, Any], cfg: Mapping[str, Any], recorded: list[dict], panel: Panel,
                   warm_rows: Mapping[str, Any], decider_factory: Callable) -> list[str]:
    """Every recorded session replays exactly (also on a same-day rerun); [] = verified."""
    if not recorded:
        return []
    s = panel.calendar.index(binding["forward_start"])
    e = panel.calendar.index(recorded[-1]["day"])
    snap = regime.snapshot(_rows(warm_rows, recorded), panel.calendar)
    _, rec = accounts.official(panel, binding["spec"], binding["source"], cfg, binding["params"], s, e,
                               decider_factory, snap)
    return [old["day"] for k, old in enumerate(recorded) if k >= len(rec) or old["official"] != rec[k]]


def demotion_reasons(binding: Mapping[str, Any], valid: list[dict], now: datetime, initial: float,
                     replay_ok: bool) -> list[str]:
    """Rule S on the valid prefix (always); rule D only when that prefix has just replayed exactly."""
    start = binding["forward_start"]
    reasons = []
    due_now = due_sessions(start, now)
    n_ok = 0
    for r, d in zip(valid, due_now):
        if r["day"] != d:
            break
        n_ok += 1
    arrears_now = len(due_now) - n_ok
    if arrears_now >= STALL_LIMIT:
        reasons.append(f"STALL_NOW: {arrears_now} due sessions unrecorded")
    for r in valid[:n_ok]:
        a = len([d for d in due_sessions(start, clock.parse_utc(r["appended_at"])) if d >= r["day"]])
        if a >= STALL_LIMIT:
            reasons.append(f"STALL_HISTORY: {r['day']} appended with {a} due sessions outstanding")
            break
    if replay_ok and n_ok:
        h = binding.get("holdout_max_drawdown")
        limit = min(MDD_CAP, MDD_MULTIPLE * h) if isinstance(h, (int, float)) else MDD_CAP
        mdd = max_drawdown(initial, [float(r["official"]["equity"]) for r in valid[:n_ok]])
        if mdd > limit:
            reasons.append(f"DRAWDOWN: {mdd:.4f} > {limit:.4f}")
    return reasons

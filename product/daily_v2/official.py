"""Official v2 accounts and the demotion rules (design harness-v2-daily.md 2.2, 2.5; harness-v2-hardening.md D3-D5).

The official account is a plain Engine2 in `forward` mode (no veto, no position action, no LLM). Its ledger is
evals/harness/arena-v2/official-<T>/: `book.json` (created by the daily list only, when neither it nor `days.jsonl`
exists and the baseline session is ready), `regime-warmup.json` and the append-only `days.jsonl`. Its market input is
the accepted tape (product/arena_v2/tape.py), never a re-fetched history. The valid prefix of `days.jsonl` ends before
the first unparsable, out-of-order, duplicated or regime-incomplete line; publication and rule D use only that prefix
(rule D only after it replayed exactly). Rule S counts every parsable record, so a damaged or reordered ledger stops
publication at once but demotes only after three due sessions stay unrecorded.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping

from product.arena import clock, readiness
from product.arena_v2 import accounts, regime
from product.arena_v2 import tape as tp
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


# ---------------------------------------------------------------- forward data: readiness and cache (hardening D4)

def fetch_problems(panel: Panel, pool: Mapping[str, str], etfs: list[str]) -> list[str]:
    """A fetch failure is not 'no bar' or 'no filing': prices that failed for a pool name or a required ETF, or 8-K
    listings that failed for a pool name, make the session not ready (retried the same night)."""
    meta = panel.meta or {}
    need = set(pool) | set(etfs)
    bad_px = sorted(t for t in (meta.get("missing_prices") or {}) if t in need)
    bad_fl = sorted(t for t in (meta.get("missing_filings") or {}) if t in pool)
    out = []
    if bad_px:
        out.append(f"PRICES_FETCH_FAILED: {len(bad_px)} ({', '.join(bad_px[:5])})")
    if bad_fl:
        out.append(f"FILINGS_FETCH_FAILED: {len(bad_fl)} ({', '.join(bad_fl[:5])})")
    return out


def _cacheable(panel: Panel, day: str, pool: Mapping[str, str], etfs: list[str]) -> bool:
    """Cache only a complete panel: no fetch failure, and every pool name and required ETF has a valid bar on `day`
    (a name the source silently left without bars would otherwise be reused for good; astra hardening r1 #8). A day
    with a halted name is simply fetched again on the next run."""
    i = len(panel.calendar) - 1
    if not (panel.calendar and panel.calendar[-1] == day and i >= 1) or fetch_problems(panel, pool, etfs):
        return False
    have = set(readiness.snapshot(panel, i))
    return all(t in have for t in pool) and not readiness.check(panel, day, sorted(have), etfs)


def forward_panel(day: str, cfg: Mapping[str, Any], cache_dir: Path) -> Panel:
    """The dev pool and benchmark ETFs from data_start through `day`; cached only when complete (no fetch failure,
    the v1 readiness rule against its own previous session), and a cached panel that is not is rebuilt."""
    from product.arena_v2 import forward
    from product.harness import gatekeeper as g1
    pool = g1.dev_pool()
    etfs = required_etfs(cfg)
    key = hashlib.sha256(json.dumps([sorted(pool.items()), cfg["data_start"], day, cfg["sec_start"]]).encode()
                         ).hexdigest()[:16]
    path = cache_dir / f"forward-{day}-{key}.npz"
    if path.exists():
        panel = Panel.from_bytes(path.read_bytes())
        if _cacheable(panel, day, pool, etfs):
            return panel
        path.unlink()                                     # a polluted cache from an earlier rule: rebuild
    panel = forward.build(pool, g1.bench_etfs(cfg), start=cfg["data_start"], end=day, sec_start=cfg["sec_start"])
    if not _cacheable(panel, day, pool, etfs):
        return panel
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


# ---------------------------------------------------------------- ledger: lock, tail repair, prefixes (hardening D5)

@contextmanager
def ledger_lock(lock_dir: Path, trial_id: str) -> Iterator[None]:
    lock_dir.mkdir(parents=True, exist_ok=True)
    with open(lock_dir / f"official-v2-{trial_id}.lock", "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def repair_tail(path: Path, now: datetime) -> str | None:
    """An append interrupted mid-line leaves bytes after the last newline: move them aside, keep the ledger."""
    if not path.exists():
        return None
    raw = path.read_bytes()
    if not raw or raw.endswith(b"\n"):
        return None
    cut = raw.rfind(b"\n") + 1
    side = path.with_name(f"days.partial-{clock.to_ms(now).replace(':', '').replace('-', '')}.txt")
    side.write_bytes(raw[cut:])
    with open(path, "r+b") as fh:
        fh.truncate(cut)
        fh.flush()
        os.fsync(fh.fileno())
    return f"LEDGER_PARTIAL_LINE_MOVED: {side.name} ({len(raw) - cut} bytes)"


ZERO = "0" * 64


def _row_sha(row: Mapping[str, Any]) -> str:
    body = {k: v for k, v in row.items() if k != "row_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _raw_lines(path: Path) -> list[bytes]:
    return [x for x in path.read_bytes().split(b"\n") if x.strip()] if path.exists() else []


def append_row(path: Path, row: Mapping[str, Any]) -> None:
    """Append one day record chained to the previous line and sealed with its own hash (astra hardening r1 #9), so a
    damaged field (appended_at above all) ends the valid prefix instead of feeding rule S."""
    lines = _raw_lines(path)
    sealed = dict(row, prev_sha256=hashlib.sha256(lines[-1]).hexdigest() if lines else ZERO)
    sealed["row_sha256"] = _row_sha(sealed)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "ab") as fh:
        fh.write((json.dumps(sealed, sort_keys=True, ensure_ascii=False) + "\n").encode())
        fh.flush()
        os.fsync(fh.fileno())


def _record(raw: bytes) -> dict | None:
    """A sealed day record, or None for anything else (bad bytes, encoding, JSON, types, seal); never raises."""
    try:
        row = json.loads(raw.decode("utf-8"))
        if not isinstance(row, dict) or not isinstance(row.get("day"), str) or not isinstance(row.get("official"), dict):
            return None
        clock.parse_utc(str(row["appended_at"]))
        eq = float(row["official"]["equity"])
        if not math.isfinite(eq) or row.get("row_sha256") != _row_sha(row):
            return None
    except Exception:                                      # noqa: BLE001 - any damage is just "not a record"
        return None
    return row


def read_prefix(path: Path) -> tuple[list[dict], str | None]:
    """(valid prefix, the problem that ended it or None): sealed, chained, strictly increasing, regime complete."""
    try:
        lines = _raw_lines(path)
    except OSError as exc:
        return [], f"LEDGER_UNREADABLE: {type(exc).__name__}"
    out: list[dict] = []
    prev = ZERO
    for n, raw in enumerate(lines, 1):
        row = _record(raw)
        if row is None:
            return out, f"LEDGER_BAD_LINE: {n}"
        if row.get("prev_sha256") != prev:
            return out, f"LEDGER_CHAIN: line {n}"
        if out and row["day"] <= out[-1]["day"]:
            return out, f"LEDGER_ORDER: line {n}"
        if not regime.complete(row.get("regime")):
            return out, f"LEDGER_REGIME: line {n}"
        out.append(row)
        prev = hashlib.sha256(raw).hexdigest()
    return out, None


def _ready_at(day: str) -> datetime | None:
    try:
        cal, early = clock.sessions(day, day)
    except Exception:                                      # noqa: BLE001
        return None
    return clock.close_utc(day, early) + v1.READY_DELAY if cal == [day] else None


def parsable_rows(path: Path, now: datetime | None = None) -> list[dict]:
    """What rule S counts as recorded: every sealed record (first one per day), whose append time lies between its
    session's readiness and `now` (a record written before its session could be due cannot pay for it). Never
    raises: a damaged file only makes fewer days count."""
    try:
        lines = _raw_lines(path)
    except OSError:
        return []
    seen: dict[str, dict] = {}
    for raw in lines:
        row = _record(raw)
        if row is None or row["day"] in seen:
            continue
        ready = _ready_at(row["day"])
        at = clock.parse_utc(str(row["appended_at"]))
        if ready is None or at < ready or (now is not None and at > now):
            continue
        seen[row["day"]] = row
    return [seen[d] for d in sorted(seen)]


def _rows(warm: Mapping[str, Any], recorded: list[dict], day: str | None = None,
          fresh: Mapping[str, Any] | None = None) -> dict[str, Any]:
    rows = dict(warm)
    for r in recorded:
        rows[r["day"]] = r["regime"]
    if day is not None and fresh is not None:
        rows[day] = fresh[day]
    return rows


# ---------------------------------------------------------------- the book

def warm_problems(warm: Mapping[str, Any], calendar: list[str]) -> list[str]:
    """Warm-up market_state rows: no hole and no incomplete row from the first complete row (rolling windows start
    empty) to the session before the start."""
    full = [d for d in warm if regime.complete(warm[d])]
    days = [d for d in calendar if full and d >= min(full)]
    if not days:
        return ["WARMUP_REGIME_EMPTY"]
    holes = [d for d in days if d not in warm]
    bad = [d for d in days if d in warm and not regime.complete(warm[d])]
    out = []
    if holes:
        out.append(f"WARMUP_REGIME_HOLES: {len(holes)} ({', '.join(holes[:3])})")
    if bad:
        out.append(f"WARMUP_REGIME_INCOMPLETE: {len(bad)} ({', '.join(bad[:3])})")
    return out


def book_record(binding: Mapping[str, Any], *, impl_sha: str, code: Mapping[str, str], pool: Mapping[str, str],
                panel: Panel, warm_rows: Mapping[str, Any], cfg: Mapping[str, Any]) -> dict[str, Any]:
    """Everything the snapshot derives for an official book; `panel` ends on the session before the forward start and
    becomes the base of the tape."""
    from product.arena import book as arena_book
    i = len(panel.calendar) - 1
    snap = readiness.snapshot(panel, i)
    etf_bad = [e for e in required_etfs(cfg) if not readiness._bar_ok(panel, e, i, readiness.FIELDS)
               or not (math.isfinite(float(panel.data[e]["adj"][i])) and panel.data[e]["adj"][i] > 0)]
    missing = [k for k in pool if k not in set(snap)]
    problems = fetch_problems(panel, pool, required_etfs(cfg)) + warm_problems(warm_rows, panel.calendar)
    if not snap or etf_bad or len(missing) / max(1, len(pool)) > BASELINE_MAX_MISSING or problems:
        raise NotReady(f"BASELINE_NOT_READY: {panel.calendar[i]} etfs {etf_bad[:5]} missing {len(missing)}/{len(pool)}"
                       f" {'; '.join(problems)[:200]}")
    return {"kind": "promoted", "trial_id": binding["trial_id"], "sleeve": binding["sleeve"],
            "promotion_seq": binding["promotion_seq"], "forward_start": binding["forward_start"],
            "params": binding["params"], "params_table_sha256": binding["params_table_sha256"],
            "spec_sha256": binding["spec_sha256"], "plugin_sha256": binding["plugin_sha256"],
            "pool_sha256": arena_book.pool_digest(pool), "impl_sha256": impl_sha, "code": dict(code),
            "regime_rule": regime.rule(), "warmup": {"day": panel.calendar[i], "snapshot": snap},
            "warmup_regime_sha256": regime.rows_sha(warm_rows), "tape_base_sha256": panel.fingerprint()}


def book_problems(binding: Mapping[str, Any], book: Mapping[str, Any], *, impl_sha: str, code: Mapping[str, str],
                  pool: Mapping[str, str], warm_rows: Mapping[str, Any] | None) -> list[str]:
    from product.arena import book as arena_book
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
    if book.get("regime_rule") != regime.rule():
        p.append("REGIME_RULE_CHANGED")
    if warm_rows is None or regime.rows_sha(warm_rows) != book.get("warmup_regime_sha256"):
        p.append("WARMUP_REGIME_CHANGED")
    if not book.get("tape_base_sha256"):
        p.append("BOOK_NO_TAPE")
    return p


def ensure_book(binding: Mapping[str, Any], cfg: Mapping[str, Any], *, ledger_dir: Path, tape_dir: Path,
                impl_sha: str, code: Mapping[str, str], pool: Mapping[str, str], panel_for: Callable[[str], Panel],
                regime_for: Callable[[str], Mapping[str, Any]]) -> tuple[dict | None, dict | None, list[str]]:
    """(book, warm-up rows, problems). Creates the book (and the base of its tape) only when neither book.json nor
    days.jsonl exists."""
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
        tp.TapeStore(tape_dir).write_base(panel)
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


# ---------------------------------------------------------------- the run

def run(binding: Mapping[str, Any], cfg: Mapping[str, Any], *, ledger_dir: Path, tape_dir: Path,
        book: Mapping[str, Any], warm_rows: Mapping[str, Any], pool: Mapping[str, str],
        panel_for: Callable[[str], Panel], regime_for: Callable[[str], Mapping[str, Any]], decider_factory: Callable,
        now: Callable[[], datetime]) -> dict[str, Any]:
    """Advance the official account over every due unrecorded session. Call with the ledger lock held."""
    start_day = binding["forward_start"]
    path = ledger_dir / "days.jsonl"
    status: dict[str, Any] = {"stopped": None, "appended": [], "recorded": [], "tape": None, "notes": []}
    fixed = repair_tail(path, now())
    if fixed:
        status["notes"].append(fixed)
    recorded, problem = read_prefix(path)
    status["recorded"] = recorded
    if problem:
        status["stopped"] = problem
        return status
    due = due_sessions(start_day, now())
    if [r["day"] for r in recorded] != due[:len(recorded)]:
        status["stopped"] = "LEDGER_GAP"
        return status
    store = tp.TapeStore(tape_dir)
    try:
        tape = store.load(recorded[-1].get("tape_sha256", "") if recorded else book["tape_base_sha256"])
    except tp.TapeError as exc:
        status["stopped"] = str(exc)
        return status
    status["tape"] = tape
    etfs = required_etfs(cfg)
    for day in due[len(recorded):]:
        fresh = panel_for(day)
        problems = fetch_problems(fresh, pool, etfs)
        new = notes = None
        if not problems:
            last = recorded[-1]["official"] if recorded else {}
            must = set(etfs) | {x["ticker"] for x in last.get("positions") or []} | \
                {x["ticker"] for x in last.get("pending") or []} | set(last.get("hedges") or {}) | \
                {e for e, _, _ in last.get("preopen_orders") or []}
            try:
                new, notes = tp.append_day(tape, fresh, day, must)
                problems += notes["problems"]
            except tp.TapeError as exc:
                problems.append(str(exc))
        if new is not None:
            prev = recorded[-1]["snapshot"] if recorded else book["warmup"]["snapshot"]
            problems += readiness.check(new, day, prev, etfs)
        fresh_rows = regime_for(day)
        if not regime.complete(fresh_rows.get(day)):
            problems.append(f"REGIME_NOT_READY: {day}")
        if problems:
            status["stopped"] = f"DATA_NOT_READY: {day}: {'; '.join(problems)[:200]}"
            break
        snap = regime.snapshot(_rows(warm_rows, recorded, day, fresh_rows), new.calendar)
        s, e = new.calendar.index(start_day), len(new.calendar) - 1
        _, rec = accounts.official(new, binding["spec"], binding["source"], cfg, binding["params"], s, e,
                                   decider_factory, snap)
        bad = [old["day"] for k, old in enumerate(recorded) if old["official"] != rec[k]]
        if bad:
            status["stopped"] = f"REPLAY_MISMATCH: {bad[:5]}"
            break
        t = now()
        arrears = len([d for d in due_sessions(start_day, t) if d >= day])
        row = {"day": day, "official": rec[-1], "regime": {c: fresh_rows[day][c] for c in regime.COLUMNS},
               "snapshot": readiness.snapshot(new, e), "appended_at": clock.to_ms(t),
               "arrears_before_append": arrears, "tape_sha256": new.fingerprint(), "tape_notes": notes}
        store.write_next(new)
        append_row(path, row)
        store.commit()
        recorded.append(row)
        tape = new
        status["tape"] = tape
        status["appended"].append(day)
    return status


def verify_history(binding: Mapping[str, Any], cfg: Mapping[str, Any], recorded: list[dict], tape: Panel,
                   warm_rows: Mapping[str, Any], decider_factory: Callable) -> list[str]:
    """Every recorded session replays exactly on the tape (also on a same-day rerun); [] = verified."""
    if not recorded:
        return []
    if tape.calendar[-1] != recorded[-1]["day"] or tape.fingerprint() != recorded[-1].get("tape_sha256"):
        return ["TAPE"]
    s = tape.calendar.index(binding["forward_start"])
    e = tape.calendar.index(recorded[-1]["day"])
    snap = regime.snapshot(_rows(warm_rows, recorded), tape.calendar)
    _, rec = accounts.official(tape, binding["spec"], binding["source"], cfg, binding["params"], s, e,
                               decider_factory, snap)
    return [old["day"] for k, old in enumerate(recorded) if k >= len(rec) or old["official"] != rec[k]]


def demotion_reasons(binding: Mapping[str, Any], valid: list[dict], now: datetime, initial: float,
                     replay_ok: bool, parsable: list[dict] | None = None) -> list[str]:
    """Rule S on every parsable record (`parsable`, default: the valid prefix); rule D only on the valid prefix and
    only when it has just replayed exactly."""
    return stall_reasons(binding["forward_start"], valid if parsable is None else parsable, now, history=valid) + \
        drawdown_reasons(binding, valid, now, initial, replay_ok)


def stall_reasons(start: str, rows: list[dict], now: datetime, history: list[dict] | None = None) -> list[str]:
    """STALL_NOW counts due sessions without a counted record (`rows`, see parsable_rows); STALL_HISTORY reads append
    times only from the sealed, chained valid prefix (`history`, default `rows`)."""
    reasons = []
    due_now = due_sessions(start, now)
    have = {r["day"] for r in rows}
    arrears_now = len([d for d in due_now if d not in have])
    if arrears_now >= STALL_LIMIT:
        reasons.append(f"STALL_NOW: {arrears_now} due sessions unrecorded")
    for r in (rows if history is None else history):
        if r["day"] not in due_now:
            continue
        a = len([d for d in due_sessions(start, clock.parse_utc(r["appended_at"])) if d >= r["day"]])
        if a >= STALL_LIMIT:
            reasons.append(f"STALL_HISTORY: {r['day']} appended with {a} due sessions outstanding")
            break
    return reasons


def drawdown_reasons(binding: Mapping[str, Any], valid: list[dict], now: datetime, initial: float,
                     replay_ok: bool) -> list[str]:
    due_now = due_sessions(binding["forward_start"], now)
    n_ok = 0
    for r, d in zip(valid, due_now):
        if r["day"] != d:
            break
        n_ok += 1
    if not (replay_ok and n_ok):
        return []
    h = binding.get("holdout_max_drawdown")
    limit = min(MDD_CAP, MDD_MULTIPLE * h) if isinstance(h, (int, float)) else MDD_CAP
    mdd = max_drawdown(initial, [float(r["official"]["equity"]) for r in valid[:n_ok]])
    return [f"DRAWDOWN: {mdd:.4f} > {limit:.4f}"] if mdd > limit else []

"""Research book freeze record (design harness-llm.md 2.1-2.2).

book.json is written once: the trial, its final dev evaluation, spec and plugin hashes, the forward parameters (the
2026 walk-forward choice of that evaluation, with the actual values), the dev pool digest, the frozen implementation
digest recomputed from IMPL_FILES, the arena code digests and the model configuration hash. Every daily run recomputes
them; any change refuses the run (a code change needs a new book).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from product.arena import clock

REPO = Path(__file__).resolve().parents[2]
ARENA_CODE = sorted([*(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "arena").glob("*.py")),
                     "scripts/harness-arena.py"])


class ArenaError(RuntimeError):
    pass


def sha_file(rel: str) -> str:
    return hashlib.sha256((REPO / rel).read_bytes()).hexdigest()


def code_digests() -> dict[str, str]:
    return {f: sha_file(f) for f in ARENA_CODE if (REPO / f).exists()}


def pool_digest(pool: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps(sorted(pool.items())).encode()).hexdigest()


def forward_params(trial_id: str, registry_entries: list[dict], spec: Mapping[str, Any], runs_dir: Path,
                   year: str = "2026") -> dict[str, Any]:
    """The trial's final dev evaluation, and the walk-forward choice for `year` from its report."""
    from product.harness.spec import grid_combos
    evs = [e for e in registry_entries if e["kind"] == "dev_eval" and e["trial_id"] == trial_id]
    if not evs:
        raise ArenaError(f"NO_DEV_EVAL: {trial_id}")
    ev = evs[-1]
    metrics = json.loads((runs_dir / ev["run_id"] / "metrics.json").read_text())
    table = (metrics.get("report") or {}).get("params_table") or {}
    if year not in table:
        raise ArenaError(f"NO_FORWARD_CHOICE: {trial_id} report has no {year} selection")
    combo = int(table[year])
    combos = grid_combos(spec)
    return {"dev_eval_seq": ev["seq"], "dev_eval_run": ev["run_id"], "n_trials": ev["n_trials"],
            "combo": combo, "params": combos[combo]}


def write_book(book_dir: Path, record: Mapping[str, Any]) -> dict:
    path = book_dir / "book.json"
    if path.exists():
        raise ArenaError(f"BOOK_EXISTS: {path} (a change needs a new book)")
    book_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return dict(record)


def build_record(trial_id: str, *, registry_entries: list[dict], spec: Mapping[str, Any], spec_sha: str,
                 plugin_sha: str, strategy_dir: str, runs_dir: Path, pool: Mapping[str, str], impl_sha: str,
                 model_config_sha: str, frozen_at: datetime, warmup_snapshot: list[str],
                 warmup_day: str) -> dict:
    hyp = [e for e in registry_entries if e["kind"] == "hypothesis" and e["trial_id"] == trial_id]
    if not hyp or hyp[-1]["spec_sha256"] != spec_sha or hyp[-1]["plugin_sha256"] != plugin_sha:
        raise ArenaError(f"TRIAL_HASH: {trial_id} files differ from the registry")
    if any(e["kind"] == "promotion" and e["trial_id"] == trial_id for e in registry_entries):
        raise ArenaError("PROMOTED: a promoted strategy gets an official book under MVP 5, not a research book")
    fwd = forward_params(trial_id, registry_entries, spec, runs_dir)
    fa = frozen_at.astimezone(UTC)
    start = first_session_after(fa)
    return {"book": f"research-{trial_id}", "kind": "research", "trial_id": trial_id,
            "strategy_dir": strategy_dir, "spec_sha256": spec_sha, "plugin_sha256": plugin_sha,
            "forward": fwd, "pool_sha256": pool_digest(pool), "pool_size": len(pool), "impl_sha256": impl_sha,
            "arena_code": code_digests(), "model_config_sha256": model_config_sha,
            "frozen_at": clock.to_ms(fa), "forward_start": start,
            "warmup": {"day": warmup_day, "snapshot_sha256": hashlib.sha256(
                json.dumps(sorted(warmup_snapshot)).encode()).hexdigest(), "snapshot": sorted(warmup_snapshot)}}


def first_session_after(moment: datetime) -> str:
    """First XNYS session whose regular open is strictly after `moment`."""
    from datetime import timedelta
    d0 = moment.astimezone(clock.NY).date()
    cal, _ = clock.sessions(d0.isoformat(), (d0 + timedelta(days=12)).isoformat())
    for d in cal:
        if clock.open_utc(d) > moment:
            return d
    raise ArenaError("NO_SESSION: no XNYS session within 12 days")


def verify_book(book: Mapping[str, Any], *, impl_sha: str, model_config_sha: str,
                spec_sha: str, plugin_sha: str, pool: Mapping[str, str]) -> None:
    problems = []
    if code_digests() != book["arena_code"]:
        problems.append("ARENA_CODE_CHANGED")
    if impl_sha != book["impl_sha256"]:
        problems.append("FROZEN_MISMATCH")
    if model_config_sha != book["model_config_sha256"]:
        problems.append("MODEL_CONFIG_CHANGED")
    if spec_sha != book["spec_sha256"] or plugin_sha != book["plugin_sha256"]:
        problems.append("STRATEGY_CHANGED")
    if pool_digest(pool) != book["pool_sha256"]:
        problems.append("POOL_CHANGED")
    if problems:
        raise ArenaError(" ".join(problems))

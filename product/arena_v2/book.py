"""Arena v2 research books (design harness-v2-llm-events.md 2.4; harness-v2-sleeves.md section 5 item 6).

A research book is created once for a forward research candidate: its latest gate-v2 dev evaluation is
`arena_candidate` or `dev_qualified` (never a promoted trial: that one gets an official book from the daily list), and a
Sleeve C trial also needs a passed ablation. The record binds the trial's files, the latest-year parameter choice of
its dev evaluation, the v2 implementation digest, the arena v2 code, both model configurations, the dev pool, the
market_state build rule (column whitelist, builder and macro-script digests) and the warm-up market_state rows frozen at
creation. Nothing in it can be changed: a change needs a new book.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from product.arena import book as v1book
from product.arena import clock

REPO = Path(__file__).resolve().parents[2]
ARENA_V2 = REPO / "evals" / "harness" / "arena-v2"
CODE = sorted([*(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "arena_v2").glob("*.py")),
               "scripts/harness-arena-v2.py",
               *(f"product/arena/{m}.py" for m in ("accounts", "clock", "daily", "llm", "package", "readiness"))])
RESEARCH_TIERS = ("arena_candidate", "dev_qualified")


class BookError(RuntimeError):
    pass


def sha_file(rel: str) -> str:
    return hashlib.sha256((REPO / rel).read_bytes()).hexdigest()


def code_digests() -> dict[str, str]:
    return {f: sha_file(f) for f in CODE if (REPO / f).exists()}


def model_config_sha() -> str:
    from product.arena import llm as veto_llm
    from product.arena_v2 import llm as pos_llm
    return hashlib.sha256(f"veto:{veto_llm.model_config_sha()}|position:{pos_llm.model_config_sha()}".encode()).hexdigest()


def regime_rule() -> dict[str, Any]:
    from product.arena_v2 import regime
    from product.harness_v2.data import REGIME_COLS
    return {"columns": dict(REGIME_COLS), "builder": "product/arena_v2/regime.py",
            "builder_sha256": sha_file("product/arena_v2/regime.py"),
            "macro_script_sha256": sha_file("scripts/build-macro-panel.py"), "lag": regime.LAG}


def rows_sha(rows: Mapping[str, Mapping[str, Any]]) -> str:
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()


def forward_params(trial_id: str, entries: list[dict], spec: Mapping[str, Any], runs_dir: Path) -> dict[str, Any]:
    """The latest dev evaluation and the combination it chose for its latest year (the report year when present)."""
    from product.harness.spec import grid_combos
    evs = [e for e in entries if e["kind"] == "dev_eval" and e["trial_id"] == trial_id]
    if not evs:
        raise BookError(f"NO_DEV_EVAL: {trial_id}")
    ev = evs[-1]
    metrics = json.loads((runs_dir / ev["run_id"] / "metrics.json").read_text())
    table = (metrics.get("report") or {}).get("params_table") or ev.get("params_table") or {}
    if not table:
        raise BookError(f"NO_PARAMS_TABLE: {trial_id}")
    year = max(table, key=int)
    combo = int(table[year])
    return {"dev_eval_seq": ev["seq"], "dev_eval_run": ev["run_id"], "tier": ev.get("tier"), "year": year,
            "combo": combo, "params": grid_combos(spec)[combo], "ablation_status": (metrics.get("ablation") or {}).get("status")}


def build_research_record(trial_id: str, *, entries: list[dict], spec: Mapping[str, Any], spec_sha: str,
                          plugin_sha: str, strategy_dir: str, runs_dir: Path, pool: Mapping[str, str],
                          impl_sha: str, frozen_at: datetime, warmup_snapshot: list[str], warmup_day: str,
                          warmup_rows: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    hyp = [e for e in entries if e["kind"] == "hypothesis" and e["trial_id"] == trial_id]
    if not hyp or hyp[-1]["spec_sha256"] != spec_sha or hyp[-1]["plugin_sha256"] != plugin_sha:
        raise BookError(f"TRIAL_HASH: {trial_id} files differ from the v2 registry")
    if any(e["kind"] == "promotion" and e["trial_id"] == trial_id for e in entries):
        raise BookError("PROMOTED: a promoted trial gets an official book from the daily list, not a research book")
    fwd = forward_params(trial_id, entries, spec, runs_dir)
    if fwd["tier"] not in RESEARCH_TIERS:
        raise BookError(f"NOT_A_CANDIDATE: {trial_id} tier {fwd['tier']}")
    if spec.get("sleeve") == "C" and fwd["ablation_status"] != "ok":
        raise BookError(f"ABLATION: {trial_id} ablation {fwd['ablation_status']}")
    fa = frozen_at.astimezone(UTC)
    return {"book": f"research-{trial_id}", "kind": "research", "trial_id": trial_id, "sleeve": spec.get("sleeve"),
            "strategy_dir": strategy_dir, "spec_sha256": spec_sha, "plugin_sha256": plugin_sha, "forward": fwd,
            "pool_sha256": v1book.pool_digest(pool), "pool_size": len(pool), "impl_sha256": impl_sha,
            "arena_code": code_digests(), "model_config_sha256": model_config_sha(), "regime_rule": regime_rule(),
            "frozen_at": clock.to_ms(fa), "forward_start": v1book.first_session_after(fa),
            "warmup": {"day": warmup_day, "snapshot": sorted(warmup_snapshot),
                       "snapshot_sha256": hashlib.sha256(json.dumps(sorted(warmup_snapshot)).encode()).hexdigest(),
                       "regime_rows_sha256": rows_sha(warmup_rows), "regime_rows": len(warmup_rows)}}


def write_book(book_dir: Path, record: Mapping[str, Any], warmup_rows: Mapping[str, Mapping[str, Any]]) -> dict:
    path = book_dir / "book.json"
    if path.exists():
        raise BookError(f"BOOK_EXISTS: {path} (a change needs a new book)")
    book_dir.mkdir(parents=True, exist_ok=True)
    (book_dir / "regime-warmup.json").write_text(json.dumps(warmup_rows, sort_keys=True) + "\n")
    path.write_text(json.dumps(record, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    return dict(record)


def load_warmup_rows(book_dir: Path, book: Mapping[str, Any]) -> dict[str, dict]:
    rows = json.loads((book_dir / "regime-warmup.json").read_text())
    if rows_sha(rows) != book["warmup"]["regime_rows_sha256"]:
        raise BookError("WARMUP_REGIME_CHANGED")
    return rows


def verify_book(book: Mapping[str, Any], *, impl_sha: str, spec_sha: str, plugin_sha: str,
                pool: Mapping[str, str]) -> None:
    problems = []
    if code_digests() != book["arena_code"]:
        problems.append("ARENA_CODE_CHANGED")
    if impl_sha != book["impl_sha256"]:
        problems.append("FROZEN_MISMATCH")
    if model_config_sha() != book["model_config_sha256"]:
        problems.append("MODEL_CONFIG_CHANGED")
    if regime_rule() != book["regime_rule"]:
        problems.append("REGIME_RULE_CHANGED")
    if spec_sha != book["spec_sha256"] or plugin_sha != book["plugin_sha256"]:
        problems.append("STRATEGY_CHANGED")
    if v1book.pool_digest(pool) != book["pool_sha256"]:
        problems.append("POOL_CHANGED")
    if problems:
        raise BookError(" ".join(problems))

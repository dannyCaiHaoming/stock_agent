"""Trusted registry snapshot and promotion bindings (design harness-daily.md 2.1).

The registry bytes are read before and after the Gatekeeper `verify` (run as its own process, the only code that
reads the private holdout directory); they must be identical, `verify` must pass with the registry chained and
anchored and report the same line count. Records are then parsed from those in-memory bytes only. A promotion binds
to its sealed candidate and to a passed holdout result of the same batch; the forward parameters are derived from the
sealed parameter table every run (book.json is only compared, never trusted).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import book as arena_book
from product.arena import clock
from product.harness.registry import KINDS, ZERO, sha256

REPO = Path(__file__).resolve().parents[2]
REGISTRY = REPO / "evals" / "harness" / "registry.jsonl"


class Untrusted(RuntimeError):
    pass


def run_verify() -> dict:
    """The frozen Gatekeeper command, in its own process."""
    out = subprocess.run([str(REPO / ".venv" / "bin" / "python"), "-I", "scripts/harness.py", "verify"], cwd=REPO,
                         capture_output=True, text=True, timeout=1800)
    if out.returncode != 0:
        raise Untrusted(f"VERIFY_FAILED: {out.stderr.strip()[-200:]}")
    return json.loads(out.stdout)


def parse_chain(raw: bytes) -> list[dict]:
    if raw and not raw.endswith(b"\n"):
        raise Untrusted("REGISTRY_CHAIN_BROKEN: last line is not terminated")
    out, prev = [], ZERO
    for n, line in enumerate([x for x in raw.split(b"\n") if x], 1):
        row = json.loads(line)
        if row.get("seq") != n or row.get("prev_sha256") != prev or row.get("kind") not in KINDS:
            raise Untrusted(f"REGISTRY_CHAIN_BROKEN: line {n}")
        out.append(row)
        prev = sha256(line)
    return out


def trusted_snapshot(registry: Path = REGISTRY, verify: Callable[[], dict] = run_verify) -> dict[str, Any]:
    if not registry.exists():
        raise Untrusted("REGISTRY_MISSING")
    before = registry.read_bytes()
    report = verify()
    after = registry.read_bytes() if registry.exists() else b""
    problems = []
    if before != after:
        problems.append("REGISTRY_CHANGED_DURING_VERIFY")
    if not report.get("ok"):
        problems.append("VERIFY_NOT_OK")
    reg = report.get("registry") or {}
    if not reg.get("ok"):
        problems.append(f"REGISTRY_NOT_OK: {reg.get('error')}")
    if not reg.get("anchored"):
        problems.append("REGISTRY_NOT_ANCHORED")
    n = len([x for x in before.split(b"\n") if x])
    if reg.get("lines") != n:
        problems.append(f"LINE_COUNT: verify {reg.get('lines')} vs snapshot {n}")
    if problems:
        raise Untrusted("; ".join(problems))
    return {"lines": n, "sha256": hashlib.sha256(before).hexdigest(), "entries": parse_chain(before)}


def table_sha(table: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(table, sort_keys=True).encode()).hexdigest()


def bindings(entries: list[dict], gate_version: str,
             load_strategy: Callable[[str], tuple[dict, str, str, str]]) -> tuple[list[dict], list[dict]]:
    """(bindings, excluded). One binding per promoted trial, founded by its earliest valid promotion.

    `load_strategy(strategy_dir)` -> (spec, source, spec_sha256, plugin_sha256) of the files as they are now.
    """
    from product.harness.spec import grid_combos
    promos = sorted((e for e in entries if e["kind"] == "promotion" and e["gate_version"] == gate_version),
                    key=lambda e: e["seq"])
    out, excluded, seen = [], [], {}
    for pr in promos:
        tid = pr["trial_id"]
        why = []
        seals = [e for e in entries if e["kind"] == "batch_seal" and e["gate_version"] == gate_version
                 and e["batch_no"] == pr["batch_no"]]
        cand = next((c for s in seals for c in s["candidates"] if c["trial_id"] == tid), None)
        results = [e for e in entries if e["kind"] == "holdout_result" and e["gate_version"] == gate_version
                   and e["batch_no"] == pr["batch_no"]]
        res = next((r for e in results for r in e["results"] if r["trial_id"] == tid), None)
        if cand is None:
            why.append("NO_SEALED_CANDIDATE")
        if res is None or not res.get("passed"):
            why.append("NO_PASSED_HOLDOUT_RESULT")
        if cand is not None:
            if table_sha(cand["params_table"]) != cand["params_table_sha256"] or \
                    cand["params_table_sha256"] != pr["params_table_sha256"]:
                why.append("PARAMS_TABLE_HASH")
            if (cand["spec_sha256"], cand["plugin_sha256"]) != (pr["spec_sha256"], pr["plugin_sha256"]):
                why.append("SEAL_PROMOTION_HASH")
        if why:
            excluded.append({"trial_id": tid, "promotion_seq": pr["seq"], "reasons": why})
            continue
        if tid in seen:                                   # a later promotion of an already founded sleeve
            seen[tid]["later_promotions"].append({"seq": pr["seq"], "batch_no": pr["batch_no"],
                                                  "same_table": pr["params_table_sha256"] ==
                                                  seen[tid]["params_table_sha256"]})
            continue
        try:
            spec, source, ssha, psha = load_strategy(cand["strategy_dir"])
        except Exception as exc:                          # noqa: BLE001 - a missing strategy is an exclusion
            excluded.append({"trial_id": tid, "promotion_seq": pr["seq"], "reasons": [f"STRATEGY: {exc}"]})
            continue
        if (ssha, psha) != (pr["spec_sha256"], pr["plugin_sha256"]):
            excluded.append({"trial_id": tid, "promotion_seq": pr["seq"], "reasons": ["STRATEGY_FILES_CHANGED"]})
            continue
        table = cand["params_table"]
        year = max(table, key=int)
        combo = int(table[year])
        pub = res.get("public") or {}
        mdd = pub.get("max_drawdown")
        b = {"trial_id": tid, "strategy_dir": cand["strategy_dir"], "spec": spec, "source": source,
             "spec_sha256": ssha, "plugin_sha256": psha, "params_table_sha256": pr["params_table_sha256"],
             "params_year": year, "combo": combo, "params": grid_combos(spec)[combo],
             "promotion_seq": pr["seq"], "promoted_at": pr["ts"], "batch_no": pr["batch_no"],
             "forward_start": arena_book.first_session_after(clock.parse_utc(pr["ts"])),
             "holdout_max_drawdown": float(mdd) if isinstance(mdd, (int, float)) else None,
             "later_promotions": []}
        seen[tid] = b
        out.append(b)
    return out, excluded


def official_code() -> dict[str, str]:
    files = sorted([*(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "arena").glob("*.py")),
                    *(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "daily").glob("*.py")),
                    "scripts/harness-arena.py", "scripts/harness-daily.py"])
    return {f: hashlib.sha256((REPO / f).read_bytes()).hexdigest() for f in files if (REPO / f).exists()}


def book_problems(binding: Mapping[str, Any], book: Mapping[str, Any] | None, impl_sha: str) -> list[str]:
    """book.json is compared with what the snapshot derives; it never supplies anything."""
    if book is None:
        return ["OFFICIAL_BOOK_MISSING"]
    p = []
    if book.get("kind") != "official" or book.get("trial_id") != binding["trial_id"]:
        p.append("BOOK_IDENTITY")
    if book.get("promotion_seq") != binding["promotion_seq"] or book.get("forward_start") != binding["forward_start"]:
        p.append("BOOK_START")
    if book.get("params") != binding["params"] or book.get("params_table_sha256") != binding["params_table_sha256"]:
        p.append("BOOK_PARAMS")
    if book.get("code") != official_code():
        p.append("ARENA_CODE_CHANGED")
    if book.get("impl_sha256") != impl_sha:
        p.append("FROZEN_MISMATCH")
    return p


def first_after(ts: str) -> str:
    return arena_book.first_session_after(clock.parse_utc(ts))


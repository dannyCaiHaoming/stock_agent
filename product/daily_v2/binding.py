"""Trusted v2 registry snapshot and promotion bindings (design harness-v2-daily.md 2.1).

This module and everything the daily entry imports never open the private holdout directory: the anchor, the secret and
the private files are read only by the Gatekeeper processes (`scripts/harness-v2.py verify`, `demote`). The registry
bytes are read before and after `verify` (the v1 snapshot rule); a promotion binds through the five-step chain: the
unique seal and result of its batch (result not invalidated, same inputs digest, the trial passed), the sealed candidate
(parameter table, files), the dev evaluation it was sealed from (dev_qualified, same implementation), the recomputed
seal inputs digest, the hypothesis (files, sleeve, base trial), and the current status (no later demotion).
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import book as arena_book
from product.arena import clock
from product.daily import binding as v1
from product.harness_v2 import gate as gate2

REPO = Path(__file__).resolve().parents[2]
REGISTRY = REPO / "evals" / "harness" / "registry-v2.jsonl"
IMPL_MANIFEST = REPO / "evals" / "harness" / "manifests" / "impl-v2.json"
COMMIT2 = REPO / "evals" / "harness" / "universes" / "holdout-v2.commit.json"
GATE_VERSION = "harness-gate-v2"
Untrusted = v1.Untrusted


def run_verify() -> dict:
    out = subprocess.run([str(REPO / ".venv" / "bin" / "python"), "-I", "scripts/harness-v2.py", "verify"], cwd=REPO,
                         capture_output=True, text=True, timeout=3600)
    if out.returncode != 0:
        raise Untrusted(f"VERIFY_FAILED: {(out.stderr or out.stdout).strip()[-200:]}")
    return json.loads(out.stdout)


def trusted_snapshot(registry: Path = REGISTRY, verify: Callable[[], dict] = run_verify) -> dict[str, Any]:
    return v1.trusted_snapshot(registry, verify)


def frozen_inputs() -> dict[str, str]:
    """Digests the seal inputs are recomputed from (the manifest passed `verify` in the same run)."""
    man = json.loads(IMPL_MANIFEST.read_text())
    return {"combined_fingerprint": man["combined_fingerprint"],
            "holdout_commit": hashlib.sha256(COMMIT2.read_bytes()).hexdigest()}


def seal_inputs_sha(cands: list[dict], impl_sha: str, combined_fp: str, commit_sha: str) -> str:
    blob = json.dumps({"candidates": cands, "impl": impl_sha, "dev_panel": combined_fp, "holdout_commit": commit_sha},
                      sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def _one(entries: list[dict], kind: str, gv: str, batch_no: Any) -> dict | None:
    xs = [e for e in entries if e["kind"] == kind and e.get("gate_version") == gv and e.get("batch_no") == batch_no]
    return xs[0] if len(xs) == 1 else None


def bindings(entries: list[dict], *, impl_sha: str, combined_fp: str, commit_sha: str,
             load_strategy: Callable[[str], tuple[dict, str, str, str]],
             gate_version: str = GATE_VERSION) -> tuple[list[dict], list[dict]]:
    """(bindings, excluded). One binding per promoted trial, founded by its earliest valid promotion."""
    from product.harness.spec import grid_combos
    by_seq = {e["seq"]: e for e in entries}
    promos = sorted((e for e in entries if e["kind"] == "promotion" and e.get("gate_version") == gate_version),
                    key=lambda e: e["seq"])
    out, excluded, seen = [], [], {}
    for pr in promos:
        tid = pr["trial_id"]
        why: list[str] = []
        seal = _one(entries, "batch_seal", gate_version, pr.get("batch_no"))
        res = _one(entries, "holdout_result", gate_version, pr.get("batch_no"))
        cand = next((c for c in (seal or {}).get("candidates", []) if c["trial_id"] == tid), None)
        r = next((x for x in (res or {}).get("results", []) if x["trial_id"] == tid), None)
        if seal is None or cand is None:
            why.append("NO_SEALED_CANDIDATE")
        if res is None:
            why.append("NO_HOLDOUT_RESULT")
        else:
            if bool(res.get("invalidated")):
                why.append("HOLDOUT_INVALIDATED")
            if seal is not None and res.get("inputs_sha256") != seal.get("inputs_sha256"):
                why.append("RESULT_INPUTS_SHA")
            if r is None or r.get("passed") is not True:
                why.append("NOT_PASSED")
        ev = None
        if cand is not None:
            if v1.table_sha(cand["params_table"]) != cand["params_table_sha256"] or \
                    cand["params_table_sha256"] != pr.get("params_table_sha256"):
                why.append("PARAMS_TABLE_HASH")
            if (cand["spec_sha256"], cand["plugin_sha256"]) != (pr.get("spec_sha256"), pr.get("plugin_sha256")):
                why.append("SEAL_PROMOTION_HASH")
            ev = by_seq.get(cand.get("dev_eval_seq"))
            if ev is None or ev["kind"] != "dev_eval" or ev.get("trial_id") != tid or \
                    ev.get("gate_version") != gate_version or ev.get("tier") != "dev_qualified" or \
                    not (ev.get("gate") or {}).get("passed") or \
                    ev.get("params_table_sha256") != cand["params_table_sha256"]:
                why.append("DEV_EVAL_CHAIN")
            elif ev.get("impl_sha256") != impl_sha:
                why.append("FROZEN_MISMATCH: dev evaluation implementation")
            elif ev.get("panel_fingerprint") not in (None, combined_fp):
                why.append("FROZEN_MISMATCH: dev evaluation panel")
            if seal is not None and seal_inputs_sha(seal["candidates"], impl_sha, combined_fp, commit_sha) != \
                    seal.get("inputs_sha256"):
                why.append("FROZEN_MISMATCH: seal inputs")
        hyps = [e for e in entries if e["kind"] == "hypothesis" and e.get("trial_id") == tid
                and e.get("gate_version") == gate_version]
        hyp = hyps[-1] if hyps else None
        if hyp is None or (cand is not None and (hyp["spec_sha256"], hyp["plugin_sha256"]) !=
                           (cand["spec_sha256"], cand["plugin_sha256"])):
            why.append("HYPOTHESIS_HASH")
        cur = gate2.current_status(entries, tid, gate_version)
        if cur is None or cur["kind"] != "promotion":
            why.append(f"DEMOTED: seq {cur['seq']}" if cur else "NOT_PROMOTED")
        if why:
            excluded.append({"trial_id": tid, "promotion_seq": pr["seq"], "reasons": why})
            continue
        if tid in seen:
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
        if hyp.get("sleeve") != spec.get("sleeve") or hyp.get("base_trial") != spec.get("base_trial"):
            excluded.append({"trial_id": tid, "promotion_seq": pr["seq"], "reasons": ["HYPOTHESIS_SLEEVE"]})
            continue
        table = cand["params_table"]
        year = max(table, key=int)
        combo = int(table[year])
        mdd = (r.get("public") or {}).get("max_drawdown")
        b = {"trial_id": tid, "sleeve": spec.get("sleeve"), "base_trial": spec.get("base_trial"),
             "strategy_dir": cand["strategy_dir"], "spec": spec, "source": source, "spec_sha256": ssha,
             "plugin_sha256": psha, "params_table_sha256": pr["params_table_sha256"], "params_year": year,
             "combo": combo, "params": grid_combos(spec)[combo], "promotion_seq": pr["seq"], "promoted_at": pr["ts"],
             "batch_no": pr["batch_no"], "forward_start": arena_book.first_session_after(clock.parse_utc(pr["ts"])),
             "holdout_max_drawdown": float(mdd) if isinstance(mdd, (int, float)) else None, "later_promotions": []}
        seen[tid] = b
        out.append(b)
    ids = {b["trial_id"] for b in out}
    for b in out:                                         # C and its base both currently promoted
        b["same_signals_as"] = b["base_trial"] if b["sleeve"] == "C" and b["base_trial"] in ids else None
    return out, excluded


OFFICIAL_CODE = ["product/daily_v2/binding.py", "product/daily_v2/official.py", "product/daily_v2/actions.py",
                 "product/daily_v2/run.py", "product/arena_v2/accounts.py", "product/arena_v2/regime.py",
                 "product/arena/clock.py", "product/arena/readiness.py"]


def official_code() -> dict[str, str]:
    missing = [f for f in OFFICIAL_CODE if not (REPO / f).exists()]
    if missing:
        raise FileNotFoundError(f"OFFICIAL_CODE_MISSING: {missing}")
    return {f: hashlib.sha256((REPO / f).read_bytes()).hexdigest() for f in OFFICIAL_CODE}

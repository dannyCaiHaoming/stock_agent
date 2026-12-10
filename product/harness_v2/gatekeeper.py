"""Trusted operations of Harness v2. Design: harness-v2-core.md sections 3.1, 3.8, 3.10.

Researcher-callable: register, dev_eval, trials, show. Gatekeeper-only: transfer_holdout, record_review, seal, gate,
demote, verify, freeze_rules, freeze_impl, baseline. The v1 Gatekeeper module is imported read-only (dev panel,
holdout loading, report checks); nothing here writes a v1 file or the v1 registry.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from product.harness import gatekeeper as g1
from product.harness import holdout as ho
from product.harness import isolation
from product.harness.data import Panel
from product.harness.registry import Registry, RegistryError, trial_digest
from product.harness.spec import SpecError
from product.harness_v2 import evaluate as ev2
from product.harness_v2 import gate as gate2
from product.harness_v2 import probe as pr2
from product.harness_v2.data import MACRO_PANEL, combined_fingerprint, load_or_build_snapshot
from product.harness_v2.runner import decider_factory
from product.harness_v2.spec import entry_digest, grid_combos, validate_bytes, validate_strategy

REPO = Path(__file__).resolve().parents[2]
HARNESS = REPO / "evals" / "harness"
STRATEGIES = HARNESS / "strategies-v2"
REGISTRY = HARNESS / "registry-v2.jsonl"
GATE_FILE = HARNESS / "gate-v2.json"
MANIFESTS = HARNESS / "manifests"
AUDITS = HARNESS / "audits"
UNIVERSES = HARNESS / "universes"
COMMIT2 = UNIVERSES / "holdout-v2.commit.json"
TRANSFER = UNIVERSES / "holdout-v2.transfer.json"
RUNS = REPO / ".local" / "runs"
RULES_SNAPSHOT = "evals/harness/rules/harness-core-rules-v2.md"
DESIGN = "fucxxx-codex-spec/designs/harness-v2-core.md"
RULE_FILES = [RULES_SNAPSHOT, "evals/harness/gate-v2.json"]
IMPL_FILES = sorted([*(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "harness_v2").glob("*.py")),
                     *(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "harness").glob("*.py")),
                     "product/deterministic/plan_math.py", "product/deterministic/decision_scoring.py",
                     "product/mcp/live/market.py", "scripts/harness-v2.py", "scripts/harness-researcher-v2.sh",
                     "evals/harness/v2/researcher-permissions.json", ".claude/hooks/holdout_guard.py",
                     ".claude/settings.json", "scripts/build-macro-panel.py"])
V1_REGISTRY = HARNESS / "registry.jsonl"
V1_COMMIT = "evals/harness/universes/holdout-v1.commit.json"
FIXED_BASELINES = ("T0013", "T0020")
V1_HOLDOUT_KINDS = ("batch_seal", "holdout_reservation", "holdout_result")
SLICES = ("A2", "B2")


class GateError(RuntimeError):
    pass


def load_config(path: Path | str = GATE_FILE) -> dict[str, Any]:
    return json.loads(Path(path).read_text())


def sha_file(rel: str) -> str:
    return hashlib.sha256((REPO / rel).read_bytes()).hexdigest()


def digest_files(files: list[str]) -> dict[str, str]:
    missing = [f for f in files if not (REPO / f).exists()]
    if missing:
        raise GateError(f"FREEZE_FILE_MISSING: {missing}")
    return {f: sha_file(f) for f in files}


def impl_sha() -> str:
    return hashlib.sha256(json.dumps(digest_files(IMPL_FILES), sort_keys=True).encode()).hexdigest()


# ---------------------------------------------------------------- anchor and registry

class Anchor2(ho.FileAnchor):
    """The v1 anchor mechanism with its own file and a v2 MAC domain."""

    def __init__(self, secret: ho.Secret, directory: Path | None = None):
        super().__init__(secret, directory)
        self.path = (directory or ho.HOLDOUT_DIR) / "anchor-v2.json"

    def _sign(self, seq: int, sha: str) -> str:
        return self.secret.mac("anchor", f"v2|{seq}|{sha}")


def anchor2(directory: Path | None = None) -> Anchor2 | None:
    directory = directory or ho.HOLDOUT_DIR
    if not ho.secret_present(directory):
        return None
    return Anchor2(ho.Secret.load(directory), directory)


def registry_for() -> Registry:
    a = anchor2()
    reg = Registry(REGISTRY, anchor=a)
    if a is not None and a.read() is None:
        if reg.lines():
            raise ho.HoldoutError("ANCHOR_MISSING: the v2 registry has lines but no anchor")
        a.initialise([])
    return reg


# ---------------------------------------------------------------- freeze status (strict for Gatekeeper steps)

def manifest_status(kind: str) -> dict[str, Any]:
    man, aud = MANIFESTS / f"{kind}-v2.json", AUDITS / f"{kind}-v2.json"
    if not man.exists() or not aud.exists():
        return {"frozen": False, "ok": False, "problems": [f"{kind}-v2 manifest or audit record missing"]}
    problems = []
    manifest, audit = json.loads(man.read_text()), json.loads(aud.read_text())
    if audit.get("manifest_sha256") != hashlib.sha256(man.read_bytes()).hexdigest():
        problems.append("manifest hash differs from the audited one")
    if audit.get("verdict") != "APPROVE":
        ruling = REPO / audit.get("user_ruling", "") if audit.get("user_ruling") else None
        if audit.get("approved_by") != "user_ruling" or ruling is None:
            problems.append("audit verdict is not APPROVE and no user ruling approves the freeze")
    report = REPO / audit.get("report", "")
    if audit.get("report") and report.exists() and hashlib.sha256(report.read_bytes()).hexdigest() != audit.get("report_sha256"):
        problems.append("audit report hash differs")
    for f, h in manifest.get("files", {}).items():
        if not (REPO / f).exists():
            problems.append(f"missing {f}")
        elif sha_file(f) != h:
            problems.append(f"changed {f}")
    return {"frozen": True, "ok": not problems, "problems": problems, "manifest": manifest}


def require_rules_frozen() -> None:
    st = manifest_status("rules")
    if not st["ok"]:
        raise GateError("RULES_NOT_FROZEN: " + "; ".join(st["problems"]))


def require_impl_consistent() -> None:
    st = manifest_status("impl")
    if st["frozen"] and not st["ok"]:
        raise GateError("FROZEN_MISMATCH: " + "; ".join(st["problems"]))


def require_frozen_for_gatekeeping() -> None:
    """record-review, seal, gate, demote: rules and implementation both frozen and consistent, anchor present."""
    require_rules_frozen()
    st = manifest_status("impl")
    if not st["ok"]:
        raise GateError("IMPL_NOT_FROZEN: " + "; ".join(st["problems"]))
    if anchor2() is None:
        raise GateError("ANCHOR_MISSING: the v2 registry anchor needs the Gatekeeper secret")


# ---------------------------------------------------------------- panel and paths

def dev_inputs(cfg: Mapping[str, Any]) -> tuple[Panel, dict[str, Any], str]:
    panel = g1.dev_panel(cfg)
    snap = load_or_build_snapshot(panel.calendar)
    return panel, snap, combined_fingerprint(panel, snap)


def strategy_dir(arg: str) -> Path:
    if ".." in Path(arg).parts:
        raise GateError("STRATEGY_PATH: '..' not allowed")
    p = (REPO / arg) if not Path(arg).is_absolute() else Path(arg)
    if p.is_symlink() or any(q.is_symlink() for q in p.parents if q.is_relative_to(REPO)):
        raise GateError("STRATEGY_PATH: symlink not allowed")
    p = p.resolve()
    if not p.is_relative_to(STRATEGIES.resolve()) or p == STRATEGIES.resolve() or not p.is_dir():
        raise GateError("STRATEGY_PATH: must be a directory under evals/harness/strategies-v2/")
    if any((p / f).is_symlink() for f in ("spec.json", "plugin.py")):
        raise GateError("STRATEGY_PATH: symlink not allowed")
    return p


def read_strategy(d: Path) -> tuple[dict, str, str, str]:
    """(spec, source, spec_sha256, plugin_sha256) from one read of each file: the hashed bytes are the executed ones."""
    sb, pb = (d / "spec.json").read_bytes(), (d / "plugin.py").read_bytes()
    spec, source = validate_bytes(sb, pb)
    return spec, source, hashlib.sha256(sb).hexdigest(), hashlib.sha256(pb).hexdigest()


def frozen_inputs_ok(cfg: Mapping[str, Any]) -> dict[str, Any]:
    """The dev panel and regime snapshot now equal the ones bound in the frozen implementation manifest."""
    st = manifest_status("impl")
    if not st["frozen"]:
        return {"ok": False, "problem": "implementation not frozen"}
    man = st["manifest"]
    panel, snap, fp = dev_inputs(cfg)
    probs = [k for k, have in (("dev_panel_fingerprint", panel.fingerprint()), ("regime_snapshot_sha256", snap["sha256"]),
                               ("combined_fingerprint", fp)) if man.get(k) != have]
    return {"ok": not probs, "problems": probs}


def require_frozen_inputs(cfg: Mapping[str, Any]) -> None:
    st = frozen_inputs_ok(cfg)
    if not st["ok"]:
        raise GateError("FROZEN_INPUTS: " + "; ".join(st.get("problems") or [st.get("problem", "")]))


# ---------------------------------------------------------------- researcher-callable

def budget_check(entries: list[dict], sleeve: str, digests: list[str], cfg: Mapping[str, Any]) -> None:
    gv = cfg["gate_version"]
    by_sleeve: dict[str, set[str]] = {}
    for e in entries:
        if e["kind"] == "hypothesis" and e["gate_version"] == gv:
            by_sleeve.setdefault(e["sleeve"], set()).update(e["trial_digests"])
    known = set().union(*by_sleeve.values()) if by_sleeve else set()
    new = [d for d in digests if d not in known]
    mine = by_sleeve.get(sleeve, set())
    b = cfg["budget"]
    if len(mine) + len(new) > int(b["per_sleeve"]):
        raise GateError(f"BUDGET_EXHAUSTED: sleeve {sleeve} would have {len(mine) + len(new)} trial digests > "
                        f"{b['per_sleeve']}")
    if len(known) + len(new) > int(b["total"]):
        raise GateError(f"BUDGET_EXHAUSTED: gate version would have {len(known) + len(new)} trial digests > {b['total']}")


def register(arg: str, reason: str, parent: str | None, attribution: str | None, cfg: Mapping[str, Any]) -> dict:
    require_rules_frozen()
    require_impl_consistent()
    d = strategy_dir(arg)
    spec, source, ssha, psha = read_strategy(d)
    for ref, name in ((attribution, "ATTRIBUTION_REF"), (parent, "PARENT_REF")):
        if ref is not None and not re.fullmatch(r"T\d{4}", ref):
            raise GateError(f"{name}: must be a trial id like T0001")
    if len(reason.strip()) < 10:
        raise GateError("REASON: at least 10 characters")
    _, _, fp = dev_inputs(cfg)
    rel = d.relative_to(REPO)
    digests = [trial_digest(ssha, psha, c, fp, cfg["gate_version"]) for c in grid_combos(spec)]
    edig = entry_digest(source)
    reg = registry_for()
    with reg.locked():
        entries = reg.entries()
        base_sleeve = None
        if spec["sleeve"] == "C":
            bh = [e for e in entries if e["kind"] == "hypothesis" and e["trial_id"] == spec["base_trial"]
                  and e["gate_version"] == cfg["gate_version"]]
            base_sleeve = bh[-1].get("sleeve") if bh else None
        for e in entries:
            if e["kind"] != "hypothesis":
                continue
            if (e.get("strategy_id"), e.get("version")) == (spec["strategy_id"], spec["version"]) and \
                    (e.get("spec_sha256"), e.get("plugin_sha256")) != (ssha, psha):
                raise GateError("VERSION_IMMUTABLE: bump version in a new directory")
            if e.get("entry_digest") == edig and e.get("sleeve") != spec["sleeve"] and not (
                    spec["sleeve"] == "C" and e.get("sleeve") == base_sleeve):
                raise GateError(f"BUDGET_RELABEL: the same entry logic is registered under sleeve {e.get('sleeve')}")
        if spec["sleeve"] == "C":
            base = [e for e in entries if e["kind"] == "hypothesis" and e["trial_id"] == spec["base_trial"]]
            if not base or base[-1].get("entry_digest") != edig:
                raise GateError("C_BASE_MISMATCH: a sleeve C plugin keeps its base trial's entry logic unchanged")
            bspec, _, bs, bp = read_strategy(REPO / base[-1]["strategy_dir"])
            if (bs, bp) != (base[-1]["spec_sha256"], base[-1]["plugin_sha256"]):
                raise GateError("C_BASE_CHANGED: the base trial's files differ from its registration")
            if base[-1].get("sleeve") not in ("A", "B"):
                raise GateError("C_BASE_MISMATCH: the base trial must be a sleeve A or B trial")
            c_problem = c_params_problem(bspec, spec)
            if c_problem:
                raise GateError("C_BASE_MISMATCH: " + c_problem)
        budget_check(entries, spec["sleeve"], digests, cfg)
        tid = f"T{sum(1 for e in entries if e['kind'] == 'hypothesis') + 1:04d}"
        row = reg._append_unlocked("hypothesis", cfg["gate_version"], {
            "trial_id": tid, "strategy_id": spec["strategy_id"], "version": spec["version"], "family": spec["family"],
            "sleeve": spec["sleeve"], "strategy_dir": str(rel), "spec_sha256": ssha, "plugin_sha256": psha,
            "entry_digest": edig, "mechanism_class": spec["mechanism_hypothesis"]["mechanism_class"],
            "parent_trial": parent, "base_trial": spec.get("base_trial"), "change_reason": reason.strip()[:600],
            "attribution_ref": attribution, "trial_digests": digests, "panel_fingerprint": fp})
    return {"trial_id": tid, "trials_registered_now": len(digests), "seq": row["seq"]}


def c_params_problem(bspec: Mapping[str, Any], spec: Mapping[str, Any]) -> str:
    """'' when a sleeve C spec keeps its base's free grid and every base fixed parameter (key and value) and adds
    only fixed parameters named hedge_* (at most 3)."""
    bp, cp = bspec["param_budget"], spec["param_budget"]
    bfree, cfree = bp.get("free_params") or {}, cp.get("free_params") or {}
    if bfree != cfree or list(bfree) != list(cfree):
        return "the free parameter grid (or its order) differs from the base trial's"
    bf, cf = bp.get("fixed_params") or {}, cp.get("fixed_params") or {}
    for k, v in bf.items():
        if k not in cf or cf[k].get("value") != v.get("value"):
            return f"base fixed parameter {k!r} is missing or changed"
    extra = [k for k in cf if k not in bf]
    if any(not k.startswith("hedge_") for k in extra) or len(extra) > 3:
        return "only up to 3 extra fixed parameters named hedge_* are allowed"
    return ""


def _hypothesis_for(reg: Registry, ssha: str, psha: str, gate_version: str) -> dict:
    hits = [e for e in reg.entries() if e["kind"] == "hypothesis" and e["spec_sha256"] == ssha
            and e["plugin_sha256"] == psha and e["gate_version"] == gate_version]
    if not hits:
        raise GateError("NOT_REGISTERED: register this exact spec and plugin first")
    return hits[-1]


def run_probe(spec: Mapping[str, Any], source: str, panel: Panel, snap: Mapping[str, Any], cfg: Mapping[str, Any],
              res: Mapping[str, Any], factory: Callable) -> dict[str, Any]:
    from product.harness import harness_eval as he
    from product.harness import probe as v1p
    from product.harness.data import xnys_calendar
    from product.mcp import data_tools
    cut = he.last_index_on_or_before(panel, cfg["gate_cut"])
    pcut = panel.truncated(cut)
    first = he.first_index_of_year(pcut, int(cfg["account_start_year"]))
    days = v1p.probe_days(list(res["decisions"].keys()), first, cut, cfg)
    cal, early = xnys_calendar(cfg["data_start"], cfg["history_end"])
    cal = cal[: cut + 1]
    closes = {d: ("13:00" if d in early else "16:00") for d in cal}
    raw = {tk: v1p.raw_series(data_tools.get_price_history(tk, start=cfg["data_start"], end=cfg["history_end"],
                                                           max_rows=6000), cal) for tk in sorted(pcut.data)}
    us = spec["universe_scope"]
    em = cfg["etf_menu"]
    stream = pr2.IndependentStream2(cal, closes, raw, pcut.filings, set(pcut.etfs), min_price=us["min_price"],
                                    min_adv=us["min_adv_usd"], min_history=us["min_history"],
                                    etf_trades=us.get("etf_trades") or (), sector=pcut.sector,
                                    regime=pr2.read_regime(MACRO_PANEL, cal), etf_min_adv=em["min_adv_usd"],
                                    etf_min_adv_short=em["min_adv_short_usd"])
    sent = res["sent_states"]
    out = pr2.run_probe(stream, res["requests"], res["decisions"], sent, days, factory, source, pcut.sector,
                        sorted(pcut.etfs))
    trunc = pr2.truncation_check(pcut, sent, days, lambda p: ev2.states_for(p, snap))
    out["truncation"] = trunc
    out["mismatches"] = int(out["mismatches"]) + int(trunc["mismatches"])
    return out


def summarize(res: Mapping[str, Any], gate: Mapping[str, Any], probe: Mapping[str, Any] | None) -> dict:
    keep = ("per_year", "mean_excess_spy", "years_beating_spy", "relative_wealth_vs_spy", "cagr", "max_drawdown",
            "monthly_sr", "info_ratio_annual", "active_monthly", "excess_without_best", "mean_return")
    m = res["metrics"]
    return {**{k: m.get(k) for k in keep}, "r": res["r"], "r_stock": res["r_stock"], "r_all": res["r_all"],
            "control": res["control"],
            "hold": res["hold"], "stress": res["stress"], "calmar": res["calmar"], "attribution": res["attribution"],
            "stock_trades_per_year": res["stock_trades_per_year"], "report": res.get("report"),
            "engine_notes": res["engine_notes"], "probe": probe, "unsettled": res["unsettled"],
            "hedge_invariant": res["hedge_invariant"], "hedge_drift_max": res["hedge_drift_max"],
            "hedge_residual_marks": res.get("hedge_residual_marks"), "state_coverage": res["state_coverage"],
            "corporate_action_unparsed": res["corporate_action_unparsed"], "dsr_info": res.get("dsr_info"),
            "ablation": res.get("ablation")}


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


def dev_eval(arg: str, cfg: Mapping[str, Any], *, sandbox: bool = True, out: Callable[[str], None] = print) -> dict:
    require_rules_frozen()
    require_impl_consistent()
    impl0 = impl_sha()
    d = strategy_dir(arg)
    spec, source, ssha, psha = read_strategy(d)
    reg = registry_for()
    hyp = _hypothesis_for(reg, ssha, psha, cfg["gate_version"])
    panel, snap, fp = dev_inputs(cfg)
    if fp != hyp["panel_fingerprint"]:
        raise GateError("PANEL_CHANGED: register again against the current dev panel and regime snapshot")
    t0 = time.time()
    factory = decider_factory(sandbox)
    res = ev2.evaluate(spec, source, panel, cfg, decider_factory=factory, snap=snap)
    probe = run_probe(spec, source, panel, snap, cfg, res, factory)
    gate = gate2.dev_gate(res, cfg, probe=probe)
    if spec["sleeve"] == "C":
        base = [e for e in reg.entries() if e["kind"] == "hypothesis" and e["trial_id"] == spec["base_trial"]][-1]
        bspec, bsource, bs, bp = read_strategy(REPO / base["strategy_dir"])
        if (bs, bp) != (base["spec_sha256"], base["plugin_sha256"]):
            raise GateError("C_BASE_CHANGED: the base trial's files differ from its registration")
        table = (res.get("report") or {}).get("params_table") or res["params_table"]
        res["ablation"] = ev2.shadow_ablation(spec, source, bspec, bsource, panel, cfg, table=table,
                                              decider_factory=factory, snap=snap)
    run_id = f"harness-v2-dev-{hyp['trial_id']}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
    table_sha = hashlib.sha256(json.dumps(res["params_table"], sort_keys=True).encode()).hexdigest()
    summary = _jsonable(summarize(res, gate, probe))
    if impl_sha() != impl0:
        raise GateError("IMPL_DRIFT: the implementation changed during the evaluation; nothing was recorded")
    with reg.locked():
        reg._append_unlocked("dev_eval", cfg["gate_version"], {
            "trial_id": hyp["trial_id"], "impl_sha256": impl0, "panel_fingerprint": fp,
            "params_table": res["params_table"], "params_table_sha256": table_sha, "run_id": run_id,
            "registry_seq_at_decision": len(reg.lines()), "tier": gate["tier"], "metrics": summary,
            "gate": {k: (v if k in ("passed", "tier") else {"pass": v["pass"], "undecidable": v["undecidable"],
                                                            "value": _jsonable(v["value"])}) for k, v in gate.items()}})
    write_run(run_id, res, gate, probe, summary)
    out(render_report(hyp["trial_id"], spec, gate, summary, run_id, time.time() - t0))
    return {"trial_id": hyp["trial_id"], "passed": gate["passed"], "tier": gate["tier"], "run_id": run_id}


def write_run(run_id: str, res: Mapping[str, Any], gate: Mapping[str, Any], probe: Any, summary: Mapping) -> Path:
    import csv
    d = RUNS / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(json.dumps(summary, indent=1, default=str))
    (d / "gate.json").write_text(json.dumps(_jsonable(gate), indent=1))
    (d / "params-table.json").write_text(json.dumps(res["params_table"]))
    (d / "control.json").write_text(json.dumps(_jsonable({"control": res["control"], "pairs": res["control_pairs"]})))
    for name, rows in (("trades.csv", res["trades"]), ("trades-report.csv", res.get("report_trades") or [])):
        if rows:
            with open(d / name, "w", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows(rows)
    return d


def _pct(x: Any) -> str:
    return "n/a" if x is None else f"{100 * float(x):+.2f}%"


def render_report(tid: str, spec: Mapping[str, Any], gate: Mapping[str, Any], s: Mapping[str, Any], run_id: str,
                  secs: float) -> str:
    lines = [f"# {tid} {spec['strategy_id']} v{spec['version']} sleeve {spec['sleeve']} — tier {gate['tier']}",
             f"run {run_id} ({secs:.0f}s)", "", "| year | return | SPY excess |", "| --- | --- | --- |"]
    for y, r in sorted((s.get("per_year") or {}).items()):
        lines.append(f"| {y} | {_pct(r.get('return'))} | {_pct(r.get('excess_spy'))} |")
    lines.append("")   # the report year (2026) is not shown to the Researcher: it takes part in no decision
    for k in sorted(x for x in gate if x.startswith("D")):
        v = gate[k]
        lines.append(f"- {k}: {'PASS' if v['pass'] else ('UNDECIDABLE' if v['undecidable'] else 'FAIL')} "
                     f"{json.dumps(_jsonable(v['value']), ensure_ascii=False)[:300]}")
    c = s.get("control") or {}
    lines.append(f"- pair test: mean {c.get('mean_diff')}, p {c.get('p')}, paired {c.get('paired')}")
    lines.append(f"- attribution: {json.dumps(s.get('attribution', {}).get('flags', []), ensure_ascii=False)[:600]}")
    lines.append(f"- stock R: {json.dumps(s.get('r_stock'), default=str)[:400]}")
    return "\n".join(lines)


def trials(cfg: Mapping[str, Any]) -> dict:
    reg = Registry(REGISTRY)
    entries = reg.entries()
    by: dict[str, set] = {}
    for e in entries:
        if e["kind"] == "hypothesis" and e["gate_version"] == cfg["gate_version"]:
            by.setdefault(e["sleeve"], set()).update(e["trial_digests"])
    return {"gate_version": cfg["gate_version"], "by_sleeve": {k: len(v) for k, v in sorted(by.items())},
            "total": len(set().union(*by.values())) if by else 0, "budget": cfg["budget"]}


def show(tid: str) -> str:
    if not re.fullmatch(r"T\d{4}", tid):
        raise GateError("TRIAL_ID")
    reg = Registry(REGISTRY)
    out = []
    for e in reg.entries():
        if e.get("trial_id") != tid or e["kind"] not in ("hypothesis", "dev_eval", "mechanism_review", "promotion",
                                                           "demotion"):
            continue
        if e["kind"] == "dev_eval":
            run = RUNS / e["run_id"] / "metrics.json"
            metrics = json.loads(run.read_text()) if run.exists() else None
            if metrics:
                metrics.pop("report", None)          # report year hidden from the Researcher (design v2-2 §2)
                ab = metrics.get("ablation")
                if isinstance(ab, dict):
                    for k in ("report_per_year", "report_flags", "report_confounded"):
                        ab.pop(k, None)
                    ab["per_year"] = {y: v for y, v in (ab.get("per_year") or {}).items()
                                      if int(y) not in {int(x) for x in load_config()["report_years"]}}
            out.append(json.dumps({"kind": "dev_eval", "tier": e.get("tier"), "gate": e["gate"], "run_id": e["run_id"],
                                   "metrics": metrics}, ensure_ascii=False, indent=1)[:60000])
        else:
            out.append(json.dumps({k: v for k, v in e.items() if k != "trial_digests"}, ensure_ascii=False))
    return "\n".join(out) or "no entries"


# ---------------------------------------------------------------- holdout transfer (Gatekeeper, once)

def v1_commit_sha() -> str:
    return sha_file(V1_COMMIT)


def v1_registry() -> Registry:
    """The v1 registry with its own trusted anchor (a truncated or rewritten tail is caught)."""
    return Registry(V1_REGISTRY, anchor=ho.registry_anchor())


def panel_blob_sha() -> str | None:
    blob = ho.HOLDOUT_DIR / "panel-v1.bin"
    return hashlib.sha256(blob.read_bytes()).hexdigest() if blob.exists() else None


def v1_registry_head() -> dict[str, Any]:
    reg = v1_registry()
    lines = reg.lines()
    entries = reg.entries()
    if reg.anchor is not None:
        reg.anchor.check(lines)
    return {"lines": len(lines), "last_sha256": hashlib.sha256(lines[-1]).hexdigest() if lines else "0" * 64,
            "holdout_rows": sum(1 for e in entries if e["kind"] in V1_HOLDOUT_KINDS)}


def v2_slices(rows: list[dict], secret: ho.Secret) -> dict[str, list[dict]]:
    """Inside each stratum, order by HMAC(secret, 'holdout-v1:slice:v2|' + CIK); the first half goes to A2."""
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["stratum"], []).append(r)
    out = {"A2": [], "B2": []}
    for _, members in sorted(by.items()):
        members = sorted(members, key=lambda r: secret.mac("slice", f"v2|{int(r['cik'])}"))
        half = int(len(members) / 2 + 0.5)
        out["A2"] += members[:half]
        out["B2"] += members[half:]
    return out


def member_mac(secret: ho.Secret, cik: Any) -> str:
    return secret.mac("member", f"v2|{int(cik)}")


def commit_v2(slices: Mapping[str, list[dict]], secret: ho.Secret, v1_commit_sha: str, quality_passed: bool) -> dict:
    return {"version": "holdout-v2", "source": "holdout-v1 members, re-sliced", "v1_commit_sha256": v1_commit_sha,
            "total": sum(len(v) for v in slices.values()),
            **{f"slice_{k}": len(v) for k, v in slices.items()},
            **{f"member_hmacs_{k}": sorted(member_mac(secret, r["cik"]) for r in v) for k, v in slices.items()},
            "list_sha256": {k: ho.list_sha(v) for k, v in slices.items()}, "v1_quality_passed": bool(quality_passed)}


def transfer_holdout(cfg: Mapping[str, Any]) -> dict:
    require_rules_frozen()
    if TRANSFER.exists() or COMMIT2.exists():
        raise GateError("TRANSFER_EXISTS: the holdout pool was already transferred to gate v2")
    secret = ho.Secret.load()
    head = v1_registry_head()
    if head["holdout_rows"]:
        raise GateError("HOLDOUT_REUSED: the v1 registry has holdout records; the pool cannot move to v2")
    h_rows, _, _ = g1.load_holdout(secret)
    commit1 = json.loads(ho.COMMIT_PATH.read_text())
    if ho.list_sha(h_rows) != commit1["holdout_sha256"] or secret.commitment() != commit1["secret_sha256"]:
        raise GateError("HOLDOUT_COMMIT: the v1 member list or secret differs from its commitment")
    if not commit1.get("quality", {}).get("passed"):
        raise GateError("HOLDOUT_QUALITY: the v1 pool did not pass its pre-registered data quality")
    slices = v2_slices(h_rows, secret)
    c2 = commit_v2(slices, secret, v1_commit_sha(), True)
    c2["built_at"] = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    COMMIT2.write_text(json.dumps(c2, indent=1, sort_keys=True) + "\n")
    rec = {"v1_registry": {"lines": head["lines"], "last_sha256": head["last_sha256"]},
           "v1_commit_sha256": v1_commit_sha(),
           "v1_panel_blob_sha256": panel_blob_sha(),
           "v2_commit_sha256": hashlib.sha256(COMMIT2.read_bytes()).hexdigest(),
           "transferred_at": c2["built_at"],
           "rule": "any batch_seal/holdout_reservation/holdout_result in the v1 registry -> HOLDOUT_REUSED"}
    TRANSFER.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return {"total": c2["total"], "A2": c2["slice_A2"], "B2": c2["slice_B2"]}


def transfer_ok() -> dict[str, Any]:
    """The v1 registry still starts with the lines bound at the transfer and holds no holdout record at all; the
    commitments are the bound ones."""
    if not TRANSFER.exists() or not COMMIT2.exists():
        return {"ok": False, "problem": "no transfer record"}
    rec = json.loads(TRANSFER.read_text())
    reg = v1_registry()
    probs = []
    try:
        lines = reg.lines()
        reg.entries()
        if reg.anchor is not None:
            reg.anchor.check(lines)
    except (RegistryError, ho.HoldoutError) as exc:
        return {"ok": False, "problems": [f"v1 registry: {exc}"]}
    n = rec["v1_registry"]["lines"]
    blob = panel_blob_sha()
    if ho.secret_present() and blob != rec["v1_panel_blob_sha256"]:
        probs.append("the encrypted holdout panel is missing or differs from the transferred one")
    if len(lines) < n or (n and hashlib.sha256(lines[n - 1]).hexdigest() != rec["v1_registry"]["last_sha256"]):
        probs.append("v1 registry lost or rewrote the transferred head")
    if any(e["kind"] in V1_HOLDOUT_KINDS for e in reg.entries()):
        probs.append("HOLDOUT_REUSED: the v1 registry has holdout records")
    if v1_commit_sha() != rec["v1_commit_sha256"]:
        probs.append("v1 commitment changed")
    if hashlib.sha256(COMMIT2.read_bytes()).hexdigest() != rec["v2_commit_sha256"]:
        probs.append("v2 commitment changed")
    return {"ok": not probs, "problems": probs}


def require_transfer() -> None:
    st = transfer_ok()
    if not st["ok"]:
        raise GateError("TRANSFER: " + "; ".join(st.get("problems") or [st.get("problem", "")]))


# ---------------------------------------------------------------- Gatekeeper-only

REVIEWERS = ("gpt-6.2-astra", "gemini-4-neon")


def record_review(tid: str, report: str, cfg: Mapping[str, Any], reviewer: str = "gpt-6.2-astra") -> dict:
    require_frozen_for_gatekeeping()
    if not re.fullmatch(r"T\d{4}", tid):
        raise GateError("TRIAL_ID")
    p = (REPO / report).resolve()
    if not p.is_relative_to((REPO / ".local" / "runs").resolve()) or not p.is_file():
        raise GateError("REPORT_PATH: must be a file under .local/runs/")
    text = p.read_text()
    m = re.search(r"^\s*\**\s*结论[:：]\s*\**\s*(APPROVE|REVISE|BLOCK)", text, re.MULTILINE)
    if not m or tid not in text:
        raise GateError("REPORT_FORMAT: needs '结论：APPROVE|REVISE|BLOCK' and the trial id")
    if reviewer not in REVIEWERS:
        raise GateError(f"REVIEWER: one of {REVIEWERS}")
    row = registry_for().append("mechanism_review", cfg["gate_version"], {
        "trial_id": tid, "reviewer": reviewer, "verdict": m.group(1), "report": str(p.relative_to(REPO)),
        "report_sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    return {"seq": row["seq"], "verdict": m.group(1)}


def _latest_dev_eval(entries: list[dict], tid: str, gv: str) -> dict | None:
    hits = [e for e in entries if e["kind"] == "dev_eval" and e["trial_id"] == tid and e["gate_version"] == gv]
    return hits[-1] if hits else None


def _review_ok(entries: list[dict], tid: str, gv: str) -> bool:
    for e in reversed([e for e in entries if e["kind"] == "mechanism_review" and e["trial_id"] == tid
                       and e["gate_version"] == gv]):
        p = REPO / e["report"]
        return e["verdict"] == "APPROVE" and p.exists() and hashlib.sha256(p.read_bytes()).hexdigest() == e["report_sha256"]
    return False


def _inputs_sha(cands: list[dict], fp: str) -> str:
    blob = json.dumps({"candidates": cands, "impl": impl_sha(), "dev_panel": fp,
                       "holdout_commit": hashlib.sha256(COMMIT2.read_bytes()).hexdigest()}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def seal(batch_file: str, cfg: Mapping[str, Any]) -> dict:
    """The only sealing event of gate v2: A2 (<= 3) and B2 (<= 2, may be empty) are fixed together, before any
    holdout data is read; nothing can be added after."""
    require_frozen_for_gatekeeping()
    require_transfer()
    require_frozen_inputs(cfg)
    p = (REPO / batch_file).resolve()
    if not p.is_relative_to((STRATEGIES / "batches").resolve()) or not p.is_file():
        raise GateError("BATCH_PATH: must be a file under evals/harness/strategies-v2/batches/")
    req = json.loads(p.read_text())
    limits = cfg["holdout"]["slices"]
    items = []
    for slc in SLICES:
        lst = req.get(slc) or []
        if len(lst) > int(limits[slc]["max_candidates"]):
            raise GateError(f"BATCH_SIZE: at most {limits[slc]['max_candidates']} candidates for {slc}")
        items += [dict(it, slice=slc) for it in lst]
    if not items:
        raise GateError("BATCH_EMPTY")
    if len({it.get("trial_id") for it in items}) != len(items):
        raise GateError("BATCH_DUPLICATE: a trial appears twice")
    _, _, fp = dev_inputs(cfg)
    impl_now = impl_sha()
    gv = cfg["gate_version"]
    reg = registry_for()
    with reg.locked():
        entries = reg.entries()
        if any(e["kind"] == "batch_seal" and e["gate_version"] == gv for e in entries):
            raise GateError("SEALED: gate v2 seals once (A2 and B2 together)")
        cands = []
        for it in items:
            tid = it.get("trial_id", "")
            d = strategy_dir(it.get("strategy_dir", ""))
            rel = d.relative_to(REPO)
            _, _, ssha, psha = read_strategy(d)
            hyp = [e for e in entries if e["kind"] == "hypothesis" and e["trial_id"] == tid and e["gate_version"] == gv]
            if not hyp or (hyp[-1]["spec_sha256"], hyp[-1]["plugin_sha256"]) != (ssha, psha):
                raise GateError(f"CANDIDATE_HASH: {tid}")
            for key, have in (("spec_sha256", ssha), ("plugin_sha256", psha)):
                if it.get(key) != have:
                    raise GateError(f"CANDIDATE_EXPECTED_HASH: {tid} {key}")
            ev = _latest_dev_eval(entries, tid, gv)
            if ev is None or ev.get("tier") != "dev_qualified" or not ev["gate"].get("passed"):
                raise GateError(f"CANDIDATE_DEV_GATE: {tid} is not dev_qualified")
            if it.get("params_table_sha256") != ev["params_table_sha256"]:
                raise GateError(f"CANDIDATE_EXPECTED_HASH: {tid} params_table_sha256")
            if ev.get("impl_sha256") != impl_now or ev.get("panel_fingerprint") != fp:
                raise GateError(f"CANDIDATE_STALE: {tid} was evaluated on another implementation or dev panel")
            if not _review_ok(entries, tid, gv):
                raise GateError(f"CANDIDATE_REVIEW: {tid} has no verified astra APPROVE")
            cands.append({"trial_id": tid, "slice": it["slice"], "strategy_dir": str(rel), "spec_sha256": ssha,
                          "plugin_sha256": psha, "params_table": ev["params_table"],
                          "params_table_sha256": ev["params_table_sha256"],
                          "dev_mean_R": ev["metrics"]["r_stock"].get("mean_R"), "dev_eval_seq": ev["seq"]})
        batch_no = 1
        reg._append_unlocked("batch_seal", gv, {"batch_no": batch_no, "slice": "A2+B2", "candidates": cands,
                                                "inputs_sha256": _inputs_sha(cands, fp)})
    return {"batch_no": batch_no, "A2": sum(c["slice"] == "A2" for c in cands),
            "B2": sum(c["slice"] == "B2" for c in cands)}


def _v1_lock():
    return Registry(V1_REGISTRY).locked()


def _complete_promotions(reg: Registry, result: Mapping[str, Any], sealed: Mapping[str, Any], gv: str) -> int:
    """Call with the lock held. Writes the promotion of every passed candidate of a valid, persisted result that has
    no promotion or demotion after the result (an interruption between the writes); never re-evaluates."""
    if result.get("invalidated"):
        return 0
    after = [e for e in reg.entries() if e["seq"] > result["seq"] and e["kind"] in ("promotion", "demotion")]
    done = {e["trial_id"] for e in after}
    n = 0
    for r, c in zip(result["results"], sealed["candidates"]):
        if r["passed"] and c["trial_id"] not in done:
            reg._append_unlocked("promotion", gv, {
                "trial_id": c["trial_id"], "batch_no": sealed["batch_no"], "spec_sha256": c["spec_sha256"],
                "plugin_sha256": c["plugin_sha256"], "params_table_sha256": c["params_table_sha256"]})
            n += 1
    return n


def gate(batch_no: int, cfg: Mapping[str, Any], *, out: Callable[[str], None] = print, sandbox: bool = True) -> dict:
    require_frozen_for_gatekeeping()
    require_frozen_inputs(cfg)
    secret = ho.Secret.load()
    gv = cfg["gate_version"]
    _, snap, fp = dev_inputs(cfg)
    reg = registry_for()
    with _v1_lock(), reg.locked():
        require_transfer()
        if reg.anchor is None:
            raise GateError("ANCHOR_MISSING")
        reg.anchor.check(reg.lines())                 # a truncated v2 tail is caught before any holdout read
        entries = reg.entries()
        seals = [e for e in entries if e["kind"] == "batch_seal" and e["batch_no"] == batch_no and e["gate_version"] == gv]
        if not seals:
            raise GateError("BATCH_NOT_SEALED")
        sealed = seals[-1]
        done = [e for e in entries if e["kind"] == "holdout_result" and e["batch_no"] == batch_no]
        if done:
            if done[-1]["inputs_sha256"] != sealed["inputs_sha256"]:
                raise GateError("BATCH_REVEALED: the stored result has other inputs")
            n = _complete_promotions(reg, done[-1], sealed, gv)
            for r in done[-1]["results"]:
                out(json.dumps(r, ensure_ascii=False))
            return {"batch_no": batch_no, "results": done[-1]["results"], "invalidated": done[-1].get("invalidated"),
                    "completed_promotions": n, "resumed": True}
        programs = []
        for c in sealed["candidates"]:
            d = REPO / c["strategy_dir"]
            spec, source, ssha, psha = read_strategy(d)
            if (ssha, psha) != (c["spec_sha256"], c["plugin_sha256"]):
                raise GateError("RESERVATION_MISMATCH: a candidate changed after sealing")
            programs.append((spec, source))
        inputs = _inputs_sha(sealed["candidates"], fp)
        if inputs != sealed["inputs_sha256"]:
            raise GateError("RESERVATION_MISMATCH: inputs differ from the sealed batch")
        rows = [e for e in entries if e["kind"] == "holdout_reservation" and e["gate_version"] == gv]
        if rows and (rows[-1]["batch_no"] != batch_no or rows[-1]["inputs_sha256"] != inputs):
            raise GateError("RESERVATION_MISMATCH: reserved with other inputs")
        if not rows:
            reg._append_unlocked("holdout_reservation", gv, {"batch_no": batch_no, "slice": "A2+B2",
                                                             "inputs_sha256": inputs})
        blob = panel_blob_sha()
        h_rows, _, panel = g1.load_holdout(secret)
        if blob != json.loads(TRANSFER.read_text())["v1_panel_blob_sha256"]:
            raise GateError("HOLDOUT_PANEL: the encrypted panel differs from the transferred one")
    slices = v2_slices(h_rows, secret)
    c2 = json.loads(COMMIT2.read_text())
    if any(ho.list_sha(slices[k]) != c2["list_sha256"][k] for k in SLICES):
        raise GateError("HOLDOUT_COMMIT: the v2 slices differ from the commitment")
    results = []
    for c, (spec, source) in zip(sealed["candidates"], programs):
        members = {r["ticker"]: r["alias"] for r in slices[c["slice"]]}
        keep = {t: a for t, a in members.items() if t in panel.data}
        sub = Panel(panel.calendar, {t: v for t, v in panel.data.items() if t in keep or t in panel.etfs},
                    {t: s for t, s in panel.sector.items() if t in keep or t in panel.etfs}, set(panel.etfs),
                    {t: v for t, v in panel.filings.items() if t in keep}, set(panel.early_closes), "holdout",
                    {"corporate_action_unparsed": [t for t in panel.unparsed if t in keep or t in panel.etfs]})
        alias_panel = sub.renamed(keep, "holdout")
        stock_set = set(keep.values())
        h = ev2.evaluate(spec, source, alias_panel, cfg, decider_factory=decider_factory(sandbox), snap=snap,
                         report=False, table=c["params_table"], stock_only=stock_set, mode="holdout")
        h["stock_only"] = stock_set
        g = gate2.holdout_gate(h, c["dev_mean_R"], cfg)
        pub = isolation.public_aggregate(h, g, min_trades=int(cfg["holdout"]["public_cell_min_trades"]),
                                         min_issuers=int(cfg["holdout"]["public_cell_min_issuers"]))
        results.append({"trial_id": c["trial_id"], "slice": c["slice"], "public": pub, "passed": bool(g["passed"])})
    with _v1_lock(), reg.locked():
        if any(e["kind"] == "holdout_result" and e["batch_no"] == batch_no for e in reg.entries()):
            raise GateError("BATCH_REVEALED")
        st = transfer_ok()
        row = reg._append_unlocked("holdout_result", gv, {"batch_no": batch_no, "slice": "A2+B2",
                                                          "inputs_sha256": inputs, "results": results,
                                                          "invalidated": not st["ok"],
                                                          "invalid_reason": st.get("problems")})
        _complete_promotions(reg, row, sealed, gv)
    for r in results:
        out(json.dumps(r, ensure_ascii=False))
    return {"batch_no": batch_no, "results": results, "invalidated": not st["ok"]}


def demote(tid: str, reason: str, cfg: Mapping[str, Any]) -> dict:
    require_frozen_for_gatekeeping()
    if not re.fullmatch(r"T\d{4}", tid) or len(reason.strip()) < 10:
        raise GateError("DEMOTE_ARGS: trial id and a reason of >= 10 characters")
    reg = registry_for()
    with reg.locked():
        cur = gate2.current_status(reg.entries(), tid, cfg["gate_version"])
        if cur is None or cur["kind"] != "promotion":
            raise GateError("NOT_PROMOTED: only a currently promoted trial can be demoted")
        row = reg._append_unlocked("demotion", cfg["gate_version"], {"trial_id": tid, "reason": reason.strip()[:600],
                                                                     "promotion_seq": cur["seq"]})
    return {"seq": row["seq"], "trial_id": tid}


def verify(cfg: Mapping[str, Any]) -> dict:
    rep: dict[str, Any] = {}
    for kind in ("rules", "impl"):
        st = manifest_status(kind)
        rep[kind] = {"frozen": st["frozen"], "ok": st["ok"], "problems": st["problems"]}
    try:
        reg = registry_for()
        lines = reg.lines()
        reg.entries()
        if reg.anchor is not None:
            reg.anchor.check(lines)
        rep["registry"] = {"ok": True, "lines": len(lines), "anchored": reg.anchor is not None}
    except (RegistryError, ho.HoldoutError) as exc:
        rep["registry"] = {"ok": False, "error": str(exc)}
    rep["transfer"] = transfer_ok()
    rep["frozen_inputs"] = frozen_inputs_ok(cfg)
    if ho.secret_present() and COMMIT2.exists():
        secret = ho.Secret.load()
        h_rows, _, _ = g1.load_holdout(secret)
        slices = v2_slices(h_rows, secret)
        c2 = json.loads(COMMIT2.read_text())
        same = all(ho.list_sha(slices[k]) == c2["list_sha256"][k]
                   and sorted(member_mac(secret, r["cik"]) for r in slices[k]) == c2[f"member_hmacs_{k}"]
                   for k in SLICES)
        members = set(c2["member_hmacs_A2"]) | set(c2["member_hmacs_B2"])
        overlap = sorted(m for m in (member_mac(secret, c) for c in g1.dev_ciks()) if m in members)
        rep["holdout"] = {"commit_matches": same, "zero_overlap_violations": len(overlap)}
    else:
        rep["holdout"] = {"skipped": "no secret or no v2 commitment on this machine"}
    from product.harness.harness_eval import load_config as load_v1
    rep["v1_verify_ok"] = bool(g1.verify(load_v1())["ok"])
    rep["ok"] = bool(rep["rules"]["ok"] and rep["impl"]["ok"] and rep["registry"].get("ok") and rep["transfer"]["ok"]
                     and rep["frozen_inputs"]["ok"]
                     and rep["holdout"].get("commit_matches", False) and rep["holdout"].get("zero_overlap_violations") == 0
                     and rep["v1_verify_ok"])
    return rep


def _write_freeze(kind: str, files: dict[str, str], extra: dict, report: str, ruling: str | None = None) -> dict:
    audit = g1._audit_from_report(report)
    approval = g1._user_ruling(ruling)
    if audit["verdict"] != "APPROVE" and approval is None:
        raise GateError(f"NOT_APPROVED: {audit['verdict']}")
    audit = {**audit, "approved_by": "auditor" if audit["verdict"] == "APPROVE" else "user_ruling", **(approval or {})}
    man, aud = MANIFESTS / f"{kind}-v2.json", AUDITS / f"{kind}-v2.json"
    if man.exists() or aud.exists():
        raise GateError(f"ALREADY_FROZEN: {kind}-v2 (a change needs a new gate version)")
    man.write_text(json.dumps({"version": f"{kind}-v2", "gate_version": "harness-gate-v2", "files": files, **extra},
                              indent=1, sort_keys=True) + "\n")
    rec = {"manifest": str(man.relative_to(REPO)), "manifest_sha256": hashlib.sha256(man.read_bytes()).hexdigest(),
           **audit, "frozen_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    aud.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return rec


def freeze_rules(report: str, ruling: str | None = None) -> dict:
    snap = REPO / RULES_SNAPSHOT
    design = (REPO / DESIGN).read_bytes()
    if not snap.exists():
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_bytes(design)
    elif snap.read_bytes() != design:
        raise GateError("RULES_SNAPSHOT: the existing snapshot differs from the approved design")
    return _write_freeze("rules", digest_files(RULE_FILES), {}, report, ruling)


def freeze_impl(report: str, cfg: Mapping[str, Any]) -> dict:
    require_rules_frozen()
    require_transfer()
    panel, snap, fp = dev_inputs(cfg)
    extra = {"dev_panel_fingerprint": panel.fingerprint(), "regime_snapshot_sha256": snap["sha256"],
             "combined_fingerprint": fp}
    files = digest_files(IMPL_FILES + ["evals/harness/universes/dev-v1.txt", "evals/harness/universes/dev-v1-expansions.txt",
                                       "evals/harness/universes/holdout-v2.commit.json",
                                       "evals/harness/universes/holdout-v2.transfer.json"])
    return _write_freeze("impl", files, extra, report)


# ---------------------------------------------------------------- read-only baselines (fixed v1 trials)

BASELINE_SLOTS = {"T0013": (8, 0, 3, 1), "T0020": (9, 3, 3, 3)}


def baseline(tid: str, cfg: Mapping[str, Any], *, sandbox: bool = True) -> dict:
    """v1 trial T0013 or T0020 (files must match the v1 registry) on the v2 engine; writes no registry."""
    import copy
    if tid not in FIXED_BASELINES:
        raise GateError("BASELINE_FIXED: only T0013 and T0020")
    rows = Registry(V1_REGISTRY).entries()
    hyp = [e for e in rows if e["kind"] == "hypothesis" and e["trial_id"] == tid][-1]
    ev = [e for e in rows if e["kind"] == "dev_eval" and e["trial_id"] == tid][-1]
    d = REPO / hyp["strategy_dir"]
    sb, pb = (d / "spec.json").read_bytes(), (d / "plugin.py").read_bytes()
    if (hashlib.sha256(sb).hexdigest(), hashlib.sha256(pb).hexdigest()) != (hyp["spec_sha256"], hyp["plugin_sha256"]):
        raise GateError("BASELINE_HASH: the v1 files differ from their registration")
    from product.harness import spec as v1spec
    spec, source = json.loads(sb.decode()), pb.decode()
    v1spec.validate_spec(spec)
    v1spec.scan_plugin(source)
    s2 = copy.deepcopy(spec)
    pp = s2["position_and_hedge_policy"]
    pp.pop("max_positions")
    pp.pop("max_per_sector")
    ls, ss, msl, mss = BASELINE_SLOTS[tid]
    pp.update({"long_slots": ls, "short_slots": ss, "max_per_sector_long": msl, "max_per_sector_short": mss})
    s2.update({"spec_version": "strategy_spec/v2", "sleeve": "A"})
    panel, snap, _ = dev_inputs(cfg)
    res = ev2.evaluate(s2, source, panel, cfg, decider_factory=decider_factory(sandbox), snap=snap,
                       table=ev["metrics"]["report"]["params_table"])
    return {"trial": tid, "v1_per_year": {y: ev["metrics"]["per_year"][y]["return"] for y in ev["metrics"]["per_year"]}
            | {"2026": ev["metrics"]["report"]["per_year"]["2026"]["return"]},
            "v2_per_year": {y: res["metrics"]["per_year"][y]["return"] for y in res["metrics"]["per_year"]}
            | {"2026": res["report"]["per_year"]["2026"]["return"]}, "result": res}

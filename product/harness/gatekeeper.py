"""Trusted operations of the Harness (frozen): dev panel, registration, dev evaluation, holdout build, sealing,
holdout gate, reservoir allocation, verification. Design: harness-core.md sections 3.1, 3.9-3.11, 4.

Researcher-callable: register, dev_eval, trials, show. Gatekeeper-only: build_holdout, record_review, seal, gate,
allocate_dev, verify. Every registry append goes through registry_for() so the trusted anchor moves with it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from product.harness import harness_eval as he
from product.harness import holdout as ho
from product.harness import isolation, promotion_gate, stats
from product.harness.data import Panel, build_panel
from product.harness.registry import Registry, RegistryError, trial_digest
from product.harness.spec import SpecError, grid_combos, validate_strategy

REPO = Path(__file__).resolve().parents[2]
STRATEGIES = REPO / "evals" / "harness" / "strategies"
UNIVERSES = REPO / "evals" / "harness" / "universes"
MANIFESTS = REPO / "evals" / "harness" / "manifests"
AUDITS = REPO / "evals" / "harness" / "audits"
PANELS = REPO / ".local" / "harness" / "panels"
RUNS = REPO / ".local" / "runs"
IMPL_FILES = sorted([*(p.relative_to(REPO).as_posix() for p in (REPO / "product" / "harness").glob("*.py")),
                     "product/deterministic/plan_math.py", "product/deterministic/decision_scoring.py",
                     "product/mcp/live/market.py", "scripts/harness.py", "scripts/harness-researcher.sh",
                     "evals/harness/researcher-permissions.json", ".claude/hooks/holdout_guard.py",
                     ".claude/settings.json"])
RULES_SNAPSHOT = "evals/harness/rules/harness-core-rules-v1.md"
RULE_FILES = [RULES_SNAPSHOT, "evals/harness/gate-v1.json"]
DESIGN = "fucxxx-codex-spec/designs/harness-core.md"


class GateError(RuntimeError):
    pass


def sha_file(rel: str) -> str:
    return hashlib.sha256((REPO / rel).read_bytes()).hexdigest()


def digest_files(files: list[str]) -> dict[str, str]:
    missing = [f for f in files if not (REPO / f).exists()]
    if missing:
        raise GateError(f"FREEZE_FILE_MISSING: {missing}")
    return {f: sha_file(f) for f in files}


def impl_sha() -> str:
    return hashlib.sha256(json.dumps(digest_files(IMPL_FILES), sort_keys=True).encode()).hexdigest()


def registry_for() -> Registry:
    return Registry(anchor=ho.registry_anchor())


# ---------------------------------------------------------------- freeze status

def manifest_status(kind: str) -> dict[str, Any]:
    """{frozen, ok, problems} for kind in ("rules", "impl")."""
    man = MANIFESTS / f"{kind}-v1.json"
    aud = AUDITS / f"{kind}-v1.json"
    if not man.exists() or not aud.exists():
        return {"frozen": False, "ok": False, "problems": [f"{kind} manifest or audit record missing"]}
    problems = []
    manifest = json.loads(man.read_text())
    audit = json.loads(aud.read_text())
    msha = hashlib.sha256(man.read_bytes()).hexdigest()
    if audit.get("manifest_sha256") != msha:
        problems.append("manifest hash differs from the audited one")
    if audit.get("verdict") != "APPROVE":
        ruling = REPO / audit.get("user_ruling", "") if audit.get("user_ruling") else None
        if audit.get("approved_by") != "user_ruling" or ruling is None:
            problems.append("audit verdict is not APPROVE and no user ruling approves the freeze")
        elif ruling.exists() and hashlib.sha256(ruling.read_bytes()).hexdigest() != audit.get("user_ruling_sha256"):
            problems.append("user ruling hash differs")
    report = REPO / audit.get("report", "")
    if audit.get("report") and report.exists() and hashlib.sha256(report.read_bytes()).hexdigest() != audit.get("report_sha256"):
        problems.append("audit report hash differs")
    for o in audit.get("also_reports", []):
        op = REPO / o["report"]
        if o.get("verdict") != "APPROVE":
            problems.append(f"{o['report']} verdict is not APPROVE")
        elif op.exists() and hashlib.sha256(op.read_bytes()).hexdigest() != o.get("report_sha256"):
            problems.append(f"{o['report']} hash differs")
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


# ---------------------------------------------------------------- pools and panels

def read_universe(path: Path) -> dict[str, str]:
    out = {}
    if path.exists():
        for line in path.read_text().splitlines():
            parts = line.split()
            if parts and not line.startswith("#"):
                out[parts[0]] = parts[1] if len(parts) > 1 else "SPY"
    return out


def dev_pool() -> dict[str, str]:
    return {**read_universe(UNIVERSES / "dev-v1.txt"), **read_universe(UNIVERSES / "dev-v1-expansions.txt")}


def bench_etfs(cfg: Mapping[str, Any]) -> list[str]:
    b = cfg["benchmarks"]
    return sorted(set(b["broad"]) | set(b["sector_theme"]) | {b["spy"], b["qqq"], b["cash"]})


def dev_panel(cfg: Mapping[str, Any], progress: Callable | None = None) -> Panel:
    pool = dev_pool()
    key = hashlib.sha256(json.dumps([sorted(pool.items()), cfg["data_start"], cfg["history_end"],
                                     cfg["sec_start"]], sort_keys=True).encode()).hexdigest()[:16]
    path = PANELS / f"dev-v1-{key}.npz"
    if path.exists():
        return Panel.from_bytes(path.read_bytes())
    _sec_env()
    panel = build_panel(pool, bench_etfs(cfg), start=cfg["data_start"], end=cfg["history_end"],
                        sec_start=cfg["sec_start"], role="dev", progress=progress)
    PANELS.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_bytes(panel.to_bytes())
    tmp.replace(path)
    return panel


def _sec_env() -> None:
    if not os.environ.get("SEC_USER_AGENT"):
        os.environ["SEC_USER_AGENT"] = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"]


def strategy_dir(arg: str) -> Path:
    """Only real directories under evals/harness/strategies/ (no symlinks, no '..')."""
    if ".." in Path(arg).parts:
        raise GateError("STRATEGY_PATH: '..' not allowed")
    p = (REPO / arg) if not Path(arg).is_absolute() else Path(arg)
    if p.is_symlink() or any(q.is_symlink() for q in p.parents if q.is_relative_to(REPO)):
        raise GateError("STRATEGY_PATH: symlink not allowed")
    p = p.resolve()
    if not p.is_relative_to(STRATEGIES.resolve()) or p == STRATEGIES.resolve() or not p.is_dir():
        raise GateError("STRATEGY_PATH: must be a directory under evals/harness/strategies/")
    if any((p / f).is_symlink() for f in ("spec.json", "plugin.py")):
        raise GateError("STRATEGY_PATH: symlink not allowed")
    return p


# ---------------------------------------------------------------- researcher-callable

def register(arg: str, reason: str, parent: str | None, attribution: str | None, cfg: Mapping[str, Any]) -> dict:
    require_rules_frozen()
    require_impl_consistent()
    d = strategy_dir(arg)
    spec, source = validate_strategy(d)
    for ref, name in ((attribution, "ATTRIBUTION_REF"), (parent, "PARENT_REF")):
        if ref is not None and not re.fullmatch(r"T\d{4}", ref):
            raise GateError(f"{name}: must be a trial id like T0001")
    if len(reason.strip()) < 10:
        raise GateError("REASON: at least 10 characters")
    panel = dev_panel(cfg)
    fp = panel.fingerprint()
    ssha, psha = sha_file(f"{d.relative_to(REPO)}/spec.json"), sha_file(f"{d.relative_to(REPO)}/plugin.py")
    digests = [trial_digest(ssha, psha, c, fp, cfg["gate_version"]) for c in grid_combos(spec)]
    reg = registry_for()
    with reg.locked():
        for e in reg.entries():
            if (e["kind"] == "hypothesis" and e.get("strategy_id") == spec["strategy_id"]
                    and e.get("version") == spec["version"]
                    and (e.get("spec_sha256"), e.get("plugin_sha256")) != (ssha, psha)):
                raise GateError("VERSION_IMMUTABLE: this (strategy_id, version) was registered with other files; "
                                "bump version in a new directory")
        tid = reg.next_trial_id()
        row = reg._append_unlocked("hypothesis", cfg["gate_version"], {
            "trial_id": tid, "strategy_id": spec["strategy_id"], "version": spec["version"], "family": spec["family"],
            "strategy_dir": str(d.relative_to(REPO)), "spec_sha256": ssha, "plugin_sha256": psha,
            "mechanism_class": spec["mechanism_hypothesis"]["mechanism_class"], "parent_trial": parent,
            "change_reason": reason.strip()[:600], "attribution_ref": attribution, "trial_digests": digests,
            "panel_fingerprint": fp})
    return {"trial_id": tid, "trials_registered_now": len(digests), "seq": row["seq"]}


def _decider(sandbox: bool = True):
    from product.harness.runner import HostDecider, InProcessDecider
    if sandbox:
        return lambda src, sector, etfs, cap: HostDecider(src, sector, etfs, cap)
    return lambda src, sector, etfs, cap: InProcessDecider(src, sector, etfs, cap)


def _hypothesis_for(reg: Registry, ssha: str, psha: str, gate_version: str) -> dict:
    hits = [e for e in reg.entries() if e["kind"] == "hypothesis" and e["spec_sha256"] == ssha
            and e["plugin_sha256"] == psha and e["gate_version"] == gate_version]
    if not hits:
        raise GateError("NOT_REGISTERED: register this exact spec and plugin first")
    return hits[-1]


def dev_eval(arg: str, cfg: Mapping[str, Any], *, sandbox: bool = True, out: Callable[[str], None] = print) -> dict:
    require_rules_frozen()
    require_impl_consistent()
    d = strategy_dir(arg)
    spec, source = validate_strategy(d)
    rel = d.relative_to(REPO)
    ssha, psha = sha_file(f"{rel}/spec.json"), sha_file(f"{rel}/plugin.py")
    reg = registry_for()
    hyp = _hypothesis_for(reg, ssha, psha, cfg["gate_version"])
    panel = dev_panel(cfg)
    if panel.fingerprint() != hyp["panel_fingerprint"]:
        raise GateError("PANEL_CHANGED: register again against the current dev panel")
    t0 = time.time()
    res = he.evaluate(spec, source, panel, cfg, decider_factory=_decider(sandbox))
    probe = run_leak_probe(spec, source, panel, cfg, res, sandbox=sandbox)
    combos = grid_combos(spec)
    digests = hyp["trial_digests"]
    by_digest = {digests[int(k)]: v for k, v in enumerate(res["combo_monthly_sr"])} if len(digests) == len(res["combo_monthly_sr"]) else {}
    with reg.locked():
        n = reg.trials(cfg["gate_version"])
        combined = {**reg.sr_by_digest(cfg["gate_version"]), **{k: v for k, v in by_digest.items() if v is not None}}
        gate = promotion_gate.dev_gate(res, cfg, n_trials=n, trial_srs=list(combined.values()), probe=probe)
        run_id = f"harness-dev-{hyp['trial_id']}-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}"
        table_sha = hashlib.sha256(json.dumps(res["params_table"], sort_keys=True).encode()).hexdigest()
        summary = summarize(res, gate, probe)
        reg._append_unlocked("dev_eval", cfg["gate_version"], {
            "trial_id": hyp["trial_id"], "impl_sha256": impl_sha(), "panel_fingerprint": res["panel_fingerprint"],
            "params_table": res["params_table"], "params_table_sha256": table_sha, "run_id": run_id,
            "registry_seq_at_decision": len(reg.lines()), "n_trials": n,
            "metrics": {**summary, "combo_monthly_sr_by_digest": by_digest,
                        "combo_active_monthly": res["combo_active_monthly"]},
            "gate": {k: (v if k == "passed" else {"pass": v["pass"], "undecidable": v["undecidable"],
                                                    "value": _jsonable(v["value"])}) for k, v in gate.items()}})
    write_run(run_id, res, gate, probe, summary)
    out(render_report(hyp["trial_id"], spec, res, gate, probe, summary, run_id, time.time() - t0))
    return {"trial_id": hyp["trial_id"], "passed": gate["passed"], "run_id": run_id}


def _jsonable(x: Any) -> Any:
    return json.loads(json.dumps(x, default=lambda o: float(o) if hasattr(o, "__float__") else str(o), allow_nan=True)
                      .replace("NaN", "null").replace("Infinity", "null"))


def summarize(res: Mapping[str, Any], gate: Mapping[str, Any], probe: Mapping[str, Any] | None) -> dict:
    m = res["metrics"]
    return _jsonable({
        "per_year": {y: {k: v for k, v in row.items() if k != "r"} | {"trades": row["trades"]}
                     for y, row in m["per_year"].items()},
        "mean_excess_spy": m["mean_excess_spy"], "years_beating_spy": m["years_beating_spy"],
        "relative_wealth_vs_spy": m["relative_wealth_vs_spy"], "cagr": m["cagr"], "max_drawdown": m["max_drawdown"],
        "monthly_sr": m["monthly_sr"], "info_ratio_annual": m["info_ratio_annual"], "active_monthly": m["active_monthly"],
        "r": res["r"], "r_stock": res["r_stock"], "control": res["control"], "hold": res["hold"], "stress": res["stress"],
        "attribution": res["attribution"], "trades_per_year": res["trades_per_year"],
        "report": res.get("report"), "engine_notes": res["engine_notes"], "probe": probe,
        "unsettled": res["unsettled"], "corporate_action_unparsed": res["corporate_action_unparsed"]})


def write_run(run_id: str, res: Mapping[str, Any], gate: Mapping[str, Any], probe: Any, summary: Mapping) -> Path:
    d = RUNS / run_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "metrics.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    (d / "gate.json").write_text(json.dumps(_jsonable(gate), indent=1))
    (d / "attribution.json").write_text(json.dumps(_jsonable(res["attribution"]), indent=1))
    (d / "control.json").write_text(json.dumps(_jsonable({"summary": res["control"], "pairs": res["control_pairs"]})))
    (d / "params-table.json").write_text(json.dumps(res["params_table"], indent=1))
    cols = ["pid", "ticker", "side", "sector", "entry", "exit", "status", "reason", "shares", "open_px", "exit_px",
            "initial_stop", "rps", "R0", "entry_cost", "exit_cost", "borrow", "dividends", "net", "R", "held",
            "equity_at_entry", "params_version", "signal_id"]
    lines = [",".join(cols)] + [",".join(str(t.get(c, "")) for c in cols) for t in res["trades"]]
    (d / "trades.csv").write_text("\n".join(lines) + "\n")
    return d


def fmt(x: Any, pct: bool = False, nd: int = 2) -> str:
    if x is None:
        return "—"
    try:
        v = float(x)
    except (TypeError, ValueError):
        return str(x)
    return f"{v * 100:+.{nd}f}%" if pct else f"{v:.{nd}f}"


def render_report(tid: str, spec: Mapping[str, Any], res: Mapping[str, Any], gate: Mapping[str, Any],
                  probe: Any, summary: Mapping, run_id: str, seconds: float) -> str:
    m, r = res["metrics"], res["r"]
    lines = [f"# 开发池评估 {tid} {spec['strategy_id']} v{spec['version']}（{run_id}，{seconds:.0f} 秒）", "",
             "| 年 | 净收益 | SPY | 超额 | QQQ 超额 | 领先板块/主题 | 捕捉率 | 年内回撤 | 平均总敞口 | 换手 | 交易 |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    for y, row in m["per_year"].items():
        lines.append(f"| {y} | {fmt(row['return'], True)} | {fmt(row['spy'], True)} | {fmt(row['excess_spy'], True)} | "
                     f"{fmt(row['excess_qqq'], True)} | {row['leader_theme']} {fmt(row['leader_theme_return'], True)} | "
                     f"{fmt(row['capture_theme'])} | {fmt(row['max_drawdown'], True)} | {fmt(row['avg_gross'], True)} | "
                     f"{fmt(row['turnover'])} | {row['trades']} |")
    rep = res.get("report") or {}
    for y, row in (rep.get("per_year") or {}).items():
        if row:
            lines.append(f"| {y}（只报告，截至 {rep.get('end')}） | {fmt(row['return'], True)} | {fmt(row['spy'], True)} | "
                         f"{fmt(row['excess_spy'], True)} | {fmt(row['excess_qqq'], True)} | {row['leader_theme']} | "
                         f"{fmt(row['capture_theme'])} | {fmt(row['max_drawdown'], True)} | {fmt(row['avg_gross'], True)} | "
                         f"{fmt(row['turnover'])} | {row['trades']} |")
    lines += ["", f"- 门槛期：年均超额 SPY {fmt(m['mean_excess_spy'], True)}，跑赢 {m['years_beating_spy']}/{m['n_years']} 年；"
              f"相对 SPY 复合财富 {fmt(m['relative_wealth_vs_spy'])}；全期回撤 {fmt(m['max_drawdown'], True)}；月度 IR（年化）{fmt(m['info_ratio_annual'])}",
              f"- 交易：{r.get('n', 0)} 笔，平均 R {fmt(r.get('mean_R'))}，中位 {fmt(r.get('median_R'))}，胜率 {fmt(r.get('win_rate'), True, 0)}，"
              f"盈亏比 {fmt(r.get('payoff'))}，R<-2 {fmt(r.get('beyond_minus2R'), True, 1)}，最差 {fmt(r.get('worst_R'))}，期末估值 {r.get('marked', 0)} 笔",
              f"- 同日选股增益：配对 {res['control']['paired']}/{res['control']['orders']}，均差 {fmt(res['control']['mean_diff'])}R，"
              f"t {fmt(res['control']['t'])}，p {fmt(res['control']['p'], nd=3)}；持有对照年均 {fmt(res['hold']['mean_return'], True)}；"
              f"压力成本年均超额 {fmt(res['stress']['mean_excess_spy'], True)}",
              f"- 泄漏探针：{(probe or {}).get('checked')} 日，不一致 {(probe or {}).get('mismatches')}",
              "", "门槛：" + "，".join(f"{k} {'过' if v['pass'] else ('不可判' if v['undecidable'] else '不过')}"
                                        for k, v in gate.items() if k != "passed") + f"；晋级开发门槛：{'是' if gate['passed'] else '否'}",
              "", "归因：" + ("；".join(f"{f['code']}" + (f"({f['year']})" if 'year' in f else "") for f in res["attribution"]["flags"]) or "无")]
    return "\n".join(lines)


def run_leak_probe(spec: Mapping[str, Any], source: str, panel: Panel, cfg: Mapping[str, Any],
                   res: Mapping[str, Any], *, sandbox: bool = True) -> dict[str, Any]:
    from product.harness import probe as pr
    from product.harness.data import xnys_calendar
    from product.mcp import data_tools
    cut = he.last_index_on_or_before(panel, cfg["gate_cut"])
    pcut = panel.truncated(cut)
    first = he.first_index_of_year(pcut, int(cfg["account_start_year"]))
    days = pr.probe_days(list(res["decisions"].keys()), first, cut, cfg)
    cal, early = xnys_calendar(cfg["data_start"], cfg["history_end"])
    cal = cal[: cut + 1]
    closes = {d: ("13:00" if d in early else "16:00") for d in cal}
    raw = {}
    for tk in sorted(pcut.data):
        resp = data_tools.get_price_history(tk, start=cfg["data_start"], end=cfg["history_end"], max_rows=6000)
        raw[tk] = pr.raw_series(resp, cal)
    us = spec["universe_scope"]
    stream = pr.IndependentStream(cal, closes, raw, pcut.filings, set(pcut.etfs), min_price=us["min_price"],
                                  min_adv=us["min_adv_usd"], min_history=us["min_history"],
                                  etf_trades=us.get("etf_trades") or ())
    return pr.run_probe(stream, res["requests"], res["decisions"], days, _decider(sandbox), source, pcut.sector,
                        sorted(pcut.etfs))


def trials(cfg: Mapping[str, Any]) -> dict:
    reg = Registry()
    return {"gate_version": cfg["gate_version"], "trials": reg.trials(cfg["gate_version"]),
            "hypotheses": sum(1 for e in reg.entries() if e["kind"] == "hypothesis")}


def show(tid: str) -> str:
    if not re.fullmatch(r"T\d{4}", tid):
        raise GateError("TRIAL_ID")
    reg = Registry()
    evs = [e for e in reg.entries() if e.get("trial_id") == tid and e["kind"] in ("hypothesis", "dev_eval",
                                                                                   "mechanism_review", "promotion",
                                                                                   "demotion")]
    out = []
    for e in evs:
        if e["kind"] == "dev_eval":
            run = RUNS / e["run_id"] / "metrics.json"
            out.append(json.dumps({"kind": "dev_eval", "gate": e["gate"], "run_id": e["run_id"],
                                   "metrics": json.loads(run.read_text()) if run.exists() else None},
                                  ensure_ascii=False, indent=1)[:60000])
        else:
            out.append(json.dumps({k: v for k, v in e.items() if k != "trial_digests"}, ensure_ascii=False))
    return "\n".join(out) or "no entries"


# ---------------------------------------------------------------- Gatekeeper-only

FRAME_CSV = UNIVERSES / "frame-v1.csv"
FRAME_EXCL = UNIVERSES / "frame-v1.exclusions.json"
EXPANSIONS = UNIVERSES / "dev-v1-expansions.txt"


def _say(out: Callable[[str], None], msg: str) -> None:
    out(msg)


def build_holdout(cfg: Mapping[str, Any], out: Callable[[str], None] = print) -> dict:
    """One-time build of holdout-v1. Prints totals and coverage only."""
    from product.harness import frame as fr
    require_rules_frozen()
    if ho.secret_present():
        raise GateError("HOLDOUT_EXISTS")
    if not FRAME_CSV.exists():
        rows, meta = fr.build_frame()
        fr.write_frame(rows, meta, UNIVERSES)
    frame_rows = fr.read_frame(FRAME_CSV)
    secret = ho.Secret.create()
    parts = ho.sample(frame_rows, secret, float(cfg["holdout"]["fraction"]))
    h = parts["holdout"]
    _say(out, f"frame {len(frame_rows)} issuers; holdout {len(h)} (A {sum(r['slice'] == 'A' for r in h)}, "
              f"B {sum(r['slice'] == 'B' for r in h)}); reservoir {len(parts['reservoir'])}")
    tmp = ho.HOLDOUT_DIR / "tmp-cache"
    os.environ["STOCK_AGENT_CACHE_DIR"] = str(tmp)
    from product.mcp import settings
    settings.cache.cache_clear()
    _sec_env()
    names = {r["ticker"]: r["sector_etf"] for r in h}
    done = {"n": 0}

    def progress(n: int, total: int, _tk: str) -> None:
        if n % 50 == 0:
            _say(out, f"  data {n}/{total}")
    try:
        panel = build_panel(names, bench_etfs(cfg), start=cfg["data_start"], end=cfg["history_end"],
                            sec_start=cfg["sec_start"], role="holdout-real", progress=progress)
        miss_p = len([t for t in panel.meta["missing_prices"] if t in names])
        miss_f = len([t for t in panel.meta["missing_filings"] if t in names])
        quality = {"prices": 1 - miss_p / len(names), "filings": 1 - miss_f / len(names),
                   "corporate_action_unparsed": len([t for t in panel.unparsed if t in names])}
        quality["acceptance_check"] = _check_acceptance_sample(panel, names, 30)
        ok = (quality["prices"] >= cfg["holdout"]["quality_min_prices"]
              and quality["filings"] >= cfg["holdout"]["quality_min_filings"]
              and quality["acceptance_check"]["mismatches"] == 0)
        quality["passed"] = ok
        ho.write_private(ho.HOLDOUT_DIR, "holdout-v1.bin", secret, json.dumps(parts["holdout"]).encode())
        ho.write_private(ho.HOLDOUT_DIR, "reservoir-v1.bin", secret, json.dumps(parts["reservoir"]).encode())
        ho.write_private(ho.HOLDOUT_DIR, "panel-v1.bin", secret, panel.to_bytes())
    finally:
        ho.clean_tmp_cache()
    commit = ho.commit_record(secret, parts, hashlib.sha256(FRAME_CSV.read_bytes()).hexdigest(),
                              cfg["history_end"], quality)
    ho.COMMIT_PATH.write_text(json.dumps(commit, indent=1) + "\n")
    anchor = ho.FileAnchor(secret)
    anchor.initialise(Registry().lines())
    overlap = ho.zero_overlap(dev_ciks(), commit, secret)
    _say(out, f"quality: prices {quality['prices']:.3f}, filings {quality['filings']:.3f}, "
              f"acceptance mismatches {quality['acceptance_check']['mismatches']}/{quality['acceptance_check']['checked']}; "
              f"passed {ok}; zero overlap {'OK' if not overlap else 'FAILED ' + str(len(overlap))}")
    return {"total": commit["total"], "A": commit["slice_A"], "B": commit["slice_B"], "quality": quality,
            "overlap": len(overlap)}


def _check_acceptance_sample(panel: Panel, names: Mapping[str, str], n: int) -> dict:
    """Compare SEC submissions acceptance times with the EDGAR index page for a fixed sample of filings."""
    import random
    from zoneinfo import ZoneInfo
    from product.mcp import data_tools
    from product.mcp.live.sec import parse_index_accepted
    from product.mcp.provenance import parse_timestamp
    ny = ZoneInfo("America/New_York")
    pool = []
    for tk in sorted(names):
        try:
            ident = data_tools.resolve_company(tk)
        except Exception:  # noqa: BLE001
            continue
        pool.append((tk, ident))
    rng = random.Random(20261209)
    checked = mismatches = 0
    client = data_tools._sec()
    for tk, ident in rng.sample(pool, min(len(pool), n)):
        try:
            filings, _ = data_tools._submissions(ident, client, datetime.now(UTC), history_years=1)
            cands = [f for f in filings.values() if f["form"].upper() in ("8-K", "8-K/A") and "2.02" in (f.get("items") or [])]
            if not cands:
                continue
            f = sorted(cands, key=lambda x: x["accession"])[0]
            acc = f["accession"]
            url = f"https://www.sec.gov/Archives/edgar/data/{int(ident['cik'])}/{acc.replace('-', '')}/{acc}-index.htm"
            rec = client.fetch(url, max_age_seconds=0, stable_document=True)
            idx = parse_index_accepted(client.cache.read(rec))
            checked += 1
            if abs((parse_timestamp(f["published_at"]) - idx).total_seconds()) > 1:
                mismatches += 1
        except Exception:  # noqa: BLE001 - counted, never printed with names
            continue
    return {"checked": checked, "mismatches": mismatches}


def _sec_ciks() -> dict[str, int]:
    from product.harness import frame as fr
    return {t: v[0] for t, v in fr.sec_map(fr.SOURCE_DIR).items()}


def dev_ciks() -> set[int]:
    m = _sec_ciks()
    return {m[t.replace(".", "-")] for t in dev_pool() if t.replace(".", "-") in m}


def load_holdout(secret: ho.Secret) -> tuple[list[dict], list[dict], Panel]:
    h = json.loads(ho.read_private(ho.HOLDOUT_DIR, "holdout-v1.bin", secret))
    r = json.loads(ho.read_private(ho.HOLDOUT_DIR, "reservoir-v1.bin", secret))
    panel = Panel.from_bytes(ho.read_private(ho.HOLDOUT_DIR, "panel-v1.bin", secret))
    return h, r, panel


def record_review(tid: str, report: str, cfg: Mapping[str, Any]) -> dict:
    if not re.fullmatch(r"T\d{4}", tid):
        raise GateError("TRIAL_ID")
    p = (REPO / report).resolve()
    if not p.is_relative_to((REPO / ".local" / "runs").resolve()) or not p.is_file():
        raise GateError("REPORT_PATH: must be a file under .local/runs/")
    text = p.read_text()
    m = re.search(r"^\s*\**\s*结论[:：]\s*\**\s*(APPROVE|REVISE|BLOCK)", text, re.MULTILINE)
    if not m or tid not in text:
        raise GateError("REPORT_FORMAT: needs '结论：APPROVE|REVISE|BLOCK' and the trial id")
    row = registry_for().append("mechanism_review", cfg["gate_version"], {
        "trial_id": tid, "reviewer": "gpt-6.2-astra", "verdict": m.group(1),
        "report": str(p.relative_to(REPO)), "report_sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    return {"seq": row["seq"], "verdict": m.group(1)}


def _latest_dev_eval(reg: Registry, tid: str, gate_version: str) -> dict | None:
    hits = [e for e in reg.entries() if e["kind"] == "dev_eval" and e["trial_id"] == tid
            and e["gate_version"] == gate_version]
    return hits[-1] if hits else None


def _review_ok(reg: Registry, tid: str, gate_version: str) -> bool:
    for e in reversed([e for e in reg.entries() if e["kind"] == "mechanism_review" and e["trial_id"] == tid
                       and e["gate_version"] == gate_version]):
        p = REPO / e["report"]
        return (e["verdict"] == "APPROVE" and p.exists()
                and hashlib.sha256(p.read_bytes()).hexdigest() == e["report_sha256"])
    return False


def _batch_inputs(cands: list[dict], cfg: Mapping[str, Any]) -> str:
    commit = ho.COMMIT_PATH.read_bytes() if ho.COMMIT_PATH.exists() else b""
    blob = json.dumps({"candidates": cands, "impl": impl_sha(), "dev_panel": dev_panel(cfg).fingerprint(),
                       "holdout_commit": hashlib.sha256(commit).hexdigest()}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def seal(batch_file: str, cfg: Mapping[str, Any]) -> dict:
    require_rules_frozen()
    require_impl_consistent()
    p = (REPO / batch_file).resolve()
    if not p.is_relative_to((STRATEGIES / "batches").resolve()) or not p.is_file():
        raise GateError("BATCH_PATH: must be a file under evals/harness/strategies/batches/")
    req = json.loads(p.read_text())
    slc = req.get("slice")
    limits = cfg["holdout"]["slices"]
    if slc not in limits:
        raise GateError("BATCH_SLICE")
    items = req.get("candidates") or []
    if not 1 <= len(items) <= int(limits[slc]["max_candidates"]):
        raise GateError(f"BATCH_SIZE: 1..{limits[slc]['max_candidates']} candidates for slice {slc}")
    if len({it.get("trial_id") for it in items}) != len(items):
        raise GateError("BATCH_DUPLICATE: a trial appears twice")
    impl_now, panel_now = impl_sha(), dev_panel(cfg).fingerprint()
    reg = registry_for()
    with reg.locked():
        if any(e["kind"] == "batch_seal" and e["slice"] == slc and e["gate_version"] == cfg["gate_version"]
               for e in reg.entries()):
            raise GateError(f"SLICE_USED: slice {slc} already has a sealed batch")
        cands = []
        for it in items:
            tid = it.get("trial_id", "")
            d = strategy_dir(it.get("strategy_dir", ""))
            rel = d.relative_to(REPO)
            ssha, psha = sha_file(f"{rel}/spec.json"), sha_file(f"{rel}/plugin.py")
            hyp = [e for e in reg.entries() if e["kind"] == "hypothesis" and e["trial_id"] == tid
                   and e["gate_version"] == cfg["gate_version"]]
            if not hyp or hyp[-1]["spec_sha256"] != ssha or hyp[-1]["plugin_sha256"] != psha:
                raise GateError(f"CANDIDATE_HASH: {tid}")
            # the batch file states what the Researcher expects to submit; every hash must match
            for key, have in (("spec_sha256", ssha), ("plugin_sha256", psha)):
                if it.get(key) != have:
                    raise GateError(f"CANDIDATE_EXPECTED_HASH: {tid} {key}")
            ev = _latest_dev_eval(reg, tid, cfg["gate_version"])
            if ev is None or not ev["gate"].get("passed"):
                raise GateError(f"CANDIDATE_DEV_GATE: {tid} has not passed the dev gate")
            if it.get("params_table_sha256") != ev["params_table_sha256"]:
                raise GateError(f"CANDIDATE_EXPECTED_HASH: {tid} params_table_sha256")
            if ev.get("impl_sha256") != impl_now or hyp[-1].get("panel_fingerprint") != panel_now:
                raise GateError(f"CANDIDATE_STALE: {tid} was evaluated on another implementation or dev panel; "
                                "run dev-eval again")
            if not _review_ok(reg, tid, cfg["gate_version"]):
                raise GateError(f"CANDIDATE_REVIEW: {tid} has no verified astra APPROVE")
            cands.append({"trial_id": tid, "strategy_dir": str(rel), "spec_sha256": ssha, "plugin_sha256": psha,
                          "params_table": ev["params_table"], "params_table_sha256": ev["params_table_sha256"],
                          "dev_mean_R": ev["metrics"]["r_stock"].get("mean_R"), "dev_eval_seq": ev["seq"]})
        batch_no = sum(1 for e in reg.entries() if e["kind"] == "batch_seal") + 1
        inputs = _batch_inputs(cands, cfg)
        reg._append_unlocked("batch_seal", cfg["gate_version"], {"batch_no": batch_no, "slice": slc,
                                                                 "candidates": cands, "inputs_sha256": inputs})
    return {"batch_no": batch_no, "slice": slc, "candidates": len(cands)}


def reserve_slice(reg: Registry, batch_no: int, slc: str, inputs: str, gate_version: str) -> bool:
    """Call with reg.locked() held. True when a new reservation was written, False when resuming the same one.
    A slice holds one reservation; a different batch or different inputs -> RESERVATION_MISMATCH."""
    rows = [e for e in reg.entries() if e["kind"] == "holdout_reservation" and e["slice"] == slc
            and e["gate_version"] == gate_version]
    if rows:
        if rows[-1]["batch_no"] != batch_no or rows[-1]["inputs_sha256"] != inputs:
            raise GateError("RESERVATION_MISMATCH: slice reserved with other inputs")
        return False
    reg._append_unlocked("holdout_reservation", gate_version, {"batch_no": batch_no, "slice": slc,
                                                               "inputs_sha256": inputs})
    return True


def gate(batch_no: int, cfg: Mapping[str, Any], *, out: Callable[[str], None] = print, sandbox: bool = True) -> dict:
    require_rules_frozen()
    require_impl_consistent()
    secret = ho.Secret.load()
    reg = registry_for()
    with reg.locked():
        entries = reg.entries()
        seals = [e for e in entries if e["kind"] == "batch_seal" and e["batch_no"] == batch_no]
        if not seals:
            raise GateError("BATCH_NOT_SEALED")
        sealed = seals[-1]
        if sealed["gate_version"] != cfg["gate_version"]:
            raise GateError("BATCH_GATE_VERSION")
        if any(e["kind"] == "holdout_result" and e["batch_no"] == batch_no for e in entries):
            raise GateError("BATCH_REVEALED")
        for c in sealed["candidates"]:
            if sha_file(f"{c['strategy_dir']}/spec.json") != c["spec_sha256"] or \
                    sha_file(f"{c['strategy_dir']}/plugin.py") != c["plugin_sha256"]:
                raise GateError("RESERVATION_MISMATCH: a candidate changed after sealing")
        inputs = _batch_inputs(sealed["candidates"], cfg)
        if inputs != sealed["inputs_sha256"]:
            raise GateError("RESERVATION_MISMATCH: inputs differ from the sealed batch")
        reserve_slice(reg, batch_no, sealed["slice"], inputs, cfg["gate_version"])
    h_rows, _, panel = load_holdout(secret)
    commit = json.loads(ho.COMMIT_PATH.read_text())
    if not commit.get("quality", {}).get("passed") or ho.list_sha(h_rows) != commit.get("holdout_sha256"):
        raise GateError("HOLDOUT_COMMIT: quality not passed or member list differs from the commitment")
    members = {r["ticker"]: r["alias"] for r in h_rows if r["slice"] == sealed["slice"]}
    keep = {t: a for t, a in members.items() if t in panel.data}
    sub = Panel(panel.calendar, {t: v for t, v in panel.data.items() if t in keep or t in panel.etfs},
                {t: s for t, s in panel.sector.items() if t in keep or t in panel.etfs}, set(panel.etfs),
                {t: v for t, v in panel.filings.items() if t in keep}, set(panel.early_closes), "holdout",
                {"corporate_action_unparsed": [t for t in panel.unparsed if t in keep]})
    alias_panel = sub.renamed(keep, "holdout")
    stock_set = set(keep.values())
    results = []
    for c in sealed["candidates"]:
        spec, source = validate_strategy(REPO / c["strategy_dir"])
        h = he.evaluate(spec, source, alias_panel, cfg, decider_factory=_decider(sandbox), report=False,
                        table=c["params_table"], stock_only=stock_set, mode="holdout")
        h["stock_only"] = stock_set
        g = promotion_gate.holdout_gate(h, {"r": {"mean_R": c["dev_mean_R"]}}, cfg)
        pub = isolation.public_aggregate(h, g, min_trades=int(cfg["holdout"]["public_cell_min_trades"]),
                                         min_issuers=int(cfg["holdout"]["public_cell_min_issuers"]))
        results.append({"trial_id": c["trial_id"], "public": pub, "passed": bool(g["passed"])})
    with reg.locked():
        # a concurrent gate on the same batch may have resumed the reservation and finished first: only the first
        # writer records and prints; everyone else stops before revealing anything
        if any(e["kind"] == "holdout_result" and e["batch_no"] == batch_no for e in reg.entries()):
            raise GateError("BATCH_REVEALED")
        reg._append_unlocked("holdout_result", cfg["gate_version"], {"batch_no": batch_no, "slice": sealed["slice"],
                                                                     "inputs_sha256": inputs, "results": results})
        for r, c in zip(results, sealed["candidates"]):
            if r["passed"]:
                reg._append_unlocked("promotion", cfg["gate_version"], {
                    "trial_id": c["trial_id"], "batch_no": batch_no, "spec_sha256": c["spec_sha256"],
                    "plugin_sha256": c["plugin_sha256"], "params_table_sha256": c["params_table_sha256"]})
    for r in results:
        out(json.dumps(r, ensure_ascii=False))
    return {"batch_no": batch_no, "results": results}


def allocate_dev(stratum: str, n: int, cfg: Mapping[str, Any]) -> dict:
    secret = ho.Secret.load()
    _, reservoir, _ = load_holdout(secret)
    members = [r for r in reservoir if r["stratum"] == stratum]
    if not members:
        raise GateError("STRATUM_UNKNOWN_OR_EMPTY")
    reg = registry_for()
    with reg.locked():
        current = dev_pool()
        allocated = [r for r in members if r["ticker"] in current]
        cap = len(members) // 2
        if n < 1 or len(allocated) + n > cap:
            raise GateError("ALLOCATION_LIMIT: the request exceeds this stratum's cap")   # no remaining count
        free = sorted((r for r in members if r["ticker"] not in current),
                      key=lambda r: secret.mac("alloc", str(r["cik"])))
        pick = free[:n]
        reg._append_unlocked("allocation", cfg["gate_version"], {"stratum": stratum, "count": len(pick),
                                                                 "tickers": [r["ticker"] for r in pick]})
        # the registry record first; the expansion list is rewritten whole from the allocation records
        rows = [f"{t} {r['sector_etf']}" for e in reg.entries() if e["kind"] == "allocation"
                for t in e["tickers"] for r in reservoir if r["ticker"] == t]
        tmp = EXPANSIONS.with_suffix(".tmp")
        tmp.write_text("".join(x + "\n" for x in rows))
        os.replace(tmp, EXPANSIONS)
    return {"stratum": stratum, "tickers": [r["ticker"] for r in pick]}


def verify(cfg: Mapping[str, Any]) -> dict:
    from product.harness import frame as fr
    report: dict[str, Any] = {}
    for kind in ("rules", "impl"):
        st = manifest_status(kind)
        report[kind] = {"frozen": st["frozen"], "ok": st["ok"], "problems": st["problems"]}
    reg = registry_for()
    try:
        lines = reg.lines()
        reg.entries()
        if reg.anchor is not None:
            reg.anchor.check(lines)
        report["registry"] = {"ok": True, "lines": len(lines), "anchored": reg.anchor is not None}
    except (RegistryError, ho.HoldoutError) as exc:
        report["registry"] = {"ok": False, "error": str(exc)}
    if FRAME_CSV.exists():
        frame_ciks = {r["cik"] for r in fr.read_frame(FRAME_CSV)}
        init_dev = {_sec_ciks().get(t.replace(".", "-")) for t in read_universe(UNIVERSES / "dev-v1.txt")} - {None}
        report["frame_vs_initial_dev"] = len(frame_ciks & init_dev)
    if ho.secret_present() and ho.COMMIT_PATH.exists():
        secret = ho.Secret.load()
        commit = json.loads(ho.COMMIT_PATH.read_text())
        h, r, _ = load_holdout(secret)
        report["holdout"] = {"commit_matches": ho.list_sha(h) == commit["holdout_sha256"]
                             and secret.commitment() == commit["secret_sha256"],
                             "zero_overlap_violations": len(ho.zero_overlap(dev_ciks(), commit, secret)),
                             "allocated_subset_of_dev": _allocations_ok(reg, r)}
    else:
        report["holdout"] = {"skipped": "no secret on this machine"}
    report["ok"] = bool(report["rules"]["ok"]
                        and (not report["impl"]["frozen"] or report["impl"]["ok"])
                        and report["registry"].get("ok") and report.get("frame_vs_initial_dev", 0) == 0
                        and report["holdout"].get("zero_overlap_violations", 0) == 0
                        and report["holdout"].get("commit_matches", True) is not False
                        and report["holdout"].get("allocated_subset_of_dev", True) is not False)
    return report


def _allocations_ok(reg: Registry, reservoir: list[dict]) -> bool:
    """Every allocated ticker came from the reservoir and is in the current dev pool (expansion list)."""
    res = {r["ticker"] for r in reservoir}
    pool = dev_pool()
    allocated = [t for e in reg.entries() if e["kind"] == "allocation" for t in e["tickers"]]
    return all(t in res and t in pool for t in allocated)


def _audit_from_report(report: str) -> dict:
    p = (REPO / report).resolve()
    if not p.is_relative_to((REPO / ".local" / "runs").resolve()) or not p.is_file():
        raise GateError("REPORT_PATH: must be a file under .local/runs/")
    m = re.search(r"^\s*\**\s*结论[:：]\s*\**\s*(APPROVE|REVISE|BLOCK)", p.read_text(), re.MULTILINE)
    if not m:
        raise GateError("REPORT_FORMAT: needs '结论：APPROVE|REVISE|BLOCK'")
    return {"report": str(p.relative_to(REPO)), "report_sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
            "verdict": m.group(1)}


USER_RULING_MARK = re.compile(r"用户裁决[:：]\s*批准冻结")


def _user_ruling(path: str | None) -> dict | None:
    """A user's ruling that approves a freeze the auditor did not approve (design section 6: a Blocker unresolved
    after the agreed rounds goes to the user). Recorded next to the auditor's own verdict, never in place of it."""
    if path is None:
        return None
    p = (REPO / path).resolve()
    if not p.is_relative_to((REPO / ".local" / "runs").resolve()) or not p.is_file():
        raise GateError("RULING_PATH: must be a file under .local/runs/")
    if not USER_RULING_MARK.search(p.read_text()):
        raise GateError("RULING_FORMAT: needs '用户裁决：批准冻结'")
    return {"user_ruling": str(p.relative_to(REPO)), "user_ruling_sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


def _write_freeze(kind: str, files: dict[str, str], extra: dict, report: str, ruling: str | None = None,
                  also: list[str] | None = None) -> dict:
    """`also`: further audit reports covering other parts of the same freeze; each must be APPROVE."""
    audit = _audit_from_report(report)
    others = [_audit_from_report(r) for r in (also or [])]
    for o in others:
        if o["verdict"] != "APPROVE":
            raise GateError(f"NOT_APPROVED: {o['report']} {o['verdict']}")
    approval = _user_ruling(ruling)
    if audit["verdict"] != "APPROVE" and approval is None:
        raise GateError(f"NOT_APPROVED: {audit['verdict']}")
    audit = {**audit, "approved_by": "auditor" if audit["verdict"] == "APPROVE" else "user_ruling", **(approval or {})}
    if others:
        audit["also_reports"] = others
    man = MANIFESTS / f"{kind}-v1.json"
    aud = AUDITS / f"{kind}-v1.json"
    if man.exists() or aud.exists():
        raise GateError(f"ALREADY_FROZEN: {kind}-v1 (a change needs a new gate version)")
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    AUDITS.mkdir(parents=True, exist_ok=True)
    man.write_text(json.dumps({"version": f"{kind}-v1", "gate_version": "harness-gate-v1", "files": files, **extra},
                              indent=1, sort_keys=True) + "\n")
    rec = {"manifest": str(man.relative_to(REPO)), "manifest_sha256": hashlib.sha256(man.read_bytes()).hexdigest(),
           **audit, "frozen_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    aud.write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return rec


def freeze_rules(report: str, ruling: str | None = None) -> dict:
    snap = REPO / RULES_SNAPSHOT
    if not snap.exists():
        snap.parent.mkdir(parents=True, exist_ok=True)
        snap.write_bytes((REPO / DESIGN).read_bytes())
    return _write_freeze("rules", digest_files(RULE_FILES), {}, report, ruling)


def freeze_impl(report: str, cfg: Mapping[str, Any], also: list[str] | None = None) -> dict:
    require_rules_frozen()
    pools = ["evals/harness/universes/dev-v1.txt", "evals/harness/universes/frame-v1.csv",
             "evals/harness/universes/frame-v1.identity.json", "evals/harness/universes/holdout-v1.commit.json"]
    return _write_freeze("impl", digest_files(IMPL_FILES + pools),
                         {"dev_panel_fingerprint": dev_panel(cfg).fingerprint()}, report, also=also)

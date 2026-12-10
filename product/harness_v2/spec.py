"""strategy_spec/v2 validation and plugin scan. Design: harness-v2-core.md section 3.2.

Every v1 rule is applied by the frozen v1 validator on a v1-shaped copy of the spec (slots, holding cap and the ETF
menu are checked here instead); the plugin is scanned by the frozen v1 scanner with the v2 API module name mapped to
the v1 name. v2 adds: sleeve and its mechanism classes, long/short slots and per-side sector caps, holding up to 252
sessions, the v2 ETF menu, dedicated hedges only on a one-sided base and disjoint from ETF trades, base_trial for C.
"""

from __future__ import annotations

import ast
import copy
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from product.harness import spec as v1
from product.harness.spec import SpecError, grid_combos  # noqa: F401 - re-exported

SPEC_VERSION = "strategy_spec/v2"
API_V2 = "product.harness_v2.api"
TRADE_MENU = ("SPY", "QQQ", "IWM", "SMH", "IGV", "XBI", "ITA", "KRE", "XHB", "GDX", "TAN", "URA", "ARKK",
              "XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLU", "XLRE")
HEDGE_MENU = v1.HEDGE_MENU
SLEEVE_CLASSES = {"A": ("earnings_repricing",),
                  "B": ("sector_leadership_diffusion", "flow_liquidity", "volatility_compression_expansion"),
                  "C": ("risk_regime_hedge",)}


def _fail(code: str, detail: str) -> None:
    raise SpecError(f"{code}: {detail}")


def _int(x: Any, name: str, lo: int, hi: int) -> int:
    if not isinstance(x, int) or isinstance(x, bool) or not lo <= x <= hi:
        _fail("SPEC_SCHEMA", f"{name} must be an integer in [{lo}, {hi}]")
    return x


def validate_spec(spec: dict) -> dict:
    if not isinstance(spec, dict) or spec.get("spec_version") != SPEC_VERSION:
        _fail("SPEC_SCHEMA", f"spec_version must be {SPEC_VERSION}")
    pp = spec.get("position_and_hedge_policy")
    ex = spec.get("exit_and_stop_geometry")
    us = spec.get("universe_scope")
    if not isinstance(pp, dict) or not isinstance(ex, dict) or not isinstance(us, dict):
        _fail("SPEC_SCHEMA", "position_and_hedge_policy, exit_and_stop_geometry and universe_scope are required")
    ls = _int(pp.get("long_slots"), "position_and_hedge_policy.long_slots", 0, 40)
    ss = _int(pp.get("short_slots"), "position_and_hedge_policy.short_slots", 0, 10)
    if ls + ss == 0:
        _fail("SPEC_SCHEMA", "at least one slot")
    _int(pp.get("max_per_sector_long"), "position_and_hedge_policy.max_per_sector_long", 1, max(1, ls))
    _int(pp.get("max_per_sector_short"), "position_and_hedge_policy.max_per_sector_short", 1, max(1, ss))
    _int(ex.get("max_hold_sessions"), "exit_and_stop_geometry.max_hold_sessions", 1, 252)
    if "max_positions" in pp or "max_per_sector" in pp:
        _fail("SPEC_SCHEMA", "v2 uses long_slots/short_slots and per-side sector caps, not max_positions/max_per_sector")
    if pp.get("direction") == "long" and ss:
        _fail("SPEC_SCHEMA", "a long strategy has short_slots 0")
    if pp.get("direction") == "short" and ls:
        _fail("SPEC_SCHEMA", "a short strategy has long_slots 0")
    etf_trades = us.get("etf_trades", False)
    if etf_trades is not False and (not isinstance(etf_trades, list) or not set(etf_trades) <= set(TRADE_MENU)):
        _fail("SPEC_SCHEMA", "universe_scope.etf_trades must be false or a list of v2 menu ETFs")
    # the frozen v1 validator on a v1-shaped copy
    s1 = copy.deepcopy(spec)
    s1["spec_version"] = v1.SPEC_VERSION
    p1 = s1["position_and_hedge_policy"]
    p1["max_positions"] = min(30, max(1, ls + ss))
    p1["max_per_sector"] = 1
    for k in ("long_slots", "short_slots", "max_per_sector_long", "max_per_sector_short"):
        p1.pop(k, None)
    s1["exit_and_stop_geometry"]["max_hold_sessions"] = min(120, ex["max_hold_sessions"])
    s1["universe_scope"]["etf_trades"] = False
    for k in ("sleeve", "base_trial"):
        s1.pop(k, None)
    if spec.get("sleeve") == "C":
        # sleeve C may add up to 3 fixed hedge parameters (hedge_*) on top of its base's; they are checked here and
        # kept out of the frozen v1 count of 8 fixed parameters
        fixed = s1.get("param_budget", {}).get("fixed_params", {}) or {}
        hedge_keys = [k for k in fixed if k.startswith("hedge_")]
        if len(hedge_keys) > 3:
            _fail("SPEC_PARAM_BUDGET", "at most 3 hedge_* fixed parameters")
        free = s1.get("param_budget", {}).get("free_params") or {}
        if any(k.startswith("hedge_") for k in free):
            _fail("SPEC_PARAM_BUDGET", "hedge_* parameters are fixed, never free")
        for k in hedge_keys:
            item = fixed[k]
            if not isinstance(item, dict) or "value" not in item or not isinstance(item.get("justification"), str) \
                    or len(item["justification"].strip()) < 20:
                _fail("SPEC_PARAM_BUDGET", f"fixed param {k!r} needs value and a justification of >= 20 characters")
            if v1.soup_hits(k) or v1.soup_hits(item["justification"]):
                _fail("SPEC_INDICATOR_SOUP", f"indicator name in {k!r}")
        s1["param_budget"]["fixed_params"] = {k: v for k, v in fixed.items() if not k.startswith("hedge_")}
    v1.validate_spec(s1)
    sleeve = spec.get("sleeve")
    if sleeve not in SLEEVE_CLASSES:
        _fail("SPEC_SCHEMA", "sleeve must be A, B or C")
    mclass = spec["mechanism_hypothesis"]["mechanism_class"]
    if mclass not in SLEEVE_CLASSES[sleeve]:
        _fail("SPEC_SLEEVE", f"sleeve {sleeve} needs mechanism_class in {SLEEVE_CLASSES[sleeve]}")
    hedge = pp.get("hedge")
    if hedge is not None:
        if pp["direction"] not in ("long", "short"):
            _fail("SPEC_SCHEMA", "dedicated hedges need a one-sided base (direction long or short)")
        v1._num(hedge.get("rebalance_band"), "hedge.rebalance_band", 0.02, 0.2)
        if etf_trades and set(hedge["instruments"]) & set(etf_trades):
            _fail("SPEC_SCHEMA", "hedge instruments and etf_trades must be disjoint")
    if sleeve == "C":
        if hedge is None:
            _fail("SPEC_SLEEVE", "sleeve C needs a hedge rule")
        if not isinstance(spec.get("base_trial"), str) or not re.fullmatch(r"T\d{4}", spec["base_trial"]):
            _fail("SPEC_SLEEVE", "sleeve C needs base_trial (a v2 trial id)")
    elif "base_trial" in spec:
        _fail("SPEC_SCHEMA", "base_trial only for sleeve C")
    return spec


IMMUTABLE = (int, float, str, bool, type(None))


def _immutable_literal(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, IMMUTABLE)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return _immutable_literal(node.operand)
    if isinstance(node, ast.Tuple):
        return all(_immutable_literal(e) for e in node.elts)
    return False


def scan_plugin(source: str) -> None:
    """v1 static rules plus: no state that outlives a call. The module body holds only imports, functions and
    immutable constants (numbers, strings, tuples of them); no classes; default arguments are immutable constants.
    So manage() of one position cannot learn about another position through a module-level container."""
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        _fail("PLUGIN_IO", f"plugin does not parse: {exc}")
    for node in tree.body:
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.FunctionDef)):
            continue
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue                                    # docstring
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None and _immutable_literal(node.value):
            continue
        _fail("PLUGIN_STATE", f"module-level {type(node).__name__} is not allowed (only imports, functions and "
              "immutable constants)")
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == "product.harness.api":
            _fail("PLUGIN_IMPORT", "a v2 plugin imports product.harness_v2.api")
        if isinstance(node, (ast.FunctionDef, ast.Lambda)) and getattr(node, "decorator_list", None):
            _fail("PLUGIN_STATE", f"decorators are not allowed ({node.name})")
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, (ast.Store, ast.Del)):
            _fail("PLUGIN_STATE", f"assigning to an attribute (.{node.attr}) is not allowed")
        if isinstance(node, ast.FunctionDef):
            for d in node.args.defaults + [x for x in node.args.kw_defaults if x is not None]:
                if not _immutable_literal(d):
                    _fail("PLUGIN_STATE", f"default argument of {node.name} must be an immutable constant")
    # exact module-name mapping, then every v1 static rule
    v1.scan_plugin(source.replace(API_V2, "product.harness.api"))


def entry_digest(source: str) -> str:
    """SHA-256 of the plugin without manage() and hedge(): the entry logic and its helpers (BUDGET_RELABEL)."""
    tree = ast.parse(source)
    tree.body = [n for n in tree.body if not (isinstance(n, ast.FunctionDef) and n.name in ("manage", "hedge"))]
    return hashlib.sha256(ast.dump(tree, annotate_fields=False, include_attributes=False).encode()).hexdigest()


def validate_bytes(spec_bytes: bytes, plugin_bytes: bytes) -> tuple[dict, str]:
    """Validation of exactly the bytes that are hashed and executed (read once by the caller)."""
    try:
        spec = json.loads(spec_bytes.decode())
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SpecError(f"SPEC_SCHEMA: cannot read spec.json: {exc}") from exc
    validate_spec(spec)
    try:
        source = plugin_bytes.decode()
    except UnicodeDecodeError as exc:
        raise SpecError(f"PLUGIN_IO: plugin.py is not UTF-8: {exc}") from exc
    scan_plugin(source)
    return spec, source


def validate_strategy(directory: Path | str) -> tuple[dict, str]:
    directory = Path(directory)
    try:
        spec = json.loads((directory / "spec.json").read_text())
    except (OSError, json.JSONDecodeError) as exc:
        raise SpecError(f"SPEC_SCHEMA: cannot read spec.json: {exc}") from exc
    validate_spec(spec)
    try:
        source = (directory / "plugin.py").read_text()
    except OSError as exc:
        raise SpecError(f"PLUGIN_IO: cannot read plugin.py: {exc}") from exc
    scan_plugin(source)
    return spec, source

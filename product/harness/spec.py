"""strategy_spec/v1 validation and plugin source scan (frozen). Design: harness-core.md section 3.2.

validate_strategy(dir) -> (spec, plugin_source) or raises SpecError("<CODE>: detail").
"""

from __future__ import annotations

import ast
import hashlib
import itertools
import json
import math
import re
from pathlib import Path
from typing import Any

SPEC_VERSION = "strategy_spec/v1"
MECHANISM_CLASSES = ("earnings_repricing", "sector_leadership_diffusion", "volatility_compression_expansion",
                     "event_drift", "risk_regime_hedge", "flow_liquidity", "weak_stock_short")
HEDGE_MENU = ("SPY", "QQQ", "IWM", "SMH", "XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLU", "XLRE")
ALLOWED_IMPORTS = {"math", "statistics", "collections", "dataclasses", "typing", "numpy", "product.harness.api"}
FORBIDDEN_CALLS = {"open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "getattr", "setattr",
                   "delattr", "input", "print", "breakpoint", "type", "object", "super", "memoryview", "bytearray"}
# attribute names that lead from a whitelisted module to the interpreter, other modules or frames
FORBIDDEN_ATTRS = {"sys", "modules", "os", "io", "builtins", "importlib", "subprocess", "socket", "ctypes", "gc",
                   "inspect", "f_globals", "f_locals", "f_back", "gi_frame", "cr_frame", "tb_frame", "load", "save",
                   "fromfile", "tofile", "loadtxt", "savetxt", "genfromtxt", "memmap", "ctypeslib", "lib", "testing"}
ALLOWED_NUMBERS = {0, 1, 2, -1, 0.5, 100, 252}
FORBIDDEN_WORDS = {"macd", "rsi", "kdj", "stoch", "stochastic", "bollinger", "boll", "cci", "williams", "ichimoku",
                   "parabolic", "sar", "adx", "aroon", "obv", "goldencross", "deathcross", "doji", "hammer",
                   "engulfing", "harami"}
FORBIDDEN_PAIRS = {("golden", "cross"), ("death", "cross"), ("ema", "cross"), ("sma", "cross"), ("ma", "cross"),
                   ("morning", "star"), ("evening", "star")}
TICKER_LITERAL = re.compile(r"^[A-Z]{1,5}$")
SLUG = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
MAX_FREE, MAX_GRID, MAX_FIXED, MAX_INPUTS = 3, 27, 8, 4


class SpecError(ValueError):
    @property
    def code(self) -> str:
        return str(self).split(":", 1)[0]


def _fail(code: str, detail: str) -> None:
    raise SpecError(f"{code}: {detail}")


def tokens(text: str) -> list[str]:
    """Split identifiers and prose into lower-case word tokens: snake_case, camelCase and punctuation boundaries."""
    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    return [t for t in re.split(r"[^A-Za-z0-9]+", text.lower()) if t]


def soup_hits(text: str) -> list[str]:
    toks = tokens(text)
    hits = [t for t in toks if t in FORBIDDEN_WORDS]
    hits += [" ".join(p) for p in zip(toks, toks[1:]) if p in FORBIDDEN_PAIRS]
    return hits


def _num(x: Any, name: str, lo: float | None = None, hi: float | None = None, *, open_lo: bool = False) -> float:
    if isinstance(x, bool) or not isinstance(x, (int, float)) or not math.isfinite(x):
        _fail("SPEC_SCHEMA", f"{name} must be a finite number")
    if lo is not None and (x < lo or (open_lo and x == lo)):
        _fail("SPEC_SCHEMA", f"{name}={x} below {'or at ' if open_lo else ''}{lo}")
    if hi is not None and x > hi:
        _fail("SPEC_SCHEMA", f"{name}={x} above {hi}")
    return float(x)


def _text(x: Any, name: str, min_len: int = 1) -> str:
    if not isinstance(x, str) or len(x.strip()) < min_len:
        _fail("SPEC_MECHANISM_MISSING" if name.startswith("mechanism") else "SPEC_SCHEMA",
              f"{name} must be text of at least {min_len} characters")
    return x


def grid_combos(spec: dict) -> list[dict[str, Any]]:
    """Every free-parameter combination (grid order), each merged over the fixed parameters."""
    fixed = {k: v["value"] for k, v in spec["param_budget"].get("fixed_params", {}).items()}
    free = spec["param_budget"].get("free_params", {})
    names = list(free)
    out = []
    for values in itertools.product(*[free[n]["grid"] for n in names]) if names else [()]:
        out.append({**fixed, **dict(zip(names, values))})
    return out


def validate_spec(spec: dict) -> dict:
    if not isinstance(spec, dict) or spec.get("spec_version") != SPEC_VERSION:
        _fail("SPEC_SCHEMA", f"spec_version must be {SPEC_VERSION}")
    for key in ("strategy_id", "family"):
        if not isinstance(spec.get(key), str) or not SLUG.match(spec[key]):
            _fail("SPEC_SCHEMA", f"{key} must be a slug")
    if not isinstance(spec.get("version"), int) or isinstance(spec.get("version"), bool) or spec["version"] < 1:
        _fail("SPEC_SCHEMA", "version must be a positive integer")

    mh = spec.get("mechanism_hypothesis")
    if not isinstance(mh, dict):
        _fail("SPEC_MECHANISM_MISSING", "mechanism_hypothesis is required")
    _text(mh.get("mechanism"), "mechanism_hypothesis.mechanism", 80)
    _text(mh.get("economic_rationale"), "mechanism_hypothesis.economic_rationale", 40)
    _text(mh.get("expected_regime"), "mechanism_hypothesis.expected_regime", 10)
    if mh.get("mechanism_class") not in MECHANISM_CLASSES:
        _fail("SPEC_MECHANISM_MISSING", f"mechanism_class must be one of {MECHANISM_CLASSES}")
    falsifiers = mh.get("falsifiers")
    if not isinstance(falsifiers, list) or len([f for f in falsifiers if isinstance(f, str) and len(f.strip()) >= 10]) < 2:
        _fail("SPEC_FALSIFIERS", "at least 2 observable falsifiers (>= 10 characters each)")

    us = spec.get("universe_scope")
    if not isinstance(us, dict):
        _fail("SPEC_SCHEMA", "universe_scope is required")
    _num(us.get("min_price"), "universe_scope.min_price", 5)
    _num(us.get("min_adv_usd"), "universe_scope.min_adv_usd", 5e6)
    _num(us.get("min_history"), "universe_scope.min_history", 60)
    etf_trades = us.get("etf_trades", False)
    if etf_trades is not False and (not isinstance(etf_trades, list) or not set(etf_trades) <= set(HEDGE_MENU)):
        _fail("SPEC_SCHEMA", "universe_scope.etf_trades must be false or a list of menu ETFs")

    inputs = spec.get("signal_inputs")
    if not isinstance(inputs, list) or not 1 <= len(inputs) <= MAX_INPUTS:
        _fail("SPEC_SCHEMA", f"signal_inputs: 1 to {MAX_INPUTS} entries")
    for i, item in enumerate(inputs):
        if not isinstance(item, dict):
            _fail("SPEC_SCHEMA", f"signal_inputs[{i}] must be an object")
        _text(item.get("name"), f"signal_inputs[{i}].name")
        _text(item.get("definition"), f"signal_inputs[{i}].definition", 10)
        _text(item.get("mechanism_link"), f"signal_inputs[{i}].mechanism_link", 10)

    em = spec.get("entry_mechanism")
    if not isinstance(em, dict):
        _fail("SPEC_SCHEMA", "entry_mechanism is required")
    _text(em.get("description"), "entry_mechanism.description", 10)
    if em.get("max_gap_pct") is not None:
        _num(em["max_gap_pct"], "entry_mechanism.max_gap_pct", 0, 0.2, open_lo=True)

    ex = spec.get("exit_and_stop_geometry")
    if not isinstance(ex, dict) or ex.get("stop_mode") not in ("close", "intraday", "hybrid"):
        _fail("SPEC_SCHEMA", "exit_and_stop_geometry.stop_mode must be close|intraday|hybrid")
    if ex["stop_mode"] == "hybrid":
        _num(ex.get("hard_stop_R"), "exit_and_stop_geometry.hard_stop_R", 1)
    hold = ex.get("max_hold_sessions")
    if not isinstance(hold, int) or isinstance(hold, bool) or not 1 <= hold <= 120:
        _fail("SPEC_SCHEMA", "exit_and_stop_geometry.max_hold_sessions must be an integer in [1, 120]")
    if not isinstance(ex.get("manage", False), bool):
        _fail("SPEC_SCHEMA", "exit_and_stop_geometry.manage must be true or false")

    pp = spec.get("position_and_hedge_policy")
    if not isinstance(pp, dict) or pp.get("direction") not in ("long", "short", "long_short"):
        _fail("SPEC_SCHEMA", "position_and_hedge_policy.direction must be long|short|long_short")
    _num(pp.get("risk_per_trade"), "position_and_hedge_policy.risk_per_trade", 0, 0.02, open_lo=True)
    mp = pp.get("max_positions")
    if not isinstance(mp, int) or isinstance(mp, bool) or not 1 <= mp <= 30:
        _fail("SPEC_SCHEMA", "position_and_hedge_policy.max_positions must be an integer in [1, 30]")
    mps = pp.get("max_per_sector")
    if not isinstance(mps, int) or isinstance(mps, bool) or not 1 <= mps <= mp:
        _fail("SPEC_SCHEMA", "position_and_hedge_policy.max_per_sector must be an integer in [1, max_positions]")
    _num(pp.get("max_position_weight"), "position_and_hedge_policy.max_position_weight", 0, 0.25, open_lo=True)
    _num(pp.get("long_cap"), "position_and_hedge_policy.long_cap", 0, 1.0)
    _num(pp.get("short_cap"), "position_and_hedge_policy.short_cap", 0, 0.6)
    _num(pp.get("gross_cap"), "position_and_hedge_policy.gross_cap", 0, 1.6, open_lo=True)
    nr = pp.get("net_range")
    if not (isinstance(nr, list) and len(nr) == 2
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in nr)
            and -0.5 <= nr[0] <= nr[1] <= 1.0):
        _fail("SPEC_SCHEMA", "position_and_hedge_policy.net_range must be [lo, hi] within [-0.5, 1.0]")
    if pp["direction"] == "long" and pp["short_cap"] > 0 and not pp.get("hedge"):
        _fail("SPEC_SCHEMA", "a long strategy without a hedge rule must have short_cap 0")
    hedge = pp.get("hedge")
    if hedge is not None:
        if not isinstance(hedge, dict) or not isinstance(hedge.get("instruments"), list) or not hedge["instruments"] \
                or not set(hedge["instruments"]) <= set(HEDGE_MENU):
            _fail("SPEC_SCHEMA", "hedge.instruments must be a non-empty list of menu ETFs")
        _num(hedge.get("max_ratio"), "hedge.max_ratio", 0, 1.0, open_lo=True)
        _num(hedge.get("rebalance_band"), "hedge.rebalance_band", 0.02)

    pb = spec.get("param_budget")
    if not isinstance(pb, dict):
        _fail("SPEC_PARAM_BUDGET", "param_budget is required")
    fixed, free = pb.get("fixed_params", {}), pb.get("free_params", {})
    if not isinstance(fixed, dict) or not isinstance(free, dict):
        _fail("SPEC_PARAM_BUDGET", "fixed_params and free_params must be objects")
    if len(fixed) > MAX_FIXED:
        _fail("SPEC_PARAM_BUDGET", f"{len(fixed)} fixed params > {MAX_FIXED}")
    for name, item in fixed.items():
        if not isinstance(item, dict) or "value" not in item or not isinstance(item.get("justification"), str) \
                or len(item["justification"].strip()) < 20:
            _fail("SPEC_PARAM_BUDGET", f"fixed param {name!r} needs value and a justification of >= 20 characters")
    if len(free) > MAX_FREE:
        _fail("SPEC_PARAM_BUDGET", f"{len(free)} free params > {MAX_FREE}")
    size = 1
    for name, item in free.items():
        grid = item.get("grid") if isinstance(item, dict) else None
        if not isinstance(grid, list) or not grid or len(set(map(json.dumps, grid))) != len(grid):
            _fail("SPEC_PARAM_BUDGET", f"free param {name!r} needs a finite grid of distinct values")
        if name in fixed:
            _fail("SPEC_PARAM_BUDGET", f"param {name!r} is both fixed and free")
        size *= len(grid)
    if size > MAX_GRID:
        _fail("SPEC_PARAM_BUDGET", f"grid has {size} combinations > {MAX_GRID}")

    hook = spec.get("llm_hook")
    if hook is not None and (not isinstance(hook, dict) or hook.get("mode") != "shadow"):
        _fail("SPEC_LLM_HOOK", "llm_hook must be null or {mode: shadow} under gate v1")
    if spec.get("plugin", "plugin.py") != "plugin.py":
        _fail("SPEC_SCHEMA", "plugin must be plugin.py")

    content = [mh["mechanism"], mh["economic_rationale"], mh["expected_regime"], *mh["falsifiers"], em["description"],
               *[f"{i['name']} {i['definition']} {i['mechanism_link']}" for i in inputs], *fixed, *free]
    hits = sorted({h for text in content for h in soup_hits(str(text))})
    if hits:
        _fail("SPEC_INDICATOR_SOUP", f"indicator or chart-pattern names in the spec: {hits}")
    return spec


def scan_plugin(source: str) -> None:
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        _fail("PLUGIN_IO", f"plugin does not parse: {exc}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name not in ALLOWED_IMPORTS:
                    _fail("PLUGIN_IMPORT", f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            if node.level or node.module not in ALLOWED_IMPORTS:
                _fail("PLUGIN_IMPORT", f"from {node.module} import ...")
            for alias in node.names:
                # the imported name is the same route as the attribute: from numpy import load == numpy.load
                if (alias.name == "*" or alias.name.startswith("_") or alias.name in FORBIDDEN_ATTRS
                        or alias.name in FORBIDDEN_CALLS):
                    _fail("PLUGIN_IMPORT", f"from {node.module} import {alias.name}")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_CALLS:
                _fail("PLUGIN_IO", f"use of {node.id}")
            if node.id.startswith("_"):
                _fail("PLUGIN_IO", f"name {node.id} starts with an underscore")
            if soup_hits(node.id):
                _fail("PLUGIN_FORBIDDEN_NAME", f"identifier {node.id}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_"):
                _fail("PLUGIN_IO", f"attribute .{node.attr}")
            if node.attr in FORBIDDEN_ATTRS:
                _fail("PLUGIN_IO", f"attribute .{node.attr}")
            if soup_hits(node.attr):
                _fail("PLUGIN_FORBIDDEN_NAME", f"attribute .{node.attr}")
        elif isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.arg)):
            name = node.arg if isinstance(node, ast.arg) else node.name
            if name.startswith("_"):
                _fail("PLUGIN_IO", f"name {name} starts with an underscore")
            if soup_hits(name):
                _fail("PLUGIN_FORBIDDEN_NAME", f"name {name}")
        elif isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bool) or value is None:
                continue
            if isinstance(value, (bytes, complex)):
                _fail("PLUGIN_IO", f"{type(value).__name__} literal")
            if isinstance(value, (int, float)):
                if value not in ALLOWED_NUMBERS:
                    _fail("PLUGIN_MAGIC_NUMBER", f"literal {value!r}; declare it in param_budget")
            elif isinstance(value, str):
                if TICKER_LITERAL.match(value):
                    _fail("PLUGIN_TICKER_LITERAL", f"string {value!r} looks like a ticker")
                if soup_hits(value):
                    _fail("PLUGIN_FORBIDDEN_NAME", f"string {value!r}")
        elif isinstance(node, (ast.ExceptHandler, ast.keyword)) and (getattr(node, "name", None) or
                                                                     getattr(node, "arg", None) or "").startswith("_"):
            _fail("PLUGIN_IO", "name starts with an underscore")
        elif isinstance(node, (ast.Global, ast.Nonlocal, ast.AsyncFunctionDef, ast.Await, ast.Yield, ast.YieldFrom,
                               ast.AsyncFor, ast.AsyncWith)):
            _fail("PLUGIN_IO", f"{type(node).__name__} is not allowed")
        elif isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub) and isinstance(node.operand, ast.Constant):
            value = node.operand.value
            if isinstance(value, (int, float)) and not isinstance(value, bool) and -value not in ALLOWED_NUMBERS:
                _fail("PLUGIN_MAGIC_NUMBER", f"literal -{value!r}")
    names = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
    if "candidates" not in names:
        _fail("PLUGIN_IO", "plugin must define candidates(ctx)")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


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

"""Public aggregate of a holdout evaluation (frozen). Design: harness-core.md section 3.10.

Gate decisions are made on full unrounded data inside the Gatekeeper; only this whitelist leaves it. A numeric cell is
published only when it rests on at least 20 trades from at least 5 issuers; otherwise it is "insufficient".
No tickers, aliases, dates or single trades.
"""

from __future__ import annotations

import math
from typing import Any, Mapping

INSUFFICIENT = "insufficient"
WHITELIST = {"strategy_id", "version", "n_trades", "issuers_ok", "mean_R", "payoff", "beyond_minus2R",
             "max_drawdown", "mean_excess_spy", "years_beating_spy", "control_t", "control_p", "control_coverage",
             "per_year", "gate"}
YEAR_FIELDS = {"return", "excess_spy"}


def _num(x: Any, nd: int) -> float | None:
    if x is None or not isinstance(x, (int, float)) or not math.isfinite(float(x)):
        return None
    return round(float(x), nd)


def public_aggregate(h: Mapping[str, Any], gate: Mapping[str, Any], *, min_trades: int, min_issuers: int) -> dict:
    trades = [t for t in h["trades"] if h.get("stock_only") is None or t["ticker"] in h["stock_only"]]
    n = len(trades)
    issuers = len({t["ticker"] for t in trades})
    ok = n >= min_trades and issuers >= min_issuers
    r, m, c = h["r"], h["metrics"], h["control"]
    cell = (lambda v, nd: _num(v, nd) if ok else INSUFFICIENT)
    per_year = {}
    for y, row in m["per_year"].items():
        yt = [t for t in trades if t["entry"][:4] == y]
        y_ok = len(yt) >= min_trades and len({t["ticker"] for t in yt}) >= min_issuers
        per_year[y] = ({"return": _num(row.get("return"), 4), "excess_spy": _num(row.get("excess_spy"), 4)}
                       if y_ok else INSUFFICIENT)
    out = {"strategy_id": h["strategy_id"], "version": h["version"], "n_trades": n if ok else INSUFFICIENT,
           "issuers_ok": ok, "mean_R": cell(r.get("mean_R"), 3), "payoff": cell(r.get("payoff"), 3),
           "beyond_minus2R": cell(r.get("beyond_minus2R"), 3), "max_drawdown": cell(m.get("max_drawdown"), 4),
           "mean_excess_spy": cell(m.get("mean_excess_spy"), 4),
           "years_beating_spy": m.get("years_beating_spy") if ok else INSUFFICIENT,
           "control_t": cell(c.get("t"), 3), "control_p": cell(c.get("p"), 3),
           "control_coverage": cell(c.get("coverage"), 3), "per_year": per_year,
           "gate": {k: bool(v["pass"]) for k, v in gate.items() if k.startswith("H")} | {"passed": bool(gate["passed"])}}
    check_public(out)
    return out


GATE_KEYS = {"H0", "H1", "H2", "H3", "H4", "H5", "passed"}
DIGITS = {"mean_R": 3, "payoff": 3, "beyond_minus2R": 3, "control_t": 3, "control_p": 3, "control_coverage": 3,
          "max_drawdown": 4, "mean_excess_spy": 4}


def _precise(v: Any, nd: int) -> bool:
    return v is None or v == INSUFFICIENT or (isinstance(v, (int, float)) and not isinstance(v, bool)
                                              and math.isfinite(float(v)) and round(float(v), nd) == float(v))


def check_public(out: Mapping[str, Any]) -> None:
    """Refuse anything outside the whitelist (keys, types, precision)."""
    if set(out) - WHITELIST:
        raise ValueError(f"PUBLIC_FIELDS: {sorted(set(out) - WHITELIST)}")
    for k, v in out.items():
        if k == "per_year":
            if not isinstance(v, Mapping):
                raise ValueError("PUBLIC_TYPES: per_year")
            for y, row in v.items():
                if not (isinstance(y, str) and len(y) == 4 and y.isdigit()):
                    raise ValueError("PUBLIC_YEAR_KEY")
                if row == INSUFFICIENT:
                    continue
                if not isinstance(row, Mapping) or set(row) - YEAR_FIELDS:
                    raise ValueError("PUBLIC_YEAR_FIELDS")
                if not all(_precise(x, 4) and x != INSUFFICIENT for x in row.values()):
                    raise ValueError("PUBLIC_YEAR_TYPES")
        elif k == "gate":
            if not isinstance(v, Mapping) or set(v) - GATE_KEYS or not all(isinstance(x, bool) for x in v.values()):
                raise ValueError("PUBLIC_GATE")
        elif k == "strategy_id":
            if not isinstance(v, str):
                raise ValueError("PUBLIC_TYPES")
        elif k in DIGITS:
            if not _precise(v, DIGITS[k]):
                raise ValueError(f"PUBLIC_PRECISION: {k}")
        elif not (v is None or v == INSUFFICIENT or isinstance(v, (bool, int))):
            raise ValueError(f"PUBLIC_TYPES: {k}")

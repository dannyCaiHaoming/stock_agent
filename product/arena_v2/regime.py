"""Forward market_state rows for arena v2 and official v2 books (design harness-v2-llm-events.md 2.4, harness-v2-daily.md
2.2).

The regime snapshot uses three whitelisted columns of scripts/build-macro-panel.py. Forward books rebuild exactly those
three with the same formulas, on the SPY session calendar, six decimals:
  vix            = ^VIX close
  vix_vix3m      = ^VIX close / ^VIX3M close
  hyg_ief_chg20  = log(adj HYG / adj IEF) minus the same value 20 SPY sessions earlier
They are written to the book's own directory and never to the macro panel bound in the frozen v2 implementation
(re-running the full script in place would change the frozen regime snapshot). Equality with the frozen panel over the
overlap is part of the v2-3 acceptance evidence. A recorded day's row is stored in the ledger and replayed from there.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Mapping

TICKERS = ("SPY", "^VIX", "^VIX3M", "HYG", "IEF")
COLUMNS = ("vix", "vix_vix3m", "hyg_ief_chg20")
LAG = 20

Prices = Mapping[str, Mapping[str, tuple[float | None, float | None]]]      # ticker -> date -> (close, adj)


def _r6(x: Any) -> Any:
    return round(x, 6) if isinstance(x, float) else x


def rows_from_prices(px: Prices, start: str = "") -> list[dict[str, Any]]:
    days = sorted(px["SPY"])

    def close(t: str, d: str) -> float | None:
        r = px[t].get(d)
        return r[0] if r else None

    def adj(t: str, d: str) -> float | None:
        r = px[t].get(d)
        return r[1] if r else None

    def credit(d: str) -> float | None:
        h, i = adj("HYG", d), adj("IEF", d)
        return math.log(h / i) if h and i else None

    out = []
    for k, d in enumerate(days):
        if d < start:
            continue
        vix, v3 = close("^VIX", d), close("^VIX3M", d)
        cur = credit(d)
        old = credit(days[k - LAG]) if k - LAG >= 0 else None
        row = {"date": d, "vix": vix, "vix_vix3m": vix / v3 if vix and v3 else None,
               "hyg_ief_chg20": cur - old if cur is not None and old is not None else None}
        out.append({c: _r6(v) for c, v in row.items()})
    return out


def fetch_prices(start: str, end: str) -> dict[str, dict[str, tuple[float | None, float | None]]]:
    """Yahoo daily rows through the same data tool the macro script uses (row = date, o, h, l, c, adj, volume)."""
    from product.mcp import data_tools
    out: dict[str, dict[str, tuple[float | None, float | None]]] = {}
    for t in TICKERS:
        r = data_tools.get_price_history(t, start=start, end=end, max_rows=10000)
        out[t] = {row[0]: (float(row[4]) if row[4] is not None else None, float(row[5]) if row[5] is not None else None)
                  for row in r["rows"]}
    return out


def complete(row: Any) -> bool:
    return isinstance(row, Mapping) and all(isinstance(row.get(c), (int, float)) and not isinstance(row.get(c), bool)
                                            and math.isfinite(row[c]) for c in COLUMNS)


def history_complete(rows: Mapping[str, Any]) -> bool:
    """Every XNYS session from the first complete row to the last row has a complete row (rolling windows start
    empty; a session missing altogether counts as a hole, Gemini hardening r2 #4)."""
    from product.arena import clock
    days = sorted(rows)
    first = next((d for d in days if complete(rows[d])), None)
    if first is None:
        return False
    cal, _ = clock.sessions(first, days[-1])
    return all(complete(rows.get(d)) for d in cal)


def write_rows(rows: list[Mapping[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(json.dumps(dict(r), sort_keys=True) + "\n" for r in rows))
    tmp.replace(path)


def snapshot(rows_by_date: Mapping[str, Mapping[str, Any]], calendar: list[str]) -> dict[str, Any]:
    """The regime snapshot shape the v2 evaluator reads ({"rows": {date: {name: value|None}}}), from forward rows keyed
    by the macro column names; a session without a row gets none (every field unknown)."""
    from product.harness_v2.data import REGIME_COLS
    out = {}
    for d in calendar:
        r = rows_by_date.get(d)
        if r is None:
            continue
        out[d] = {name: (float(r[col]) if isinstance(r.get(col), (int, float)) and math.isfinite(r[col]) else None)
                  for name, col in REGIME_COLS.items()}
    days = sorted(out)
    return {"rows": out, "first": days[0] if days else None, "last": days[-1] if days else None}


def rows_through(day: str, cache_dir: Path) -> dict[str, dict[str, Any]]:
    """Forward rows through `day`, fetched once per day into the book's own cache directory (never the macro panel)."""
    from datetime import date, timedelta
    path = cache_dir / f"regime-{day}.json"
    if path.exists():
        rows = json.loads(path.read_text())
        if complete(rows.get(day)) and history_complete(rows):
            return rows
        path.unlink()                                # an incomplete cache from an earlier rule: fetch again
    end = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    rows = {r["date"]: r for r in rows_from_prices(fetch_prices("2017-01-01", end)) if r["date"] <= day}
    if not complete(rows.get(day)) or not history_complete(rows):
        return rows                                  # not ready: never cached, a rerun fetches again
    cache_dir.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, sort_keys=True))
    tmp.replace(path)
    return rows


def rule() -> dict[str, Any]:
    """The market_state build rule an official or research book binds (column whitelist, this builder, the macro
    script it reproduces, the lag)."""
    import hashlib
    from product.harness_v2.data import REGIME_COLS
    repo = Path(__file__).resolve().parents[2]

    def sha(rel: str) -> str:
        return hashlib.sha256((repo / rel).read_bytes()).hexdigest()
    return {"columns": dict(REGIME_COLS), "builder": "product/arena_v2/regime.py",
            "builder_sha256": sha("product/arena_v2/regime.py"),
            "macro_script_sha256": sha("scripts/build-macro-panel.py"), "lag": LAG}


def rows_sha(rows: Mapping[str, Mapping[str, Any]]) -> str:
    import hashlib
    return hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()

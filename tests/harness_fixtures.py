"""Synthetic panels for Harness tests (no network)."""

from __future__ import annotations

import numpy as np

from product.harness.data import FIELDS, Panel, xnys_calendar

SECTORS = ["XLK", "XLF", "XLV", "XLE"]
BENCH = ["SPY", "QQQ", "IWM", "BIL", "SMH", "IGV", "XBI", "ITA", "KRE", "XHB", "GDX", "TAN", "URA", "ARKK",
         "XLK", "XLC", "XLY", "XLP", "XLV", "XLF", "XLI", "XLE", "XLB", "XLU", "XLRE"]


def walk(rng, T, p0, drift=0.0003, vol=0.015, jumps=None):
    r = drift + vol * rng.standard_normal(T)
    r[0] = 0.0
    for i, j in (jumps or {}).items():
        r[i] += j
    c = p0 * np.cumprod(1 + r)
    o = np.r_[c[0], c[:-1]] * (1 + 0.003 * rng.standard_normal(T))
    h = np.maximum(o, c) * (1 + np.abs(0.004 * rng.standard_normal(T)))
    lo = np.minimum(o, c) * (1 - np.abs(0.004 * rng.standard_normal(T)))
    return {"o": o, "h": h, "l": lo, "c": c, "adj": c.copy(), "v": np.full(T, 3e6), "div": np.zeros(T),
            "split": np.ones(T)}


def synthetic_panel(n_stocks: int = 24, seed: int = 7, start: str = "2018-06-01", end: str = "2026-11-30",
                    role: str = "dev") -> Panel:
    rng = np.random.default_rng(seed)
    cal, early = xnys_calendar(start, end)
    T = len(cal)
    data, sector, filings = {}, {}, {}
    for s in BENCH:
        data[s] = walk(rng, T, 100.0, drift=0.0001 if s == "BIL" else 0.0003, vol=0.0 if s == "BIL" else 0.012)
        sector[s] = s
    for k in range(n_stocks):
        tk = "S" + chr(65 + k // 26) + chr(65 + k % 26)
        quarters = list(range(40, T - 5, 63))
        times, jumps = [], {}
        for q in quarters:
            i = q + int(rng.integers(0, 5))
            hhmm = ["07:30", "16:05", "12:00"][int(rng.integers(0, 3))]
            times.append(f"{cal[i]}T{hhmm}")
            d0 = i if hhmm == "07:30" else i + 1
            if d0 < T:
                jumps[d0] = float(rng.normal(0.0, 0.07))
        data[tk] = walk(rng, T, float(rng.uniform(20, 200)), jumps=jumps)
        sector[tk] = SECTORS[k % len(SECTORS)]
        filings[tk] = times
    return Panel(cal, data, sector, set(BENCH), filings, early, role, {})

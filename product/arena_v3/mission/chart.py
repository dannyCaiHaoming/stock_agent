"""K-line charts from a frozen panel (design harness-v3-mission.md §3.5).

No plotting library: numpy rasterizes candles, volume and two moving averages; the PNG is encoded here (zlib + CRC).
Prices are total-return adjusted to the last valid session (each day's OHLC scaled by adj/close, all as
`visible.arrays` gives them: nothing in them comes from after the decision day). Weekly and monthly
bars aggregate calendar weeks and months; the last bar is marked incomplete when the period has not ended on the
decision day (the next XNYS session still falls in the same period).
"""

from __future__ import annotations

import math
import struct
import zlib
from datetime import date
from typing import Any, Sequence

import numpy as np

from product.arena.clock import next_session
from product.arena_v3.mission import visible

W, H = 960, 540
TOP, PRICE_BOTTOM, VOL_TOP, BOTTOM, LEFT, RIGHT = 40, 400, 420, 520, 10, 950
BG, GRID = (255, 255, 255), (230, 230, 230)
UP, DOWN, MA20, MA50, TEXT, MARK = (0, 140, 60), (200, 30, 30), (30, 80, 220), (240, 140, 0), (20, 20, 20), (150, 0, 150)
PERIODS = ("daily", "weekly", "monthly")
MAX_BARS = 260


class ChartError(ValueError):
    pass


# 5x7 bitmap font: each glyph is 7 rows of 5 bits.
_FONT = {
    "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
    "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11110 00001 00001 01110 00001 00001 11110",
    "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
    "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
    "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
    "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
    "C": "01110 10001 10000 10000 10000 10001 01110", "D": "11100 10010 10001 10001 10001 10010 11100",
    "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
    "G": "01110 10001 10000 10111 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
    "I": "01110 00100 00100 00100 00100 00100 01110", "J": "00111 00010 00010 00010 00010 10010 01100",
    "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
    "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 10001 11001 10101 10011 10001 10001",
    "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
    "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
    "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
    "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
    "W": "10001 10001 10001 10101 10101 10101 01010", "X": "10001 10001 01010 00100 01010 10001 10001",
    "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
    "-": "00000 00000 00000 11111 00000 00000 00000", ":": "00000 01100 01100 00000 01100 01100 00000",
    ".": "00000 00000 00000 00000 00000 01100 01100", "/": "00001 00010 00010 00100 01000 01000 10000",
    "=": "00000 00000 11111 00000 11111 00000 00000", " ": "00000 00000 00000 00000 00000 00000 00000",
    "(": "00010 00100 01000 01000 01000 00100 00010", ")": "01000 00100 00010 00010 00010 00100 01000",
}


def png_bytes(img: np.ndarray) -> bytes:
    """RGB uint8 array (h, w, 3) -> PNG bytes (filter 0 on every row, zlib level 9)."""
    if img.dtype != np.uint8 or img.ndim != 3 or img.shape[2] != 3:
        raise ChartError("PNG_INPUT_INVALID")
    h, w, _ = img.shape
    raw = b"".join(b"\x00" + img[y].tobytes() for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def _period_key(day: str, period: str) -> tuple[int, ...]:
    d = date.fromisoformat(day)
    if period == "weekly":
        y, w, _ = d.isocalendar()
        return (y, w)
    if period == "monthly":
        return (d.year, d.month)
    return (d.year, d.month, d.day)


def daily_rows(calendar: Sequence[str], a: dict[str, np.ndarray]) -> list[dict[str, Any]]:
    """Completed sessions with a finite positive close, OHLC scaled to the total-return adjusted basis. A session
    whose open, high, low, volume or adjustment factor had to be filled in is marked `filled` (implementation audit
    r1 A6): the bar's shape is then partly made up and the metadata says so."""
    rows = []
    for i, day in enumerate(calendar):
        c, adj = float(a["c"][i]), float(a["adj"][i])
        if not (math.isfinite(c) and c > 0):
            continue
        has_adj = math.isfinite(adj) and adj > 0
        k = adj / c if has_adj else 1.0
        vals = [float(a[f][i]) for f in ("o", "h", "l")]
        o, h, l = (v * k if math.isfinite(v) and v > 0 else c * k for v in vals)
        v = float(a["v"][i])
        filled = not has_adj or any(not (math.isfinite(x) and x > 0) for x in vals) or not (math.isfinite(v) and v >= 0)
        rows.append({"day": day, "o": o, "h": max(h, o, c * k), "l": min(l, o, c * k), "c": c * k,
                     "v": v if math.isfinite(v) and v >= 0 else 0.0, "filled": filled})
    return rows


def aggregate(rows: Sequence[dict[str, Any]], period: str, decision_day: str) -> list[dict[str, Any]]:
    """Bars of the period; every bar carries its last actual session and whether the period had ended."""
    if period not in PERIODS:
        raise ChartError(f"PERIOD_INVALID: {period}")
    out: list[dict[str, Any]] = []
    for r in rows:
        key = _period_key(r["day"], period)
        if out and out[-1]["key"] == key:
            b = out[-1]
            b.update(h=max(b["h"], r["h"]), l=min(b["l"], r["l"]), c=r["c"], v=b["v"] + r["v"], last_day=r["day"],
                     filled=b["filled"] or bool(r.get("filled")))
        else:
            out.append({"key": key, "first_day": r["day"], "last_day": r["day"], "o": r["o"], "h": r["h"],
                        "l": r["l"], "c": r["c"], "v": r["v"], "filled": bool(r.get("filled"))})
    following = _period_key(next_session(decision_day), period)
    for b in out:
        b["complete"] = period == "daily" or b["key"] != following
        del b["key"]
    return out


def _sma(values: list[float], n: int) -> list[float | None]:
    out: list[float | None] = []
    for i in range(len(values)):
        out.append(sum(values[i - n + 1:i + 1]) / n if i + 1 >= n else None)
    return out


def _text(img: np.ndarray, x: int, y: int, s: str, color: tuple[int, int, int], scale: int = 2) -> None:
    for ch in s.upper():
        rows = _FONT.get(ch, _FONT[" "]).split()
        for r, bits in enumerate(rows):
            for c, bit in enumerate(bits):
                if bit == "1":
                    img[y + r * scale:y + (r + 1) * scale, x + c * scale:x + (c + 1) * scale] = color
        x += 6 * scale


def _line(img: np.ndarray, x0: int, y0: int, x1: int, y1: int, color: tuple[int, int, int]) -> None:
    n = max(abs(x1 - x0), abs(y1 - y0), 1)
    xs = np.rint(np.linspace(x0, x1, n + 1)).astype(int)
    ys = np.rint(np.linspace(y0, y1, n + 1)).astype(int)
    ok = (xs >= 0) & (xs < W) & (ys >= 0) & (ys < H)
    img[ys[ok], xs[ok]] = color


def render(ticker: str, period: str, bars: Sequence[dict[str, Any]]) -> bytes:
    if not bars:
        raise ChartError("NO_BARS")
    img = np.empty((H, W, 3), dtype=np.uint8)
    img[:] = BG
    n = len(bars)
    lo = min(b["l"] for b in bars)
    hi = max(b["h"] for b in bars)
    if hi <= lo:
        hi, lo = hi * 1.01 + 1e-9, lo * 0.99
    vmax = max(b["v"] for b in bars) or 1.0
    step = (RIGHT - LEFT) / n
    half = max(int(step * 0.35), 1)

    def py(p: float) -> int:
        return int(round(PRICE_BOTTOM - (p - lo) / (hi - lo) * (PRICE_BOTTOM - TOP)))
    for k in range(5):
        y = TOP + k * (PRICE_BOTTOM - TOP) // 4
        img[y, LEFT:RIGHT] = GRID
    img[VOL_TOP - 1, LEFT:RIGHT] = GRID
    for i, b in enumerate(bars):
        x = int(LEFT + (i + 0.5) * step)
        color = UP if b["c"] >= b["o"] else DOWN
        img[py(b["h"]):py(b["l"]) + 1, x] = color
        top, bot = sorted((py(b["o"]), py(b["c"])))
        img[top:bot + 1, max(x - half, LEFT):min(x + half + 1, RIGHT)] = color
        vh = int(round(b["v"] / vmax * (BOTTOM - VOL_TOP)))
        img[BOTTOM - vh:BOTTOM, max(x - half, LEFT):min(x + half + 1, RIGHT)] = color
        if not b["complete"]:                                    # incomplete bar: framed by two marker lines
            img[TOP:BOTTOM, max(x - half - 2, LEFT)] = MARK
            img[TOP:BOTTOM, min(x + half + 2, RIGHT - 1)] = MARK
    closes = [b["c"] for b in bars]
    for n_ma, color in ((20, MA20), (50, MA50)):
        ma = _sma(closes, n_ma)
        pts = [(int(LEFT + (i + 0.5) * step), py(v)) for i, v in enumerate(ma) if v is not None]
        for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
            _line(img, x0, y0, x1, y1, color)
    last = bars[-1]
    label = f"{ticker} {period} {n} BARS LAST {last['last_day']}" + ("" if last["complete"] else " INCOMPLETE")
    _text(img, LEFT, 8, label, TEXT)
    _text(img, RIGHT - 6 * 2 * 10, 8, "MA20", MA20)
    _text(img, RIGHT - 6 * 2 * 5, 8, "MA50", MA50)
    _text(img, LEFT, TOP + 4, f"H {hi:.2f}", TEXT)
    _text(img, LEFT, PRICE_BOTTOM - 18, f"L {lo:.2f}", TEXT)
    return png_bytes(img)


def chart(ticker: str, calendar: Sequence[str], arrays: dict[str, np.ndarray], *, period: str, bars: int,
          decision_day: str) -> tuple[bytes, dict[str, Any]]:
    """PNG bytes and the metadata the evidence binds (every aggregated bar is recomputable from the panel)."""
    if not isinstance(bars, int) or not 1 <= bars <= MAX_BARS:
        raise ChartError(f"BARS_INVALID: 1..{MAX_BARS}")
    seen = visible.arrays(calendar, arrays, decision_day)
    rows = daily_rows(calendar[:len(seen["c"])], seen)
    if not rows:
        raise ChartError("NO_BARS")
    agg = aggregate(rows, period, decision_day)[-bars:]
    png = render(ticker, period, agg)
    meta = {"ticker": ticker, "period": period, "bars": len(agg), "adjusted": "total_return",
            "first_day": agg[0]["first_day"], "last_day": agg[-1]["last_day"], "complete": agg[-1]["complete"],
            "filled_bars": sum(1 for b in agg if b["filled"]),
            "last_bars": [{k: (round(v, 6) if isinstance(v, float) else v) for k, v in b.items()} for b in agg[-5:]],
            "png_bytes": len(png), "zlib": zlib.ZLIB_VERSION}
    return png, meta

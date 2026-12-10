"""Accepted-input tape of an official v2 account (design harness-v2-hardening.md D4).

The official account never re-fetches history to replay itself: data revisions (a late bar, a dividend that rescales
adj_close, a filing listed late, a revised volume) would otherwise make a recorded session unreproducible and the
breaker would demote a sound strategy. The tape is the baseline panel accepted when the book was created plus, for
every recorded session, the one row the fresh panel showed that night. History already on the tape is never revised;
fresh revisions of it are only counted in the day's notes. Its fingerprint is written into every day record.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import numpy as np

from product.harness.data import FIELDS, Panel, compute_events


class TapeError(RuntimeError):
    pass


def _empty(T: int) -> dict[str, np.ndarray]:
    a = {f: np.full(T, np.nan) for f in FIELDS}
    a["div"][:] = 0.0
    a["split"][:] = 1.0
    return a


def _valid(a: dict[str, np.ndarray], k: int) -> bool:
    c, o = a["c"][k], a["o"][k]
    return bool(np.isfinite(c) and c > 0 and np.isfinite(o) and o > 0)


BASIS_TOL = 0.05                     # a common factor beyond this between fresh and tape history: a different basis
BASIS_AGREE = 0.01                   # ... when the last common sessions agree on it within this (not one bad bar)
BASIS_SESSIONS = 5


def basis_shift(old: dict[str, np.ndarray], fr: dict[str, np.ndarray], n: int) -> float | None:
    """The common price factor tape/fresh over the last common valid sessions when they agree on one beyond
    BASIS_TOL (a split or another per-share change the fresh panel applies differently), else None. A single
    revised bar does not agree with its neighbours and is ignored (history on the tape is never revised)."""
    ks = [k for k in range(n - 1, -1, -1) if _valid(old, k) and _valid(fr, k)][:BASIS_SESSIONS]
    if not ks:
        return None
    r = sorted(float(old["c"][k] / fr["c"][k]) for k in ks)
    med = r[len(r) // 2]
    if abs(med - 1.0) <= BASIS_TOL:
        return None
    return med if all(abs(x / med - 1.0) <= BASIS_AGREE for x in r) else None


def append_day(tape: Panel, fresh: Panel, day: str, must: frozenset[str] | set[str] = frozenset()
               ) -> tuple[Panel, dict[str, Any]]:
    """The tape through the previous session plus `fresh` (a panel through `day`) -> the tape through `day`.

    Per ticker, the fresh row must be on the tape's basis: forward panels are fetched as traded on the day
    (product/arena_v2/forward.py), so a fresh history that differs from the tape by one common factor over its last
    sessions means an unexplained per-share change; nothing is rescaled, the name gets no bar that session (a must
    name makes the session not ready). A single revised bar is ignored. adj_close is chained
    from the last tape session with a finite value. `notes["problems"]` lists what makes the session not ready for a
    name in `must` (required ETFs and every name the account holds, queues or hedges): no reference session, an
    unchainable total-return ratio, or a new unparsed corporate action. Other names get an empty row instead."""
    n = len(tape.calendar)
    if not fresh.calendar or fresh.calendar[-1] != day:
        raise TapeError(f"TAPE_FRESH_END: the fresh panel ends {fresh.calendar[-1] if fresh.calendar else None}")
    i = len(fresh.calendar) - 1
    if i != n or fresh.calendar[:n] != tape.calendar:
        raise TapeError(f"TAPE_CALENDAR: {day} is not the session after {tape.calendar[-1]}")
    unparsed_new = sorted(set(fresh.meta.get("corporate_action_unparsed", [])) - tape.unparsed)
    notes: dict[str, Any] = {"revised_bars": 0, "late_filings": 0, "new_tickers": [], "adj_unchained": [],
                             "basis_shift": {}, "unparsed_new": unparsed_new, "dropped": [], "problems": []}
    data: dict[str, dict[str, np.ndarray]] = {}
    for t in sorted(set(tape.data) | set(fresh.data)):
        old = tape.data.get(t)
        if old is None:
            old = _empty(n)
            notes["new_tickers"].append(t)
        fr = fresh.data.get(t)
        row = {f: float("nan") for f in FIELDS} | {"div": 0.0, "split": 1.0}
        if fr is not None and t in unparsed_new:
            if t in must:
                notes["problems"].append(f"CORPORATE_ACTION_UNPARSED: {t}")
            notes["dropped"].append(t)
        elif fr is not None:
            for f in ("o", "h", "l", "c", "v", "div", "split"):
                row[f] = float(fr[f][i])
            lo = max(0, n - 5)
            for f in ("o", "h", "l", "c", "adj"):
                same = (old[f][lo:n] == fr[f][lo:n]) | (np.isnan(old[f][lo:n]) & np.isnan(fr[f][lo:n]))
                notes["revised_bars"] += int((~same).sum())
            ref = next((k for k in range(n - 1, -1, -1) if _valid(old, k) and _valid(fr, k)), None)
            has_bar = bool(np.isfinite(row["c"]) and row["c"] > 0)
            if ref is None and t not in notes["new_tickers"] and has_bar and t in must:
                notes["problems"].append(f"PRICE_BASIS_UNKNOWN: {t}")
            shift = basis_shift(old, fr, n) if ref is not None else None
            if shift is not None:                 # never rescaled (Gemini r2 #3): a must name waits, others go empty
                notes["basis_shift"][t] = round(shift, 6)
                if t in must:
                    notes["problems"].append(f"PRICE_BASIS_CHANGED: {t} x{shift:.4f}")
                row = {f: float("nan") for f in FIELDS} | {"div": 0.0, "split": 1.0}
                notes["dropped"].append(t)
                data[t] = {f: np.append(old[f], row[f]) for f in FIELDS}
                continue
            prev = next((k for k in range(n - 1, -1, -1) if _valid(old, k) and np.isfinite(old["adj"][k])), None)
            if prev is None:
                row["adj"] = float(fr["adj"][i])                 # first bar of the ticker: its own scale
            elif np.isfinite(fr["adj"][i]) and np.isfinite(fr["adj"][prev]) and fr["adj"][prev] > 0:
                row["adj"] = float(old["adj"][prev] * (fr["adj"][i] / fr["adj"][prev]))
            elif has_bar:
                notes["adj_unchained"].append(t)                  # no total-return ratio for this session
                if t in must:
                    notes["problems"].append(f"ADJ_UNCHAINED: {t}")
        data[t] = {f: np.append(old[f], row[f]) for f in FIELDS}
    cal = tape.calendar + [day]
    early = set(tape.early_closes) | ({day} if day in fresh.early_closes else set())
    filings: dict[str, list[str]] = {}
    for t in sorted(set(tape.filings) | set(fresh.filings)):
        have = list(tape.filings.get(t, []))
        seen = set(have)
        for stamp in fresh.filings.get(t, []):
            if stamp in seen or stamp[:10] > day:
                continue
            ev = compute_events(cal, [stamp], early)
            if ev and ev[0][3] < n:                               # would change a session already recorded
                notes["late_filings"] += 1
                continue
            have.append(stamp)
            seen.add(stamp)
        filings[t] = sorted(have)
    sector = dict(tape.sector)
    for t in notes["new_tickers"]:
        sector[t] = fresh.sector.get(t, "SPY")
    meta = dict(tape.meta, tape_end=day)
    out = Panel(cal, data, sector, set(tape.etfs) | set(fresh.etfs), filings, early, tape.role, meta)
    return out, notes


class TapeStore:
    """tape.npz holds the tape through the last recorded session. A new session is written to tape.next.npz first,
    then its day record is appended, then tape.next.npz replaces tape.npz; load() recovers from an interruption
    between the two by the fingerprint the last day record names."""

    def __init__(self, directory: Path):
        self.dir = Path(directory)
        self.cur, self.nxt = self.dir / "tape.npz", self.dir / "tape.next.npz"

    def _write(self, path: Path, panel: Panel) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as fh:
            fh.write(panel.to_bytes())
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    def write_base(self, panel: Panel) -> None:
        self._write(self.cur, panel)

    def write_next(self, panel: Panel) -> None:
        self._write(self.nxt, panel)

    def commit(self) -> None:
        os.replace(self.nxt, self.cur)

    def load(self, expected_sha256: str) -> Panel:
        for path in (self.cur, self.nxt):
            if path.exists():
                try:
                    panel = Panel.from_bytes(path.read_bytes())
                except Exception:                         # noqa: BLE001 - an undecodable file: try the other one
                    continue
                if panel.fingerprint() == expected_sha256:
                    if path == self.nxt:
                        os.replace(self.nxt, self.cur)
                    return panel
        raise TapeError("TAPE_MISMATCH: no stored tape has the fingerprint of the last recorded session")

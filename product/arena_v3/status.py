"""Append-only hash-chained ledger, per-route-day terminal status book (status/v1) and anchors."""

from __future__ import annotations

import fcntl
import json
import os
import re
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena_v3.store import canonical, sha256_hex

GENESIS = "0" * 64
TERMINAL = ("OK", "DATA_NOT_READY", "MODEL_FAILED", "LATE", "MISSED", "BUDGET_PAUSED", "VALIDATION_FAILED")
_NAME = re.compile(r"[A-Za-z0-9._-]+")


class LedgerError(RuntimeError):
    """Ledger integrity or usage failure."""


class AnchorError(RuntimeError):
    """Anchor mismatch (fork) or bad name."""


class ChainLedger:
    """Append-only JSONL; each record carries seq and prev_sha256 (digest of previous line)."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def _lines(self) -> list[bytes]:
        """Read and verify; return raw lines without newlines."""
        if not self.path.exists():
            return []
        data = self.path.read_bytes()
        if not data:
            return []
        if not data.endswith(b"\n"):
            raise LedgerError("LEDGER_TORN_TAIL")
        lines = data[:-1].split(b"\n")
        prev = GENESIS
        for i, line in enumerate(lines, 1):
            try:
                rec = json.loads(line.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise LedgerError(f"LEDGER_UNPARSABLE: line {i}") from None
            if not isinstance(rec, dict) or rec.get("seq") != i:
                raise LedgerError(f"LEDGER_SEQ_BROKEN: line {i}")
            if rec.get("prev_sha256") != prev:
                raise LedgerError(f"LEDGER_CHAIN_BROKEN: seq {i}")
            prev = sha256_hex(line)
        return lines

    def verify(self) -> None:
        self._lines()

    def lines(self) -> list[bytes]:
        """The verified raw lines (without newlines): the exact bytes a caller can compare."""
        return self._lines()

    def records(self) -> list[dict]:
        return [json.loads(x) for x in self._lines()]

    def head(self) -> tuple[int, str]:
        lines = self._lines()
        return (len(lines), sha256_hex(lines[-1])) if lines else (0, GENESIS)

    def digest_at(self, n: int) -> str:
        if n == 0:
            return GENESIS
        lines = self._lines()
        if not 1 <= n <= len(lines):
            raise LedgerError(f"LEDGER_NO_SUCH_SEQ: {n}")
        return sha256_hex(lines[n - 1])

    def append(self, body: dict) -> dict:
        return self.append_with(lambda _records: body)  # type: ignore[return-value]

    def append_with(self, decide: Callable[[list[dict]], dict | None]) -> dict | None:
        """One critical section: verify, read, let `decide(records)` choose the body (None = append nothing), append
        and fsync, all under the ledger's exclusive lock, so a check and the write it depends on cannot interleave
        with another process."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path.with_name(self.path.name + ".lock"), "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                lines = self._lines()
                body = decide([json.loads(x) for x in lines])
                if body is None:
                    return None
                if "seq" in body or "prev_sha256" in body:
                    raise LedgerError("LEDGER_RESERVED_KEY: seq/prev_sha256")
                rec = {**body, "seq": len(lines) + 1, "prev_sha256": sha256_hex(lines[-1]) if lines else GENESIS}
                line = canonical(rec)
                with open(self.path, "ab") as f:
                    f.write(line + b"\n")
                    f.flush()
                    os.fsync(f.fileno())
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
        return {**rec, "sha256": sha256_hex(line)}


class StatusBook:
    """status/v1 rows over a ChainLedger; one terminal state per (experiment, route, version, day)."""

    def __init__(self, path: Path) -> None:
        self.ledger = ChainLedger(path)

    @staticmethod
    def _key(r: Mapping[str, Any]) -> tuple:
        return (r.get("experiment_version"), r.get("route"), r.get("route_version"), r.get("decision_day"))

    def _terminals(self, records: list[dict], key: tuple) -> list[dict]:
        return [r for r in records if r.get("kind") == "terminal" and self._key(r) == key]

    def terminal(self, experiment_version: str, route: str, route_version: str, decision_day: str) -> dict | None:
        """The key's terminal row; two terminals for one key are an integrity failure, never resolved by order."""
        found = self._terminals(self.ledger.records(), (experiment_version, route, route_version, decision_day))
        if len(found) > 1:
            raise LedgerError(f"STATUS_DUPLICATE_TERMINAL: {decision_day}")
        return found[0] if found else None

    def _row(self, kind: str, ev: str, route: str, rv: str, day: str, at: str, detail: dict | None) -> dict:
        return {"schema": "status/v1", "kind": kind, "experiment_version": ev, "route": route,
                "route_version": rv, "decision_day": day, "detail": dict(detail or {}), "at": at}

    def set_terminal(self, experiment_version: str, route: str, route_version: str, decision_day: str,
                     state: str, *, at: str, detail: dict | None = None) -> dict:
        """The check for an existing terminal and the append happen in one locked section (astra impl r1 B3)."""
        if state not in TERMINAL:
            raise LedgerError(f"STATUS_BAD_STATE: {state!r}")
        key = (experiment_version, route, route_version, decision_day)
        existing: list[dict] = []

        def decide(records: list[dict]) -> dict:
            found = self._terminals(records, key)
            if len(found) > 1:
                raise LedgerError(f"STATUS_DUPLICATE_TERMINAL: {decision_day}")
            if found:
                existing.append(found[0])
                row = self._row("event", experiment_version, route, route_version, decision_day, at,
                                {"requested": state, "existing": found[0]["state"], **(detail or {})})
                row["event"] = "DUPLICATE_TERMINAL"
                return row
            row = self._row("terminal", experiment_version, route, route_version, decision_day, at, detail)
            row["state"] = state
            return row
        out = self.ledger.append_with(decide)
        return existing[0] if existing else out  # type: ignore[return-value]

    def terminal_row(self, experiment_version: str, route: str, route_version: str, decision_day: str, state: str,
                     *, at: str, detail: dict | None = None) -> dict:
        """The exact row set_terminal would append (a host can record it as a pending intent first)."""
        if state not in TERMINAL:
            raise LedgerError(f"STATUS_BAD_STATE: {state!r}")
        row = self._row("terminal", experiment_version, route, route_version, decision_day, at, detail)
        row["state"] = state
        return row

    def event_row(self, experiment_version: str, route: str, route_version: str, decision_day: str, event: str,
                  *, at: str, detail: dict | None = None) -> dict:
        row = self._row("event", experiment_version, route, route_version, decision_day, at, detail)
        row["event"] = event
        return row

    def append_terminal_row(self, row: Mapping[str, Any]) -> dict:
        """Append a prepared terminal row only if its key has no terminal yet (checked in the same locked section)."""
        key = self._key(row)

        def decide(records: list[dict]) -> dict:
            if self._terminals(records, key):
                raise LedgerError(f"STATUS_DUPLICATE_TERMINAL: {row.get('decision_day')}")
            return dict(row)
        return self.ledger.append_with(decide)  # type: ignore[return-value]

    def event(self, experiment_version: str, route: str, route_version: str, decision_day: str,
              event: str, *, at: str, detail: dict | None = None) -> dict:
        row = self._row("event", experiment_version, route, route_version, decision_day, at, detail)
        row["event"] = event
        return self.ledger.append(row)

    def coverage(self, expected_days: list[str], experiment_version: str, route: str, route_version: str) -> dict:
        """Denominator = every expected day; a day with two terminals stops the reading (integrity failure)."""
        records = self.ledger.records()
        by_state: dict[str, int] = {}
        missing = []
        for d in expected_days:
            found = self._terminals(records, (experiment_version, route, route_version, d))
            if len(found) > 1:
                raise LedgerError(f"STATUS_DUPLICATE_TERMINAL: {d}")
            if not found:
                missing.append(d)
            else:
                by_state[found[0]["state"]] = by_state.get(found[0]["state"], 0) + 1
        return {"expected": len(expected_days), "by_state": by_state, "missing": missing}


class Anchors:
    """Per-experiment anchor of ledger (n, head) pairs, detecting truncation or rewrite."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[2] / ".local" / "v3" / "anchors"

    def _file(self, experiment: str) -> Path:
        if not isinstance(experiment, str) or not _NAME.fullmatch(experiment):
            raise AnchorError(f"ANCHOR_BAD_NAME: {experiment!r}")
        return self.root / f"{experiment}.json"

    def read(self, experiment: str) -> dict | None:
        f = self._file(experiment)
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

    # a pending intent: the exact rows a host is about to append, written before the appends and removed after the
    # anchor moves, so an interrupted transaction can be told from rows that appeared otherwise (astra impl r2 N2)
    def _pending_file(self, experiment: str) -> Path:
        return self._file(experiment).with_name(f"{experiment}.pending.json")

    def get_pending(self, experiment: str) -> dict | None:
        f = self._pending_file(experiment)
        return json.loads(f.read_text(encoding="utf-8")) if f.exists() else None

    def set_pending(self, experiment: str, intent: Mapping[str, Any]) -> None:
        f = self._pending_file(experiment)
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f".{f.name}.{os.getpid()}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(canonical(dict(intent)) + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, f)

    def clear_pending(self, experiment: str) -> None:
        f = self._pending_file(experiment)
        if f.exists():
            f.unlink()

    def check(self, experiment: str, ledgers: Mapping[str, ChainLedger]) -> dict:
        f = self._file(experiment)
        if not f.exists():
            return {"ok": True, "new": True, "ahead": {}}
        anchored = json.loads(f.read_text(encoding="utf-8"))["ledgers"]
        ahead: dict[str, int] = {}
        for name, a in anchored.items():
            led = ledgers.get(name)
            try:
                if led is None or led.head()[0] < a["n"] or led.digest_at(a["n"]) != a["head"]:
                    raise AnchorError(f"ANCHOR_FORK: {name}")
                if led.head()[0] > a["n"]:
                    ahead[name] = led.head()[0] - a["n"]
            except LedgerError:
                raise AnchorError(f"ANCHOR_FORK: {name}") from None
        for name, led in ledgers.items():
            if name not in anchored and led.head()[0] > 0:
                ahead[name] = led.head()[0]
        return {"ok": True, "new": False, "ahead": ahead}

    def write(self, experiment: str, ledgers: Mapping[str, ChainLedger], *, at: str) -> dict:
        self.check(experiment, ledgers)
        f = self._file(experiment)
        doc = {"experiment": experiment, "at": at,
               "ledgers": {k: {"n": (h := v.head())[0], "head": h[1]} for k, v in ledgers.items()}}
        f.parent.mkdir(parents=True, exist_ok=True)
        tmp = f.with_name(f".{f.name}.{os.getpid()}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(canonical(doc) + b"\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, f)
        return doc


def same_rows(a: Any, b: Any) -> bool:
    """Exact equality of rows as canonical bytes: `true` is not `1` (implementation audit confirmation-2 A2)."""
    return canonical(a) == canonical(b)


class ProtectedLedger:
    """A shared append-only registry (rehearsal plans, live assignments, isolation probes; implementation audit
    confirmation C4): every row one transaction (pending intent, append, anchor), recovery completes only the exact
    pending row, any other unanchored tail stops everything, and reads see the anchored prefix only."""

    def __init__(self, path: Path, anchors: "Anchors", name: str) -> None:
        self.ledger, self.anchors, self.name = ChainLedger(path), anchors, name

    def _anchored(self) -> int:
        self.anchors.check(self.name, {"rows": self.ledger})
        return ((self.anchors.read(self.name) or {}).get("ledgers", {}).get("rows", {}) or {}).get("n", 0)

    def lock(self):
        from contextlib import contextmanager

        @contextmanager
        def cm():
            self.ledger.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.ledger.path.with_name(self.ledger.path.name + ".registry.lock"), "a") as fh:
                fcntl.flock(fh, fcntl.LOCK_EX)
                try:
                    self._recover()
                    yield
                finally:
                    fcntl.flock(fh, fcntl.LOCK_UN)
        return cm()

    def _recover(self) -> None:
        n = self._anchored()
        tail = self.ledger.records()[n:]
        pending = self.anchors.get_pending(self.name)
        if not tail:
            if pending:
                self.anchors.clear_pending(self.name)
            return
        want = (pending or {}).get("row")
        got = [{k: v for k, v in r.items() if k not in ("seq", "prev_sha256")} for r in tail]
        if want is None or not same_rows(got, [want]):
            raise AnchorError(f"TAIL_NOT_PENDING: {self.name}")
        self.anchors.write(self.name, {"rows": self.ledger}, at=str(want.get("at", "")))
        self.anchors.clear_pending(self.name)

    def rows(self) -> list[dict]:
        with self.lock():
            n = self._anchored()
            return self.ledger.records()[:n]

    def append(self, body: dict, *, unless: Callable[[list[dict]], bool] | None = None) -> dict | None:
        """Append `body` in one transaction, unless `unless(anchored rows)` says it is already there."""
        with self.lock():
            if unless is not None and unless(self.ledger.records()):
                return None
            self.anchors.set_pending(self.name, {"row": body})
            row = self.ledger.append(body)
            self.anchors.write(self.name, {"rows": self.ledger}, at=str(body.get("at", "")))
            self.anchors.clear_pending(self.name)
            return row

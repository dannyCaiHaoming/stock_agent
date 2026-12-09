"""Append-only experiment registry with a hash chain and a trusted anchor (frozen). Design: harness-core.md 3.9.

Every line is one JSON object: seq (1, 2, ...), ts (UTC), kind, gate_version, prev_sha256 (SHA-256 of the previous
line's bytes; 64 zeros for the first) and the kind's body. Writers hold a file lock around check + append + anchor.
The multiple-testing N of a gate version is the number of distinct trial digests registered under it (counted at
registration, so aborted trials count too; re-running the same digest does not add).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator, Protocol

REPO = Path(__file__).resolve().parents[2]
DEFAULT_PATH = REPO / "evals" / "harness" / "registry.jsonl"
ZERO = "0" * 64
KINDS = ("hypothesis", "dev_eval", "mechanism_review", "batch_seal", "holdout_reservation", "holdout_result",
         "promotion", "demotion", "allocation", "note")
REQUIRED = {
    "hypothesis": ("trial_id", "strategy_id", "version", "family", "spec_sha256", "plugin_sha256", "mechanism_class",
                   "change_reason", "trial_digests"),
    "dev_eval": ("trial_id", "impl_sha256", "panel_fingerprint", "metrics", "gate", "run_id", "params_table_sha256"),
    "mechanism_review": ("trial_id", "reviewer", "verdict", "report", "report_sha256"),
    "batch_seal": ("batch_no", "slice", "candidates", "inputs_sha256"),
    "holdout_reservation": ("batch_no", "slice", "inputs_sha256"),
    "holdout_result": ("batch_no", "slice", "inputs_sha256", "results"),
    "promotion": ("trial_id", "batch_no", "spec_sha256", "plugin_sha256", "params_table_sha256"),
    "demotion": ("trial_id", "reason"),
    "allocation": ("stratum", "count", "tickers"),
    "note": ("text",),
}


class RegistryError(ValueError):
    """Message starts with an upper-case code."""


class Anchor(Protocol):
    def check(self, lines: list[bytes]) -> None: ...
    def update(self, seq: int, line_sha256: str) -> None: ...


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def trial_digest(spec_sha: str, plugin_sha: str, combo: dict, panel_fp: str, gate_version: str) -> str:
    return sha256(f"{spec_sha}|{plugin_sha}|{json.dumps(combo, sort_keys=True)}|{panel_fp}|{gate_version}".encode())


class Registry:
    def __init__(self, path: Path | str = DEFAULT_PATH, anchor: Anchor | None = None):
        self.path = Path(path)
        self.anchor = anchor

    def lines(self) -> list[bytes]:
        if not self.path.exists():
            return []
        raw = self.path.read_bytes()
        if raw and not raw.endswith(b"\n"):
            raise RegistryError("REGISTRY_CHAIN_BROKEN: last line is not terminated")
        return [line for line in raw.split(b"\n") if line]

    def entries(self) -> list[dict[str, Any]]:
        out, prev = [], ZERO
        for n, line in enumerate(self.lines(), 1):
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RegistryError(f"REGISTRY_CHAIN_BROKEN: line {n} is not JSON") from exc
            if row.get("seq") != n or row.get("prev_sha256") != prev or row.get("kind") not in KINDS:
                raise RegistryError(f"REGISTRY_CHAIN_BROKEN: line {n}")
            out.append(row)
            prev = sha256(line)
        return out

    def find(self, kind: str, **match: Any) -> list[dict[str, Any]]:
        return [e for e in self.entries() if e["kind"] == kind and all(e.get(k) == v for k, v in match.items())]

    def trial_digests(self, gate_version: str) -> set[str]:
        out: set[str] = set()
        for e in self.entries():
            if e["kind"] == "hypothesis" and e["gate_version"] == gate_version:
                out |= set(e["trial_digests"])
        return out

    def trials(self, gate_version: str) -> int:
        return len(self.trial_digests(gate_version))

    def monthly_srs(self, gate_version: str) -> list[float]:
        return list(self.sr_by_digest(gate_version).values())

    def sr_by_digest(self, gate_version: str) -> dict[str, float]:
        seen: dict[str, float] = {}
        for e in self.entries():
            if e["kind"] == "dev_eval" and e["gate_version"] == gate_version:
                for digest, sr in (e["metrics"].get("combo_monthly_sr_by_digest") or {}).items():
                    if sr is not None:
                        seen[digest] = float(sr)
        return seen

    def next_trial_id(self) -> str:
        return f"T{sum(1 for e in self.entries() if e['kind'] == 'hypothesis') + 1:04d}"

    @contextmanager
    def locked(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(self.path.name + ".lock")
        if self.path.resolve().is_relative_to(REPO / "evals"):
            lock_path = REPO / ".local" / "harness" / "locks" / (self.path.name + ".lock")
            lock_path.parent.mkdir(parents=True, exist_ok=True)
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                self._catch_up_anchor()
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _catch_up_anchor(self) -> None:
        """Inside the lock: an append that was interrupted before its anchor write leaves the registry one or more
        valid lines ahead of the anchor; check the chain and the anchored line, then move the anchor forward."""
        if self.anchor is None or not self.path.exists():
            return
        lines = self.lines()
        cur = self.anchor.read()
        if cur is None or cur[0] >= len(lines):
            return
        self.entries()                  # chain check
        self.anchor.check(lines)        # the anchored line is still there, unchanged
        self.anchor.update(len(lines), hashlib.sha256(lines[-1]).hexdigest())

    def _append_unlocked(self, kind: str, gate_version: str, body: dict[str, Any]) -> dict[str, Any]:
        if kind not in KINDS:
            raise RegistryError(f"REGISTRY_KIND: {kind!r}")
        missing = [k for k in REQUIRED[kind] if k not in body]
        if missing:
            raise RegistryError(f"REGISTRY_FIELDS: {kind} needs {missing}")
        if {"seq", "ts", "kind", "gate_version", "prev_sha256"} & set(body):
            raise RegistryError("REGISTRY_FIELDS: reserved keys")
        lines = self.lines()
        self.entries()
        if self.anchor is not None:
            self.anchor.check(lines)
        row = {"seq": len(lines) + 1, "ts": _now(), "kind": kind, "gate_version": gate_version,
               "prev_sha256": sha256(lines[-1]) if lines else ZERO, **body}
        raw = json.dumps(row, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode() + b"\n"
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        with os.fdopen(fd, "ab") as handle:
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if self.anchor is not None:
            self.anchor.update(row["seq"], sha256(raw[:-1]))
        return row

    def append(self, kind: str, gate_version: str, body: dict[str, Any]) -> dict[str, Any]:
        with self.locked():
            return self._append_unlocked(kind, gate_version, body)

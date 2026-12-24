"""Server lifecycle: lock, release, heartbeat and the attempt state machine (design harness-v3-mission.md §3.1;
second-round N3, N4).

The server and the launcher share only files in the attempt's run directory:
- `host-log.jsonl` (server writes): one `instance` row per server start — instance id, one-time challenge, attempt,
  registered tool names, parameter-schema digest and implementation digest;
- `release.json` (launcher writes once, atomically): attempt, instance, challenge, verified configuration digest;
  the server accepts it only for its own instance and challenge, and consumes it by renaming it away;
- `heartbeat.json` (launcher rewrites): launcher pid, attempt, monotonic sequence, host time; the server refuses every
  call when it is older than 5 seconds, the launcher process is gone, or `revoked` exists.
The model has no file tools and no MCP tool that writes files, so it cannot forge any of them.
"""

from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena_v3.status import ChainLedger
from product.arena_v3.store import canonical, sha256_hex

LOCKED, INPUT_REQUIRED, INPUT_GENERATING, ACTIVE = "LOCKED", "INPUT_REQUIRED", "INPUT_GENERATING", "ACTIVE"
SUBMIT_PENDING, SUBMITTED, CLOSED_FAILED = "SUBMIT_PENDING", "SUBMITTED", "CLOSED_FAILED"
HEARTBEAT_MAX_AGE = 5.0
INPUT_TOOL, SUBMIT_TOOL = "get_mission_input", "submit_decision"


class GateError(RuntimeError):
    """A refused call; the message starts with the code returned to the model."""


def iso(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse(text: str) -> datetime:
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%S.%fZ").replace(tzinfo=UTC)


def write_atomic(path: Path, obj: Any) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    tmp.write_bytes(canonical(obj))
    os.replace(tmp, path)


def pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def write_release(rundir: Path, *, attempt_id: str, instance_id: str, challenge: str, config_sha256: str) -> None:
    write_atomic(Path(rundir) / "release.json", {"attempt_id": attempt_id, "instance_id": instance_id,
                                                 "challenge": challenge, "config_sha256": config_sha256})


def write_heartbeat(rundir: Path, *, attempt_id: str, launcher_pid: int, seq: int, at: datetime) -> None:
    write_atomic(Path(rundir) / "heartbeat.json", {"attempt_id": attempt_id, "launcher_pid": launcher_pid,
                                                   "seq": seq, "at": iso(at)})


def revoke(rundir: Path) -> None:
    (Path(rundir) / "revoked").write_text("revoked\n")


def instances(rundir: Path) -> list[dict]:
    return [r for r in ChainLedger(Path(rundir) / "host-log.jsonl").records() if r.get("event") == "instance"]


class Lifecycle:
    def __init__(self, rundir: Path, *, attempt_id: str, config_sha256: str, tools: list[str], schema_sha256: str,
                 impl_sha256: str, now: Callable[[], datetime] = lambda: datetime.now(UTC),
                 alive: Callable[[int], bool] = pid_alive):
        self.root = Path(rundir)
        self.attempt_id, self.config_sha256 = attempt_id, config_sha256
        self.now, self.alive = now, alive
        self.instance_id = secrets.token_hex(16)
        self.challenge = secrets.token_hex(16)
        self.state = LOCKED
        self.reason: str | None = None
        self.frozen: dict | None = None
        self.receipt: dict | None = None
        self._last_seq = -1
        self._lock = threading.Lock()
        self.log = ChainLedger(self.root / "host-log.jsonl")
        self.log.append({"event": "instance", "instance_id": self.instance_id, "challenge": self.challenge,
                         "attempt_id": attempt_id, "pid": os.getpid(), "tools": sorted(tools),
                         "schema_sha256": schema_sha256, "impl_sha256": impl_sha256, "at": iso(now())})

    # ------------------------------------------------------------ checks (call with the lock held)
    def _consume_release(self) -> bool:
        p = self.root / "release.json"
        try:
            rec = json.loads(p.read_bytes())
        except (OSError, ValueError):
            return False
        want = {"attempt_id": self.attempt_id, "instance_id": self.instance_id, "challenge": self.challenge,
                "config_sha256": self.config_sha256}
        if not isinstance(rec, dict) or rec != want:
            return False
        try:
            os.rename(p, self.root / f"release.consumed-{self.instance_id}.json")
        except OSError:
            return False
        self.log.append({"event": "released", "instance_id": self.instance_id, "at": iso(self.now())})
        return True

    def _liveness(self) -> str | None:
        if (self.root / "revoked").exists():
            return "REVOKED"
        try:
            hb = json.loads((self.root / "heartbeat.json").read_bytes())
            at = parse(hb["at"])
            seq, pid = int(hb["seq"]), int(hb["launcher_pid"])
        except (OSError, ValueError, KeyError, TypeError):
            return "HEARTBEAT_MISSING"
        if hb.get("attempt_id") != self.attempt_id:
            return "HEARTBEAT_FOREIGN"
        if not self.alive(pid):
            return "LAUNCHER_GONE"
        if seq < self._last_seq:
            return "HEARTBEAT_REWOUND"
        age = (self.now() - at).total_seconds()
        if not 0 <= age <= HEARTBEAT_MAX_AGE:
            return "HEARTBEAT_STALE"
        self._last_seq = seq
        return None

    def _close(self, reason: str) -> None:
        if self.state != CLOSED_FAILED:
            self.state, self.reason = CLOSED_FAILED, reason
            self.log.append({"event": "closed_failed", "instance_id": self.instance_id, "reason": reason,
                             "at": iso(self.now())})

    # ------------------------------------------------------------ gate
    def admit(self, tool: str) -> str:
        """Check one call before it runs; returns the state it runs in, or raises GateError with the refusal code."""
        with self._lock:
            if self.state == CLOSED_FAILED:
                raise GateError(f"CLOSED_FAILED: {self.reason}")
            if self.state == LOCKED:
                if not self._consume_release():
                    raise GateError("LOCKED")
                self.state = INPUT_REQUIRED
            code = self._liveness()
            if code:
                if code in ("REVOKED", "LAUNCHER_GONE", "HEARTBEAT_FOREIGN", "HEARTBEAT_REWOUND"):
                    self._close(code)
                raise GateError(f"LIFECYCLE: {code}")
            if self.state == INPUT_REQUIRED:
                if tool != INPUT_TOOL:
                    raise GateError("MISSION_INPUT_FIRST")
                self.state = INPUT_GENERATING                  # concurrent calls cannot pass until it completes
                return INPUT_GENERATING
            if self.state == INPUT_GENERATING:
                raise GateError("MISSION_INPUT_FIRST")
            if self.state in (SUBMIT_PENDING, SUBMITTED) and tool != SUBMIT_TOOL:
                raise GateError(self.state)
            return self.state

    def input_done(self, ok: bool) -> None:
        with self._lock:
            if self.state != INPUT_GENERATING:
                raise GateError(f"STATE: {self.state}")
            if ok:
                self.state = ACTIVE
                self.log.append({"event": "active", "instance_id": self.instance_id, "at": iso(self.now())})
            else:
                self._close("INPUT_FAILED")

    # ------------------------------------------------------------ submission
    def freeze(self, decision_sha256: str, make: Callable[[], Mapping[str, Any]]) -> tuple[dict, bool]:
        """First final submission that passed validation: in one critical section, freeze the submission, its
        evidence set and the call-log prefix, and enter SUBMIT_PENDING. The same submission again returns the frozen
        record (idempotent retransmission); a different one is refused."""
        with self._lock:
            if self.frozen is not None:
                if self.frozen["decision_sha256"] == decision_sha256:
                    return self.frozen, False
                raise GateError("ALREADY_SUBMITTED_DIFFERENT")
            if self.state != ACTIVE:
                raise GateError(f"STATE: {self.state}")
            self.frozen = dict(make(), decision_sha256=decision_sha256)
            self.state = SUBMIT_PENDING
            self.log.append({"event": "submit_pending", "instance_id": self.instance_id,
                             "frozen_sha256": sha256_hex(canonical(self.frozen)), "at": iso(self.now())})
            return self.frozen, True

    def submitted(self, receipt: Mapping[str, Any]) -> None:
        with self._lock:
            if self.state not in (SUBMIT_PENDING, SUBMITTED):
                raise GateError(f"STATE: {self.state}")
            if self.state == SUBMIT_PENDING:
                self.state, self.receipt = SUBMITTED, dict(receipt)
                self.log.append({"event": "submitted", "instance_id": self.instance_id,
                                 "receipt_sha256": sha256_hex(canonical(receipt)), "at": iso(self.now())})

    def refused_by_host(self, reason: str) -> None:
        """The host proved the request was never accepted: the attempt closes (no reopening of research)."""
        with self._lock:
            self._close(f"HOST_REFUSED: {reason}")

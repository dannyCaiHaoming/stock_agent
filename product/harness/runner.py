"""Trusted side of plugin execution (frozen): starts the plugin host in a sandbox and talks to it line by line.

HostDecider: subprocess under /usr/bin/sandbox-exec (deny network, file writes, process creation, and reads of every
local artifact, research text, ledger, setting and credential directory) with the audit-hook lock-down that
plugin_host.main() installs before any plugin code runs. Only JSON crosses the
boundary; the host's stderr is discarded. InProcessDecider runs the same host code in-process (unit tests only).
Design: harness-core.md section 3.10.
"""

from __future__ import annotations

import json
import select
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping

from product.harness import plugin_host

REPO = Path(__file__).resolve().parents[2]
SANDBOX = "/usr/bin/sandbox-exec"
RECV_TIMEOUT = 300.0      # seconds for one host reply (a plugin stuck in a loop must not hang the evaluation)


class RunnerError(RuntimeError):
    pass


# Everything a plugin host never needs to read: all local artifacts, research text, ledgers, settings, credentials.
DENY_REPO = (".local", "docs", "archive", "fucxxx-codex-spec", ".handoff", "evals", ".git", ".claude", ".codex")
DENY_HOME = (".claude", ".codex", ".ssh", ".config", ".aws", ".gnupg", "Library", "Documents/StockAgentData")


def sandbox_profile(repo: Path = REPO) -> str:
    home = Path.home()
    paths = [(repo / p).resolve() for p in DENY_REPO] + [home / p for p in DENY_HOME if not
                                                         str(repo.resolve()).startswith(str(home / p))]
    deny_reads = " ".join(f'(subpath "{p}")' for p in paths)
    return ("(version 1)\n(allow default)\n(deny network*)\n(deny file-write*)\n"
            '(allow file-write* (literal "/dev/null"))\n'
            "(deny process-fork)\n"
            f"(deny file-read* {deny_reads})\n")


def sandbox_available() -> bool:
    if not Path(SANDBOX).exists():
        return False
    try:
        done = subprocess.run([SANDBOX, "-p", sandbox_profile(), "/usr/bin/true"], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


class HostDecider:
    def __init__(self, plugin_source: str, sector: Mapping[str, str], etfs: list[str], capacity: int, *,
                 sandbox: bool = True):
        if sandbox and not sandbox_available():
            raise RunnerError("SANDBOX_UNAVAILABLE")
        code = (f"import sys; sys.path.insert(0, {str(REPO)!r}); "
                "import product.harness.plugin_host as h; h.main()")
        cmd = [sys.executable, "-I", "-B", "-c", code]
        if sandbox:
            cmd = [SANDBOX, "-p", sandbox_profile()] + cmd
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     cwd=str(REPO), env={"PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"})
        try:
            self._send({"kind": "init", "plugin_source": plugin_source, "sector": dict(sector), "etfs": list(etfs),
                        "capacity": int(capacity)})
            ready = self._recv()
            if not ready.get("ready"):
                raise RunnerError(str(ready.get("error") or "PLUGIN_HOST_NOT_READY")[:60])
        except RunnerError:
            self.close()
            raise

    def _send(self, msg: Mapping[str, Any]) -> None:
        try:
            self.proc.stdin.write(json.dumps(msg, allow_nan=True).encode() + b"\n")
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise RunnerError("PLUGIN_HOST_CRASHED") from exc

    def _recv(self) -> dict[str, Any]:
        ready, _, _ = select.select([self.proc.stdout], [], [], RECV_TIMEOUT)
        if not ready:
            self.proc.kill()
            raise RunnerError("PLUGIN_HOST_TIMEOUT")
        line = self.proc.stdout.readline()
        if not line:
            raise RunnerError("PLUGIN_HOST_CRASHED")
        try:
            out = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RunnerError("PLUGIN_HOST_PROTOCOL") from exc
        if not isinstance(out, dict):
            raise RunnerError("PLUGIN_HOST_PROTOCOL")
        return out

    def day(self, payload: Mapping[str, Any], decide: Mapping[str, Any] | None) -> dict[str, Any]:
        self._send({"kind": "day", **payload, "decide": decide})
        out = self._recv()
        if "error" in out:
            self.close()
            raise RunnerError(str(out["error"])[:60])
        return out

    def decide_only(self, decide: Mapping[str, Any]) -> dict[str, Any]:
        self._send({"kind": "decide", "decide": decide})
        out = self._recv()
        if "error" in out:
            raise RunnerError(str(out["error"])[:60])
        return out

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self._send({"kind": "end"})
                self.proc.wait(timeout=10)
            except (RunnerError, subprocess.TimeoutExpired):
                self.proc.kill()
                self.proc.wait(timeout=10)
        for stream in (self.proc.stdin, self.proc.stdout):
            try:
                stream.close()
            except OSError:
                pass


class InProcessDecider:
    """Same host logic without a process boundary (tests and synthetic fixtures)."""

    def __init__(self, plugin_source: str, sector: Mapping[str, str], etfs: list[str], capacity: int, **_: Any):
        self.funcs = plugin_host.load_plugin(plugin_source)
        self.store = plugin_host.HostStore(sector, etfs, capacity)

    def day(self, payload: Mapping[str, Any], decide: Mapping[str, Any] | None) -> dict[str, Any]:
        msg = json.loads(json.dumps({**payload, "decide": decide}, allow_nan=True))
        self.store.append(msg)
        if not decide:
            return {"ok": True}
        try:
            return plugin_host.decide(self.funcs, self.store, msg["decide"])
        except plugin_host.LeakError as exc:
            raise RunnerError("LEAK_ACCESS") from exc
        except RunnerError:
            raise
        except Exception as exc:  # noqa: BLE001 - same boundary as the subprocess host
            raise RunnerError(f"PLUGIN_ERROR:{type(exc).__name__}") from exc

    def decide_only(self, decide: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return plugin_host.decide(self.funcs, self.store, json.loads(json.dumps(decide, allow_nan=True)))
        except plugin_host.LeakError as exc:
            raise RunnerError("LEAK_ACCESS") from exc

    def close(self) -> None:
        pass


def which_python() -> str:
    return shutil.which("python3") or sys.executable

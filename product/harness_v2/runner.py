"""Trusted side of v2 plugin execution: the frozen v1 sandbox (same sandbox-exec profile, same audit-hook lock-down),
starting the v2 host. Design: harness-v2-core.md section 3.4."""

from __future__ import annotations

import json
import subprocess
import sys
from typing import Any, Mapping

from product.harness import runner as v1
from product.harness.runner import RunnerError  # noqa: F401 - re-exported
from product.harness_v2 import plugin_host as host2


class HostDecider2(v1.HostDecider):
    def __init__(self, plugin_source: str, sector: Mapping[str, str], etfs: list[str], capacity: int, *,
                 sandbox: bool = True):
        if sandbox and not v1.sandbox_available():
            raise RunnerError("SANDBOX_UNAVAILABLE")
        code = (f"import sys; sys.path.insert(0, {str(v1.REPO)!r}); "
                "import product.harness_v2.plugin_host as h; h.main()")
        cmd = [sys.executable, "-I", "-B", "-c", code]
        if sandbox:
            cmd = [v1.SANDBOX, "-p", v1.sandbox_profile()] + cmd
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     cwd=str(v1.REPO), env={"PYTHONDONTWRITEBYTECODE": "1", "PATH": "/usr/bin:/bin"})
        try:
            self._send({"kind": "init", "plugin_source": plugin_source, "sector": dict(sector), "etfs": list(etfs),
                        "capacity": int(capacity)})
            ready = self._recv()
            if not ready.get("ready"):
                raise RunnerError(str(ready.get("error") or "PLUGIN_HOST_NOT_READY")[:60])
        except RunnerError:
            self.close()
            raise


class InProcessDecider2:
    """Same v2 host logic without a process boundary (tests, synthetic fixtures, read-only baselines)."""

    def __init__(self, plugin_source: str, sector: Mapping[str, str], etfs: list[str], capacity: int, **_: Any):
        self.funcs = host2.load_plugin(plugin_source)
        self.store = host2.HostStore2(sector, etfs, capacity)

    def day(self, payload: Mapping[str, Any], decide: Mapping[str, Any] | None) -> dict[str, Any]:
        msg = json.loads(json.dumps({**payload, "decide": decide}, allow_nan=True))
        self.store.append(msg)
        if not decide:
            return {"ok": True}
        try:
            return host2.decide(self.funcs, self.store, msg["decide"])
        except host2.LeakError as exc:
            raise RunnerError("LEAK_ACCESS") from exc
        except RunnerError:
            raise
        except Exception as exc:  # noqa: BLE001 - same boundary as the subprocess host
            raise RunnerError(f"PLUGIN_ERROR:{type(exc).__name__}") from exc

    def decide_only(self, decide: Mapping[str, Any]) -> dict[str, Any]:
        try:
            return host2.decide(self.funcs, self.store, json.loads(json.dumps(decide, allow_nan=True)))
        except host2.LeakError as exc:
            raise RunnerError("LEAK_ACCESS") from exc
        except Exception as exc:  # noqa: BLE001 - same boundary as the subprocess host
            raise RunnerError(f"PLUGIN_ERROR:{type(exc).__name__}") from exc

    def close(self) -> None:
        pass


def decider_factory(sandbox: bool = True):
    if sandbox:
        return lambda src, sector, etfs, cap: HostDecider2(src, sector, etfs, cap)
    return lambda src, sector, etfs, cap: InProcessDecider2(src, sector, etfs, cap)

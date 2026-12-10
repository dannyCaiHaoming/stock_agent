"""Plugin host of Harness v2. Design: harness-v2-core.md section 3.4.

Same protocol, sandbox and lock-down as the frozen v1 host (product.harness.plugin_host); differences: the day message
carries `market_state`, positions are v2 PositionView (MFE/MAE), the context is the v2 DayContext, and a plugin may
import `product.harness_v2.api` (v1 plugins importing `product.harness.api` also run, for baseline comparisons only).
"""

from __future__ import annotations

import json
import sys
from typing import Any, Mapping

from product.harness import plugin_host as v1
from product.harness.api import Exit, LeakError, Signal, TightenStop
from product.harness_v2.api import DayContext, MarketState, PositionView, market_state_from_json

API_NAMES = {"product.harness_v2.api", "product.harness.api"}


class HostStore2(v1.HostStore):
    def __init__(self, sector: Mapping[str, str], etfs: list[str], capacity: int):
        super().__init__(sector, etfs, capacity)
        self.states: list[MarketState | None] = []

    def append(self, msg: Mapping[str, Any]) -> int:
        t = super().append(msg)
        self.states.append(market_state_from_json(msg.get("market_state")))
        return t


class HostSource2(v1.HostSource):
    def market_state(self, t: int, lag: int) -> MarketState | None:
        if lag < 0:
            raise LeakError("LEAK_ACCESS")
        if t != len(self.s.dates) - 1:
            raise LeakError("LEAK_ACCESS: host asked for a session it does not hold")
        k = t - lag
        return self.s.states[k] if 0 <= k < len(self.s.states) else None


def decide(funcs: Mapping[str, Any], store: HostStore2, req: Mapping[str, Any]) -> dict[str, Any]:
    t = len(store.dates) - 1
    raw_params = json.dumps(req["params"])

    def fresh() -> dict[int, Any]:
        """A deep copy for every callback: nothing a callback writes into its parameters reaches another call."""
        return {int(k): v for k, v in json.loads(raw_params).items()}

    params_by_version = fresh()
    views = [PositionView(**p) for p in req.get("positions", [])]
    source = HostSource2(store)
    ctx = DayContext(day=store.dates[t], params=params_by_version[int(req["version"])],
                     params_by_version=params_by_version, source=source, t=t, positions=views)
    out: dict[str, Any] = {"signals": [], "manage": {}, "hedge": None}
    if req.get("manage") and funcs.get("manage") is not None:
        for pv in views:
            # manage() sees only the position it manages (design v2 section 3.3): the same rule for the official
            # account and for a same-day replacement control, so a control is never managed against a portfolio
            # that did not exist
            # ... and only its own parameter version plus the day's current one, so nothing about other positions
            # (their versions) reaches it either
            pv_params = fresh()
            own = {v: pv_params[v] for v in {pv.params_version, int(req["version"])}}
            pctx = DayContext(day=ctx.day, params=own[pv.params_version],
                              params_by_version=own, source=source, t=t, positions=[pv])
            act = funcs["manage"](pctx, pv)
            if isinstance(act, Exit):
                out["manage"][pv.ticker] = {"kind": "exit", "reason": str(act.reason)[:40]}
            elif isinstance(act, TightenStop):
                out["manage"][pv.ticker] = {"kind": "tighten", "price": float(act.price)}
    if req.get("candidates", True):
        for sig in funcs["candidates"](ctx) or []:
            if not isinstance(sig, Signal):
                raise TypeError("SIGNAL_TYPE")
            out["signals"].append({"ticker": str(sig.ticker), "side": str(sig.side),
                                   "stop": v1.stop_to_json(sig.stop), "priority": float(sig.priority),
                                   "tag": str(sig.tag)[:40]})
    if req.get("hedge") and funcs.get("hedge") is not None:
        hp = fresh()
        hctx = DayContext(day=ctx.day, params=hp[int(req["version"])], params_by_version=hp, source=source, t=t,
                          positions=views)
        out["hedge"] = {str(k): float(v) for k, v in (funcs["hedge"](hctx) or {}).items()}
    return out


def _plugin_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    import builtins
    top = name.split(".")[0]
    if level != 0 or not (top in v1.PLUGIN_MODULES or (name in API_NAMES and fromlist)):
        raise ImportError(f"PLUGIN_IMPORT {name}")
    return builtins.__import__(name, globals, locals, fromlist, level)


def plugin_builtins() -> dict[str, Any]:
    safe = v1.plugin_builtins()
    safe["__import__"] = _plugin_import
    return safe


def run_plugin_code(code: Any) -> dict[str, Any]:
    namespace: dict[str, Any] = {"__name__": "harness_plugin", "__builtins__": plugin_builtins()}
    exec(code, namespace)  # noqa: S102 - scanned first; in the host, after lock_down
    if "candidates" not in namespace:
        raise ValueError("PLUGIN_IO: no candidates()")
    return {"candidates": namespace["candidates"], "manage": namespace.get("manage"), "hedge": namespace.get("hedge")}


def load_plugin(source: str) -> dict[str, Any]:
    return run_plugin_code(compile(source, "plugin.py", "exec"))


def main() -> None:
    import math, statistics, collections, dataclasses, typing  # noqa: F401,E401 - preload the whitelist
    import product.harness.api  # noqa: F401 - preloaded so a v1 plugin's import needs no new module after lock-down
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    init = json.loads(inp.readline())
    try:
        code = compile(init["plugin_source"], "plugin.py", "exec")
    except SyntaxError:
        out.write(b'{"error": "PLUGIN_SYNTAX"}\n')
        out.flush()
        return
    store = HostStore2(init["sector"], init["etfs"], init["capacity"])
    v1.lock_down(allowed_code=code)
    if not v1.lock_holds():
        out.write(b'{"error": "SANDBOX_UNAVAILABLE"}\n')
        out.flush()
        return
    try:
        funcs = run_plugin_code(code)
    except Exception as exc:  # noqa: BLE001 - only the type name crosses the boundary
        out.write(json.dumps({"error": f"PLUGIN_ERROR {type(exc).__name__}"}).encode() + b"\n")
        out.flush()
        return
    out.write(b'{"ready": true}\n')
    out.flush()
    for line in inp:
        msg = json.loads(line)
        if msg.get("kind") == "end":
            break
        try:
            if msg.get("kind") == "decide":
                res = decide(funcs, store, msg["decide"])
            else:
                store.append(msg)
                res = decide(funcs, store, msg["decide"]) if msg.get("decide") else {"ok": True}
        except LeakError:
            res = {"error": "LEAK_ACCESS"}
        except Exception as exc:  # noqa: BLE001 - only the type crosses the boundary
            res = {"error": f"PLUGIN_ERROR:{type(exc).__name__}"}
        out.write(json.dumps(res).encode() + b"\n")
        out.flush()


if __name__ == "__main__":
    main()

"""Plugin host (frozen): runs one strategy plugin on data appended one session at a time.

Runs inside the sandbox started by runner.py (no network, no file writes, no reads of private data), or in-process
for unit tests (InProcessDecider). The host never holds a row after the current session and never sees an adj_close
level: it rebuilds the anchored total-return series from actual prices and the per-session total-return ratio.
Protocol (one JSON object per line): {"kind": "init", ...} then {"kind": "day", ...} per session, {"kind": "end"}.
Design: harness-core.md sections 3.3 and 3.10.
"""

from __future__ import annotations

import json
import math
import sys
from typing import Any, Mapping

import numpy as np

from product.harness.api import (Bars, DayContext, EarningsEvent, Exit, LeakError, PositionView, Signal,
                                 StopClipOpen, StopLevel, TightenStop)

COLS = 6  # open high low close volume dollar_volume


class HostStore:
    """Session-by-session history for every ticker, as the host received it."""

    def __init__(self, sector: Mapping[str, str], etfs: list[str], capacity: int):
        self.sector = dict(sector)
        self.etfs = set(etfs)
        self.cap = max(1, int(capacity))
        self.dates: list[str] = []
        self.rows: dict[str, np.ndarray] = {}
        self.logtr: dict[str, np.ndarray] = {}
        self.last_logtr: dict[str, float] = {}
        self.last_close: dict[str, float] = {}
        self.events: dict[str, list[tuple[str, int, int]]] = {}
        self.today_events: list[tuple[str, tuple[str, int, int]]] = []
        self.universe: list[str] = []
        self.shortable: list[str] = []

    def _arrays(self, ticker: str) -> tuple[np.ndarray, np.ndarray]:
        if ticker not in self.rows:
            self.rows[ticker] = np.full((self.cap, COLS), np.nan)
            self.logtr[ticker] = np.full(self.cap, np.nan)
        return self.rows[ticker], self.logtr[ticker]

    def append(self, msg: Mapping[str, Any]) -> int:
        t = int(msg["t"])
        if t != len(self.dates):
            raise ValueError(f"HOST_SEQUENCE: expected session {len(self.dates)}, got {t}")
        if t >= self.cap:
            raise ValueError("HOST_CAPACITY")
        self.dates.append(str(msg["date"]))
        for ticker, row in msg["bars"].items():
            rows, logtr = self._arrays(ticker)
            o, h, lo, c, v, dv, g = row
            rows[t] = (o, h, lo, c, v, dv)
            prev = self.last_close.get(ticker)
            if g is None or not (isinstance(g, (int, float)) and math.isfinite(g) and g > 0):
                g = (c / prev) if prev else 1.0
            base = self.last_logtr.get(ticker, 0.0)
            logtr[t] = base + (math.log(g) if prev is not None else 0.0)
            self.last_logtr[ticker] = float(logtr[t])
            self.last_close[ticker] = float(c)
        self.today_events = []
        for ticker, stamp, p, d0 in msg.get("events", []):
            ev = (str(stamp), int(p), int(d0))
            self.events.setdefault(ticker, []).append(ev)
            self.today_events.append((ticker, ev))
        self.universe = list(msg.get("universe", []))
        self.shortable = list(msg.get("shortable", []))
        return t


class HostSource:
    """DayContext source over a HostStore at its latest session."""

    def __init__(self, store: HostStore):
        self.s = store

    def universe(self, t: int) -> list[str]:
        return list(self.s.universe)

    def shortable(self, t: int) -> list[str]:
        return list(self.s.shortable)

    def _bars(self, ticker: str, t: int, n: int, lag: int) -> Bars:
        if lag < 0:
            raise LeakError("LEAK_ACCESS")
        if t != len(self.s.dates) - 1:
            raise LeakError("LEAK_ACCESS: host asked for a session it does not hold")
        rows = self.s.rows.get(ticker)
        if rows is None:
            raise KeyError(f"UNKNOWN_TICKER: {ticker}")
        end = t - lag
        if n <= 0 or end < 0:
            e = np.array([], dtype=float)
            return Bars((), e, e, e, e, e, e)
        start = max(0, end - n + 1)
        logtr = self.s.logtr[ticker]
        anchor_close = self.s.last_close.get(ticker, float("nan"))
        anchor_log = self.s.last_logtr.get(ticker, float("nan"))
        sl = slice(start, end + 1)
        block = rows[sl]
        close = block[:, 3]
        level = anchor_close * np.exp(logtr[sl] - anchor_log)     # anchored close
        scale = level / close
        out = Bars(tuple(self.s.dates[sl]), block[:, 0] * scale, block[:, 1] * scale, block[:, 2] * scale,
                   np.array(level, dtype=float), np.array(block[:, 4]), np.array(block[:, 5]))
        for arr in (out.open, out.high, out.low, out.close, out.volume, out.dollar_volume):
            arr.flags.writeable = False
        return out

    def bars(self, ticker: str, t: int, n: int, lag: int) -> Bars:
        return self._bars(ticker, t, n, lag)

    def etf_bars(self, symbol: str, t: int, n: int, lag: int) -> Bars:
        if symbol not in self.s.etfs:
            raise KeyError(f"NOT_AN_ETF: {symbol}")
        return self._bars(symbol, t, n, lag)

    def sector_of(self, ticker: str) -> str:
        return self.s.sector.get(ticker, "SPY")

    def earnings(self, ticker: str, t: int) -> list[EarningsEvent]:
        return [EarningsEvent(e[0], e[1] - t, e[2] - t) for e in self.s.events.get(ticker, [])]

    def earnings_today(self, t: int) -> list[tuple[str, EarningsEvent]]:
        out = [(tk, EarningsEvent(stamp, p - t, d0 - t)) for tk, evs in self.s.events.items()
               for stamp, p, d0 in evs if d0 == t]
        return sorted(out)


def stop_to_json(stop: Any) -> dict:
    if isinstance(stop, StopLevel):
        return {"type": "level", "price": float(stop.price)}
    if isinstance(stop, StopClipOpen):
        return {"type": "clip_open", "raw": float(stop.raw), "sigma": float(stop.sigma), "lo": float(stop.lo),
                "hi": float(stop.hi)}
    raise TypeError("SIGNAL_STOP_TYPE")


def stop_from_json(d: Mapping[str, Any]) -> StopLevel | StopClipOpen:
    if d.get("type") == "level":
        return StopLevel(float(d["price"]))
    if d.get("type") == "clip_open":
        return StopClipOpen(float(d["raw"]), float(d["sigma"]), float(d["lo"]), float(d["hi"]))
    raise ValueError("SIGNAL_STOP_TYPE")


def decide(funcs: Mapping[str, Any], store: HostStore, req: Mapping[str, Any]) -> dict[str, Any]:
    t = len(store.dates) - 1
    params_by_version = {int(k): v for k, v in req["params"].items()}
    views = [PositionView(**p) for p in req.get("positions", [])]
    source = HostSource(store)
    ctx = DayContext(day=store.dates[t], params=params_by_version[int(req["version"])],
                     params_by_version=params_by_version, source=source, t=t, positions=views)
    out: dict[str, Any] = {"signals": [], "manage": {}, "hedge": None}
    if req.get("manage") and funcs.get("manage") is not None:
        for pv in views:
            pctx = DayContext(day=ctx.day, params=params_by_version[pv.params_version],
                              params_by_version=params_by_version, source=source, t=t, positions=views)
            act = funcs["manage"](pctx, pv)
            if isinstance(act, Exit):
                out["manage"][pv.ticker] = {"kind": "exit", "reason": str(act.reason)[:40]}
            elif isinstance(act, TightenStop):
                out["manage"][pv.ticker] = {"kind": "tighten", "price": float(act.price)}
    if req.get("candidates", True):
        for sig in funcs["candidates"](ctx) or []:
            if not isinstance(sig, Signal):
                raise TypeError("SIGNAL_TYPE")
            out["signals"].append({"ticker": str(sig.ticker), "side": str(sig.side), "stop": stop_to_json(sig.stop),
                                   "priority": float(sig.priority), "tag": str(sig.tag)[:40]})
    if req.get("hedge") and funcs.get("hedge") is not None:
        out["hedge"] = {str(k): float(v) for k, v in (funcs["hedge"](ctx) or {}).items()}
    return out


SAFE_BUILTINS = ("abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter", "float", "frozenset", "int",
                 "isinstance", "len", "list", "map", "max", "min", "pow", "range", "reversed", "round", "set",
                 "sorted", "str", "sum", "tuple", "zip", "ValueError", "KeyError", "IndexError", "TypeError",
                 "ZeroDivisionError", "ArithmeticError", "Exception", "True", "False", "None", "object",
                 "NotImplemented", "property", "staticmethod", "classmethod", "super", "hash", "iter", "next",
                 "slice", "type")


PLUGIN_MODULES = {"math", "statistics", "collections", "dataclasses", "typing", "numpy"}


def _plugin_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
    """The only import a plugin gets: whitelisted, already-loaded modules; `product.harness.api` only via `from`."""
    import builtins
    top = name.split(".")[0]
    if level != 0 or not (top in PLUGIN_MODULES or (name == "product.harness.api" and fromlist)):
        raise ImportError(f"PLUGIN_IMPORT {name}")
    return builtins.__import__(name, globals, locals, fromlist, level)


def plugin_builtins() -> dict[str, Any]:
    import builtins
    safe = {k: getattr(builtins, k) for k in SAFE_BUILTINS if hasattr(builtins, k)}
    safe["__import__"] = _plugin_import
    safe["__build_class__"] = builtins.__build_class__
    return safe


def run_plugin_code(code: Any) -> dict[str, Any]:
    """Execute compiled plugin code with the restricted builtins from its first line on."""
    namespace: dict[str, Any] = {"__name__": "harness_plugin", "__builtins__": plugin_builtins()}
    exec(code, namespace)  # noqa: S102 - scanned by spec.scan_plugin first; in the host, after lock_down
    if "candidates" not in namespace:
        raise ValueError("PLUGIN_IO: no candidates()")
    return {"candidates": namespace["candidates"], "manage": namespace.get("manage"), "hedge": namespace.get("hedge")}


def load_plugin(source: str) -> dict[str, Any]:
    """In-process loading (tests): the same restricted builtins, no audit hook."""
    return run_plugin_code(compile(source, "plugin.py", "exec"))


ALLOWED_AFTER_LOCK = {"math", "statistics", "collections", "dataclasses", "typing", "numpy"}
BLOCKED_PREFIXES = ("os.", "shutil.", "glob.", "fcntl.", "mmap.", "socket.", "subprocess.", "ctypes.", "urllib.",
                    "http.", "ftplib.", "smtplib.", "telnetlib.", "webbrowser.", "pty.", "sqlite3.", "code.",
                    "cpython.", "sys._getframe", "sys.settrace", "sys.setprofile", "sys.addaudithook", "marshal.",
                    "pickle.", "tempfile.", "importlib.")
BLOCKED_EXACT = {"open", "exec", "compile", "builtins.input", "breakpoint"}


def lock_down(allowed_code: Any = None) -> None:
    """Audit hook (cannot be removed): no file opens, sockets, processes, ctypes or new imports from here on. It is
    installed before any plugin code runs; `allowed_code` is the one compiled plugin module the host may exec."""
    once = {"code": allowed_code}

    def hook(event: str, args: tuple) -> None:
        if event == "exec" and once["code"] is not None and args and args[0] is once["code"]:
            once["code"] = None
            return
        if event == "import":
            name = str(args[0]) if args else ""
            if name.split(".")[0] not in ALLOWED_AFTER_LOCK:
                raise RuntimeError(f"SANDBOX_DENIED import {name}")
            return
        if event in BLOCKED_EXACT or event.startswith(BLOCKED_PREFIXES):
            raise RuntimeError(f"SANDBOX_DENIED {event}")
    sys.addaudithook(hook)


def lock_holds() -> bool:
    """Self-check after lock_down: a file open must be refused by the audit hook."""
    try:
        open("/dev/null").close()  # noqa: SIM115
    except RuntimeError:
        return True
    return False


def main() -> None:
    import math, statistics, collections, dataclasses, typing  # noqa: F401,E401 - preload the whitelist
    inp, out = sys.stdin.buffer, sys.stdout.buffer
    init = json.loads(inp.readline())
    try:
        code = compile(init["plugin_source"], "plugin.py", "exec")
    except SyntaxError:
        out.write(b'{"error": "PLUGIN_SYNTAX"}\n')
        out.flush()
        return
    store = HostStore(init["sector"], init["etfs"], init["capacity"])
    lock_down(allowed_code=code)          # before any plugin code runs
    if not lock_holds():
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

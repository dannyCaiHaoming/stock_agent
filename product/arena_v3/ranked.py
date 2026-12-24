"""Route A execution over the raw-signal tape, and per-signal queue explanations (design harness-v3.md 4.2, 3.2).

TapeEngine is the frozen Engine2 with one change of input path: the account's own plugin call carries its real
positions with candidates=false (manage and hedge as the spec says), and the day's entry candidates come from the
raw-signal tape, which a separate plugin host produced with an empty-position context (product.arena_v3.tape). Every
other step - risk checks, apply_manage, _queue, fills, stops, costs, the close - is Engine2's own code. The claim
"route A equals the frozen strategy" holds only while the differential check against an unmodified Engine2 passes
(scripts/harness-v3.py diff; tests/test_arena_v3_tape.py).

QueueExplainMixin records, for every raw signal of a _queue call, the engine's own outcome: queued (with its order) or
the note code the engine wrote for it. It reconstructs nothing by guesswork: it captures the engine's notes and order
appends in sequence and maps them onto the signals in the engine's own sort order; any count or ticker mismatch raises
QUEUE_EXPLAIN_MISMATCH. The extra detail (sub-reason of SIGNAL_NOT_TRADABLE, the size caps behind SIZE_ZERO) is
descriptive and never changes the result.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

from product.deterministic.plan_math import PlanMathError, size_position
from product.harness.engine import EngineError, resolve_stop, tie_key
from product.harness.plugin_host import stop_from_json
from product.harness_v2.engine import Engine2


class _Capture(list):
    """The engine's order list during one _queue call: appends are logged in sequence with the notes."""

    def __init__(self, items: Sequence[Any], log: list):
        super().__init__(items)
        self._log = log

    def append(self, item: Any) -> None:            # noqa: D401 - list API
        self._log.append(("order", item))
        super().append(item)


def parse_signal(raw: Mapping[str, Any]) -> dict[str, Any] | None:
    """The engine's own validity rule for a raw signal (Engine2._queue, first loop); None = SIGNAL_INVALID."""
    try:
        sig = {"ticker": str(raw["ticker"]), "side": raw["side"], "stop": stop_from_json(raw["stop"]),
               "priority": float(raw.get("priority", 0.0)), "tag": str(raw.get("tag", ""))[:40]}
    except (KeyError, TypeError, ValueError):
        return None
    if sig["side"] not in ("long", "short") or not math.isfinite(sig["priority"]):
        return None
    return sig


class QueueExplainMixin:
    queue_log: list[dict[str, Any]]

    def __init__(self, *args: Any, **kw: Any):
        super().__init__(*args, **kw)
        self.queue_log = []
        self._capture: list | None = None

    def note(self, code: str) -> None:
        if self._capture is not None:
            self._capture.append(("note", code))
        super().note(code)                                       # type: ignore[misc]

    def _queue(self, raw_signals: Sequence[Mapping[str, Any]], t: int, version: int) -> None:
        held = {k for k, p in self.positions.items() if not p.pending}          # type: ignore[attr-defined]
        hedge_codes = set(self.hedges) | set(self.pol.hedge_instruments)       # type: ignore[attr-defined]
        eq = self.equity                                                         # type: ignore[attr-defined]
        ex = self.exposures(t)                                                   # type: ignore[attr-defined]
        log: list = []
        orders = self.orders                                                     # type: ignore[attr-defined]
        self._capture = log
        self.orders = _Capture(orders, log)                                      # type: ignore[attr-defined]
        try:
            super()._queue(raw_signals, t, version)                             # type: ignore[misc]
        finally:
            captured = list(self.orders)                                         # type: ignore[attr-defined]
            self.orders = captured                                               # type: ignore[attr-defined]
            self._capture = None
        self.queue_log.extend(self._explain(raw_signals, log, t, held, hedge_codes, eq, ex))

    # -------------------------------------------------------------- mapping the engine's own events
    def _explain(self, raw_signals, log, t, held, hedge_codes, eq, ex) -> list[dict[str, Any]]:
        day = self.p.calendar[t]                                                 # type: ignore[attr-defined]
        parsed = [(k, parse_signal(r)) for k, r in enumerate(raw_signals)]
        invalid = [k for k, s in parsed if s is None]
        valid = [(k, s) for k, s in parsed if s is not None]
        valid.sort(key=lambda ks: (-ks[1]["priority"], tie_key(ks[1]["ticker"])))
        if len(log) != len(invalid) + len(valid) or any(e != ("note", "SIGNAL_INVALID") for e in log[:len(invalid)]):
            raise EngineError(f"QUEUE_EXPLAIN_MISMATCH: {day}: {len(log)} events for {len(raw_signals)} signals")
        out = [{"t": t, "day": day, "raw_index": k, "ticker": str(raw_signals[k].get("ticker", "")), "rank": None,
                "priority": None, "result": "SIGNAL_INVALID", "detail": None, "shares": 0, "state": None}
               for k in invalid]
        seen: set[str] = set()
        add_long = add_short = 0.0
        for rank, ((k, sig), ev) in enumerate(zip(valid, log[len(invalid):])):
            tk = sig["ticker"]
            row = {"t": t, "day": day, "raw_index": k, "ticker": tk, "rank": rank, "priority": sig["priority"],
                   "result": None, "detail": None, "shares": 0, "state": None}
            if ev[0] == "order":
                od = ev[1]
                side = 1 if sig["side"] == "long" else -1
                if od.ticker != tk or od.priority != sig["priority"] or od.side != side or od.stop != sig["stop"]:
                    raise EngineError(f"QUEUE_EXPLAIN_MISMATCH: {day}: order {od.ticker} at signal {tk}")
                row.update(result="queued", shares=od.shares, state=dict(od.queue_state), order_no=od.order_no,
                           signal_id=od.signal_id, ref=od.ref)
                seen.add(tk)
                if od.side > 0:
                    add_long += od.shares * od.ref
                else:
                    add_short += od.shares * od.ref
            else:
                code = ev[1]
                row["result"] = code
                if code == "SIGNAL_NOT_TRADABLE":
                    row["detail"] = self._not_tradable(tk, sig, t, held, seen, hedge_codes)
                elif code != "SIGNAL_DIRECTION" and not code.startswith(("NO_SLOT", "SECTOR_FULL")):
                    # SIZE_ZERO, STOP_WRONG_SIDE or a plan_math code: queue_shares rejected it
                    row["detail"] = self._size_detail(sig, t, eq, ex, add_long, add_short)
            out.append(row)
        return out

    def _not_tradable(self, tk, sig, t, held, seen, hedge_codes) -> str:
        side = 1 if sig["side"] == "long" else -1
        if tk in held:
            return "held"
        if tk in seen:
            return "duplicate_today"
        if tk in hedge_codes:
            return "hedge_code"
        if tk not in self.p.data:                                                # type: ignore[attr-defined]
            return "not_in_panel"
        if not self.elig.tradable(tk, t, side):                                  # type: ignore[attr-defined]
            return "ineligible"
        return "unknown"

    def _size_detail(self, sig, t, eq, ex, add_long, add_short) -> dict[str, Any]:
        """The caps of queue_shares for a rejected signal, recomputed from the same inputs (descriptive)."""
        pol = self.pol                                                           # type: ignore[attr-defined]
        side = 1 if sig["side"] == "long" else -1
        tk = sig["ticker"]
        ref = float(self.p.data[tk]["c"][t])                                     # type: ignore[attr-defined]
        adv = self.adv(tk, t)                                                    # type: ignore[attr-defined]
        est = resolve_stop(sig["stop"], ref, side)
        out: dict[str, Any] = {"ref": ref, "stop_est": est, "equity": eq, "adv20": adv}
        if est is None or (ref - est) * side <= 0:
            out["cap"] = "stop_wrong_side"
            return out
        try:
            sized = size_position(ref, est, pol.risk_per_trade * eq) if side > 0 else \
                size_position(est, ref, pol.risk_per_trade * eq)
            out["risk_shares"] = sized["shares"]
        except PlanMathError as exc:
            out["risk_shares"] = 0
            out["plan_math"] = str(exc).split(":", 1)[0]
        long_room = pol.long_cap * eq - ex["long"] - add_long
        short_room = pol.short_cap * eq - ex["short"] - add_short
        gross_room = pol.gross_cap * eq - ex["long"] - ex["short"] - add_long - add_short
        net = ex["long"] + add_long - ex["short"] - add_short
        room = min(long_room, pol.net_hi * eq - net) if side > 0 else min(short_room, net - pol.net_lo * eq)
        room = min(room, gross_room)
        out.update({"weight_cap": math.floor(pol.max_position_weight * eq / ref),
                    "participation_cap": math.floor(pol.participation * adv / ref),
                    "room": room, "room_cap": math.floor(max(0.0, room) / ref)})
        caps = {k: out[k] for k in ("risk_shares", "weight_cap", "participation_cap", "room_cap")}
        out["binding"] = sorted(k for k, v in caps.items() if v <= 0)
        return out


class ExplainedEngine2(QueueExplainMixin, Engine2):
    """An unmodified Engine2 plus the queue explanation (diagnostics: which signal was rejected and why)."""


class TapeEngine(QueueExplainMixin, Engine2):
    """Engine2 whose entry candidates come from the raw-signal tape (design 4.2). `tape`: date -> list of raw
    signals in the plugin's own emission order (the format Engine2._queue receives)."""

    def __init__(self, *args: Any, tape: Mapping[str, Sequence[Mapping[str, Any]]], **kw: Any):
        super().__init__(*args, **kw)
        self.tape = tape

    def _decide_plugin(self, t: int) -> None:
        version = self.version_at(t)
        needed = {version} | {p.params_version for p in self.positions.values()}
        views = [self.view(pos) for pos in self.positions.values()]
        req = {"version": version, "params": {str(v): self.params[v] for v in sorted(needed)},
               "positions": views, "manage": bool(self.pol.manage), "candidates": False,
               "hedge": bool(self.pol.hedge_instruments)}
        self.requests[t] = req
        res = self._send(t, req)
        if res.get("signals"):
            raise EngineError("TAPE_ENGINE: the account's own plugin call returned candidates")
        day = self.p.calendar[t]
        if day not in self.tape:
            raise EngineError(f"TAPE_MISSING: {day}")
        signals = [dict(s) for s in self.tape[day]]
        if signals or res.get("manage") or res.get("hedge") is not None:
            self.decisions[t] = {"signals": signals, "manage": res.get("manage") or {},
                                 "hedge": res.get("hedge"), "positions": views, "version": version,
                                 "params": req["params"]}
        self.apply_manage(res.get("manage") or {})
        self._queue(signals, t, version)
        if self.pol.hedge_instruments and res.get("hedge") is not None:
            raw = {}
            for etf, w in res["hedge"].items():
                if etf not in self.pol.hedge_instruments:
                    self.note("HEDGE_INSTRUMENT_REJECTED")
                    continue
                raw[etf] = float(w)
            self.hedge_raw_targets = raw


# ---------------------------------------------------------------- differential check (design 5.4 acceptance 1)

def engine_trace(eng: Engine2) -> dict[str, Any]:
    """Everything an account produced that route A must reproduce: the day's candidates and manage outputs, every
    order with its queue and fill state, rejection counts, closed and open positions, daily equity rows, MFE/MAE,
    hedge checkpoints, cash and equity. `requests` is excluded (TapeEngine's own call differs by design)."""
    from product.harness_v2.engine import trade_record2
    last = eng.p.T - 1
    open_ = []
    for p in sorted(eng.all_positions(), key=lambda p: p.pid):
        rec = trade_record2(eng, p, marked_idx=last)
        rec.update({"stop": p.stop, "hard": p.hard, "pending": p.pending, "held": p.held, "last_px": p.last_px})
        open_.append(rec)
    return {"decisions": {eng.p.calendar[t]: d for t, d in sorted(eng.decisions.items())},
            "order_log": eng.order_log, "notes": dict(sorted(eng.notes.items())),
            "closed": [trade_record2(eng, p) for p in eng.closed], "open": open_, "daily": eng.daily,
            "mfe": dict(sorted(eng.mfe.items())), "mfe_close": dict(sorted(eng.mfe_close.items())),
            "mae": dict(sorted(eng.mae.items())), "hedge_log": eng.hedge_log, "cash": eng.cash,
            "equity": eng.equity, "unsettled": eng.unsettled, "hedge_invariant": eng.hedge_invariant_broken,
            # state the next session would continue from (astra impl r1 A1)
            "orders_pending": [{k: v for k, v in vars(o).items()} for o in eng.orders],
            "prev_free_cash": eng.prev_free_cash, "preopen_orders": eng.preopen_orders,
            "hedge_raw_targets": eng.hedge_raw_targets, "vetoes": sorted(eng.vetoes)}


def _dump(x: Any) -> str:
    import json
    return json.dumps(x, sort_keys=True, allow_nan=True, default=str)


def trace_diff(a: Mapping[str, Any], b: Mapping[str, Any]) -> list[dict[str, Any]]:
    """[] when identical; else one entry per differing key with the first differing element."""
    out = []
    for k in sorted(set(a) | set(b)):
        va, vb = a.get(k), b.get(k)
        if _dump(va) == _dump(vb):
            continue
        first = None
        if isinstance(va, list) and isinstance(vb, list):
            for i, (x, y) in enumerate(zip(va, vb)):
                if _dump(x) != _dump(y):
                    first = {"index": i, "a": x, "b": y}
                    break
            if first is None:
                first = {"length": [len(va), len(vb)]}
        elif isinstance(va, Mapping) and isinstance(vb, Mapping):
            for kk in sorted(set(va) | set(vb), key=str):
                if _dump(va.get(kk)) != _dump(vb.get(kk)):
                    first = {"key": kk, "a": va.get(kk), "b": vb.get(kk)}
                    break
        else:
            first = {"a": va, "b": vb}
        out.append({"field": k, "first": first})
    return out

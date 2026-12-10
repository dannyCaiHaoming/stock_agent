"""Shadow account engine with position actions (design harness-v2-llm-events.md 2.3, version 2).

ShadowActionEngine is the Harness v2 engine in `forward` mode that also accepts, before step(d), final position
actions decided on the previous session. Each action needs position_id (the opening order's signal_id: strategy,
version, DECISION day, ticker, side), action, decided_at (UTC) , model and input_sha256; times are parsed and compared
as UTC instants (a '...00.999Z' reply after a '...00Z' open is late); late, unparseable or incomplete -> void.

Open order of a session: (1) PROTECT_WINNER: cancels a pending close stop or plugin exit only if the position is up
>= 1.5R, above the forced-exit line, and was never protected before (at most once per position); (2) EXIT: pending
'llm_exit'; (3) pending exits and gap stops; (4) REDUCE: half the shares at the open (rounded down; 1 share ->
shares_too_small; no open -> void, not deferred), the rest keeps its per-share risk and stop, R0 and paid costs
split pro rata; (5) new entries, pre-open hedge orders and the post-open hedge checkpoint, which therefore see the
positions after the actions. The official account is a plain Engine2: no action input exists on its path.
"""

from __future__ import annotations

import copy
import math
from typing import Any, Mapping, Sequence

from product.arena import clock
from product.harness.engine import EngineError, Position
from product.harness_v2.engine import Engine2

ACTIONS = ("EXIT", "REDUCE", "PROTECT_WINNER")
PROTECTABLE = ("stop_close", "manage:")
PROTECT_MIN_R = 1.5


def explicit_utc(text: str) -> bool:
    """A time with a clock time and an explicit zone ('Z' or an offset); a bare date or a naive time is not one."""
    import re
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})", text.strip()):
        return False
    try:
        clock.parse_utc(text)
    except ValueError:
        return False
    return True


class ShadowActionEngine(Engine2):
    def __init__(self, *args: Any, **kw: Any):
        super().__init__(*args, **kw)
        self.pos_actions: dict[str, dict[str, Any]] = {}
        self.action_log: list[dict[str, Any]] = []
        self.protected: set[str] = set()

    def apply_position_actions(self, actions: Sequence[Mapping[str, Any]], cutoff_utc: str) -> None:
        if self.mode != "forward":
            raise EngineError("ACTION_NOT_ALLOWED: position actions are accepted only in forward mode")
        cutoff = clock.parse_utc(cutoff_utc)
        for a in actions:
            if not all(a.get(k) for k in ("position_id", "action", "decided_at", "model", "input_sha256")) \
                    or a["action"] not in ACTIONS:
                self.note("ACTION_INCOMPLETE")
                continue
            if not explicit_utc(str(a["decided_at"])):
                self.note("ACTION_INCOMPLETE")
                continue
            when = clock.parse_utc(str(a["decided_at"]))
            if when > cutoff:
                self.note("ACTION_LATE")
                continue
            self.pos_actions[str(a["position_id"])] = dict(a)

    def _by_signal(self) -> dict[str, Position]:
        return {p.signal_id: p for p in self.positions.values()}

    def _log_action(self, t: int, pid: str, action: str, result: str, **extra: Any) -> None:
        self.action_log.append({"t": t, "position_id": pid, "action": action, "result": result, **extra})

    def _open(self, t: int) -> None:
        pos = self._by_signal()
        reduce = []
        for pid, a in sorted(self.pos_actions.items()):
            p = pos.get(pid)
            act = a["action"]
            if p is None:
                self._log_action(t, pid, act, "not_held")
                continue
            if act == "PROTECT_WINNER":
                ur = self.pnl(p, p.last_px) / p.R0 if p.R0 else 0.0
                if pid in self.protected:
                    self.note("ACTION_PROTECT_LIMIT")
                    self._log_action(t, pid, act, "limit")
                elif not (p.pending and p.pending.startswith(PROTECTABLE)):
                    self._log_action(t, pid, act, "nothing_to_cancel", pending=p.pending)
                elif ur < PROTECT_MIN_R or self.pnl(p, p.last_px) < -self.pol.forced_exit_loss * self.equity:
                    self._log_action(t, pid, act, "not_eligible", unrealized_R=ur)
                else:
                    self._log_action(t, pid, act, "cancelled", cancelled=p.pending)
                    p.pending = None
                    self.protected.add(pid)
            elif act == "EXIT":
                if not p.pending:
                    p.pending = "llm_exit"
                self._log_action(t, pid, act, "pending")
            elif act == "REDUCE":
                reduce.append(pid)
        self.pos_actions = {}
        # (3) pending exits and gap stops: the Engine2 open with only the open as a same-day field
        for p in list(self.positions.values()):
            if p.pending and self._has_open(p.ticker, t):
                self._close(p, t, self.px(p.ticker, "o", t), p.pending)
        for p in list(self.positions.values()):
            if not self._has_open(p.ticker, t):
                continue
            o = self.px(p.ticker, "o", t)
            if self.pol.stop_mode == "hybrid" and p.hard is not None and (o - p.hard) * p.side <= 0:
                self._close(p, t, o, "hard_stop_gap")
            elif self.pol.stop_mode == "intraday" and (o - p.stop) * p.side <= 0:
                self._close(p, t, o, "stop_gap")
        # (4) REDUCE before anything else trades at this open
        pos = self._by_signal()
        for pid in reduce:
            p = pos.get(pid)
            if p is None:
                self._log_action(t, pid, "REDUCE", "not_held")
                continue
            if not self._has_open(p.ticker, t):
                self._log_action(t, pid, "REDUCE", "void_no_open")
                continue
            k = p.shares // 2
            if k <= 0:
                self._log_action(t, pid, "REDUCE", "shares_too_small")
                continue
            self._split_close(p, k, t, self.px(p.ticker, "o", t), "llm_reduce")
            self._log_action(t, pid, "REDUCE", "done", shares=k)
        # (5) entries, pre-open hedge orders, post-open hedge checkpoint
        orders, self.orders = self.orders, []
        for od in orders:
            self._fill(od, t)
        self.hedge_targets = None
        self._execute_preopen(t)
        self._plan_post_open(t)

    def _split_close(self, pos: Position, k: int, t: int, price: float, reason: str) -> None:
        """Close k of pos.shares at `price` as its own closed record (R0, entry cost, borrow, dividends, cash in lieu
        split pro rata by shares); the rest stays open with the same per-share risk and stops."""
        part = copy.copy(pos)
        share = k / pos.shares
        for attr in ("entry_cost", "borrow", "dividends", "cash_in_lieu", "R0"):
            setattr(part, attr, getattr(pos, attr) * share)
            setattr(pos, attr, getattr(pos, attr) * (1 - share))
        part.shares, pos.shares = k, pos.shares - k
        self.pid += 1
        part.pid = self.pid
        bps = self.costs.exit_bps(self.adv(pos.ticker, t - 1), self.is_etf(pos.ticker))
        notional = k * price
        cost = notional * bps / 1e4
        self.cash += pos.side * notional - cost
        part.exit_cost = cost
        self.costs_paid += cost
        self.traded_turnover += notional
        part.exit_idx, part.exit_px, part.exit_reason = t, price, reason
        self.closed.append(part)
        for d in (self.mfe, self.mae, self.mfe_close):
            d[part.pid] = d.get(pos.pid, 0.0)
        if not math.isfinite(self.cash):
            raise EngineError("CASH_NOT_FINITE")

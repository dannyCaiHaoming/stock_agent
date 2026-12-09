"""Portfolio day-stepper of the Harness (frozen). Design: harness-core.md sections 3.4-3.6.

Actual traded prices and whole shares. One event table per session t:
  pre-open  corporate actions: dividends paid/received, splits (positions and pending orders converted)
  open      (a) pending exits  (b) gap checks of positions still held  (c) entries by priority  (d) hedge rebalance
  intraday  stops on positions still held (including today's fills)
  close     time exits at the close (pre-scheduled), then mark, borrow fee, cash interest -> the day's single equity
  decide    close stops and forced exits for the next open; plugin manage, candidates, hedge (via the plugin host)
Sizing uses plan_math.size_position (short: mirrored arguments). R0 = |fill open - initial stop| x shares.
"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence

import numpy as np

from product.deterministic.plan_math import PlanMathError, size_position
from product.harness.api import StopClipOpen, StopLevel
from product.harness.data import Eligibility, Panel, day_payload
from product.harness.plugin_host import stop_from_json

ILLIQUID_EXIT_BPS = 100.0
ILLIQUID_BORROW = 0.10


class EngineError(RuntimeError):
    pass


@dataclass(frozen=True)
class Costs:
    tiers: tuple[tuple[float, float], ...]          # (adv lower bound inclusive, bps per side), descending bounds
    borrow: tuple[tuple[float, float], ...]         # (adv lower bound inclusive, annual rate), descending bounds
    etf_bps: float = 10.0
    etf_borrow: float = 0.005
    multiplier: float = 1.0

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any], multiplier: float = 1.0) -> "Costs":
        c = cfg["costs"]
        return cls(tuple((float(a), float(b)) for a, b in c["slippage_bps"]),
                   tuple((float(a), float(b)) for a, b in c["borrow_annual"]),
                   float(c["etf_bps"]), float(c["etf_borrow_annual"]), multiplier)

    def entry_bps(self, adv: float, is_etf: bool) -> float | None:
        if is_etf:
            return self.etf_bps * self.multiplier
        for lower, bps in self.tiers:
            if adv >= lower:
                return bps * self.multiplier
        return None

    def exit_bps(self, adv: float, is_etf: bool) -> float:
        bps = self.entry_bps(adv, is_etf)
        return bps if bps is not None else ILLIQUID_EXIT_BPS * self.multiplier

    def borrow_rate(self, adv: float, is_etf: bool) -> float:
        if is_etf:
            return self.etf_borrow * self.multiplier
        for lower, rate in self.borrow:
            if adv >= lower:
                return rate * self.multiplier
        return ILLIQUID_BORROW * self.multiplier


@dataclass(frozen=True)
class Policy:
    direction: str
    risk_per_trade: float
    max_positions: int
    max_per_sector: int
    max_position_weight: float
    long_cap: float
    short_cap: float
    gross_cap: float
    net_lo: float
    net_hi: float
    stop_mode: str
    hard_stop_R: float | None
    max_hold: int
    manage: bool
    max_gap_pct: float | None
    hedge_instruments: tuple[str, ...] = ()
    hedge_max_ratio: float = 0.0
    hedge_band: float = 0.02
    participation: float = 0.05
    forced_exit_loss: float = 0.04

    @classmethod
    def from_spec(cls, spec: Mapping[str, Any], cfg: Mapping[str, Any]) -> "Policy":
        pp, ex = spec["position_and_hedge_policy"], spec["exit_and_stop_geometry"]
        hedge = pp.get("hedge") or {}
        lim = cfg["limits"]
        return cls(pp["direction"], float(pp["risk_per_trade"]), int(pp["max_positions"]), int(pp["max_per_sector"]),
                   float(pp["max_position_weight"]), float(pp["long_cap"]), float(pp["short_cap"]),
                   float(pp["gross_cap"]), float(pp["net_range"][0]), float(pp["net_range"][1]), ex["stop_mode"],
                   float(ex["hard_stop_R"]) if ex.get("hard_stop_R") is not None else None,
                   int(ex["max_hold_sessions"]), bool(ex.get("manage", False)),
                   spec["entry_mechanism"].get("max_gap_pct"), tuple(hedge.get("instruments", ())),
                   float(hedge.get("max_ratio", 0.0)), float(hedge.get("rebalance_band", 0.02)),
                   float(lim["participation"]), float(lim["forced_exit_loss"]))


@dataclass
class Position:
    pid: int
    ticker: str
    side: int                     # +1 long, -1 short
    shares: int
    kind: str                     # trade | hedge
    decided_idx: int
    entry_idx: int
    open_px: float                # fill open before costs (R basis)
    stop: float
    initial_stop: float
    hard: float | None
    rps: float
    R0: float
    params_version: int
    sector: str
    tag: str
    signal_id: str
    entry_cost: float = 0.0
    exit_cost: float = 0.0
    borrow: float = 0.0
    dividends: float = 0.0        # signed cash: + received (long), - paid (short)
    cash_in_lieu: float = 0.0
    held: int = 0
    last_px: float = 0.0
    stale: int = 0
    pending: str | None = None
    equity_at_entry: float = 0.0
    exit_idx: int | None = None
    exit_px: float | None = None
    exit_reason: str | None = None


@dataclass
class Order:
    signal_id: str
    ticker: str
    side: int
    shares: int
    ref: float
    stop: StopLevel | StopClipOpen
    priority: float
    tag: str
    decided_idx: int
    params_version: int
    order_no: int
    queue_state: dict = field(default_factory=dict)


def signal_id(strategy: str, version: int, day: str, ticker: str, side: int) -> str:
    return hashlib.sha256(f"{strategy}|{version}|{day}|{ticker}|{side}".encode()).hexdigest()[:16]


def tie_key(ticker: str) -> str:
    return hashlib.sha256(f"harness-tie:{ticker}".encode()).hexdigest()


def resolve_stop(stop: StopLevel | StopClipOpen, price: float, side: int) -> float | None:
    """Initial stop for a fill at `price`. StopClipOpen: signed distance (long: price - raw; short: raw - price)
    clipped to [lo, hi] x sigma x price."""
    if isinstance(stop, StopLevel):
        return float(stop.price) if math.isfinite(stop.price) else None
    if isinstance(stop, StopClipOpen):
        if not (math.isfinite(stop.raw) and math.isfinite(stop.sigma) and stop.sigma > 0 and 0 < stop.lo <= stop.hi):
            return None
        dist = (price - stop.raw) if side > 0 else (stop.raw - price)
        dist = min(max(dist, stop.lo * stop.sigma * price), stop.hi * stop.sigma * price)
        return price - side * dist
    return None


def scale_stop(stop: StopLevel | StopClipOpen, ratio: float) -> StopLevel | StopClipOpen:
    if isinstance(stop, StopLevel):
        return StopLevel(stop.price / ratio)
    return StopClipOpen(stop.raw / ratio, stop.sigma, stop.lo, stop.hi)


class Engine:
    def __init__(self, panel: Panel, elig: Eligibility, policy: Policy, costs: Costs, decider: Any, *,
                 strategy_id: str, version: int, params_by_version: Mapping[int, Mapping[str, Any]],
                 schedule: Sequence[tuple[int, int]], initial_equity: float, mode: str = "backtest",
                 cash_proxy: str = "BIL"):
        if mode not in ("backtest", "holdout", "forward"):
            raise EngineError(f"MODE: {mode}")
        self.p, self.elig, self.pol, self.costs, self.decider = panel, elig, policy, costs, decider
        self.sid, self.version, self.mode = strategy_id, version, mode
        self.params = {int(k): dict(v) for k, v in params_by_version.items()}
        self.schedule = sorted((int(a), int(b)) for a, b in schedule)
        self.cash = float(initial_equity)
        self.initial_equity = float(initial_equity)
        self.positions: dict[str, Position] = {}
        self.hedges: dict[str, Position] = {}
        self.orders: list[Order] = []
        self.hedge_targets: dict[str, float] | None = None
        self.closed: list[Position] = []
        self.daily: list[dict[str, Any]] = []
        self.order_log: list[dict[str, Any]] = []
        self.notes: dict[str, int] = {}
        self.cash_proxy = cash_proxy
        self.prev_free_cash: float | None = None
        self.hedge_pnl = 0.0
        self.pid = 0
        self.order_no = 0
        self.equity = float(initial_equity)
        self.unsettled = False
        self.vetoes: set[str] = set()
        self.fed = -1
        self.traded_turnover = 0.0
        self.costs_paid = 0.0
        self.decisions: dict[int, dict[str, Any]] = {}
        self.requests: dict[int, dict[str, Any]] = {}

    # ------------------------------------------------------------ helpers
    def note(self, code: str) -> None:
        self.notes[code] = self.notes.get(code, 0) + 1

    def version_at(self, t: int) -> int:
        v = self.schedule[0][1]
        for start, ver in self.schedule:
            if start <= t:
                v = ver
        return v

    def px(self, ticker: str, f: str, t: int) -> float:
        return float(self.p.data[ticker][f][t])

    def has_bar(self, ticker: str, t: int) -> bool:
        return bool(self.p.valid[ticker][t])

    def is_etf(self, ticker: str) -> bool:
        return ticker in self.p.etfs

    def adv(self, ticker: str, t: int) -> float:
        v = self.p.adv20[ticker][t]
        return float(v) if np.isfinite(v) else 0.0

    def all_positions(self) -> list[Position]:
        return list(self.positions.values()) + list(self.hedges.values())

    def exposures(self, t: int, use_open: bool = False) -> dict[str, float]:
        out = {"long": 0.0, "short": 0.0, "base_long": 0.0, "base_short": 0.0}
        for pos in self.all_positions():
            price = self.px(pos.ticker, "o", t) if (use_open and self.has_bar(pos.ticker, t)) else pos.last_px
            mv = pos.shares * price
            key = "long" if pos.side > 0 else "short"
            out[key] += mv
            if pos.kind == "trade":
                out["base_" + key] += mv
        return out

    def mark_equity(self) -> float:
        return self.cash + sum(pos.side * pos.shares * pos.last_px for pos in self.all_positions())

    def pnl(self, pos: Position, price: float) -> float:
        return (pos.side * (price - pos.open_px) * pos.shares + pos.dividends + pos.cash_in_lieu - pos.entry_cost
                - pos.exit_cost - pos.borrow)

    # ------------------------------------------------------------ vetoes (forward only)
    def apply_vetoes(self, vetoes: Sequence[Mapping[str, Any]], cutoff_utc: str) -> None:
        if self.mode != "forward":
            raise EngineError("VETO_NOT_ALLOWED: external vetoes are accepted only in forward mode")
        for v in vetoes:
            if not all(v.get(k) for k in ("signal_id", "decided_at", "model", "input_sha256")):
                self.note("VETO_INCOMPLETE")
                continue
            if str(v["decided_at"]) > cutoff_utc:
                self.note("VETO_LATE")
                continue
            self.vetoes.add(str(v["signal_id"]))

    # ------------------------------------------------------------ closing a position
    def _close(self, pos: Position, t: int, price: float, reason: str) -> None:
        # Cost tier from the decision day behind the execution (the last close before session t: pending exits,
        # stops and scheduled time exits are all set by then), not from session t's own volume.
        bps = self.costs.exit_bps(self.adv(pos.ticker, t - 1), self.is_etf(pos.ticker))
        notional = pos.shares * price
        cost = notional * bps / 1e4
        self.cash += pos.side * notional - cost
        pos.exit_cost += cost
        self.costs_paid += cost
        self.traded_turnover += notional
        pos.exit_idx, pos.exit_px, pos.exit_reason = t, price, reason
        if pos.kind == "hedge":
            self.hedge_pnl += self.pnl(pos, price)
            self.hedges.pop(pos.ticker, None)
        else:
            self.positions.pop(pos.ticker, None)
        self.closed.append(pos)

    # ------------------------------------------------------------ the session
    def feed(self, t: int) -> None:
        """Warm-up session: the plugin host receives the day's data, the account does nothing."""
        self._send(t, None)

    def step(self, t: int) -> None:
        self._corporate_actions(t)
        self._open(t)
        self._intraday(t)
        self._closing(t)
        self._decide(t)

    def _send(self, t: int, decide: Mapping[str, Any] | None) -> dict[str, Any]:
        if t != self.fed + 1:
            raise EngineError(f"FEED_SEQUENCE: {self.fed} then {t}")
        self.fed = t
        return self.decider.day(day_payload(self.p, self.elig, t), decide)

    def _corporate_actions(self, t: int) -> None:
        for pos in self.all_positions():
            a = self.p.data[pos.ticker]
            div = float(a["div"][t])
            if div and math.isfinite(div):
                cash = pos.shares * div * pos.side
                self.cash += cash
                pos.dividends += cash
            ratio = float(a["split"][t])
            if ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
                exact = pos.shares * ratio
                whole = math.floor(exact + 1e-9)
                frac = exact - whole
                for attr in ("open_px", "stop", "initial_stop", "rps", "last_px"):
                    setattr(pos, attr, getattr(pos, attr) / ratio)
                if pos.hard is not None:
                    pos.hard /= ratio
                pos.shares = whole
                if frac > 1e-9:
                    # Held shares only (orders below are floored): the fraction is settled at the effective date's
                    # open as a paper proxy for the issuer's cash in lieu, no fee. Without that open there is no
                    # amount to book -> the account cannot be settled (design section 3.4).
                    if not self.has_bar(pos.ticker, t):
                        self.unsettled = True
                        self.note("CASH_IN_LIEU_NO_PRICE")
                    else:
                        lieu = frac * self.px(pos.ticker, "o", t) * pos.side
                        self.cash += lieu
                        pos.cash_in_lieu += lieu - frac * pos.open_px * pos.side
                        self.note("CASH_IN_LIEU")
                if whole == 0:
                    pos.exit_idx, pos.exit_px, pos.exit_reason = t, pos.open_px, "cash_in_lieu"
                    if pos.kind == "hedge":
                        self.hedge_pnl += self.pnl(pos, pos.open_px)
                        self.hedges.pop(pos.ticker, None)
                    else:
                        self.positions.pop(pos.ticker, None)
                    self.closed.append(pos)
        for od in self.orders:
            ratio = float(self.p.data[od.ticker]["split"][t])
            if ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
                od.shares = math.floor(od.shares * ratio + 1e-9)
                od.ref /= ratio
                od.stop = scale_stop(od.stop, ratio)
                self.note("ORDER_SPLIT_CONVERTED")

    def _open(self, t: int) -> None:
        for pos in list(self.all_positions()):
            if pos.pending and self.has_bar(pos.ticker, t):
                self._close(pos, t, self.px(pos.ticker, "o", t), pos.pending)
        for pos in list(self.positions.values()):
            if not self.has_bar(pos.ticker, t):
                continue
            o = self.px(pos.ticker, "o", t)
            if self.pol.stop_mode == "hybrid" and pos.hard is not None and (o - pos.hard) * pos.side <= 0:
                self._close(pos, t, o, "hard_stop_gap")
            elif self.pol.stop_mode == "intraday" and (o - pos.stop) * pos.side <= 0:
                self._close(pos, t, o, "stop_gap")
        orders, self.orders = self.orders, []
        for od in orders:
            self._fill(od, t)
        if self.hedge_targets is not None:
            self._rebalance_hedges(t, self.hedge_targets)
            self.hedge_targets = None

    def fill_rooms(self, t: int) -> dict[str, float]:
        eq = self.equity
        ex = self.exposures(t, use_open=True)
        net = ex["long"] - ex["short"]
        return {"equity": eq, "long_room": self.pol.long_cap * eq - ex["long"],
                "short_room": self.pol.short_cap * eq - ex["short"],
                "gross_room": self.pol.gross_cap * eq - ex["long"] - ex["short"],
                "net_up_room": self.pol.net_hi * eq - net, "net_down_room": net - self.pol.net_lo * eq,
                "free_cash": self.cash - ex["short"]}

    def _log(self, od: Order, status: str, **extra: Any) -> None:
        stop = od.stop
        self.order_log.append({"signal_id": od.signal_id, "ticker": od.ticker, "side": od.side,
                               "decided_idx": od.decided_idx, "ref": od.ref, "shares": od.shares,
                               "stop": {"type": "level", "price": stop.price} if isinstance(stop, StopLevel) else
                               {"type": "clip_open", "raw": stop.raw, "sigma": stop.sigma, "lo": stop.lo,
                                "hi": stop.hi},
                               "status": status, "params_version": od.params_version, "order_no": od.order_no,
                               "queue_state": od.queue_state, **extra})

    def _fill(self, od: Order, t: int) -> None:
        rooms = self.fill_rooms(t)
        if od.signal_id in self.vetoes:
            self._log(od, "vetoed", fill_state=rooms)
            return
        if od.ticker in self.positions or not self.has_bar(od.ticker, t):
            self._log(od, "unfilled", reason="no_bar" if od.ticker not in self.positions else "held",
                      fill_state=rooms)
            return
        o = self.px(od.ticker, "o", t)
        shares, stop, reason = fill_shares(od, o, rooms, self.pol, self.costs, self.adv(od.ticker, od.decided_idx),
                                           self.is_etf(od.ticker))
        if shares <= 0:
            self._log(od, "unfilled", reason=reason, fill_state=rooms)
            return
        bps = self.costs.entry_bps(self.adv(od.ticker, od.decided_idx), self.is_etf(od.ticker))
        notional = shares * o
        cost = notional * bps / 1e4
        self.cash -= od.side * notional + cost
        self.costs_paid += cost
        self.traded_turnover += notional
        rps = abs(o - stop)
        hard = o - od.side * self.pol.hard_stop_R * rps if (self.pol.stop_mode == "hybrid" and self.pol.hard_stop_R) \
            else None
        self.pid += 1
        pos = Position(self.pid, od.ticker, od.side, shares, "trade", od.decided_idx, t, o, stop, stop, hard, rps,
                       rps * shares, od.params_version, self.elig.sector_of(od.ticker), od.tag, od.signal_id,
                       entry_cost=cost, last_px=o, equity_at_entry=rooms["equity"])
        self.positions[od.ticker] = pos
        self._log(od, "filled", fill_idx=t, fill_open=o, final_stop=stop, filled_shares=shares, pid=pos.pid,
                  fill_state=rooms)

    def _rebalance_hedges(self, t: int, targets: Mapping[str, float]) -> None:
        """At the open of t, after pending exits, gap stops and new entries (design section 3.6): the targets decided
        at t-1 are clipped again against the base exposure that is actually held now (direction, at most
        max_ratio x |base net|, zero when the base is flat), then each hedge trades only the difference, capped so
        that long, short, gross and net limits and (for buys) free cash still hold."""
        eq = self.equity
        if eq <= 0:
            return
        ex = self.exposures(t, use_open=True)
        base_net = (ex["base_long"] - ex["base_short"]) / eq
        clipped = {k: float(w) for k, w in targets.items() if base_net != 0.0 and float(w) * base_net < 0}
        total = sum(abs(w) for w in clipped.values())
        limit = self.pol.hedge_max_ratio * abs(base_net)
        if total > limit and total > 0:
            self.note("HEDGE_CLIPPED_AT_OPEN")
            clipped = {k: w * limit / total for k, w in clipped.items()}
        for etf in sorted(set(clipped) | set(self.hedges)):
            if not self.has_bar(etf, t):
                continue
            o = self.px(etf, "o", t)
            target_w = clipped.get(etf, 0.0)
            cur = self.hedges.get(etf)
            side = 1 if target_w > 0 else -1
            flip = cur is not None and (target_w == 0.0 or cur.side != side)
            cur_signed = cur.side * cur.shares if cur else 0
            if abs(target_w - cur_signed * o / eq) <= self.pol.hedge_band and not flip:
                continue
            uncapped = want = math.floor(abs(target_w) * eq / o) if target_w else 0
            if flip:
                self._close(cur, t, o, "hedge_rebalance")
                cur = None
            if want == 0:
                continue
            # caps with everything else as it stands at this open
            now = self.exposures(t, use_open=True)
            other_long = now["long"] - (cur.shares * o if cur and cur.side > 0 else 0.0)
            other_short = now["short"] - (cur.shares * o if cur and cur.side < 0 else 0.0)
            net_other = other_long - other_short
            if side > 0:
                room = min(self.pol.long_cap * eq - other_long, self.pol.net_hi * eq - net_other)
            else:
                room = min(self.pol.short_cap * eq - other_short, net_other - self.pol.net_lo * eq)
            room = min(room, self.pol.gross_cap * eq - other_long - other_short)
            want = min(want, math.floor(max(0.0, room) / o))
            have = cur.shares if cur else 0
            delta = want - have
            bps = self.costs.entry_bps(0.0, True)
            if delta > 0 and side > 0:
                free = self.cash - now["short"]
                delta = min(delta, math.floor(max(0.0, free) / (o * (1 + bps / 1e4))))
            if have + delta < uncapped:
                self.note("HEDGE_CAPPED")
            if have + delta == 0 and cur is not None:
                self._close(cur, t, o, "hedge_rebalance")     # capped to nothing: no zero-share position left
                continue
            if delta == 0:
                continue
            if delta < 0:
                self._reduce_hedge(cur, -delta, t, o, bps)
                continue
            cost = delta * o * bps / 1e4
            self.cash -= side * delta * o + cost
            self.costs_paid += cost
            self.traded_turnover += delta * o
            if cur is None:
                self.pid += 1
                self.hedges[etf] = Position(self.pid, etf, side, delta, "hedge", t - 1, t, o, math.nan, math.nan,
                                            None, 0.0, 0.0, 0, etf, "hedge", "", entry_cost=cost, last_px=o,
                                            equity_at_entry=eq)
            else:
                cur.open_px = (cur.open_px * cur.shares + o * delta) / (cur.shares + delta)
                cur.shares += delta
                cur.entry_cost += cost

    def _reduce_hedge(self, pos: Position, k: int, t: int, price: float, bps: float) -> None:
        """Partial close of a hedge at `price`: the cost falls on the k shares traded only."""
        cost = k * price * bps / 1e4
        share = k / pos.shares
        alloc_entry = pos.entry_cost * share
        alloc_borrow = pos.borrow * share
        alloc_div = pos.dividends * share
        alloc_lieu = pos.cash_in_lieu * share
        self.cash += pos.side * k * price - cost
        self.costs_paid += cost
        self.traded_turnover += k * price
        self.hedge_pnl += (pos.side * (price - pos.open_px) * k + alloc_div + alloc_lieu - alloc_entry - alloc_borrow
                           - cost)
        pos.entry_cost -= alloc_entry
        pos.borrow -= alloc_borrow
        pos.dividends -= alloc_div
        pos.cash_in_lieu -= alloc_lieu
        pos.shares -= k

    def _intraday(self, t: int) -> None:
        for pos in list(self.positions.values()):
            if not self.has_bar(pos.ticker, t):
                continue
            worst = self.px(pos.ticker, "l" if pos.side > 0 else "h", t)
            if self.pol.stop_mode == "hybrid" and pos.hard is not None and (worst - pos.hard) * pos.side <= 0:
                self._close(pos, t, pos.hard, "hard_stop")
            elif self.pol.stop_mode == "intraday" and (worst - pos.stop) * pos.side <= 0:
                self._close(pos, t, pos.stop, "stop")

    def _closing(self, t: int) -> None:
        for pos in self.all_positions():
            if self.has_bar(pos.ticker, t):
                pos.last_px = self.px(pos.ticker, "c", t)
                pos.held += 1
                pos.stale = 0
            else:
                pos.stale += 1
                if pos.stale > 20:
                    self.unsettled = True
        # pre-scheduled time exits fill at this close, before the day's equity is written
        for pos in list(self.positions.values()):
            if self.has_bar(pos.ticker, t) and pos.held >= self.pol.max_hold:
                self._close(pos, t, pos.last_px, "time")
        for pos in self.all_positions():
            if pos.side < 0:
                fee = pos.shares * pos.last_px * self.costs.borrow_rate(self.adv(pos.ticker, t), self.is_etf(pos.ticker)) / 252
                self.cash -= fee
                pos.borrow += fee
                self.costs_paid += fee
        proxy = self.p.data.get(self.cash_proxy)
        if proxy is not None and t > 0 and self.prev_free_cash is not None and self.prev_free_cash > 0:
            c0, c1 = proxy["adj"][t - 1], proxy["adj"][t]
            if np.isfinite(c0) and np.isfinite(c1) and c0 > 0:
                self.cash += self.prev_free_cash * (c1 / c0 - 1)
        ex = self.exposures(t)
        self.equity = self.mark_equity()
        self.prev_free_cash = self.cash - ex["short"]
        hedge_unreal = sum(self.pnl(h, h.last_px) for h in self.hedges.values())
        self.daily.append({"t": t, "date": self.p.calendar[t], "equity": self.equity, "cash": self.cash,
                           "long": ex["long"], "short": ex["short"], "base_long": ex["base_long"],
                           "base_short": ex["base_short"], "hedge_pnl_cum": self.hedge_pnl + hedge_unreal,
                           "n": len(self.positions), "turnover_cum": self.traded_turnover,
                           "costs_cum": self.costs_paid})

    def _decide(self, t: int) -> None:
        self._decide_risk(t, self.equity)
        self._decide_plugin(t)

    def _decide_risk(self, t: int, equity: float) -> None:
        for pos in self.positions.values():
            if pos.pending or not self.has_bar(pos.ticker, t):
                continue
            if self.pol.stop_mode in ("close", "hybrid") and (pos.last_px - pos.stop) * pos.side <= 0:
                pos.pending = "stop_close"
            elif self.pnl(pos, pos.last_px) < -self.pol.forced_exit_loss * equity:
                pos.pending = "forced"

    def apply_manage(self, actions: Mapping[str, Any]) -> None:
        for ticker, act in (actions or {}).items():
            pos = self.positions.get(ticker)
            if pos is None or pos.pending:
                continue
            if act.get("kind") == "exit":
                pos.pending = "manage:" + str(act.get("reason", ""))[:40]
            elif act.get("kind") == "tighten":
                level = float(act.get("price", float("nan")))
                if math.isfinite(level) and (level - pos.stop) * pos.side > 0 and (pos.last_px - level) * pos.side > 0:
                    pos.stop = level
                else:
                    self.note("TIGHTEN_REJECTED")

    def _decide_plugin(self, t: int) -> None:
        version = self.version_at(t)
        needed = {version} | {p.params_version for p in self.positions.values()}
        views = [self.view(pos) for pos in self.positions.values()]
        req = {"version": version, "params": {str(v): self.params[v] for v in sorted(needed)},
               "positions": views, "manage": bool(self.pol.manage), "candidates": True,
               "hedge": bool(self.pol.hedge_instruments)}
        self.requests[t] = req
        res = self._send(t, req)
        if res.get("signals") or res.get("manage") or res.get("hedge"):
            self.decisions[t] = {"signals": res.get("signals") or [], "manage": res.get("manage") or {},
                                 "hedge": res.get("hedge"), "positions": views, "version": version,
                                 "params": req["params"]}
        self.apply_manage(res.get("manage") or {})
        self._queue(res.get("signals") or [], t, version)
        if res.get("hedge") is not None and self.pol.hedge_instruments:
            self.hedge_targets = self._clip_hedge(res["hedge"], t)

    def view(self, pos: Position) -> dict[str, Any]:
        ur = self.pnl(pos, pos.last_px) / pos.R0 if pos.R0 else 0.0
        return {"ticker": pos.ticker, "side": "long" if pos.side > 0 else "short", "shares": pos.shares,
                "entry_day": self.p.calendar[pos.entry_idx], "sessions_held": pos.held, "fill_price": pos.open_px,
                "stop": pos.stop, "initial_stop": pos.initial_stop, "risk_per_share": pos.rps, "unrealized_R": ur,
                "params_version": pos.params_version}

    def _clip_hedge(self, targets: Mapping[str, float], t: int) -> dict[str, float]:
        ex = self.exposures(t)
        eq = self.equity
        base_net = (ex["base_long"] - ex["base_short"]) / eq if eq > 0 else 0.0
        out = {}
        for etf, w in targets.items():
            if etf not in self.pol.hedge_instruments:
                self.note("HEDGE_INSTRUMENT_REJECTED")
                continue
            w = float(w)
            if not math.isfinite(w) or w == 0.0:
                continue
            if base_net == 0.0 or w * base_net >= 0:
                self.note("HEDGE_DIRECTION_REJECTED")
                continue
            out[etf] = w
        total = sum(abs(w) for w in out.values())
        limit = self.pol.hedge_max_ratio * abs(base_net)
        if total > limit and total > 0:
            self.note("HEDGE_CLIPPED")
            out = {k: v * limit / total for k, v in out.items()}
        return out

    def _queue(self, raw_signals: Sequence[Mapping[str, Any]], t: int, version: int) -> None:
        eq = self.equity
        ex = self.exposures(t)
        day = self.p.calendar[t]
        held = {k for k, p in self.positions.items() if not p.pending}
        sectors: dict[str, int] = {}
        for k in held:
            s = self.positions[k].sector
            sectors[s] = sectors.get(s, 0) + 1
        slots = self.pol.max_positions - len(held)
        add_long = add_short = 0.0
        sigs = []
        for raw in raw_signals:
            try:
                sig = {"ticker": str(raw["ticker"]), "side": raw["side"], "stop": stop_from_json(raw["stop"]),
                       "priority": float(raw.get("priority", 0.0)), "tag": str(raw.get("tag", ""))[:40]}
            except (KeyError, TypeError, ValueError):
                self.note("SIGNAL_INVALID")
                continue
            if sig["side"] not in ("long", "short") or not math.isfinite(sig["priority"]):
                self.note("SIGNAL_INVALID")
                continue
            sigs.append(sig)
        sigs.sort(key=lambda s: (-s["priority"], tie_key(s["ticker"])))
        seen: set[str] = set()
        for sig in sigs:
            side = 1 if sig["side"] == "long" else -1
            tk = sig["ticker"]
            if (side > 0 and self.pol.direction == "short") or (side < 0 and self.pol.direction == "long"):
                self.note("SIGNAL_DIRECTION")
                continue
            if tk in held or tk in seen or tk not in self.p.data or not self.elig.tradable(tk, t, side):
                self.note("SIGNAL_NOT_TRADABLE")
                continue
            sector = self.elig.sector_of(tk)
            state = {"equity": eq, "slots": slots, "sector_count": sectors.get(sector, 0),
                     "long_room": self.pol.long_cap * eq - ex["long"] - add_long,
                     "short_room": self.pol.short_cap * eq - ex["short"] - add_short,
                     "gross_room": self.pol.gross_cap * eq - ex["long"] - ex["short"] - add_long - add_short,
                     "net_up_room": self.pol.net_hi * eq - (ex["long"] + add_long - ex["short"] - add_short),
                     "net_down_room": (ex["long"] + add_long - ex["short"] - add_short) - self.pol.net_lo * eq,
                     "taken_sectors": dict(sectors), "taken": sorted(held | seen)}
            if slots <= 0:
                self.note("NO_SLOT")
                continue
            if sectors.get(sector, 0) >= self.pol.max_per_sector:
                self.note("SECTOR_FULL")
                continue
            ref = self.px(tk, "c", t)
            shares, why = queue_shares(sig["stop"], side, ref, state, self.pol, self.adv(tk, t))
            if shares <= 0:
                self.note(why)
                continue
            seen.add(tk)
            slots -= 1
            sectors[sector] = sectors.get(sector, 0) + 1
            if side > 0:
                add_long += shares * ref
            else:
                add_short += shares * ref
            self.order_no += 1
            self.orders.append(Order(signal_id(self.sid, self.version, day, tk, side), tk, side, shares, ref,
                                     sig["stop"], sig["priority"], sig["tag"], t, version, self.order_no, state))

    # ------------------------------------------------------------ run helpers
    def run(self, start: int, end: int) -> None:
        for t in range(self.fed + 1, start):
            self.feed(t)
        for t in range(start, end + 1):
            self.step(t)


def queue_shares(stop: StopLevel | StopClipOpen, side: int, ref: float, state: Mapping[str, float], pol: Policy,
                 adv: float) -> tuple[int, str]:
    """Shares for an order decided at close price `ref` facing the account state `state` (the dollar rooms left after
    the orders queued before it). Shared by the engine and the same-day replacement control."""
    est = resolve_stop(stop, ref, side)
    if est is None or (ref - est) * side <= 0:
        return 0, "STOP_WRONG_SIDE"
    budget = pol.risk_per_trade * state["equity"]
    try:
        sized = size_position(ref, est, budget) if side > 0 else size_position(est, ref, budget)
    except PlanMathError as exc:
        return 0, str(exc).split(":", 1)[0]
    shares = sized["shares"]
    shares = min(shares, math.floor(pol.max_position_weight * state["equity"] / ref))
    shares = min(shares, math.floor(pol.participation * adv / ref))
    room = min(state["long_room"], state["net_up_room"]) if side > 0 else \
        min(state["short_room"], state["net_down_room"])
    room = min(room, state["gross_room"])
    shares = min(shares, math.floor(max(0.0, room) / ref))
    return (shares, "") if shares > 0 else (0, "SIZE_ZERO")


def fill_shares(od: Order, o: float, rooms: Mapping[str, float], pol: Policy, costs: Costs, adv: float,
                is_etf: bool) -> tuple[int, float, str]:
    """(shares, initial stop, reason) for an order at open price `o` facing `rooms` at the open. Only reduces."""
    if pol.max_gap_pct is not None and abs(o / od.ref - 1) > pol.max_gap_pct:
        return 0, math.nan, "gap"
    stop = resolve_stop(od.stop, o, od.side)
    if stop is None or (o - stop) * od.side <= 0:
        return 0, math.nan, "beyond_stop"
    bps = costs.entry_bps(adv, is_etf)
    if bps is None:
        return 0, stop, "untradable"
    eq = rooms["equity"]
    shares = min(od.shares, math.floor(pol.max_position_weight * eq / o))
    room = min(rooms["long_room"], rooms["net_up_room"]) if od.side > 0 else \
        min(rooms["short_room"], rooms["net_down_room"])
    room = min(room, rooms["gross_room"])
    shares = min(shares, math.floor(max(0.0, room) / o))
    if od.side > 0:
        shares = min(shares, math.floor(max(0.0, rooms["free_cash"]) / (o * (1 + bps / 1e4))))
    return (shares, stop, "") if shares > 0 else (0, stop, "capacity")


def trade_record(pos: Position, panel: Panel, marked_idx: int | None = None) -> dict[str, Any]:
    if marked_idx is not None:
        px_ = pos.last_px
        net = (pos.side * (px_ - pos.open_px) * pos.shares + pos.dividends + pos.cash_in_lieu - pos.entry_cost
               - pos.borrow)
        exit_idx, reason, status = marked_idx, "marked", "marked"
    else:
        px_ = pos.exit_px
        net = (pos.side * (px_ - pos.open_px) * pos.shares + pos.dividends + pos.cash_in_lieu - pos.entry_cost
               - pos.exit_cost - pos.borrow)
        exit_idx, reason, status = pos.exit_idx, pos.exit_reason, "closed"
    return {"pid": pos.pid, "ticker": pos.ticker, "side": pos.side, "kind": pos.kind, "sector": pos.sector,
            "decided_idx": pos.decided_idx, "entry_idx": pos.entry_idx, "exit_idx": exit_idx,
            "entry": panel.calendar[pos.entry_idx], "exit": panel.calendar[exit_idx], "status": status,
            "reason": reason, "shares": pos.shares, "open_px": pos.open_px, "exit_px": px_,
            "initial_stop": pos.initial_stop, "rps": pos.rps, "R0": pos.R0, "entry_cost": pos.entry_cost,
            "exit_cost": pos.exit_cost if marked_idx is None else 0.0, "borrow": pos.borrow,
            "dividends": pos.dividends + pos.cash_in_lieu, "net": net, "R": net / pos.R0 if pos.R0 else None,
            "held": pos.held, "equity_at_entry": pos.equity_at_entry, "params_version": pos.params_version,
            "signal_id": pos.signal_id, "tag": pos.tag}

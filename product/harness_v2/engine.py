"""Portfolio day-stepper of Harness v2: a subclass of the frozen v1 Engine. Design: harness-v2-core.md section 3.5.

Changes against v1 (everything else is inherited unchanged):
  1. long and short entries have separate slot budgets and separate per-sector counts; dedicated hedges use none;
     at the fill the slot and the sector are checked again against what is actually still held (a pending exit
     without a price keeps its slot), and the fill_state records that occupancy for the same-day controls;
  2. dedicated hedges (one-sided base only) trade only at two verifiable checkpoints:
       pre-open  orders sized at the previous close with what is known then: held base without pending exits, the
                 latest targets, room = max_ratio x |base| minus the legs that stay, account caps projected with the
                 queued entries; filled at the open;
       post-open market-on-close orders sized at the open with what the open revealed (pending exits and gap stops
                 done, entries filled, time exits scheduled for this close): every leg on the base's side or a flat
                 base is closed, legs above max_ratio x |base| are cut; filled at the close.
     Intraday stops are not verifiable before the close cut-off: their hedge residual stays until the next open and is
     counted in P&L and measured (hedge_residual). A required reduction without a price, or a non-positive equity at a
     checkpoint, sets HEDGE_INVARIANT (the evaluation is undecidable);
  3. MFE / MAE of every trade position, in R, from the fill open to each close, passed to the plugin's manage();
  4. ETFs: menu and liquidity enforced on the trusted fill path; slippage and borrow by 20-day dollar-volume tier;
     maximum holding period up to 252 sessions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

import numpy as np

from product.harness.engine import (ILLIQUID_BORROW, ILLIQUID_EXIT_BPS, Costs, Engine, EngineError, Order, Policy,  # noqa: F401
                                    Position, fill_shares, queue_shares, scale_stop, signal_id, tie_key, trade_record)
from product.harness.plugin_host import stop_from_json

HEDGE_TOL = 1e-9
REDUCE_TOL = 0.0025          # below the limit, a leg is cut to its target once it exceeds it by 0.25% of equity


@dataclass(frozen=True)
class Costs2(Costs):
    etf_tiers: tuple[tuple[float, float], ...] = ()
    etf_borrow_tiers: tuple[tuple[float, float], ...] = ()

    @classmethod
    def from_config(cls, cfg: Mapping[str, Any], multiplier: float = 1.0) -> "Costs2":
        c = cfg["costs"]
        return cls(tuple((float(a), float(b)) for a, b in c["slippage_bps"]),
                   tuple((float(a), float(b)) for a, b in c["borrow_annual"]),
                   10.0, 0.005, multiplier,
                   tuple((float(a), float(b)) for a, b in c["etf_slippage_bps"]),
                   tuple((float(a), float(b)) for a, b in c["etf_borrow_annual"]))

    def entry_bps(self, adv: float, is_etf: bool) -> float | None:
        if not is_etf:
            return super().entry_bps(adv, False)
        for lower, bps in self.etf_tiers:
            if adv >= lower:
                return bps * self.multiplier
        return None

    def exit_bps(self, adv: float, is_etf: bool) -> float:
        bps = self.entry_bps(adv, is_etf)
        return bps if bps is not None else ILLIQUID_EXIT_BPS * self.multiplier

    def borrow_rate(self, adv: float, is_etf: bool) -> float:
        if not is_etf:
            return super().borrow_rate(adv, False)
        for lower, rate in self.etf_borrow_tiers:
            if adv >= lower:
                return rate * self.multiplier
        return ILLIQUID_BORROW * self.multiplier


@dataclass(frozen=True)
class Policy2(Policy):
    long_slots: int = 0
    short_slots: int = 0
    max_per_sector_long: int = 1
    max_per_sector_short: int = 1
    etf_min_price: float = 5.0
    etf_min_history: int = 60
    etf_min_adv: float = 5e7
    etf_min_adv_short: float = 1e8

    @classmethod
    def from_spec(cls, spec: Mapping[str, Any], cfg: Mapping[str, Any]) -> "Policy2":
        pp, ex = spec["position_and_hedge_policy"], spec["exit_and_stop_geometry"]
        hedge = pp.get("hedge") or {}
        lim = cfg["limits"]
        em = cfg.get("etf_menu", {})
        ls, ss = int(pp["long_slots"]), int(pp["short_slots"])
        return cls(pp["direction"], float(pp["risk_per_trade"]), ls + ss,
                   max(int(pp["max_per_sector_long"]), int(pp["max_per_sector_short"])),
                   float(pp["max_position_weight"]), float(pp["long_cap"]), float(pp["short_cap"]),
                   float(pp["gross_cap"]), float(pp["net_range"][0]), float(pp["net_range"][1]), ex["stop_mode"],
                   float(ex["hard_stop_R"]) if ex.get("hard_stop_R") is not None else None,
                   int(ex["max_hold_sessions"]), bool(ex.get("manage", False)),
                   spec["entry_mechanism"].get("max_gap_pct"), tuple(hedge.get("instruments", ())),
                   float(hedge.get("max_ratio", 0.0)), float(hedge.get("rebalance_band", 0.02)),
                   float(lim["participation"]), float(lim["forced_exit_loss"]),
                   ls, ss, int(pp["max_per_sector_long"]), int(pp["max_per_sector_short"]),
                   float(em.get("min_price", 5.0)), int(em.get("min_history", 60)),
                   float(em.get("min_adv_usd", 5e7)), float(em.get("min_adv_short_usd", 1e8)))


class Engine2(Engine):
    def __init__(self, *args: Any, payload_fn: Callable[[int], dict] | None = None, **kw: Any):
        super().__init__(*args, **kw)
        if not isinstance(self.pol, Policy2):
            raise EngineError("POLICY: Engine2 needs Policy2")
        if self.pol.hedge_instruments and self.pol.direction not in ("long", "short"):
            raise EngineError("HEDGE_NEEDS_ONE_SIDED_BASE: dedicated hedges need direction long or short")
        self.payload_fn = payload_fn
        self.sent_states: dict[int, Any] = {}
        self.mfe: dict[int, float] = {}
        self.mfe_close: dict[int, float] = {}
        self.mae: dict[int, float] = {}
        self.hedge_raw_targets: dict[str, float] = {}
        self.preopen_orders: list[tuple[str, int, int]] = []     # (etf, side, signed share change)
        self.moc_orders: list[tuple[str, int]] = []              # (etf, shares to cover / sell)
        self.hedge_invariant_broken = False
        self.hedge_drift_max = 0.0
        self.hedge_residual_marks = 0
        self.hedge_log: list[dict[str, Any]] = []

    # ------------------------------------------------------------ helpers
    def _send(self, t: int, decide: Mapping[str, Any] | None) -> dict[str, Any]:
        if self.payload_fn is None:
            return super()._send(t, decide)
        if t != self.fed + 1:
            raise EngineError(f"FEED_SEQUENCE: {self.fed} then {t}")
        self.fed = t
        payload = self.payload_fn(t)
        self.sent_states[t] = payload.get("market_state")       # what the host received (D10 compares this)
        return self.decider.day(payload, decide)

    def _price(self, ticker: str, field: str, t: int) -> float | None:
        """The session's own open or close when it exists (an open fill does not depend on the close existing)."""
        v = float(self.p.data[ticker][field][t])
        return v if math.isfinite(v) and v > 0 else None

    def _broken(self, code: str) -> None:
        self.hedge_invariant_broken = True
        self.note(code)
        self.note("HEDGE_INVARIANT")

    def _base_net(self, pricing: Callable[[Position], float], exclude: set[str] = frozenset()) -> float:
        return sum(p.side * p.shares * pricing(p) for p in self.positions.values() if p.ticker not in exclude)

    def _legs_abs(self, pricing: Callable[[Position], float]) -> float:
        return sum(p.shares * pricing(p) for p in self.hedges.values())

    def _hedge_liquid(self, etf: str, t: int, side: int) -> bool:
        """New or larger hedge legs: the ETF menu floor on the decision day t."""
        a = self.p.data.get(etf)
        if a is None:
            return False
        c = float(a["c"][t])
        adv = self.adv(etf, t)
        floor = self.pol.etf_min_adv_short if side < 0 else self.pol.etf_min_adv
        return (math.isfinite(c) and c >= self.pol.etf_min_price and int(self.p.hist[etf][t]) >= self.pol.etf_min_history
                and adv >= floor and self.costs.entry_bps(adv, True) is not None)

    def _trade_leg(self, etf: str, side: int, delta: int, t: int, price: float, reason: str) -> None:
        """delta > 0 adds |delta| shares on `side`, delta < 0 removes them. Entry cost needs an entry tier (decision
        day t-1); removals use the exit tier."""
        cur = self.hedges.get(etf)
        if delta < 0:
            if cur is None:
                return
            k = min(cur.shares, -delta)
            self._reduce_hedge(cur, k, t, price, self.costs.exit_bps(self.adv(etf, t - 1), True))
            if cur.shares == 0:
                self.hedges.pop(etf, None)
                cur.exit_idx, cur.exit_px, cur.exit_reason = t, price, reason
                self.closed.append(cur)
            return
        bps = self.costs.entry_bps(self.adv(etf, t - 1), True)
        if bps is None or delta <= 0:
            return
        eq = self.equity
        cost = delta * price * bps / 1e4
        self.cash -= side * delta * price + cost
        self.costs_paid += cost
        self.traded_turnover += delta * price
        if cur is None:
            self.pid += 1
            self.hedges[etf] = Position(self.pid, etf, side, delta, "hedge", t - 1, t, price, math.nan, math.nan, None,
                                        0.0, 0.0, 0, etf, "hedge", "", entry_cost=cost, last_px=price,
                                        equity_at_entry=eq)
        else:
            cur.open_px = (cur.open_px * cur.shares + price * delta) / (cur.shares + delta)
            cur.shares += delta
            cur.entry_cost += cost

    # ------------------------------------------------------------ pre-open hedge orders (decided at the close of t)
    def _plan_preopen_hedges(self, t: int) -> None:
        """Orders for the next open, sized with the close of t: base = held positions without a pending exit.
        Orders are (etf, side, delta) with delta None = close every share held at execution."""
        self.preopen_orders = []
        if not self.pol.hedge_instruments and not self.hedges:
            return
        eq = self.equity
        if not (math.isfinite(eq) and eq > 0):
            self._broken("HEDGE_EQUITY")
            for etf, cur in sorted(self.hedges.items()):
                self.preopen_orders.append((etf, cur.side, None))
            return
        last = lambda p: p.last_px  # noqa: E731
        pending = {k for k, p in self.positions.items() if p.pending}
        b = self._base_net(last, exclude=pending)
        limit = self.pol.hedge_max_ratio * abs(b)
        targets = {}
        bw = b / eq
        for etf, w in self.hedge_raw_targets.items():
            if etf in self.pol.hedge_instruments and math.isfinite(w) and w != 0.0 and bw != 0.0 and w * bw < 0:
                targets[etf] = w
        tot = sum(abs(w) for w in targets.values())
        if tot > self.pol.hedge_max_ratio * abs(bw) and tot > 0:
            targets = {k: v * self.pol.hedge_max_ratio * abs(bw) / tot for k, v in targets.items()}
        keep: dict[str, int] = {}
        over = self._legs_abs(last) > limit * (1 + HEDGE_TOL)
        for etf, cur in sorted(self.hedges.items()):
            px = cur.last_px
            tw = targets.get(etf, 0.0)
            if tw == 0.0 or cur.side != (1 if tw > 0 else -1) or b == 0.0 or cur.side * b > 0:
                self.preopen_orders.append((etf, cur.side, None))
                continue
            want = math.floor(abs(tw) * eq / px)
            if cur.shares > want and (over or (cur.shares - want) * px / eq > REDUCE_TOL):
                self.preopen_orders.append((etf, cur.side, -(cur.shares - want)))
                keep[etf] = want
            else:
                keep[etf] = cur.shares
        kept = lambda: sum(keep[e] * self.hedges[e].last_px for e in keep)  # noqa: E731
        if kept() > limit * (1 + HEDGE_TOL):
            scale = limit / kept()
            for e in sorted(keep):
                new = math.floor(keep[e] * scale)
                if new < keep[e]:
                    self.preopen_orders.append((e, self.hedges[e].side, -(keep[e] - new)))
                    keep[e] = new
        room = limit - kept()
        bounds = self._projected_bounds(pending, {e: (self.hedges[e].side, keep[e], self.hedges[e].last_px)
                                                  for e in keep})
        adds = {}
        for etf in sorted(targets):
            side = 1 if targets[etf] > 0 else -1
            px = float(self.p.data[etf]["c"][t])
            if not (math.isfinite(px) and px > 0):
                continue
            have = keep.get(etf, 0)
            if abs(targets[etf]) - have * px / eq <= self.pol.hedge_band or not self._hedge_liquid(etf, t, side):
                continue
            want = math.floor(abs(targets[etf]) * eq / px)
            add = min(want - have, math.floor(max(0.0, room) / px), self._cap_shares(side, px, eq, bounds))
            if add > 0:
                self.preopen_orders.append((etf, side, add))
                adds[etf] = add
                room -= add * px
                v = add * px
                if side > 0:
                    for k in ("long_hi", "net_hi", "gross_hi"):
                        bounds[k] += v
                    bounds["net_lo"] += v
                    bounds["cash_lo"] -= v
                else:
                    for k in ("short_hi", "gross_hi"):
                        bounds[k] += v
                    bounds["net_hi"] -= v
                    bounds["net_lo"] -= v
        self.hedge_log.append({"t": t, "point": "preopen", "base": b, "limit": limit, "keep": dict(keep),
                               "adds": adds, "prices": {e: float(self.p.data[e]["c"][t]) for e in set(keep) | set(adds)},
                               "orders": list(self.preopen_orders)})

    def _projected_bounds(self, pending: set[str], legs: Mapping[str, tuple[int, int, float]]) -> dict[str, float]:
        """The account at the next open as known at the close of t, at the close of t: held positions without a
        pending exit, the legs that stay after tonight's reductions, and the queued entries taken in the adverse case
        for each bound (filled for the long, short, gross and upper-net bounds and for cash; not filled for the
        lower-net bound when they are longs, filled when they are shorts)."""
        long_ = short = 0.0
        for p in self.positions.values():
            if p.ticker in pending:
                continue
            if p.side > 0:
                long_ += p.shares * p.last_px
            else:
                short += p.shares * p.last_px
        for side, shares, px in legs.values():
            if side > 0:
                long_ += shares * px
            else:
                short += shares * px
        q_long = sum(od.shares * od.ref for od in self.orders if od.side > 0)
        q_short = sum(od.shares * od.ref for od in self.orders if od.side < 0)
        return {"long_hi": long_ + q_long, "short_hi": short + q_short, "gross_hi": long_ + short + q_long + q_short,
                "net_hi": long_ + q_long - short, "net_lo": long_ - short - q_short,
                "cash_lo": self.cash - q_long - short - q_short}

    def _cap_shares(self, side: int, px: float, eq: float, b: Mapping[str, float]) -> int:
        if side > 0:
            room = min(self.pol.long_cap * eq - b["long_hi"], self.pol.net_hi * eq - b["net_hi"],
                       b["cash_lo"] / (1 + 0.002))
        else:
            room = min(self.pol.short_cap * eq - b["short_hi"], b["net_lo"] - self.pol.net_lo * eq)
        room = min(room, self.pol.gross_cap * eq - b["gross_hi"])
        return max(0, math.floor(room / px))

    # ------------------------------------------------------------ the open (only what the open reveals)
    def _has_open(self, ticker: str, t: int) -> bool:
        return self._price(ticker, "o", t) is not None

    def exposures(self, t: int, use_open: bool = False) -> dict[str, float]:
        out = {"long": 0.0, "short": 0.0, "base_long": 0.0, "base_short": 0.0}
        for pos in self.all_positions():
            price = self.px(pos.ticker, "o", t) if (use_open and self._has_open(pos.ticker, t)) else pos.last_px
            mv = pos.shares * price
            key = "long" if pos.side > 0 else "short"
            out[key] += mv
            if pos.kind == "trade":
                out["base_" + key] += mv
        return out

    def _corporate_actions(self, t: int) -> None:
        """v1 corporate actions with the open as the only same-day field (cash in lieu at the open), and the pending
        pre-open hedge orders converted by the split like any other pending order."""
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
                    if not self._has_open(pos.ticker, t):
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
        conv = []
        for etf, side, delta in self.preopen_orders:
            ratio = float(self.p.data[etf]["split"][t])
            if delta is not None and ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
                delta = int(math.copysign(math.floor(abs(delta) * ratio + 1e-9), delta))
                self.note("HEDGE_ORDER_SPLIT_CONVERTED")
            conv.append((etf, side, delta))
        self.preopen_orders = conv

    def _open(self, t: int) -> None:
        for pos in list(self.positions.values()):
            if pos.pending and self._has_open(pos.ticker, t):
                self._close(pos, t, self.px(pos.ticker, "o", t), pos.pending)
        for pos in list(self.positions.values()):
            if not self._has_open(pos.ticker, t):
                continue
            o = self.px(pos.ticker, "o", t)
            if self.pol.stop_mode == "hybrid" and pos.hard is not None and (o - pos.hard) * pos.side <= 0:
                self._close(pos, t, o, "hard_stop_gap")
            elif self.pol.stop_mode == "intraday" and (o - pos.stop) * pos.side <= 0:
                self._close(pos, t, o, "stop_gap")
        orders, self.orders = self.orders, []
        for od in orders:
            self._fill(od, t)
        self.hedge_targets = None
        self._execute_preopen(t)
        self._plan_post_open(t)

    def _intraday(self, t: int) -> None:
        for pos in list(self.positions.values()):
            worst = self._price(pos.ticker, "l" if pos.side > 0 else "h", t)
            if worst is None or not self._has_open(pos.ticker, t):
                continue
            if self.pol.stop_mode == "hybrid" and pos.hard is not None and (worst - pos.hard) * pos.side <= 0:
                self._close(pos, t, pos.hard, "hard_stop")
            elif self.pol.stop_mode == "intraday" and (worst - pos.stop) * pos.side <= 0:
                self._close(pos, t, pos.stop, "stop")

    def _execute_preopen(self, t: int) -> None:
        for etf, side, delta in self.preopen_orders:
            o = self._price(etf, "o", t)
            cur = self.hedges.get(etf)
            if delta is None:
                if cur is None:
                    continue
                delta = -cur.shares
            if o is None:
                if delta < 0:
                    self._broken("HEDGE_NO_PRICE")
                continue
            self._trade_leg(etf, side, delta, t, o, "hedge_rebalance")
        self.preopen_orders = []

    def _open_equity(self, t: int) -> float:
        return self.cash + sum(p.side * p.shares * (self._price(p.ticker, "o", t) or p.last_px)
                               for p in self.all_positions())

    def _plan_post_open(self, t: int) -> None:
        """Market-on-close orders sized with what the open revealed (design v2 3.5 item 2): pending exits and gap
        stops done, entries filled, time exits scheduled for this close (known since the previous close)."""
        self.moc_orders = []
        if self.pol.hedge_instruments:
            eq_open = self._open_equity(t)
            if not (math.isfinite(eq_open) and eq_open > 0):
                self._broken("HEDGE_EQUITY")
        if not self.hedges:
            return
        at_open = lambda p: (self._price(p.ticker, "o", t) or p.last_px)  # noqa: E731
        expiring = {k for k, p in self.positions.items() if p.held + 1 >= self.pol.max_hold}
        b = self._base_net(at_open, exclude=expiring)
        legs = sorted(self.hedges.values(), key=lambda p: p.ticker)
        prices = {p.ticker: at_open(p) for p in legs}
        if b == 0.0 or any(p.side * b > 0 for p in legs):
            self.moc_orders = [(p.ticker, p.shares) for p in legs if b == 0.0 or p.side * b > 0]
        else:
            limit = self.pol.hedge_max_ratio * abs(b)
            have = self._legs_abs(at_open)
            if have > limit * (1 + HEDGE_TOL):
                scale = limit / have
                self.moc_orders = [(p.ticker, p.shares - math.floor(p.shares * scale)) for p in legs
                                   if math.floor(p.shares * scale) < p.shares]
        cut = dict(self.moc_orders)
        self.hedge_log.append({"t": t, "point": "open", "base": b, "legs": {p.ticker: p.side * p.shares for p in legs},
                               "prices": prices, "limit": self.pol.hedge_max_ratio * abs(b),
                               "legs_abs": self._legs_abs(at_open), "moc": list(self.moc_orders),
                               "after_moc": {p.ticker: p.side * (p.shares - cut.get(p.ticker, 0)) for p in legs}})

    # ------------------------------------------------------------ the close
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
        for pos in self.positions.values():
            if self.has_bar(pos.ticker, t) and pos.rps > 0:
                hi = self.px(pos.ticker, "h" if pos.side > 0 else "l", t)
                lo = self.px(pos.ticker, "l" if pos.side > 0 else "h", t)
                self.mfe[pos.pid] = max(self.mfe.get(pos.pid, 0.0), (hi - pos.open_px) * pos.side / pos.rps)
                self.mfe_close[pos.pid] = max(self.mfe_close.get(pos.pid, 0.0),
                                              (pos.last_px - pos.open_px) * pos.side / pos.rps)
                self.mae[pos.pid] = min(self.mae.get(pos.pid, 0.0), (lo - pos.open_px) * pos.side / pos.rps)
        for pos in list(self.positions.values()):
            if self.has_bar(pos.ticker, t) and pos.held >= self.pol.max_hold:
                self._close(pos, t, pos.last_px, "time")
        for etf, k in self.moc_orders:
            cur = self.hedges.get(etf)
            c = self._price(etf, "c", t)
            if cur is None or k <= 0:
                continue
            if c is None:
                self._broken("HEDGE_NO_PRICE")
                continue
            self._trade_leg(etf, cur.side, -k, t, c, "hedge_moc")
            self.note("HEDGE_MOC")
        self.moc_orders = []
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
        b = sum(p.side * p.shares * p.last_px for p in self.positions.values())
        h = sum(p.side * p.shares * p.last_px for p in self.hedges.values())
        self.daily.append({"t": t, "date": self.p.calendar[t], "equity": self.equity, "cash": self.cash,
                           "long": ex["long"], "short": ex["short"], "base_long": ex["base_long"],
                           "base_short": ex["base_short"], "hedge_pnl_cum": self.hedge_pnl + hedge_unreal,
                           "n": len(self.positions), "turnover_cum": self.traded_turnover,
                           "costs_cum": self.costs_paid, "base_net": b, "hedge_net": h})
        self._mark_hedges(b, h)

    def _mark_hedges(self, b: float, h: float) -> None:
        """Close mark: measure the residual between checkpoints (intraday stops, price drift); the next checkpoint
        removes it. A checkpoint that could not act was already flagged."""
        if self.pol.hedge_instruments and not (math.isfinite(self.equity) and self.equity > 0):
            self._broken("HEDGE_EQUITY")
        legs = list(self.hedges.values())
        if not legs:
            return
        if b == 0.0 or any(p.side * b > 0 for p in legs) or (b + h) * b < 0:
            self.hedge_residual_marks += 1
            self.note("HEDGE_RESIDUAL")
        limit = self.pol.hedge_max_ratio * abs(b)
        excess = (abs(h) - limit) / self.equity if self.equity > 0 else float("inf")
        self.hedge_drift_max = max(self.hedge_drift_max, excess)

    # ------------------------------------------------------------ decisions
    def _decide(self, t: int) -> None:
        super()._decide(t)
        self._plan_preopen_hedges(t)

    def _decide_plugin(self, t: int) -> None:
        version = self.version_at(t)
        needed = {version} | {p.params_version for p in self.positions.values()}
        views = [self.view(pos) for pos in self.positions.values()]
        req = {"version": version, "params": {str(v): self.params[v] for v in sorted(needed)},
               "positions": views, "manage": bool(self.pol.manage), "candidates": True,
               "hedge": bool(self.pol.hedge_instruments)}
        self.requests[t] = req
        res = self._send(t, req)
        if res.get("signals") or res.get("manage") or res.get("hedge") is not None:
            self.decisions[t] = {"signals": res.get("signals") or [], "manage": res.get("manage") or {},
                                 "hedge": res.get("hedge"), "positions": views, "version": version,
                                 "params": req["params"]}
        self.apply_manage(res.get("manage") or {})
        self._queue(res.get("signals") or [], t, version)
        if self.pol.hedge_instruments and res.get("hedge") is not None:
            raw = {}
            for etf, w in res["hedge"].items():
                if etf not in self.pol.hedge_instruments:
                    self.note("HEDGE_INSTRUMENT_REJECTED")
                    continue
                raw[etf] = float(w)
            self.hedge_raw_targets = raw

    def view(self, pos: Position) -> dict[str, Any]:
        v = super().view(pos)
        v.update({"mfe_R": self.mfe.get(pos.pid, 0.0), "mfe_close_R": self.mfe_close.get(pos.pid, 0.0),
                  "mae_R": self.mae.get(pos.pid, 0.0)})
        return v

    def _occupancy(self) -> dict[str, Any]:
        sectors: dict[int, dict[str, int]] = {1: {}, -1: {}}
        count = {1: 0, -1: 0}
        for p in self.positions.values():
            sectors[p.side][p.sector] = sectors[p.side].get(p.sector, 0) + 1
            count[p.side] += 1
        return {"codes": sorted(set(self.positions) | set(self.hedges)), "count": count, "sectors": sectors}

    def _queue(self, raw_signals: Sequence[Mapping[str, Any]], t: int, version: int) -> None:
        eq = self.equity
        ex = self.exposures(t)
        day = self.p.calendar[t]
        held = {k for k, p in self.positions.items() if not p.pending}
        sectors: dict[int, dict[str, int]] = {1: {}, -1: {}}
        count = {1: 0, -1: 0}
        for k in held:
            p = self.positions[k]
            sectors[p.side][p.sector] = sectors[p.side].get(p.sector, 0) + 1
            count[p.side] += 1
        slots = {1: self.pol.long_slots - count[1], -1: self.pol.short_slots - count[-1]}
        caps = {1: self.pol.max_per_sector_long, -1: self.pol.max_per_sector_short}
        tag = {1: "LONG", -1: "SHORT"}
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
        hedge_codes = set(self.hedges) | set(self.pol.hedge_instruments)
        for sig in sigs:
            side = 1 if sig["side"] == "long" else -1
            tk = sig["ticker"]
            if (side > 0 and self.pol.direction == "short") or (side < 0 and self.pol.direction == "long"):
                self.note("SIGNAL_DIRECTION")
                continue
            if (tk in held or tk in seen or tk in hedge_codes or tk not in self.p.data
                    or not self.elig.tradable(tk, t, side)):
                self.note("SIGNAL_NOT_TRADABLE")
                continue
            sector = self.elig.sector_of(tk)
            state = {"equity": eq, "side": side, "slots": slots[side], "sector_count": sectors[side].get(sector, 0),
                     "sector_cap": caps[side],
                     "long_room": self.pol.long_cap * eq - ex["long"] - add_long,
                     "short_room": self.pol.short_cap * eq - ex["short"] - add_short,
                     "gross_room": self.pol.gross_cap * eq - ex["long"] - ex["short"] - add_long - add_short,
                     "net_up_room": self.pol.net_hi * eq - (ex["long"] + add_long - ex["short"] - add_short),
                     "net_down_room": (ex["long"] + add_long - ex["short"] - add_short) - self.pol.net_lo * eq,
                     "taken_sectors": dict(sectors[side]), "taken": sorted(held | seen | set(self.hedges))}
            if slots[side] <= 0:
                self.note("NO_SLOT_" + tag[side])
                continue
            if sectors[side].get(sector, 0) >= caps[side]:
                self.note("SECTOR_FULL_" + tag[side])
                continue
            ref = self.px(tk, "c", t)
            shares, why = queue_shares(sig["stop"], side, ref, state, self.pol, self.adv(tk, t))
            if shares <= 0:
                self.note(why)
                continue
            seen.add(tk)
            slots[side] -= 1
            sectors[side][sector] = sectors[side].get(sector, 0) + 1
            if side > 0:
                add_long += shares * ref
            else:
                add_short += shares * ref
            self.order_no += 1
            self.orders.append(Order(signal_id(self.sid, self.version, day, tk, side), tk, side, shares, ref,
                                     sig["stop"], sig["priority"], sig["tag"], t, version, self.order_no, state))

    def fill_rooms(self, t: int) -> dict[str, Any]:
        rooms = super().fill_rooms(t)
        occ = self._occupancy()
        rooms.update({"codes": occ["codes"], "count_long": occ["count"][1], "count_short": occ["count"][-1],
                      "sectors_long": occ["sectors"][1], "sectors_short": occ["sectors"][-1],
                      "slots_long": self.pol.long_slots, "slots_short": self.pol.short_slots,
                      "cap_long": self.pol.max_per_sector_long, "cap_short": self.pol.max_per_sector_short})
        return rooms

    def _fill(self, od: Order, t: int) -> None:
        """v1 fill logic with the open as the only same-day field, and the occupancy re-check."""
        rooms = self.fill_rooms(t)
        if od.signal_id in self.vetoes:
            self._log(od, "vetoed", fill_state=rooms)
            return
        why = occupancy_block(od.ticker, od.side, self.elig.sector_of(od.ticker), rooms)
        if why:
            self._log(od, "unfilled", reason=why, fill_state=rooms)
            return
        o = self._price(od.ticker, "o", t)
        if o is None:
            self._log(od, "unfilled", reason="no_open", fill_state=rooms)
            return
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


def occupancy_block(ticker: str, side: int, sector: str, rooms: Mapping[str, Any]) -> str:
    """Reason an order cannot fill given what is actually held at the open ('' when it can): the code is taken
    (either side, or as a hedge), the side has no slot left, or the side's sector is full."""
    if ticker in set(rooms.get("codes", [])):
        return "code_occupied"
    key = "long" if side > 0 else "short"
    if rooms.get(f"count_{key}", 0) >= rooms.get(f"slots_{key}", 1 << 30):
        return "slot_occupied"
    if rooms.get(f"sectors_{key}", {}).get(sector, 0) >= rooms.get(f"cap_{key}", 1 << 30):
        return "sector_occupied"
    return ""


def trade_record2(eng: Engine2, pos: Position, marked_idx: int | None = None) -> dict[str, Any]:
    rec = trade_record(pos, eng.p, marked_idx=marked_idx)
    rec.update({"mfe_R": eng.mfe.get(pos.pid, 0.0), "mfe_close_R": eng.mfe_close.get(pos.pid, 0.0),
                "mae_R": eng.mae.get(pos.pid, 0.0)})
    return rec


class ShadowHedgeEngine(Engine2):
    """Sleeve C ablation (design v2 3.9): the base account runs exactly as without hedges; the hedge legs live in a
    sub-ledger (cash, costs, borrow, ETF dividends, splits) that never feeds the base account's equity, cash, exposure
    or slots. Targets and limits use the base account's exposure. At both hedge checkpoints the legs may only use the
    room the base leaves under the account caps (long, short, gross, net range, free cash for long legs), measured on
    base + sub-ledger with the combined equity at that checkpoint's own prices: the pre-open check rewrites the
    pre-open orders, the post-open check merges its cut into the same market-on-close orders (nothing trades at the
    open on what the open revealed). A non-positive combined equity flags ABLATION_CAPACITY (undecidable). The
    sub-ledger's cash earns no interest."""

    def __init__(self, *args: Any, **kw: Any):
        super().__init__(*args, **kw)
        self.shadow_cash = 0.0
        self.shadow_costs = 0.0
        self.shadow_turnover = 0.0
        self.shadow_borrow_cum = 0.0
        self.shadow_daily: list[dict[str, Any]] = []
        self.ablation_capacity = False
        self._costs_marks: list[tuple[str, float, float]] = []
        self.flag_days: list[tuple[str, str]] = []        # (session date, flag) for the gate-period status
        self.cut_days: list[tuple[str, str]] = []         # (session date, checkpoint) where the combined caps cut legs
        self._cur_t = 0

    def step(self, t: int) -> None:
        self._cur_t = t
        before = (self.ablation_capacity, self.hedge_invariant_broken, self.unsettled)
        super().step(t)
        after = (self.ablation_capacity, self.hedge_invariant_broken, self.unsettled)
        for name, b, a in zip(("capacity", "hedge_invariant", "unsettled"), before, after):
            if a and not b:
                self.flag_days.append((self.p.calendar[t], name))

    def all_positions(self) -> list[Position]:
        return list(self.positions.values())          # base only: equity, exposure, corporate actions, borrow

    def _in_shadow(self, fn: Callable[[], None]) -> None:
        saved = (self.cash, self.costs_paid, self.traded_turnover)
        self.cash, self.costs_paid, self.traded_turnover = self.shadow_cash, self.shadow_costs, self.shadow_turnover
        try:
            fn()
        finally:
            self.shadow_cash, self.shadow_costs, self.shadow_turnover = self.cash, self.costs_paid, self.traded_turnover
            self.cash, self.costs_paid, self.traded_turnover = saved

    def _trade_leg(self, etf: str, side: int, delta: int, t: int, price: float, reason: str) -> None:
        self._in_shadow(lambda: Engine2._trade_leg(self, etf, side, delta, t, price, reason))

    def _close(self, pos: Position, t: int, price: float, reason: str) -> None:
        if pos.kind == "hedge":
            self._in_shadow(lambda: Engine2._close(self, pos, t, price, reason))
        else:
            super()._close(pos, t, price, reason)

    def _projected_bounds(self, pending: set[str], legs: Mapping[str, tuple[int, int, float]]) -> dict[str, float]:
        out = super()._projected_bounds(pending, legs)
        out["cash_lo"] += self.shadow_cash           # base + sub-ledger cash for the free-cash bound
        return out

    # combined caps at both checkpoints (decided with the checkpoint's own prices, executed at its fill time) --------
    def _combined_ok(self, b_long: float, b_short: float, legs0: Mapping[str, tuple[int, int, float]],
                     legs: Mapping[str, tuple[int, int, float]], cash0: float,
                     net_bounds: tuple[float, float] | None = None) -> bool:
        """The sub-ledger may only use the room the base account leaves: every cap a leg can worsen is compared with
        max(cap x combined equity, the value without any leg), so holding no leg always satisfies it. `cash0` is the
        cash of the base exposure (b_long, b_short) as given: exits removed and queued entries counted are already in
        it, so cash0 + b_long - b_short + current legs = combined equity (trading at a price does not change equity);
        cash moves with the hypothetical trades. Long-side caps bind only with a long leg, short-side caps only with a
        short leg. `net_bounds` = (base net if queued shorts do not fill, base net if queued longs do not fill): the
        adverse case of each net bound."""
        legs0_net = sum(side * n * px for side, n, px in legs0.values())
        eq = cash0 + b_long - b_short + legs0_net
        if not (math.isfinite(eq) and eq > 0):
            return False
        cash_flat = cash0 + legs0_net                                        # cash after closing every current leg
        cash = cash_flat - sum(side * n * px for side, n, px in legs.values())
        l_long = sum(n * px for side, n, px in legs.values() if side > 0)
        l_short = sum(n * px for side, n, px in legs.values() if side < 0)
        lg, sh = b_long + l_long, b_short + l_short
        gross0 = b_long + b_short
        net_hi0, net_lo0 = net_bounds if net_bounds is not None else (b_long - b_short, b_long - b_short)
        tol = 1 + HEDGE_TOL
        if lg + sh > max(self.pol.gross_cap * eq * tol, gross0 + 1e-6):
            return False
        if l_long > 0 and (lg > max(self.pol.long_cap * eq * tol, b_long + 1e-6)
                           or net_hi0 + l_long - l_short > max(self.pol.net_hi * eq, net_hi0) + 1e-6
                           or cash - sh < min(0.0, cash_flat - b_short) - 1e-6):
            return False
        if l_short > 0 and (sh > max(self.pol.short_cap * eq * tol, b_short + 1e-6)
                            or net_lo0 + l_long - l_short < min(self.pol.net_lo * eq, net_lo0) - 1e-6):
            return False
        return True

    def _fit_legs(self, b_long: float, b_short: float, legs0: Mapping[str, tuple[int, int, float]],
                  legs: Mapping[str, tuple[int, int, float]], cash0: float,
                  net_bounds: tuple[float, float] | None = None) -> tuple[dict[str, int], bool]:
        """Largest common scale s in [0, 1] (bisection, whole shares rounded down) of the planned `legs` at which the
        caps hold; returns the shares per leg and capacity = True only when the combined equity is not positive (no
        leg always satisfies the room-left caps)."""
        if self._combined_ok(b_long, b_short, legs0, legs, cash0, net_bounds):
            return {e: n for e, (_, n, _) in legs.items()}, False
        scaled = lambda s: {e: (side, math.floor(n * s), px) for e, (side, n, px) in legs.items()}  # noqa: E731
        if not self._combined_ok(b_long, b_short, legs0, scaled(0.0), cash0, net_bounds):
            return {e: 0 for e in legs}, True
        lo, hi = 0.0, 1.0
        for _ in range(40):
            mid = (lo + hi) / 2
            if self._combined_ok(b_long, b_short, legs0, scaled(mid), cash0, net_bounds):
                lo = mid
            else:
                hi = mid
        return {e: v[1] for e, v in scaled(lo).items()}, False

    def _plan_preopen_hedges(self, t: int) -> None:
        """First checkpoint: Engine2's orders, then the combined caps at the close of t (queued entries counted as
        filled, the adverse case for the caps a leg can break); legs are scaled down in the same pre-open orders."""
        super()._plan_preopen_hedges(t)
        if not self.hedges and not self.preopen_orders:
            return
        legs0: dict[str, tuple[int, int, float]] = {e: (c.side, c.shares, c.last_px) for e, c in self.hedges.items()}
        result = dict(legs0)
        for etf, side, delta in self.preopen_orders:
            px = float(self.p.data[etf]["c"][t])
            px = px if math.isfinite(px) and px > 0 else (self.hedges[etf].last_px if etf in self.hedges else 0.0)
            have = result.get(etf, (side, 0, px))[1]
            new = 0 if delta is None else max(0, have + delta)
            result[etf] = (side, new, px)
            legs0.setdefault(etf, (side, 0, px))
        held = [p for p in self.positions.values() if not p.pending]      # pending exits leave at the next open
        gone = [p for p in self.positions.values() if p.pending]
        h_long = sum(p.shares * p.last_px for p in held if p.side > 0)
        h_short = sum(p.shares * p.last_px for p in held if p.side < 0)
        q_long = sum(od.shares * od.ref for od in self.orders if od.side > 0)
        q_short = sum(od.shares * od.ref for od in self.orders if od.side < 0)
        exit_cash = sum(p.side * p.shares * p.last_px for p in gone)
        cash = self.cash + self.shadow_cash + exit_cash - q_long + q_short
        nb = (h_long + q_long - h_short, h_long - h_short - q_short)       # (queued shorts unfilled, longs unfilled)
        fit, capacity = self._fit_legs(h_long + q_long, h_short + q_short, legs0, result, cash, nb)
        if capacity:
            self.ablation_capacity = True
            self.note("ABLATION_CAPACITY")
        if all(fit[e] == result[e][1] for e in result):
            return
        self.note("ABLATION_CUT")
        self.cut_days.append((self.p.calendar[t], "preopen"))
        orders = []
        for etf in sorted(result):
            side = result[etf][0]
            cur = self.hedges[etf].shares if etf in self.hedges else 0
            if fit[etf] == 0 and cur:
                orders.append((etf, self.hedges[etf].side, None))
            elif fit[etf] != cur:
                orders.append((etf, side, fit[etf] - cur))
        self.preopen_orders = orders
        if self.hedge_log and self.hedge_log[-1].get("t") == t and self.hedge_log[-1].get("point") == "preopen":
            self.hedge_log[-1]["orders"] = list(orders)
            self.hedge_log[-1]["combined_fit"] = dict(fit)

    def _plan_post_open(self, t: int) -> None:
        """Second checkpoint: Engine2's market-on-close plan, then the combined caps with what the open revealed (open
        prices, today's time exits excluded); any further cut is merged into the same market-on-close orders, so
        nothing trades at the open on what the open revealed."""
        super()._plan_post_open(t)
        if not self.hedges:
            return
        at_open = lambda p: (self._price(p.ticker, "o", t) or p.last_px)  # noqa: E731
        stay = [p for p in self.positions.values() if p.held + 1 < self.pol.max_hold]   # time exits at today's close
        gone = [p for p in self.positions.values() if p.held + 1 >= self.pol.max_hold]
        b_long = sum(p.shares * at_open(p) for p in stay if p.side > 0)
        b_short = sum(p.shares * at_open(p) for p in stay if p.side < 0)
        cut = dict(self.moc_orders)
        legs0 = {e: (p.side, p.shares, at_open(p)) for e, p in self.hedges.items()}
        rem = {e: (p.side, p.shares - cut.get(e, 0), at_open(p)) for e, p in self.hedges.items()}
        cash = self.cash + self.shadow_cash + sum(p.side * p.shares * at_open(p) for p in gone)
        fit, capacity = self._fit_legs(b_long, b_short, legs0, rem, cash)
        if capacity:
            self.ablation_capacity = True
            self.note("ABLATION_CAPACITY")
        if all(fit[e] == rem[e][1] for e in rem):
            return
        self.note("ABLATION_CUT")
        self.cut_days.append((self.p.calendar[t], "post_open"))
        self.moc_orders = [(e, self.hedges[e].shares - fit[e]) for e in sorted(rem)
                           if self.hedges[e].shares - fit[e] > 0]
        if self.hedge_log and self.hedge_log[-1].get("t") == t:
            self.hedge_log[-1]["moc"] = list(self.moc_orders)
            self.hedge_log[-1]["after_moc"] = {e: self.hedges[e].side * fit[e] for e in rem}

    # corporate actions on the legs ------------------------------------------------------------------------------
    def _corporate_actions(self, t: int) -> None:
        super()._corporate_actions(t)
        for pos in list(self.hedges.values()):
            a = self.p.data[pos.ticker]
            div = float(a["div"][t])
            if div and math.isfinite(div):
                cash = pos.shares * div * pos.side
                self.shadow_cash += cash
                pos.dividends += cash
            ratio = float(a["split"][t])
            if ratio != 1.0 and math.isfinite(ratio) and ratio > 0:
                exact = pos.shares * ratio
                whole = math.floor(exact + 1e-9)
                frac = exact - whole
                for attr in ("open_px", "last_px"):
                    setattr(pos, attr, getattr(pos, attr) / ratio)
                pos.shares = whole
                if frac > 1e-9:
                    o = self._price(pos.ticker, "o", t)
                    if o is None:
                        self._broken("HEDGE_NO_PRICE")
                    else:
                        lieu = frac * o * pos.side
                        self.shadow_cash += lieu
                        pos.cash_in_lieu += lieu - frac * pos.open_px * pos.side
                if whole == 0:
                    pos.exit_idx, pos.exit_px, pos.exit_reason = t, pos.open_px, "cash_in_lieu"
                    self.hedges.pop(pos.ticker, None)
                    self.closed.append(pos)

    def _closing(self, t: int) -> None:
        for pos in self.hedges.values():
            if self.has_bar(pos.ticker, t):
                pos.last_px = self.px(pos.ticker, "c", t)
                pos.stale = 0
            else:
                pos.stale += 1
                if pos.stale > 20:
                    self.unsettled = True
        super()._closing(t)
        for pos in self.hedges.values():
            if pos.side < 0:
                fee = pos.shares * pos.last_px * self.costs.borrow_rate(self.adv(pos.ticker, t), True) / 252
                self.shadow_cash -= fee
                pos.borrow += fee
                self.shadow_costs += fee
                self.shadow_borrow_cum += fee
        marks = sum(p.side * p.shares * p.last_px for p in self.hedges.values())
        if not (math.isfinite(self.equity + self.shadow_cash + marks) and self.equity + self.shadow_cash + marks > 0):
            self.ablation_capacity = True
            self.note("ABLATION_CAPACITY")
        date = self.p.calendar[t]
        self._costs_marks.append((date, self.shadow_costs, self.shadow_borrow_cum))
        self.shadow_daily.append({"t": t, "date": date, "shadow_equity": self.shadow_cash + marks,
                                  "base_equity": self.equity, "hedge_net": marks})

    def shadow_costs_by_year_until(self, year: int) -> float:
        rows = [c for d, c, _ in self._costs_marks if d[:4] <= str(year)]
        return rows[-1] if rows else 0.0

    def shadow_borrow_by_year_until(self, year: int) -> float:
        rows = [b for d, _, b in self._costs_marks if d[:4] <= str(year)]
        return rows[-1] if rows else 0.0

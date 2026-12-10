"""Plugin-facing API of Harness v2. Design: harness-v2-core.md section 3.3.

A v2 plugin may import only this module plus the whitelisted standard modules. Everything a v1 plugin sees is here
unchanged (re-exported); v2 adds MFE/MAE in the position view and market_state() in the day context.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from product.harness.api import (Action, Bars, DayContext as _V1Context, EarningsEvent, Exit, LeakError, Signal,  # noqa: F401
                                 StopClipOpen, StopLevel, TightenStop)


@dataclass(frozen=True)
class PositionView:
    ticker: str
    side: str
    shares: int
    entry_day: str
    sessions_held: int
    fill_price: float
    stop: float
    initial_stop: float
    risk_per_share: float
    unrealized_R: float
    params_version: int
    mfe_R: float = 0.0            # best intraday price since the fill (long: high, short: low) vs the fill open, in R
    mfe_close_R: float = 0.0      # the same with closes
    mae_R: float = 0.0            # worst intraday price since the fill, in R (<= 0 unless the trade never went against)


@dataclass(frozen=True)
class ThemeState:
    rs20: float | None
    rs60: float | None
    rs120: float | None
    dv_ratio: float | None


@dataclass(frozen=True)
class SectorState:
    n: int
    up20_share: float | None
    above50_share: float | None
    dv_ratio: float | None


@dataclass(frozen=True)
class MarketState:
    """Market-wide state known at the close of `day` (None where the source has no value)."""
    day: str
    vix: float | None = None
    vix_term: float | None = None
    credit_chg20: float | None = None
    sector_above50: float | None = None
    stock_above50: float | None = None
    stock_up20: float | None = None
    themes: Mapping[str, ThemeState] = field(default_factory=dict)
    sectors: Mapping[str, SectorState] = field(default_factory=dict)


def market_state_from_json(d: Mapping[str, Any] | None) -> MarketState | None:
    if not d:
        return None
    th = {k: ThemeState(*(v.get(x) for x in ("rs20", "rs60", "rs120", "dv_ratio"))) for k, v in (d.get("themes") or {}).items()}
    se = {k: SectorState(int(v.get("n") or 0), v.get("up20_share"), v.get("above50_share"), v.get("dv_ratio"))
          for k, v in (d.get("sectors") or {}).items()}
    # read-only mappings: a plugin cannot keep state in the shared market state between calls
    return MarketState(str(d["day"]), d.get("vix"), d.get("vix_term"), d.get("credit_chg20"),
                       d.get("sector_above50"), d.get("stock_above50"), d.get("stock_up20"),
                       MappingProxyType(th), MappingProxyType(se))


class DayContext(_V1Context):
    """v1 context plus market_state(); built by the v2 host."""

    def __init__(self, *, day: str, params: Mapping[str, Any], params_by_version: Mapping[int, Mapping[str, Any]],
                 source: Any, t: int, positions: Sequence[PositionView]):
        super().__init__(day=day, params=params, params_by_version=params_by_version, source=source, t=t,
                         positions=positions)

    def market_state(self, lag: int = 0) -> MarketState | None:
        if lag < 0:
            raise LeakError(f"LEAK_ACCESS: market_state(lag={lag}) asks for data after {self.day}")
        return self._source.market_state(self._t, lag)


@dataclass
class Plugin:
    candidates: Any
    manage: Any = None
    hedge: Any = None
    meta: dict[str, Any] = field(default_factory=dict)

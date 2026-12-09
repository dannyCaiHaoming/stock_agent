"""Plugin-facing API of the Harness (frozen). A strategy plugin may import only this module plus the whitelisted
standard modules (see spec.py). Design: fucxxx-codex-spec/designs/harness-core.md section 3.3.

Prices seen by a plugin on decision day t are a total-return series anchored at t: bar k <= t equals the Yahoo adjusted
price times (actual close on t / adj_close on t). Only ratios inside [k, t] are used, so the series carries no
dividend or split that happens after t, and its last bar equals the actual close on t. Stops and levels a plugin
returns are in actual prices of day t.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

import numpy as np


class LeakError(RuntimeError):
    """A plugin asked for data after its decision day."""


@dataclass(frozen=True)
class StopLevel:
    price: float                      # actual price on the decision day


@dataclass(frozen=True)
class StopClipOpen:
    """Initial stop fixed at the fill open. Signed distance on the trade's side: long d = open - raw, short
    d = raw - open; d is clipped to [lo*sigma*open, hi*sigma*open] (a gap through raw gives the lo floor, e.g. raw 100,
    open 90, sigma 2% -> long stop 88.2); stop = open - d (long) or open + d (short)."""
    raw: float                        # actual price on the decision day (e.g. the reaction-day low)
    sigma: float                      # daily return standard deviation, a fraction
    lo: float = 1.0
    hi: float = 4.0


@dataclass(frozen=True)
class Signal:
    ticker: str
    side: str                         # "long" | "short"
    stop: StopLevel | StopClipOpen
    priority: float = 0.0
    tag: str = ""


@dataclass(frozen=True)
class Exit:
    reason: str = "manage"


@dataclass(frozen=True)
class TightenStop:
    price: float                      # actual price on the decision day; long may only raise, short only lower


Action = Exit | TightenStop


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


@dataclass(frozen=True)
class Bars:
    dates: tuple[str, ...]
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray
    dollar_volume: np.ndarray

    def __len__(self) -> int:
        return len(self.dates)


@dataclass(frozen=True)
class EarningsEvent:
    accepted_ny: str                  # 'YYYY-MM-DDTHH:MM' New York
    p_offset: int                     # P session relative to t (<= 0)
    d0_offset: int                    # D0 relative to t; +1 means D0 has not closed yet (no D0 observation)


class DayContext:
    """Read-only view of day t. Built by the engine; plugins must not touch attributes starting with '_'."""

    def __init__(self, *, day: str, params: Mapping[str, Any], params_by_version: Mapping[int, Mapping[str, Any]],
                 source: Any, t: int, positions: Sequence[PositionView]):
        self._source, self._t = source, t
        self.day = day
        self.params = dict(params)
        self._params_by_version = {k: dict(v) for k, v in params_by_version.items()}
        self._positions = tuple(positions)

    def params_of(self, version: int) -> dict[str, Any]:
        return dict(self._params_by_version[version])

    def universe(self) -> list[str]:
        return self._source.universe(self._t)

    def shortable(self) -> list[str]:
        return self._source.shortable(self._t)

    def bars(self, ticker: str, n: int, lag: int = 0) -> Bars:
        if lag < 0:
            raise LeakError(f"LEAK_ACCESS: bars({ticker!r}, lag={lag}) asks for data after {self.day}")
        return self._source.bars(ticker, self._t, n, lag)

    def etf_bars(self, symbol: str, n: int, lag: int = 0) -> Bars:
        if lag < 0:
            raise LeakError(f"LEAK_ACCESS: etf_bars({symbol!r}, lag={lag}) asks for data after {self.day}")
        return self._source.etf_bars(symbol, self._t, n, lag)

    def sector_of(self, ticker: str) -> str:
        return self._source.sector_of(ticker)

    def earnings(self, ticker: str) -> list[EarningsEvent]:
        return self._source.earnings(ticker, self._t)

    def earnings_today(self) -> list[tuple[str, EarningsEvent]]:
        return self._source.earnings_today(self._t)

    def positions(self) -> list[PositionView]:
        return list(self._positions)

    def sigma(self, ticker: str, n: int = 20) -> float | None:
        b = self.bars(ticker, n + 1)
        c = b.close
        if len(c) < n + 1 or not np.all(np.isfinite(c)) or np.any(c <= 0):
            return None
        r = c[1:] / c[:-1] - 1.0
        s = float(np.std(r))           # population standard deviation, as statistics.pstdev
        return s if s > 0 else None


@dataclass
class Plugin:
    """Loaded strategy plugin functions."""
    candidates: Callable[[DayContext], list[Signal]]
    manage: Callable[[DayContext, PositionView], Action | None] | None = None
    hedge: Callable[[DayContext], dict[str, float]] | None = None
    meta: dict[str, Any] = field(default_factory=dict)

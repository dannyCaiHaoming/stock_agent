"""Small explicit panels and scripted plugins for Harness engine tests."""

from __future__ import annotations

import json
from datetime import date, timedelta

import numpy as np

from product.harness.data import Eligibility, FIELDS, Panel
from product.harness.engine import Costs, Engine, Policy
from product.harness.runner import InProcessDecider

CFG = json.load(open("evals/harness/gate-v1.json"))


def days(n: int, start: date = date(2021, 1, 4)) -> list[str]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def flat(T: int, price: float, vol: float = 1e7) -> dict:
    c = np.full(T, float(price))
    return {"o": c.copy(), "h": c * 1.001, "l": c * 0.999, "c": c.copy(), "adj": c.copy(), "v": np.full(T, vol),
            "div": np.zeros(T), "split": np.ones(T)}


def set_bar(a: dict, i: int, o: float, h: float, lo: float, c: float) -> None:
    a["o"][i], a["h"][i], a["l"][i], a["c"][i], a["adj"][i] = o, h, lo, c, c


def make_panel(T: int, stocks: dict, sectors: dict | None = None, extra_etfs: tuple = ()) -> Panel:
    cal = days(T)
    data = {k: v for k, v in stocks.items()}
    etfs = {"SPY", "BIL", "XLK", *extra_etfs}
    for e in etfs:
        data.setdefault(e, flat(T, 100.0, vol=1e9))
    sector = {k: (sectors or {}).get(k, "XLK") for k in stocks}
    sector.update({e: e for e in etfs})
    return Panel(cal, data, sector, etfs, {k: [] for k in stocks}, set(), "test", {})


SCRIPT = '''
from product.harness.api import Signal, StopLevel, StopClipOpen
def candidates(ctx):
    out = []
    for item in ctx.params.get("script", []):
        if item["day"] == ctx.day:
            stop = StopLevel(item["stop"]) if "stop" in item else StopClipOpen(item["raw"], item["sigma"], 1, 4)
            out.append(Signal(item["ticker"], item["side"], stop, item.get("priority", 0.0)))
    return out
def hedge(ctx):
    return {k: v for k, v in ctx.params.get("hedge", {}).items()} if ctx.params.get("hedge") else {}
'''


def policy(**kw) -> Policy:
    base = dict(direction="long_short", risk_per_trade=0.01, max_positions=10, max_per_sector=10,
                max_position_weight=0.25, long_cap=1.0, short_cap=0.6, gross_cap=1.6, net_lo=-0.5, net_hi=1.0,
                stop_mode="hybrid", hard_stop_R=2.0, max_hold=60, manage=False, max_gap_pct=None,
                hedge_instruments=(), hedge_max_ratio=0.0, hedge_band=0.02, participation=0.05, forced_exit_loss=0.04)
    base.update(kw)
    return Policy(**base)


def run(panel: Panel, pol: Policy, params: dict, start: int = 0, end: int | None = None, mult: float = 1.0,
        min_history: int = 1) -> Engine:
    elig = Eligibility(panel, min_price=5, min_adv=5e6, min_history=min_history)
    dec = InProcessDecider(SCRIPT, panel.sector, sorted(panel.etfs), panel.T)
    eng = Engine(panel, elig, pol, Costs.from_config(CFG, mult), dec, strategy_id="t", version=1,
                 params_by_version={0: params}, schedule=[(0, 0)], initial_equity=1_000_000)
    eng.run(start, panel.T - 1 if end is None else end)
    return eng

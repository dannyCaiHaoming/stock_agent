"""Small explicit panels and scripted v2 plugins for Harness v2 engine tests."""

from __future__ import annotations

import json

from product.harness_v2.data import Eligibility2
from product.harness_v2.engine import Costs2, Engine2, Policy2
from product.harness_v2.runner import InProcessDecider2
from tests.harness_helpers import days, flat, make_panel, set_bar  # noqa: F401 - re-exported

CFG2 = json.load(open("evals/harness/gate-v2.json"))

SCRIPT2 = '''
from product.harness_v2.api import Signal, StopLevel, StopClipOpen, Exit
def candidates(ctx):
    out = []
    for item in ctx.params.get("script", []):
        if item["day"] == ctx.day:
            stop = StopLevel(item["stop"]) if "stop" in item else StopClipOpen(item["raw"], item["sigma"], 1, 4)
            out.append(Signal(item["ticker"], item["side"], stop, item.get("priority", 0.0)))
    return out
def manage(ctx, pos):
    lim = ctx.params.get("exit_at_mfe")
    if lim is not None and pos.mfe_R >= lim:
        return Exit(reason="mfe")
    return None
def hedge(ctx):
    by_day = ctx.params.get("hedge_by_day")
    if by_day is not None:
        return by_day.get(ctx.day, {})
    return dict(ctx.params.get("hedge", {}))
'''


def policy2(**kw) -> Policy2:
    base = dict(direction="long_short", risk_per_trade=0.01, max_positions=20, max_per_sector=10,
                max_position_weight=0.25, long_cap=1.0, short_cap=0.6, gross_cap=1.6, net_lo=-0.5, net_hi=1.0,
                stop_mode="hybrid", hard_stop_R=2.0, max_hold=60, manage=True, max_gap_pct=None,
                hedge_instruments=(), hedge_max_ratio=0.0, hedge_band=0.02, participation=0.05, forced_exit_loss=0.04,
                long_slots=10, short_slots=10, max_per_sector_long=10, max_per_sector_short=10,
                etf_min_history=1)
    base.update(kw)
    return Policy2(**base)


def run2(panel, pol: Policy2, params: dict, start: int = 0, end: int | None = None, mult: float = 1.0,
         min_history: int = 1, etf_trades: tuple = (), source: str = SCRIPT2) -> Engine2:
    elig = Eligibility2(panel, min_price=5, min_adv=5e6, min_history=min_history, etf_trades=etf_trades)
    dec = InProcessDecider2(source, panel.sector, sorted(panel.etfs), panel.T)
    eng = Engine2(panel, elig, pol, Costs2.from_config(CFG2, mult), dec, strategy_id="t", version=1,
                  params_by_version={0: params}, schedule=[(0, 0)], initial_equity=1_000_000)
    eng.run(start, panel.T - 1 if end is None else end)
    return eng

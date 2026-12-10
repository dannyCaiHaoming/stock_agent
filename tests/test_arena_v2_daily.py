"""Arena v2 day cycle (design harness-v2-llm-events.md 2.3-2.4): synthetic XNYS panel, a plugin that reads
market_state, fake models and a simulated clock; no network.

Counterexamples: market_state columns must reach the plugin; a later revision of a recorded day's columns must not
break the replay (recorded values are used); a session without its columns is not ready; a position EXIT reaches the
shadow account only; the cycle is idempotent and never calls a model after the next open."""

from __future__ import annotations

import copy
import json
import shutil
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from product.arena import clock, readiness
from product.arena_v2 import accounts, daily, regime
from product.harness_v2.runner import InProcessDecider2
from tests.harness_fixtures import synthetic_panel
from tests.harness_v2_helpers import CFG2
from tests.test_arena_v2 import FakeFetch

REPO = Path(__file__).resolve().parents[1]
FULL = synthetic_panel(n_stocks=6, seed=5, start="2021-01-04", end="2021-04-30")
CAL = FULL.calendar
START = 40

PLUGIN = '''
from product.harness_v2.api import Signal, StopLevel
def candidates(ctx):
    ms = ctx.market_state()
    if ms is None or ms.vix_term is None or ms.vix_term > ctx.params.get("vix_term_max", 9.0):
        return []
    out = []
    for item in ctx.params.get("script", []):
        if item["day"] == ctx.day:
            out.append(Signal(item["ticker"], item["side"], StopLevel(item["stop"]), 0.0))
    return out
'''

SPEC = {"strategy_id": "arena_v2_test", "version": 1, "sleeve": "A",
        "universe_scope": {"min_price": 5, "min_adv_usd": 5e6, "min_history": 1, "etf_trades": False},
        "position_and_hedge_policy": {"direction": "long", "risk_per_trade": 0.01, "long_slots": 2, "short_slots": 0,
                                      "max_per_sector_long": 2, "max_per_sector_short": 1, "max_position_weight": 0.25,
                                      "long_cap": 1.0, "short_cap": 0.0, "gross_cap": 1.0, "net_range": [0.0, 1.0],
                                      "hedge": None},
        "exit_and_stop_geometry": {"stop_mode": "close", "hard_stop_R": 2, "max_hold_sessions": 10, "manage": False},
        "entry_mechanism": {"max_gap_pct": None}}


def c(tk, i):
    return float(FULL.data[tk]["c"][i])


PARAMS = {"vix_term_max": 1.0,
          "script": [{"day": CAL[START + 1], "ticker": "SAA", "side": "long", "stop": c("SAA", START + 1) * 0.7},
                     {"day": CAL[START + 3], "ticker": "SAB", "side": "long", "stop": c("SAB", START + 3) * 0.7}]}


def factory(source, sector, etfs, capacity, **_):
    return InProcessDecider2(source, sector, etfs, capacity)


class KeepVeto:
    def __init__(self, now):
        self.now, self.calls = now, 0

    def __call__(self, msg, wd, tag):
        self.calls += 1
        return {"valid": True, "decision": "KEEP", "reply": None, "returned_at": self.now() + timedelta(seconds=1),
                "init_clean": True, "error": None}


class PositionModel:
    def __init__(self, now, action="HOLD"):
        self.now, self.action, self.calls = now, action, []

    def __call__(self, msg, wd, tag, allowed):
        self.calls.append(tag)
        return {"valid": True, "action": self.action, "returned_at": self.now() + timedelta(seconds=1), "error": None,
                "reply": {"action": self.action}}


class NoVetoFetch:
    def filings(self, ticker, as_of):
        return []

    def filing_text(self, ticker, accession, as_of):
        return {}

    def news(self, ticker, as_of):
        return []


class ArenaV2Daily(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.sim = {"now": None}
        self.rows = {d: {"date": d, "vix": 20.0, "vix_vix3m": 0.9, "hyg_ief_chg20": 0.001} for d in CAL}
        self.rows[CAL[START + 3]]["vix_vix3m"] = 1.2                # backwardation: the plugin skips SAB that day
        self.book = {"book": "t", "trial_id": "TX", "forward_start": CAL[START], "forward": {"params": PARAMS},
                     "warmup": {"snapshot": readiness.snapshot(FULL, START - 1)}}
        self.cfg = copy.deepcopy(CFG2)
        self.cfg["etf_menu"]["min_history"] = 1
        self.fetch = FakeFetch([])
        self.model = PositionModel(lambda: self.sim["now"])

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def ctx(self):
        now = lambda: self.sim["now"]                                # noqa: E731
        return daily.Context(book=self.book, spec=SPEC, source=PLUGIN, cfg=self.cfg,
                             panel_for=lambda d: FULL.truncated(CAL.index(d)),
                             regime_for=lambda d: {k: dict(v) for k, v in self.rows.items() if k <= d},
                             decider_factory=factory, veto_caller=KeepVeto(now), caller=self.model,
                             veto_fetch=NoVetoFetch(), fetch=self.fetch, now=now, ledger_dir=self.root / "ledger",
                             run_dir=self.root / "run",
                             warmup_rows={d: dict(self.rows[d]) for d in CAL[:START]})

    def evening(self, i):
        _, early = clock.sessions(CAL[i], CAL[i])
        self.sim["now"] = clock.close_utc(CAL[i], early) + timedelta(hours=3)

    def run_to(self, ctx, i):
        out = None
        for k in range(START, i + 1):
            self.evening(k)
            out = daily.run(ctx, CAL[k])
        return out

    def days(self):
        return daily._read(self.root / "ledger" / "days.jsonl")

    def test_cycle_records_regime_and_gates_entries_by_market_state(self):
        ctx = self.ctx()
        st = self.run_to(ctx, START + 6)
        self.assertIsNone(st["stopped"])
        rec = self.days()
        self.assertEqual([r["day"] for r in rec], CAL[START:START + 7])
        self.assertEqual(rec[3]["regime"], {"vix": 20.0, "vix_vix3m": 1.2, "hyg_ief_chg20": 0.001})
        self.assertEqual([o["ticker"] for o in rec[1]["official"]["pending"]], ["SAA"])   # normal day: queued
        self.assertEqual(rec[3]["official"]["pending"], [])                               # vix_term 1.2: skipped
        for k in ("equity", "positions", "pending", "exits"):            # no action: the two accounts agree
            self.assertEqual(rec[-1]["official"][k], rec[-1]["shadow"][k], k)
        self.assertNotIn("actions", rec[-1]["official"])
        n = len(rec)
        again = daily.run(ctx, CAL[START + 6])                     # same evening again: nothing new
        self.assertEqual((again["appended"], len(self.days())), ([], n))

    def test_states_sent_to_the_plugin_come_from_the_rows(self):
        snap = regime.snapshot(self.rows, CAL)
        eng, _ = accounts.official(FULL.truncated(START + 3), SPEC, PLUGIN, self.cfg, PARAMS, START, START + 3,
                                   factory, snap)
        st = eng.states[START + 3]
        self.assertEqual((st["vix"], st["vix_term"], st["credit_chg20"]), (20.0, 1.2, 0.001))

    def test_revised_columns_of_a_recorded_day_do_not_break_the_replay(self):
        ctx = self.ctx()
        self.run_to(ctx, START + 4)
        self.rows[CAL[START + 1]]["vix_vix3m"] = 1.5               # a later revision would have blocked SAA
        self.evening(START + 5)
        st = daily.run(ctx, CAL[START + 5])
        self.assertEqual((st["stopped"], st["appended"]), (None, [CAL[START + 5]]))

    def test_a_tampered_recorded_row_is_caught_by_the_replay(self):
        ctx = self.ctx()
        self.run_to(ctx, START + 3)
        path = self.root / "ledger" / "days.jsonl"
        rows = self.days()
        rows[1]["regime"]["vix_vix3m"] = 1.5                       # SAA would not have been queued
        path.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
        self.evening(START + 4)
        st = daily.run(ctx, CAL[START + 4])
        self.assertTrue(st["stopped"].startswith("REPLAY_MISMATCH"), st["stopped"])

    def test_missing_columns_mean_not_ready(self):
        self.rows[CAL[START]]["vix"] = None
        self.evening(START)
        st = daily.run(self.ctx(), CAL[START])
        self.assertTrue(st["stopped"].startswith("DATA_NOT_READY") and "REGIME_NOT_READY" in st["stopped"])
        self.assertEqual(self.days(), [])

    def test_position_exit_reaches_the_shadow_account_only(self):
        d = CAL[START + 4]
        _, early = clock.sessions(d, d)
        when = (clock.close_utc(d, early) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.fetch.rows = [{"accession": "a1", "form": "NT 10-Q", "items_8k": None, "published_at": when}]
        self.fetch.texts = {"a1": {"text": "late filing notice", "published_at": when}}
        self.model.action = "EXIT"
        ctx = self.ctx()
        self.run_to(ctx, START + 5)
        acts = daily._read(self.root / "ledger" / "actions.jsonl")
        decided = [a for a in acts if a["status"] == "DECIDED"]
        self.assertTrue(decided and all(a["action"] == "EXIT" for a in decided))
        self.assertEqual(decided[0]["decision_day"], d)
        rec = self.days()[-1]
        self.assertIn("SAA", [p["ticker"] for p in rec["official"]["positions"]])
        self.assertNotIn("SAA", [p["ticker"] for p in rec["shadow"]["positions"]])
        self.assertIn("llm_exit", [x["reason"] for x in rec["shadow"]["exits"]])

    def test_after_the_open_a_trigger_is_missed_without_a_call(self):
        d = CAL[START + 4]
        _, early = clock.sessions(d, d)
        when = (clock.close_utc(d, early) - timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.fetch.rows = [{"accession": "a1", "form": "NT 10-Q", "items_8k": None, "published_at": when}]
        self.model.action = "EXIT"
        ctx = self.ctx()
        self.run_to(ctx, START + 3)
        self.evening(START + 4)
        nxt = clock.next_session(d)
        orig = daily._decide
        daily._decide = lambda *a, **k: {}                          # the evening run dies after appending d
        try:
            daily.run(ctx, d)
        finally:
            daily._decide = orig
        self.sim["now"] = clock.open_utc(nxt) + timedelta(minutes=5)   # resumed only after the next open
        calls = len(self.model.calls)
        daily.run(ctx, d)
        acts = [a for a in daily._read(self.root / "ledger" / "actions.jsonl") if a["decision_day"] == d]
        self.assertEqual(len(self.model.calls), calls)
        self.assertTrue(acts and {a["status"] for a in acts} == {"MISSED"})


if __name__ == "__main__":
    unittest.main()

"""Arena v2 position events (offline, fake data and fake model): action timing, PROTECT_WINNER bounds, REDUCE order
before the hedge checkpoint, trigger exclusivity, MISSED without a call, combination rule, official account untouched.
Design: fucxxx-codex-spec/designs/harness-v2-llm-events.md version 2."""

from __future__ import annotations

import shutil
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from product.arena import clock
from product.arena_v2 import decide as dec
from product.arena_v2 import events, llm
from product.arena_v2.engine import ShadowActionEngine
from product.harness_v2.data import Eligibility2
from product.harness_v2.engine import Costs2, Engine2
from product.harness_v2.runner import InProcessDecider2
from tests.harness_v2_helpers import CFG2, SCRIPT2, days, flat, make_panel, policy2, set_bar

T = 40
REPO = Path(__file__).resolve().parents[1]


def build(panel, pol, params, cls, mode="forward"):
    elig = Eligibility2(panel, min_price=5, min_adv=5e6, min_history=1)
    d = InProcessDecider2(SCRIPT2, panel.sector, sorted(panel.etfs), panel.T)
    return cls(panel, elig, pol, Costs2.from_config(CFG2), d, strategy_id="t", version=1,
               params_by_version={0: params}, schedule=[(0, 0)], initial_equity=1_000_000, mode=mode)


def act(pid, action, at):
    return {"position_id": pid, "action": action, "decided_at": at, "model": "m", "input_sha256": "x"}


class EngineActions(unittest.TestCase):
    def setUp(self):
        self.d = days(T)
        a = flat(T, 100.0)
        for i in range(23, T):
            set_bar(a, i, 130.0, 131.0, 129.0, 130.0)        # +3R winner (stop 90)
        self.panel = make_panel(T, {"AAA": a})
        self.params = {"script": [{"day": self.d[21], "ticker": "AAA", "side": "long", "stop": 90.0}]}

    def run_to(self, eng, end, actions_at=None):
        for t in range(0, end + 1):
            if t < 21:
                eng.feed(t)
                continue
            if actions_at and t in actions_at:
                eng.apply_position_actions(actions_at[t], clock.to_engine(clock.open_utc(self.d[t])))
            eng.step(t)
        return eng

    def test_late_by_milliseconds_is_void(self):
        eng = build(self.panel, policy2(direction="long"), self.params, ShadowActionEngine)
        self.run_to(eng, 24)
        pid = eng.positions["AAA"].signal_id
        opening = clock.to_engine(clock.open_utc(self.d[25]))           # 'YYYY-MM-DDT14:30:00Z'
        late = opening[:-1] + ".999Z"
        eng.apply_position_actions([act(pid, "EXIT", late)], opening)
        self.assertEqual(eng.pos_actions, {})
        self.assertEqual(eng.notes.get("ACTION_LATE"), 1)
        eng.apply_position_actions([act(pid, "EXIT", opening)], opening)    # exactly at the open: valid
        self.assertIn(pid, eng.pos_actions)
        eng.apply_position_actions([{"position_id": pid, "action": "EXIT"}], opening)
        self.assertEqual(eng.notes.get("ACTION_INCOMPLETE"), 1)

    def test_exit_and_official_untouched(self):
        off = self.run_to(build(self.panel, policy2(direction="long"), self.params, Engine2), 30)
        sh = build(self.panel, policy2(direction="long"), self.params, ShadowActionEngine)
        self.run_to(sh, 24)
        pid = sh.positions["AAA"].signal_id
        self.run_to_rest(sh, 25, 30, {25: [act(pid, "EXIT", clock.to_engine(clock.open_utc(self.d[25])))]})
        self.assertNotIn("AAA", sh.positions)
        self.assertEqual(next(p for p in sh.closed if p.ticker == "AAA").exit_reason, "llm_exit")
        self.assertIn("AAA", off.positions)                              # the official account never saw it

    def run_to_rest(self, eng, start, end, actions_at):
        for t in range(start, end + 1):
            if t in actions_at:
                eng.apply_position_actions(actions_at[t], clock.to_engine(clock.open_utc(self.d[t])))
            eng.step(t)

    def test_reduce_splits_pro_rata(self):
        sh = build(self.panel, policy2(direction="long"), self.params, ShadowActionEngine)
        self.run_to(sh, 24)
        p = sh.positions["AAA"]
        n, r0, cost = p.shares, p.R0, p.entry_cost
        self.run_to_rest(sh, 25, 25, {25: [act(p.signal_id, "REDUCE", clock.to_engine(clock.open_utc(self.d[25])))]})
        part = next(x for x in sh.closed if x.exit_reason == "llm_reduce")
        self.assertEqual(part.shares + p.shares, n)
        self.assertAlmostEqual(part.R0 + p.R0, r0)
        self.assertAlmostEqual(part.entry_cost + p.entry_cost, cost)
        self.assertEqual(p.rps, part.rps)

    def test_protect_winner_bounds(self):
        sh = build(self.panel, policy2(direction="long", stop_mode="close"), self.params, ShadowActionEngine)
        self.run_to(sh, 24)
        p = sh.positions["AAA"]
        p.pending = "stop_close"
        at = clock.to_engine(clock.open_utc(self.d[25]))
        self.run_to_rest(sh, 25, 25, {25: [act(p.signal_id, "PROTECT_WINNER", at)]})
        self.assertIn("AAA", sh.positions)                                 # cancelled once
        p.pending = "stop_close"
        self.run_to_rest(sh, 26, 26, {26: [act(p.signal_id, "PROTECT_WINNER", clock.to_engine(clock.open_utc(self.d[26])))]})
        self.assertNotIn("AAA", sh.positions)                              # second time: limit, the stop executes
        self.assertEqual(sh.notes.get("ACTION_PROTECT_LIMIT"), 1)

    def test_protect_never_cancels_a_forced_exit(self):
        sh = build(self.panel, policy2(direction="long"), self.params, ShadowActionEngine)
        self.run_to(sh, 24)
        p = sh.positions["AAA"]
        p.pending = "forced"
        self.run_to_rest(sh, 25, 25, {25: [act(p.signal_id, "PROTECT_WINNER", clock.to_engine(clock.open_utc(self.d[25])))]})
        self.assertNotIn("AAA", sh.positions)

    def test_reduce_comes_before_the_hedge_checkpoint(self):
        d = self.d
        p = make_panel(T, {"AAA": flat(T, 100.0)})
        params = {"script": [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0}], "hedge": {"SPY": -0.25}}
        sh = build(p, policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, etf_min_history=1),
                   params, ShadowActionEngine)
        for t in range(0, 25):
            sh.feed(t) if t < 21 else sh.step(t)
        pid = sh.positions["AAA"].signal_id
        before = sh.positions["AAA"].shares
        sh.apply_position_actions([act(pid, "REDUCE", clock.to_engine(clock.open_utc(d[25])))],
                                  clock.to_engine(clock.open_utc(d[25])))
        sh.step(25)
        log = next(r for r in sh.hedge_log if r["t"] == 25 and r["point"] == "open")
        self.assertAlmostEqual(log["base"], (before - before // 2) * 100.0)    # the checkpoint saw the reduced base
        self.assertTrue(log["moc"])                                         # and cuts the hedge the same session


class FakeFetch:
    def __init__(self, filings=(), texts=None):
        self.rows, self.texts = list(filings), texts or {}

    def filings(self, ticker, as_of):
        return self.rows

    def filing_text(self, ticker, accession, form, as_of):
        return self.texts.get(accession, {"text": "body", "published_at": "2026-12-04T21:45:13Z"})

    def estimate_down(self, ticker, since, as_of):
        return None

    def news(self, ticker, as_of):
        return []


NT = {"accession": "a1", "form": "NT 10-Q", "items_8k": None, "published_at": "2026-12-04T21:45:13Z"}
K502 = {"accession": "a2", "form": "8-K", "items_8k": "5.02,9.01", "published_at": "2026-11-23T13:57:54Z"}
K202 = {"accession": "a3", "form": "8-K", "items_8k": "2.02,9.01", "published_at": "2026-11-17T21:20:51Z"}


def utc(day, hm):
    return datetime.fromisoformat(f"{day}T{hm}:00+00:00").astimezone(UTC)


class Detection(unittest.TestCase):
    pos = {"signal_id": "s1", "ticker": "NVDA", "side": 1, "unrealized_R": 0.2, "pending": None, "is_etf": False}

    def test_after_close_filing_waits_for_the_next_decision(self):
        f = FakeFetch([NT])
        self.assertEqual(events.detect(self.pos, utc("2026-12-03", "21:00"), utc("2026-12-04", "21:00"), f)["allowed"], [])
        d = events.detect(self.pos, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), f)
        self.assertEqual(d["allowed"], ["HOLD", "REDUCE", "EXIT"])
        self.assertEqual(d["default"], "HOLD")

    def test_routine_502_is_not_a_trigger_but_202_is(self):
        self.assertEqual(events.detect(self.pos, utc("2026-11-20", "21:00"), utc("2026-11-23", "21:00"),
                                       FakeFetch([K502]))["allowed"], [])
        d = events.detect(self.pos, utc("2026-11-17", "21:00"), utc("2026-11-18", "21:00"), FakeFetch([K202]))
        self.assertEqual([t["trigger"] for t in d["triggers"]], ["EARNINGS_OR_GUIDANCE"])

    def test_exclusivity(self):
        f = FakeFetch([NT])
        forced = dict(self.pos, pending="forced")
        self.assertEqual(events.detect(forced, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), f)["skip"],
                         "pending_hard")
        stopped = dict(self.pos, pending="stop_close", unrealized_R=2.0)
        d = events.detect(stopped, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), f)
        self.assertEqual((d["allowed"], d["default"]), ([], "FOLLOW"))     # negative + pending exit: no call
        d = events.detect(stopped, utc("2026-12-01", "21:00"), utc("2026-12-02", "21:00"), f)
        self.assertEqual(d["allowed"], ["FOLLOW", "PROTECT_WINNER"])
        self.assertEqual(events.detect(dict(stopped, protected=True), utc("2026-12-01", "21:00"),
                                       utc("2026-12-02", "21:00"), f)["allowed"], [])
        self.assertEqual(events.detect(dict(stopped, unrealized_R=1.4), utc("2026-12-01", "21:00"),
                                       utc("2026-12-02", "21:00"), f)["allowed"], [])
        etf = dict(self.pos, is_etf=True)
        self.assertEqual(events.detect(etf, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), f)["allowed"], [])

    def test_text_after_the_close_is_rejected(self):
        f = FakeFetch([NT], {"a1": {"text": "late", "published_at": "2026-12-07T22:00:00Z"}})
        d = events.detect(self.pos, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), f)
        pkg = events.build_package(self.pos, d, {}, utc("2026-12-07", "21:00"), f, "2026-12-07")
        self.assertEqual(pkg["facts"], [])
        self.assertEqual(pkg["rejected_after_decision"], 1)
        f2 = FakeFetch([NT], {"a1": {"text": "x", "published_at": "not a time"}})
        pkg2 = events.build_package(self.pos, d, {}, utc("2026-12-07", "21:00"), f2, "2026-12-07")
        self.assertEqual((pkg2["facts"], pkg2["rejected_after_decision"]), ([], 1))


def reply(action):
    return {"valid": True, "action": action, "returned_at": datetime(2026, 12, 7, 23, 0, tzinfo=UTC), "error": None,
            "reply": {"action": action}}


class Decide(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.tmp = Path(tempfile.mkdtemp(dir=base))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_decide(self, fetch, answers, now):
        calls = []

        def caller(msg, wd, tag, allowed):
            calls.append(tag)
            return reply(answers[len(calls) - 1])
        pos = [{"signal_id": "s1", "ticker": "NVDA", "side": 1, "unrealized_R": 0.2, "pending": None, "is_etf": False}]
        recs = dec.decide(pos, decision_day="2026-12-07", prev_close=utc("2026-12-04", "21:00"),
                          close_at=utc("2026-12-07", "21:00"), next_open=clock.open_utc("2026-12-08"),
                          exec_day="2026-12-08", fetch=fetch, caller=caller, run_dir=self.tmp, now=lambda: now,
                          market_for=lambda p: {})
        return recs, calls

    def test_no_trigger_no_call(self):
        recs, calls = self.run_decide(FakeFetch([]), [], utc("2026-12-07", "23:00"))
        self.assertEqual((calls, recs[0]["status"], recs[0]["action"]), ([], "NO_CALL", "HOLD"))

    def test_combination_rules(self):
        for answers, want in ((["EXIT", "EXIT"], "EXIT"), (["EXIT", "REDUCE"], "REDUCE"), (["EXIT", "HOLD"], "HOLD"),
                              (["REDUCE", "REDUCE"], "REDUCE")):
            recs, calls = self.run_decide(FakeFetch([NT]), answers, utc("2026-12-07", "23:00"))
            self.assertEqual((len(calls), recs[0]["action"]), (2, want), answers)
        acts = dec.engine_actions(recs)
        self.assertEqual([a["action"] for a in acts], ["REDUCE"])

    def test_missed_after_the_open_never_calls(self):
        recs, calls = self.run_decide(FakeFetch([NT]), ["EXIT", "EXIT"], utc("2026-12-08", "14:30"))
        self.assertEqual((calls, recs[0]["status"], recs[0]["action"]), ([], "MISSED", "HOLD"))
        self.assertEqual(dec.engine_actions(recs), [])

    def test_reply_needs_both_steps(self):
        self.assertIsNone(llm.parse_reply('{"action": "EXIT", "step1": "", "step2": "x", "reason": "y"}', ["EXIT"]))
        self.assertIsNotNone(llm.parse_reply('{"action": "EXIT", "step1": "a", "step2": "b", "reason": "c"}', ["EXIT"]))
        self.assertIsNone(llm.parse_reply('{"action": "PROTECT_WINNER", "step1": "a", "step2": "b", "reason": "c"}',
                                          ["HOLD", "REDUCE", "EXIT"]))


if __name__ == "__main__":
    unittest.main()


class ExplicitTimes(unittest.TestCase):
    def test_bare_dates_and_naive_times_are_void(self):
        from product.arena_v2.engine import explicit_utc
        self.assertFalse(explicit_utc("2026-12-08"))
        self.assertFalse(explicit_utc("2026-12-08T14:29:59"))
        self.assertTrue(explicit_utc("2026-12-08T14:29:59Z"))
        self.assertTrue(explicit_utc("2026-12-08T09:29:59-05:00"))
        self.assertTrue(explicit_utc("2026-12-08T14:30:00.999Z"))
        f = FakeFetch([dict(NT, published_at="2026-12-05")])
        d = events.detect(Detection.pos, utc("2026-12-04", "21:00"), utc("2026-12-07", "21:00"), f)
        self.assertEqual(d["allowed"], [])                     # an unverifiable filing time never triggers

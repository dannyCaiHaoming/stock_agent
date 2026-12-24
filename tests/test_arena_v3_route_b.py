"""Route B (design harness-v3-mission.md §8; second-round A3, A4): the decision boundary split keeps the frozen
engine's order; with the mechanical order and every candidate taken, RankedEngine equals TapeEngine (and Engine2)
up to the re-encoded priorities; skips, same-score ties, a skipped top candidate and the three queue simulations on
isolated copies; the per-candidate mapping cand_id -> emit index -> queue input -> result -> order number."""

from __future__ import annotations

import json
import unittest

from product.arena_v3 import ranked, tape as tp
from product.arena_v3.mission import route_b as rb
from tests.test_arena_v3_tape import PANEL, factory, run_pair, t6_spec


def normalized(trace):
    """Priorities differ only by re-encoding; compare everything else."""
    s = json.dumps(trace, sort_keys=True, default=str)
    d = json.loads(s)
    for o in d.get("order_log", []):
        o.pop("priority", None)
    for v in d.get("decisions", {}).values():
        for sig in v.get("signals", []):
            sig.pop("priority", None)
        v["signals"] = sorted(v.get("signals", []), key=lambda x: json.dumps(x, sort_keys=True))
    for o in d.get("orders_pending", []):
        o.pop("priority", None)
    return d


def drive(eng, start, end, decide):
    for t in range(eng.fed + 1, start):
        eng.feed(t)
    for t in range(start, end + 1):
        eng.step_until_queue(t)
        eng.finish_queue(t, decide(eng, t))


class RouteB(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.spec, cls.source, cls.params = t6_spec(long_slots=3, max_per_sector_long=1, risk_per_trade=0.02)
        cls.start, cls.end = 130, PANEL.T - 1

    def engines(self):
        base, eng, tape = run_pair(PANEL, self.spec, self.source, self.params, self.start, self.end,
                                   engine_cls=rb.RankedEngine)
        return base, eng, tape

    def fresh(self, tape):
        """A RankedEngine over the same inputs, not yet run."""
        from product.harness_v2.data import day_payload2, market_states
        from product.harness_v2.engine import Costs2, Policy2
        from product.harness_v2.evaluate import make_elig, state_elig
        from tests.harness_v2_helpers import CFG2
        states = market_states(PANEL, state_elig(PANEL), None)
        elig = make_elig(PANEL, self.spec, CFG2)
        return rb.RankedEngine(PANEL, elig, Policy2.from_spec(self.spec, CFG2), Costs2.from_config(CFG2),
                               factory(self.source, PANEL.sector, sorted(PANEL.etfs), PANEL.T),
                               strategy_id=self.spec["strategy_id"], version=int(self.spec["version"]),
                               params_by_version={0: self.params}, schedule=[(0, 0)], initial_equity=1_000_000.0,
                               payload_fn=lambda t: day_payload2(PANEL, elig, t, states),
                               tape={d: v["signals"] for d, v in tape.items()})

    def test_state_digest_covers_the_eligibility_the_queue_reads(self):
        """r2 B11: same panel, tape, account, strategy, costs and parameters; only a stricter liquidity floor makes
        some name untradable on the day - the digest must differ."""
        import copy
        from product.harness_v2.evaluate import make_elig
        from tests.harness_v2_helpers import CFG2
        _, _, tape = self.engines()
        a = self.fresh(tape)
        b = self.fresh(tape)
        spec = copy.deepcopy(self.spec)
        spec["universe_scope"] = dict(spec["universe_scope"], min_adv_usd=float(spec["universe_scope"]["min_adv_usd"]) * 50)
        b.elig = make_elig(PANEL, spec, CFG2)
        for eng in (a, b):
            for t in range(eng.fed + 1, self.start):
                eng.feed(t)
            eng.step_until_queue(self.start)
        try:
            self.assertEqual(a.pre_queue_state(), b.pre_queue_state())       # the account itself looks the same
            self.assertNotEqual(a.state_digest(), b.state_digest())
        finally:
            a.decider.close()
            b.decider.close()

    def test_split_step_with_the_mechanical_tape_is_route_a(self):
        base, eng, _ = self.engines()
        self.assertEqual(ranked.trace_diff(ranked.engine_trace(base), ranked.engine_trace(eng)), [])

    def test_mechanical_order_all_taken_equals_tape_engine(self):
        base, _, tape = self.engines()
        eng = self.fresh(tape)
        maps = []

        def decide(e, t):
            day = PANEL.calendar[t]
            sigs = e.tape[day]
            cids = [tp.cand_id("x", day, "T0006", s["ticker"], s["side"]) for s in sigs]
            signals, mapping = rb.rank(sigs, cids, rb.mechanical_scores(sigs), {c: True for c in cids})
            maps.append((t, mapping))
            return signals
        drive(eng, self.start, self.end, decide)
        self.assertEqual(normalized(ranked.engine_trace(base)), normalized(ranked.engine_trace(eng)))
        self.assertGreater(sum(1 for _, m in maps if len(m) >= 2), 5)       # days with competing candidates

    def test_skips_and_reorder_change_the_account(self):
        _, _, tape = self.engines()
        eng = self.fresh(tape)
        days = []

        def decide(e, t):
            day = PANEL.calendar[t]
            sigs = e.tape[day]
            cids = [tp.cand_id("x", day, "T0006", s["ticker"], s["side"]) for s in sigs]
            mech = rb.mechanical_scores(sigs)
            # reverse the order and skip the mechanically best candidate
            scores = {k: -v for k, v in mech.items()}
            top = max(range(len(sigs)), key=lambda i: (sigs[i].get("priority", 0), ), default=None)
            take = {c: (i != top) for i, c in enumerate(cids)}
            signals, mapping = rb.rank(sigs, cids, scores, take)
            if len(sigs) >= 2:
                sims = {name: e.simulate(s) for name, s in (("mechanical", sigs), ("agent", signals))}
                before = e.state_digest()
                self.assertEqual(sims["mechanical"]["start_sha256"], sims["agent"]["start_sha256"])
                self.assertEqual(e.state_digest(), before)                  # the account did not move
                days.append((t, mapping, sims))
            return signals
        drive(eng, self.start, self.end, decide)
        self.assertTrue(days)
        t, mapping, sims = days[0]
        self.assertTrue(any(m.get("queue_result") == "SKIPPED_BY_B" for m in mapping))
        bound = rb.bind_results(mapping, sims["agent"]["queue"])
        self.assertEqual([m["emit_index"] for m in bound], sorted(m["emit_index"] for m in bound))
        self.assertTrue(all("queue_result" in m for m in bound))

    def test_hedge_actions_after_the_queue_are_kept(self):
        """A hedging account: the second half keeps the hedge targets and _plan_preopen_hedges (second-round A3)."""
        from product.harness_v2.data import Eligibility2
        from product.harness_v2.engine import Costs2, Engine2
        from product.harness_v2.runner import InProcessDecider2
        from tests.harness_v2_helpers import CFG2, SCRIPT2, days, flat, make_panel, policy2
        d = days(40)
        p = make_panel(40, {"AAA": flat(40, 100.0), "BBB": flat(40, 100.0)})
        script = [{"day": d[21], "ticker": "AAA", "side": "long", "stop": 96.0},
                  {"day": d[25], "ticker": "BBB", "side": "long", "stop": 96.0}]
        params = {"script": script, "hedge": {"SPY": -0.25}}
        pol = policy2(direction="long", hedge_instruments=("SPY",), hedge_max_ratio=1.0, etf_min_history=1)

        def make(cls, **kw):
            elig = Eligibility2(p, min_price=5, min_adv=5e6, min_history=1)
            dec = InProcessDecider2(SCRIPT2, p.sector, sorted(p.etfs), p.T)
            return cls(p, elig, pol, Costs2.from_config(CFG2), dec, strategy_id="t", version=1,
                       params_by_version={0: params}, schedule=[(0, 0)], initial_equity=1_000_000, **kw)
        base = make(Engine2)
        base.run(20, 35)
        tape_ = {p.calendar[t]: [] for t in range(p.T)}
        for t, dec in base.decisions.items():
            tape_[p.calendar[t]] = dec["signals"]
        eng = make(rb.RankedEngine, tape=tape_)
        eng.run(20, 35)
        self.assertTrue(base.hedges or base.hedge_log)                     # the fixture really hedges
        self.assertEqual(ranked.trace_diff(ranked.engine_trace(base), ranked.engine_trace(eng)), [])

    def test_rank_ties_and_encoding(self):
        sigs = [{"ticker": "BBB", "side": "long", "priority": 1.0}, {"ticker": "AAA", "side": "long", "priority": 5.0},
                {"ticker": "CCC", "side": "long", "priority": 3.0}]
        cids = ["b", "a", "c"]
        signals, mapping = rb.rank(sigs, cids, {"AAA": 0.5, "BBB": 0.5, "CCC": 0.9}, {"a": True, "b": True, "c": False})
        self.assertEqual([s["priority"] for s in signals], [2.0, 1.0])
        import hashlib
        first = sorted(["AAA", "BBB"], key=lambda t: hashlib.sha256(t.encode()).hexdigest())[0]
        self.assertEqual(signals[0]["ticker"], first)                       # same score: sha256(ticker)
        skipped = [m for m in mapping if m.get("queue_result") == "SKIPPED_BY_B"]
        self.assertEqual([m["cand_id"] for m in skipped], ["c"])            # the best score, skipped

    def test_registered_tie_order_and_repeated_candidates(self):
        """Ties follow sha256(ticker) as registered, not the engine's salted key (AAPL before MSFT; the engine's key
        orders them the other way); a ticker emitted twice gets two ids, taken or skipped separately; ids must be
        distinct and one per signal (implementation audit r1 B12)."""
        from product.arena_v3 import tape as tp
        from product.harness.engine import tie_key
        self.assertGreater(tie_key("AAPL"), tie_key("MSFT"))                 # the engine would pick MSFT first
        sigs = [{"ticker": "MSFT", "side": "long", "priority": 1.0}, {"ticker": "AAPL", "side": "long", "priority": 1.0}]
        signals, _ = rb.rank(sigs, ["m", "a"], {"AAPL": 0.5, "MSFT": 0.5}, {"m": True, "a": True})
        self.assertEqual([s["ticker"] for s in signals], ["AAPL", "MSFT"])
        twice = [{"ticker": "AAA", "side": "long", "priority": 2.0}, {"ticker": "AAA", "side": "long", "priority": 1.0}]
        ids = tp.day_cand_ids("exp", "2026-12-01", "T0006", twice)
        self.assertEqual(len(set(ids)), 2)
        signals, mapping = rb.rank(twice, ids, {"AAA": 0.5}, {ids[0]: False, ids[1]: True})
        self.assertEqual([s["priority"] for s in signals], [1.0])
        self.assertEqual({m["cand_id"]: m.get("queue_result") for m in mapping if m.get("queue_result")},
                         {ids[0]: "SKIPPED_BY_B"})
        with self.assertRaises(Exception):
            rb.rank(twice, [ids[0], ids[0]], {"AAA": 0.5}, {ids[0]: True})

    def test_half_step_discipline(self):
        _, _, tape = self.engines()
        eng = self.fresh(tape)
        for t in range(eng.fed + 1, self.start):
            eng.feed(t)
        eng.step_until_queue(self.start)
        with self.assertRaises(Exception):
            eng.step_until_queue(self.start + 1)                            # one half-step at a time
        with self.assertRaises(Exception):
            eng.finish_queue(self.start + 1, [])
        eng.finish_queue(self.start, [])                                    # a day with no valid decision
        st = None
        eng.step_until_queue(self.start + 1)
        st = eng.pre_queue_state()
        self.assertEqual(st["day"], PANEL.calendar[self.start + 1])
        self.assertLessEqual(st["free_long_slots"], 3)


if __name__ == "__main__":
    unittest.main()

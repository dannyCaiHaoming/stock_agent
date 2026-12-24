"""Harness V3 route A (design harness-v3.md 4.2, 5.4 acceptance 1): the raw-signal tape plus TapeEngine reproduce an
unmodified Engine2 exactly; the check catches tape and plugin mutations; queue explanations reconcile with the
engine's own notes and orders; questions and probes follow 4.3. Synthetic panels, in-process plugin host, no network."""

from __future__ import annotations

import copy
import json
import unittest
from pathlib import Path

from product.arena_v3 import ranked, tape
from product.harness.engine import EngineError
from product.harness_v2.data import Eligibility2, market_states
from product.harness_v2.engine import Costs2, Engine2, Policy2
from product.harness_v2.evaluate import make_elig, state_elig
from product.harness_v2.runner import InProcessDecider2
from tests.harness_fixtures import synthetic_panel
from tests.harness_v2_helpers import CFG2, SCRIPT2, flat, make_panel, policy2, set_bar

REPO = Path(__file__).resolve().parents[1]
T6 = REPO / "evals" / "harness" / "strategies-v2" / "a_earnings_leaders_v4"
PANEL = synthetic_panel(n_stocks=40, seed=11, start="2019-01-02", end="2021-06-30")


def factory(source, sector, etfs, capacity, **_):
    return InProcessDecider2(source, sector, etfs, capacity)


def t6_spec(**pp):
    spec = json.loads((T6 / "spec.json").read_text())
    spec["position_and_hedge_policy"].update(pp)
    spec["universe_scope"]["min_history"] = 60
    params = {k: v["value"] for k, v in spec["param_budget"]["fixed_params"].items()}
    params["reaction_threshold"] = 0.03            # synthetic jumps are N(0, 7%): enough signals to contend
    return spec, (T6 / "plugin.py").read_text(), params


def run_pair(panel, spec, source, params, start, end, tape_override=None, engine_cls=ranked.TapeEngine):
    states = market_states(panel, state_elig(panel), None)
    pol = Policy2.from_spec(spec, CFG2)
    costs = Costs2.from_config(CFG2)

    def engine(cls, **kw):
        elig = make_elig(panel, spec, CFG2)
        from product.harness_v2.data import day_payload2
        return cls(panel, elig, pol, costs, factory(source, panel.sector, sorted(panel.etfs), panel.T),
                   strategy_id=spec["strategy_id"], version=int(spec["version"]), params_by_version={0: params},
                   schedule=[(0, 0)], initial_equity=1_000_000.0,
                   payload_fn=lambda t: day_payload2(panel, elig, t, states), **kw)
    base = engine(Engine2)
    base.run(start, end)
    tp = tape.signal_tape(panel, spec, source, CFG2, params_by_version={0: params}, schedule=[(0, 0)],
                          states=states, decider_factory=factory, start=start, end=end)
    sigs = {d: v["signals"] for d, v in tp.items()}
    if tape_override:
        sigs = tape_override(sigs)
    eng = engine(engine_cls, tape=sigs) if issubclass(engine_cls, ranked.TapeEngine) else engine(engine_cls)
    eng.run(start, end)
    return base, eng, tp


class Differential(unittest.TestCase):
    def test_t0006_contended_account_is_identical(self):
        spec, source, params = t6_spec(long_slots=3, max_per_sector_long=1, risk_per_trade=0.02)
        base, eng, tp = run_pair(PANEL, spec, source, params, 130, PANEL.T - 1)
        self.assertEqual(ranked.trace_diff(ranked.engine_trace(base), ranked.engine_trace(eng)), [])
        notes = base.notes
        self.assertGreater(sum(v["signals"] != [] for v in tp.values()), 20)
        self.assertGreater(len(base.closed), 10)
        # the run must exercise the contention paths it claims to cover
        self.assertTrue(any(k.startswith(("NO_SLOT", "SECTOR_FULL")) for k in notes), notes)
        self.assertTrue(any(r["reason"] == "manage" or str(r["reason"]).startswith(("stop", "hard"))
                            for r in ranked.engine_trace(base)["closed"]) or base.closed)

    def test_scripted_manage_exit_and_split(self):
        T = 70
        stocks = {"AAA": flat(T, 50.0), "BBB": flat(T, 30.0), "CCC": flat(T, 20.0)}
        set_bar(stocks["AAA"], 25, 50.0, 60.0, 49.9, 52.0)             # MFE above 1.5R -> manage exit
        stocks["BBB"]["split"][30] = 2.0                               # split while held
        for f in ("o", "h", "l", "c", "adj"):
            stocks["BBB"][f][30:] /= 2.0
        p = make_panel(T, stocks, sectors={"AAA": "XLF", "BBB": "XLK", "CCC": "XLK"}, extra_etfs=("XLF",))
        cal = p.calendar
        script = [{"day": cal[20], "ticker": "AAA", "side": "long", "stop": 45.0, "priority": 1.0},
                  {"day": cal[20], "ticker": "BBB", "side": "long", "stop": 28.0, "priority": 2.0},
                  {"day": cal[20], "ticker": "CCC", "side": "long", "stop": 19.0, "priority": 0.5},
                  {"day": cal[21], "ticker": "AAA", "side": "long", "stop": 45.0, "priority": 3.0}]
        params = {"script": script, "exit_at_mfe": 1.5}
        spec = {"strategy_id": "t", "version": 1, "universe_scope": {"min_price": 5, "min_adv_usd": 5e6,
                                                                       "min_history": 1, "etf_trades": []},
                "position_and_hedge_policy": {}, "exit_and_stop_geometry": {}, "entry_mechanism": {}}
        pol = policy2(long_slots=3, max_per_sector_long=1)
        elig = Eligibility2(p, min_price=5, min_adv=5e6, min_history=1)

        def eng(cls, **kw):
            return cls(p, elig, pol, Costs2.from_config(CFG2), factory(SCRIPT2, p.sector, sorted(p.etfs), p.T),
                       strategy_id="t", version=1, params_by_version={0: params}, schedule=[(0, 0)],
                       initial_equity=1_000_000.0, **kw)
        a = eng(Engine2)
        a.run(0, p.T - 1)
        dec = factory(SCRIPT2, p.sector, sorted(p.etfs), p.T)
        from product.harness.data import day_payload
        sigs = {}
        for t in range(p.T):
            req = {"version": 0, "params": {"0": params}, "positions": [], "manage": False, "candidates": True,
                   "hedge": False}
            sigs[cal[t]] = dec.day(day_payload(p, elig, t), req)["signals"]
        b = eng(ranked.TapeEngine, tape=sigs)
        b.run(0, p.T - 1)
        self.assertEqual(ranked.trace_diff(ranked.engine_trace(a), ranked.engine_trace(b)), [])
        self.assertIn("SECTOR_FULL_LONG", a.notes)
        self.assertTrue(any(str(c.exit_reason).startswith("manage") for c in a.closed))
        del spec

    def test_mutations_are_caught(self):
        spec, source, params = t6_spec(long_slots=3, max_per_sector_long=1)
        start, end = 130, 400
        days_with = None

        def drop_one(sigs):
            nonlocal days_with
            days_with = [d for d, s in sorted(sigs.items()) if s]
            out = dict(sigs)
            out[days_with[0]] = []
            return out

        def reprioritise(sigs):
            out = copy.deepcopy(sigs)
            d = next(d for d, s in sorted(out.items()) if len(s) >= 2)
            for s in out[d]:
                s["priority"] = -s["priority"]
            return out
        for mut in (drop_one, reprioritise):
            base, eng, _ = run_pair(PANEL, spec, source, params, start, end, tape_override=mut)
            self.assertNotEqual(ranked.trace_diff(ranked.engine_trace(base), ranked.engine_trace(eng)), [], mut.__name__)

    def test_position_dependent_plugin_is_caught(self):
        src = SCRIPT2.replace("def candidates(ctx):\n    out = []",
                              "def candidates(ctx):\n    out = []\n    if ctx.positions():\n        return out")
        p = make_panel(40, {"AAA": flat(40, 50.0), "BBB": flat(40, 30.0)}, sectors={"AAA": "XLK", "BBB": "XLF"},
                       extra_etfs=("XLF",))
        cal = p.calendar
        params = {"script": [{"day": cal[25], "ticker": "AAA", "side": "long", "stop": 45.0},
                             {"day": cal[27], "ticker": "BBB", "side": "long", "stop": 27.0}]}
        pol = policy2()
        elig = Eligibility2(p, min_price=5, min_adv=5e6, min_history=1)

        def eng(cls, **kw):
            return cls(p, elig, pol, Costs2.from_config(CFG2), factory(src, p.sector, sorted(p.etfs), p.T),
                       strategy_id="t", version=1, params_by_version={0: params}, schedule=[(0, 0)],
                       initial_equity=1_000_000.0, **kw)
        a = eng(Engine2)
        a.run(0, p.T - 1)
        dec = factory(src, p.sector, sorted(p.etfs), p.T)
        from product.harness.data import day_payload
        sigs = {cal[t]: dec.day(day_payload(p, elig, t), {"version": 0, "params": {"0": params}, "positions": [],
                                                             "manage": False, "candidates": True, "hedge": False})
                ["signals"] for t in range(p.T)}
        b = eng(ranked.TapeEngine, tape=sigs)
        b.run(0, p.T - 1)
        self.assertEqual([o["ticker"] for o in a.order_log], ["AAA"])          # the plugin saw AAA held on day 27
        self.assertEqual([o["ticker"] for o in b.order_log], ["AAA", "BBB"])   # the empty-context tape did not
        self.assertNotEqual(ranked.trace_diff(ranked.engine_trace(a), ranked.engine_trace(b)), [])

    def test_end_state_and_manage_only_mutations_are_caught(self):
        """astra impl r1 A1: a change that only touches the orders queued on the last day, or only one day's manage
        output, must still be caught."""
        spec, source, params = t6_spec(long_slots=3, max_per_sector_long=1, risk_per_trade=0.02)
        end = 140                                       # early in the run: the account still has room
        last = PANEL.calendar[end]
        elig = make_elig(PANEL, spec, CFG2)
        tk = next(t for t in PANEL.tickers() if elig.tradable(t, end, 1))

        def add_last(sigs):
            out = copy.deepcopy(sigs)
            ref = float(PANEL.data[tk]["c"][end])
            out[last] = list(out[last]) + [{"ticker": tk, "side": "long", "stop": {"type": "level", "price": ref * 0.9},
                                             "priority": 99.0, "tag": "x"}]
            return out
        base, eng, _ = run_pair(PANEL, spec, source, params, 130, end, tape_override=add_last)
        diff = ranked.trace_diff(ranked.engine_trace(base), ranked.engine_trace(eng))
        self.assertIn("orders_pending", {d["field"] for d in diff})

        class DropManage(ranked.TapeEngine):
            def apply_manage(self, actions):
                if self.p.calendar[self.fed] == self.drop_day:
                    actions = {}
                return super().apply_manage(actions)
        full_end = PANEL.T - 1
        base, eng, _ = run_pair(PANEL, spec, source, params, 130, full_end)
        manage_days = [eng.p.calendar[t] for t, d in sorted(eng.decisions.items()) if d.get("manage")]
        self.assertTrue(manage_days)
        DropManage.drop_day = manage_days[0]
        base2, eng2, _ = run_pair(PANEL, spec, source, params, 130, full_end, engine_cls=DropManage)
        self.assertNotEqual(ranked.trace_diff(ranked.engine_trace(base2), ranked.engine_trace(eng2)), [])

    def test_missing_tape_day_stops(self):
        spec, source, params = t6_spec()
        with self.assertRaises(EngineError):
            run_pair(PANEL, spec, source, params, 130, 140, tape_override=lambda s: {})


class QueueExplanation(unittest.TestCase):
    def test_reconciles_with_notes_and_orders(self):
        spec, source, params = t6_spec(long_slots=3, max_per_sector_long=1, risk_per_trade=0.02)
        base, eng, _ = run_pair(PANEL, spec, source, params, 130, PANEL.T - 1)
        log = eng.queue_log
        queued = [r for r in log if r["result"] == "queued"]
        self.assertEqual(len(queued), len(base.order_log))
        self.assertEqual([r["signal_id"] for r in queued], [o["signal_id"] for o in base.order_log])
        counts = {}
        for r in log:
            if r["result"] != "queued":
                counts[r["result"]] = counts.get(r["result"], 0) + 1
        for code, n in counts.items():
            self.assertEqual(base.notes.get(code), n, code)
        for r in log:
            if r["result"] == "SIZE_ZERO":
                self.assertTrue(r["detail"]["binding"], r)

    def test_same_ticker_twice_and_invalid_signals_in_between(self):
        """astra impl r1 A2: a repeated code (first rejected for size, then queued with a closer stop; same priority
        keeps emission order) and invalid signals between valid ones map onto the engine's own outcomes."""
        p = PANEL
        t = 140
        spec0, _, _ = t6_spec()
        elig = make_elig(p, spec0, CFG2)
        ok = [tk for tk in p.tickers() if elig.tradable(tk, t, 1)]
        a, b = ok[0], next(tk for tk in ok[1:] if p.sector[tk] != p.sector[ok[0]])
        ra, rb = float(p.data[a]["c"][t]), float(p.data[b]["c"][t])
        sigs = [{"ticker": a, "side": "long", "stop": {"type": "level", "price": ra * 1.1}, "priority": 1.0},   # wrong side
                {"ticker": "BAD", "side": "sideways", "stop": {"type": "level", "price": 1.0}, "priority": 2.0},
                {"ticker": a, "side": "long", "stop": {"type": "level", "price": ra * 0.9}, "priority": 1.0},
                {"ticker": b, "side": "long", "stop": {"type": "nope"}, "priority": 5.0},
                {"ticker": b, "side": "long", "stop": {"type": "level", "price": rb * 0.9}, "priority": 0.5}]
        spec, source, params = t6_spec()

        def put(tape):
            out = dict(tape)
            out[p.calendar[t]] = sigs
            return out
        base, eng, _ = run_pair(p, spec, source, params, 130, t + 2, tape_override=put)
        rows = [r for r in eng.queue_log if r["day"] == p.calendar[t]]
        res = {(r["raw_index"], r["result"]) for r in rows}
        self.assertIn((1, "SIGNAL_INVALID"), res)
        self.assertIn((3, "SIGNAL_INVALID"), res)
        self.assertIn((0, "STOP_WRONG_SIDE"), res)
        self.assertIn((2, "queued"), res)
        self.assertIn((4, "queued"), res)
        self.assertEqual([o["ticker"] for o in eng.order_log if o["decided_idx"] == t], [a, b])   # the engine's own
        self.assertEqual(eng.notes.get("SIGNAL_INVALID"), 2)

    def test_explained_engine2_is_unmodified(self):
        spec, source, params = t6_spec(long_slots=3, max_per_sector_long=1, risk_per_trade=0.02)
        base, eng, _ = run_pair(PANEL, spec, source, params, 130, 500, engine_cls=ranked.ExplainedEngine2)
        self.assertEqual(ranked.trace_diff(ranked.engine_trace(base), ranked.engine_trace(eng)), [])
        self.assertTrue(eng.queue_log)


class Questions(unittest.TestCase):
    def test_probe_order_and_eligibility(self):
        t = 300
        pool = PANEL.tickers()
        got = tape.probes(PANEL, t, pool, exclude=set())
        ok = [tk for tk in pool if tape.probe_eligible(PANEL, tk, t)]
        self.assertEqual(got, sorted(ok, key=lambda tk: tape.probe_key(PANEL.calendar[t], tk))[:8])
        self.assertEqual(len(got), 8)
        self.assertFalse(tape.probe_eligible(PANEL, pool[0], 100))          # fewer than 130 sessions
        self.assertFalse(tape.probe_eligible(PANEL, "SPY", t))               # ETFs are never probes
        p = copy.deepcopy(PANEL)
        tk = got[0]
        p.data[tk]["h"][t - 50] = float("nan")                                 # a missing high inside the window
        p._derive()
        self.assertFalse(tape.probe_eligible(p, tk, t))
        p = copy.deepcopy(PANEL)
        p.data[got[1]]["v"][t - 3] = float("nan")                              # a missing volume
        p._derive()
        self.assertFalse(tape.probe_eligible(p, got[1], t))

    def test_merge_duplicate_and_nodes(self):
        t = 300
        day = PANEL.calendar[t]
        pool = PANEL.tickers()
        uni = set(pool) | set(PANEL.etfs)
        rows = {"T0006": [{"ticker": pool[0], "side": "long", "cand_id": "c1"}],
                "T0005": [{"ticker": pool[0], "side": "long", "cand_id": "c2"},
                          {"ticker": pool[1], "side": "long", "cand_id": "c3"}]}
        nodes = [{"date": day, "ticker": pool[2], "strategy": "S2", "type": "breakout", "detected_at": day + "T23:00:00Z"},
                 {"date": day, "ticker": pool[3], "strategy": "S2", "type": "breakout", "detected_at": day + "T23:59:59Z"},
                 {"date": day, "ticker": pool[4], "strategy": "S1b", "type": "earnings", "detected_at": day + "T22:00:00Z"}]
        cutoff = day + "T23:30:00Z"
        kept, skipped = tape.on_time_nodes(nodes, day, cutoff, uni)
        self.assertEqual([n["ticker"] for n in kept], [pool[2]])
        self.assertEqual(skipped["late"], 1)
        self.assertEqual(skipped["other_strategy"], 1)
        qs = tape.questions_for_day("x", PANEL, t, tapes=rows, nodes=kept, pool=pool, recent=[{pool[1]}], universe=uni)
        by = {q["ticker"]: q for q in qs}
        self.assertEqual(by[pool[0]]["sources"], ["T0005", "T0006"])
        self.assertEqual(by[pool[0]]["cand_ids"], ["c1", "c2"])
        self.assertTrue(by[pool[1]]["duplicate"])
        self.assertFalse(by[pool[0]]["duplicate"])
        self.assertEqual(by[pool[2]]["sources"], ["node:S2:breakout"])
        probes = [q for q in qs if q["sources"] == ["probe"]]
        self.assertEqual(len(probes), 8)
        self.assertFalse({q["ticker"] for q in probes} & {pool[0], pool[1], pool[2]})
        self.assertEqual(len({q["question_id"] for q in qs}), len(qs))


if __name__ == "__main__":
    unittest.main()

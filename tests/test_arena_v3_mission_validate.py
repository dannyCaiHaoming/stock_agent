"""mission_decision/v1 validation (design harness-v3-mission.md §7)."""

from __future__ import annotations

import copy
import unittest

from product.arena_v3.mission import validate as v

E_AAA = "a" * 64
E_PUB = "b" * 64
E_BBB = "c" * 64
E_ASM = "d" * 64
E_AAA2 = "a" * 10 + "f" * 54          # shares a 10-character prefix with E_AAA


def ctx(route="C", **kw):
    base = dict(
        route=route, decision_day="2026-11-30",
        sessions_after=["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07", "2026-12-08",
                        "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"],
        questions={"q1": "AAA", "q2": "BBB"},
        universe=frozenset({"AAA", "BBB", "CCC", "XLK", "SPY"}), long_ok=frozenset({"AAA", "BBB", "CCC", "XLK"}),
        hedge_ok=frozenset({"XLK"}),
        evidence={E_AAA: {"category": "single", "tickers": ["AAA"]}, E_PUB: {"category": "public", "tickers": []},
                  E_BBB: {"category": "single", "tickers": ["BBB"]}, E_ASM: {"category": "assumption", "tickers": []}},
        candidates=["c1", "c2"],
        positions={"p1": {"ticker": "CCC", "exit_pending": False}, "p2": {"ticker": "BBB", "exit_pending": True}},
        waits={"w1": {"ticker": "AAA", "recheck_on": "2026-11-30"}})
    base.update(kw)
    return v.Context(**base)


def scores():
    return [{"question_id": "q1", "p": 0.6, "reason": "r", "evidence": [E_AAA]},
            {"question_id": "q2", "p": 0.4, "reason": "r", "evidence": [E_PUB]}]


def buy(**kw):
    a = {"ref": "a1", "type": "BUY", "ticker": "AAA", "entry_band": [10.0, 10.5], "entry_valid_sessions": 3,
         "valid_until": "2026-12-03", "price_invalidation": 9.2, "abandon_facts": ["guidance cut"],
         "horizon_sessions": 60, "risk_fraction": 0.01, "priority": 1, "reason": "r", "evidence": [E_AAA]}
    a.update(kw)
    return a


def decision_c(**kw):
    d = {"schema": v.SCHEMA, "scores": scores(), "research": [{"ticker": "AAA", "p": 0.6, "status": "selected"}],
         "market_view": "risk on", "positions": [
             {"position_id": "p1", "intent": "HOLD", "reason": "thesis intact", "evidence": [E_PUB]},
             {"position_id": "p2", "intent": "HOLD", "reason": "exit pending", "evidence": [E_BBB]}],
         "actions": [buy()]}
    d.update(kw)
    return d


def codes(res):
    return [(e["path"], e["code"]) for e in res["errors"]]


class Accepts(unittest.TestCase):
    def test_route_c(self):
        res = v.validate(decision_c(), ctx())
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["normalized"]["system_holds"], [])

    def test_route_b(self):
        d = {"schema": v.SCHEMA, "scores": scores(),
             "take": [{"cand_id": "c1", "take": True, "reason": "r"}, {"cand_id": "c2", "take": False, "reason": "r"}]}
        self.assertTrue(v.validate(d, ctx("B"))["ok"])

    def test_unique_prefix_expands_and_input_is_untouched(self):
        d = decision_c()
        d["scores"][0]["evidence"] = ["b" * 12]
        before = copy.deepcopy(d)
        res = v.validate(d, ctx())
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["normalized"]["scores"][0]["evidence"], [E_PUB])
        self.assertEqual(d, before)

    def test_missing_position_gets_a_system_hold(self):
        d = decision_c(positions=[{"position_id": "p2", "intent": "HOLD", "reason": "r", "evidence": [E_BBB]}])
        res = v.validate(d, ctx())
        self.assertTrue(res["ok"], res["errors"])
        self.assertEqual(res["normalized"]["system_holds"], [{"position_id": "p1", "intent": "HOLD", "system": True}])

    def test_risk_fraction_boundary(self):
        self.assertTrue(v.validate(decision_c(actions=[buy(risk_fraction=0.015)]), ctx())["ok"])


class Refuses(unittest.TestCase):
    def check(self, d, want, c=None):
        res = v.validate(d, c or ctx())
        self.assertFalse(res["ok"])
        self.assertIn(want, codes(res))
        self.assertIsNone(res["normalized"])

    def test_schema_and_fields(self):
        self.check(decision_c(schema="x"), ("schema", "SCHEMA_INVALID"))
        self.check(decision_c(action_id="x"), ("decision.action_id", "FIELD_FORBIDDEN"))
        self.check(decision_c(extra=1), ("decision.extra", "FIELD_UNKNOWN"))
        self.check(decision_c(actions=[buy(shares=10)]), ("actions[0].shares", "FIELD_FORBIDDEN"))
        self.check(decision_c(take=[]), ("decision.take", "FIELD_UNKNOWN"))
        d = {"schema": v.SCHEMA, "scores": scores(), "take": [], "actions": []}
        self.check(d, ("decision.actions", "FIELD_UNKNOWN"), ctx("B"))

    def test_wrong_types_are_field_errors_not_crashes(self):
        """Unhashable or non-text ids give a validation error, never an exception (implementation audit r1 A3)."""
        s = scores()
        s[0]["question_id"] = ["q1"]
        res = v.validate(decision_c(scores=s), ctx())
        self.assertFalse(res["ok"])
        d = {"schema": v.SCHEMA, "scores": scores(), "take": [{"cand_id": {"x": 1}, "take": True, "reason": "r"}]}
        self.assertFalse(v.validate(d, ctx("B"))["ok"])
        self.assertFalse(v.validate(decision_c(actions=[dict(buy(), ticker=["AAA"])]), ctx())["ok"])

    def test_scores_cover_every_question_exactly_once(self):
        s = scores()
        self.check(decision_c(scores=s[:1]), ("scores", "QUESTION_MISSING: q2"))
        self.check(decision_c(scores=s + [dict(s[0])]), ("scores[2].question_id", "QUESTION_DUPLICATE"))
        self.check(decision_c(scores=s + [dict(s[0], question_id="q9")]), ("scores[2].question_id", "QUESTION_UNKNOWN"))
        for bad in (1.2, -0.1, True, float("nan"), "0.5"):
            s2 = scores()
            s2[0]["p"] = bad
            res = v.validate(decision_c(scores=s2), ctx())
            self.assertFalse(res["ok"], bad)

    def test_take_covers_every_candidate(self):
        d = {"schema": v.SCHEMA, "scores": scores(), "take": [{"cand_id": "c1", "take": True, "reason": "r"}]}
        self.check(d, ("take", "CANDIDATE_MISSING: c2"), ctx("B"))
        d["take"].append({"cand_id": "c2", "take": "yes", "reason": "r"})
        self.check(d, ("take[1].take", "BOOL_INVALID"), ctx("B"))

    def test_evidence(self):
        s = scores()
        s[0]["evidence"] = ["e" * 64]
        self.check(decision_c(scores=s), ("scores[0].evidence[0]", "EVIDENCE_UNKNOWN"))
        s[0]["evidence"] = [E_BBB]                       # a fact about another ticker
        self.check(decision_c(scores=s), ("scores[0].evidence", "NO_FACT_FOR_TICKER"))
        s[0]["evidence"] = [E_ASM]                       # an assumption alone
        self.check(decision_c(scores=s), ("scores[0].evidence", "NO_FACT_FOR_TICKER"))
        s[0]["evidence"] = []
        self.check(decision_c(scores=s), ("scores[0].evidence", "EVIDENCE_EMPTY"))
        s[0]["evidence"] = ["a" * 10]
        c = ctx(evidence=dict(ctx().evidence, **{E_AAA2: {"category": "single", "tickers": ["AAA"]}}))
        self.check(decision_c(scores=s), ("scores[0].evidence[0]", "EVIDENCE_AMBIGUOUS"), c)
        s[0]["evidence"] = ["a" * 9]
        self.check(decision_c(scores=s), ("scores[0].evidence[0]", "EVIDENCE_INVALID"))

    def test_entry_fields(self):
        self.check(decision_c(actions=[buy(entry_band=[10.5, 10.0])]), ("actions[0].entry_band", "BAND_INVERTED"))
        self.check(decision_c(actions=[buy(entry_band=[0, 10.0])]), ("actions[0].entry_band", "BAND_INVALID"))
        self.check(decision_c(actions=[buy(price_invalidation=10.0)]),
                   ("actions[0].price_invalidation", "INVALIDATION_WRONG_SIDE"))
        self.check(decision_c(actions=[buy(risk_fraction=0)]), ("actions[0].risk_fraction", "OUT_OF_RANGE"))
        self.check(decision_c(actions=[buy(risk_fraction=0.0151)]), ("actions[0].risk_fraction", "OUT_OF_RANGE"))
        self.check(decision_c(actions=[buy(entry_valid_sessions=6)]), ("actions[0].entry_valid_sessions", "OUT_OF_RANGE"))
        self.check(decision_c(actions=[buy(horizon_sessions=121)]), ("actions[0].horizon_sessions", "OUT_OF_RANGE"))
        self.check(decision_c(actions=[buy(valid_until="2026-12-05")]),
                   ("actions[0].valid_until", "NOT_A_SESSION_IN_RANGE"))
        self.check(decision_c(actions=[buy(valid_until="2026-12-08")]),       # the sixth session
                   ("actions[0].valid_until", "NOT_A_SESSION_IN_RANGE"))
        self.check(decision_c(actions=[buy(priority=None)]), ("actions[0].priority", "MISSING"))
        self.check(decision_c(actions=[buy(ticker="ZZZ")]), ("actions[0].ticker", "OUT_OF_UNIVERSE"))
        self.check(decision_c(actions=[buy(ticker="SPY", evidence=[E_PUB])]), ("actions[0].ticker", "TICKER_NOT_ALLOWED"))

    def test_hedge_side_and_instrument(self):
        h = buy(type="HEDGE", ticker="XLK", price_invalidation=10.6, evidence=[E_PUB])
        self.assertTrue(v.validate(decision_c(actions=[h]), ctx())["ok"])
        self.check(decision_c(actions=[dict(h, price_invalidation=9.0)]),
                   ("actions[0].price_invalidation", "INVALIDATION_WRONG_SIDE"))
        self.check(decision_c(actions=[dict(h, ticker="AAA", price_invalidation=10.6)]),
                   ("actions[0].ticker", "TICKER_NOT_ALLOWED"))

    def test_conflicts(self):
        ex = {"ref": "x", "type": "EXIT", "position_id": "p1", "reason": "r", "evidence": [E_PUB]}
        add = buy(ref="y", type="ADD", position_id="p1", ticker="CCC", evidence=[E_PUB])
        pos = [{"position_id": "p1", "intent": "EXIT", "reason": "r", "evidence": [E_PUB]}]
        self.check(decision_c(positions=pos, actions=[ex, add]), ("actions", "POSITION_CONFLICT: p1"))
        nt = {"ref": "n", "type": "NO_TRADE", "reason": "r"}
        self.check(decision_c(actions=[buy(), nt]), ("actions", "NO_TRADE_WITH_NEW_ORDERS"))
        ex2 = dict(ex, position_id="p2")
        pos2 = [{"position_id": "p2", "intent": "EXIT", "reason": "r", "evidence": [E_BBB]}]
        self.check(decision_c(positions=pos2, actions=[ex2]), ("actions", "EXIT_ALREADY_PENDING: p2"))
        self.check(decision_c(actions=[ex]), ("positions", "INTENT_ACTION_MISMATCH: p1"))
        self.check(decision_c(positions=pos, actions=[]), ("positions", "INTENT_ACTION_MISMATCH: p1"))
        dup = decision_c()
        dup["positions"].append(dict(dup["positions"][0]))
        self.check(dup, ("positions[2].position_id", "POSITION_DUPLICATE"))
        self.check(decision_c(actions=[buy(), buy()]), ("actions[1].ref", "REF_DUPLICATE"))

    def test_waits_must_be_linked(self):
        w = {"ref": "w", "type": "WAIT", "ticker": "AAA", "condition": "earnings", "recheck_on": "2026-12-14"}
        self.check(decision_c(actions=[w]), ("actions[0]", "WAIT_UNLINKED"))
        self.assertTrue(v.validate(decision_c(actions=[dict(w, resolves_wait="w1")]), ctx())["ok"])
        self.check(decision_c(actions=[dict(w, recheck_on="2026-12-15")]), ("actions[0].recheck_on", "NOT_A_SESSION_IN_RANGE"))
        cancel = {"ref": "c", "type": "WAIT_CANCEL", "wait_id": "w1", "reason": "r"}
        self.check(decision_c(actions=[cancel, dict(w, resolves_wait="w1")]), ("actions", "WAIT_RESOLVED_TWICE: w1"))

    def test_route_c_needs_a_market_view(self):
        d = decision_c()
        del d["market_view"]
        self.check(d, ("decision.market_view", "MISSING"))
        d2 = decision_c()
        del d2["market_view"]
        self.assertTrue(v.validate(d2, ctx("D"))["ok"])


if __name__ == "__main__":
    unittest.main()

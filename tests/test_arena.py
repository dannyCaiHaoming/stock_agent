"""Forward arena (design harness-llm.md section 3): counterexamples that a wrong implementation would fail.
Synthetic panels on the XNYS calendar, a scripted plugin, a fake model and a simulated clock; no network."""

from __future__ import annotations

import json
import math
import shutil
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

from product.arena import accounts, clock, daily, llm, package, readiness
from product.harness.runner import InProcessDecider
from tests.harness_fixtures import synthetic_panel
from tests.harness_helpers import CFG, SCRIPT

REPO = Path(__file__).resolve().parents[1]
FULL = synthetic_panel(n_stocks=6, seed=5, start="2021-01-04", end="2021-04-30")
CAL = FULL.calendar
START = 40                                      # forward start index
SPEC = {"strategy_id": "arena_test", "version": 1,
        "universe_scope": {"min_price": 5, "min_adv_usd": 5e6, "min_history": 1, "etf_trades": False},
        "position_and_hedge_policy": {"direction": "long_short", "risk_per_trade": 0.01, "max_positions": 1,
                                      "max_per_sector": 1, "max_position_weight": 0.25, "long_cap": 1.0,
                                      "short_cap": 0.6, "gross_cap": 1.6, "net_range": [-0.5, 1.0], "hedge": None},
        "exit_and_stop_geometry": {"stop_mode": "close", "hard_stop_R": 2, "max_hold_sessions": 3, "manage": False},
        "entry_mechanism": {"max_gap_pct": None}}


def c(tk, i):
    return float(FULL.data[tk]["c"][i])


# SAA long decided at START+1; SAB long at START+2 (no slot while SAA is held); SAC long at START+6
PARAMS = {"script": [{"day": CAL[START + 1], "ticker": "SAA", "side": "long", "stop": c("SAA", START + 1) * 0.7},
                     {"day": CAL[START + 2], "ticker": "SAB", "side": "long", "stop": c("SAB", START + 2) * 0.7},
                     {"day": CAL[START + 6], "ticker": "SAC", "side": "long", "stop": c("SAC", START + 6) * 0.7}]}


def factory(source, sector, etfs, capacity, **_):
    return InProcessDecider(SCRIPT, sector, etfs, capacity)


class FakeModel:
    def __init__(self, decide=lambda ticker: "KEEP", now=None):
        self.decide, self.now, self.calls = decide, now, []

    def __call__(self, msg, wd, tag):
        ticker = json.loads(msg)["step2_price_and_order"]["order"]["ticker"]
        self.calls.append((ticker, tag))
        return {"valid": True, "decision": self.decide(ticker), "reply": None,
                "returned_at": self.now() + timedelta(seconds=1), "init_clean": True, "error": None}


class NoFetch:
    def filings(self, ticker, as_of):
        return []

    def filing_text(self, ticker, accession, as_of):
        return {}

    def news(self, ticker, as_of):
        return []


class Arena(unittest.TestCase):
    def setUp(self):
        base = REPO / ".local" / "runs" / "harness-tests"
        base.mkdir(parents=True, exist_ok=True)
        self.root = Path(tempfile.mkdtemp(dir=base))
        self.sim = {"now": None}
        self.book = {"book": "t", "trial_id": "TX", "forward_start": CAL[START], "forward": {"params": PARAMS},
                     "warmup": {"snapshot": readiness.snapshot(FULL, START - 1)}}
        self.panel_for = lambda d: FULL.truncated(CAL.index(d))

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def ctx(self, model, panel_for=None):
        return daily.Context(book=self.book, spec=SPEC, source=SCRIPT, cfg=CFG, panel_for=panel_for or self.panel_for,
                             decider_factory=factory, caller=model, fetch=NoFetch(), now=lambda: self.sim["now"],
                             ledger_dir=self.root / "ledger", run_dir=self.root / "run")

    def at_evening(self, i):
        _, early = clock.sessions(CAL[i], CAL[i])
        self.sim["now"] = clock.close_utc(CAL[i], early) + timedelta(hours=3)

    def run_to(self, ctx, i):
        out = None
        for k in range(START, i + 1):
            self.at_evening(k)
            out = daily.run(ctx, CAL[k])
        return out

    # ------------------------------------------------------------ veto semantics
    def veto(self, decided_at, **drop):
        rec = {"signal_id": None, "decided_at": decided_at, "model": "m", "input_sha256": "h"}
        rec.update(drop)
        return rec

    def test_six_veto_cases_and_official_invariance(self):
        end = START + 4
        _, off = accounts.official(FULL.truncated(end), SPEC, SCRIPT, CFG, PARAMS, START, end, factory)
        _, base = accounts.shadow(FULL.truncated(end), SPEC, SCRIPT, CFG, PARAMS, START, end, factory, {})
        self.assertEqual(off, base)
        sid = base[1]["pending"][0]["signal_id"]                  # SAA decided at START+1
        exec_day = CAL[START + 2]
        opens = clock.open_utc(exec_day)
        cases = {
            "keep": ([], "filled"),
            "veto_on_time": ([self.veto(clock.to_engine(opens - timedelta(hours=10)), signal_id=sid)], "vetoed"),
            "veto_at_open": ([self.veto(clock.to_engine(opens), signal_id=sid)], "vetoed"),
            "veto_1ms_late": ([self.veto(clock.to_engine(opens + timedelta(milliseconds=1)), signal_id=sid)], "filled"),
            "veto_incomplete": ([self.veto(clock.to_engine(opens - timedelta(hours=1)), signal_id=sid,
                                           input_sha256="")], "filled"),
        }
        fin = llm.final({"valid": True, "decision": "VETO", "returned_at": opens - timedelta(hours=2)},
                        {"valid": True, "decision": "KEEP", "returned_at": opens - timedelta(hours=2)})
        self.assertEqual((fin["decision"], fin["unstable"]), ("KEEP", True))
        unstable = daily.vetoes_by_exec_day({sid: {"signal_id": sid, "status": "DECIDED", "exec_day": exec_day,
                                                   "decision": fin["decision"], "decided_at": fin["decided_at"],
                                                   "model": "m", "input_sha256": "h"}})
        cases["unstable_is_keep"] = (unstable.get(exec_day, []), "filled")
        for name, (vetoes, expect) in cases.items():
            with self.subTest(case=name):
                eng, rec = accounts.shadow(FULL.truncated(end), SPEC, SCRIPT, CFG, PARAMS, START, end, factory,
                                           {exec_day: vetoes})
                ev = [e for e in rec[2]["events"] if e["signal_id"] == sid]
                self.assertEqual(ev[0]["status"], expect)
                if name == "veto_1ms_late":
                    self.assertEqual(eng.notes.get("VETO_LATE"), 1)
                if name == "veto_incomplete":
                    self.assertEqual(eng.notes.get("VETO_INCOMPLETE"), 1)
                _, off2 = accounts.official(FULL.truncated(end), SPEC, SCRIPT, CFG, PARAMS, START, end, factory)
                self.assertEqual(off2, off)                           # the official account never moves

    def test_only_final_vetoes_reach_the_engine(self):
        decided = {"a": {"signal_id": "a", "status": "DECIDED", "decision": "KEEP", "exec_day": "d", "decided_at": "x",
                         "model": "m", "input_sha256": "h"},
                   "b": {"signal_id": "b", "status": "DECIDED", "decision": "VETO", "exec_day": "d", "decided_at": "x",
                         "model": "m", "input_sha256": "h"},
                   "c": {"signal_id": "c", "status": "MISSED", "decision": "KEEP", "exec_day": "d"}}
        self.assertEqual([v["signal_id"] for v in daily.vetoes_by_exec_day(decided)["d"]], ["b"])

    # ------------------------------------------------------------ daily cycle
    def test_queue_divergence_uses_the_shadow_queue(self):
        model = FakeModel(lambda tk: "VETO" if tk == "SAA" else "KEEP", now=lambda: self.sim["now"])
        ctx = self.ctx(model)
        self.run_to(ctx, START + 3)
        days = daily._read(ctx.ledger_dir / "days.jsonl")
        off_pend = [o["ticker"] for o in days[2]["official"]["pending"]]
        sh_pend = [o["ticker"] for o in days[2]["shadow"]["pending"]]
        self.assertEqual(off_pend, [])                               # official holds SAA: no slot for SAB
        self.assertEqual(sh_pend, ["SAB"])                           # shadow vetoed SAA: SAB queues
        self.assertIn(("SAB", "run1"), model.calls)                  # the model saw the shadow queue
        dec = daily.decisions(ctx)
        self.assertEqual({r["decision"] for r in dec.values() if r["decision_day"] == CAL[START + 1]}, {"VETO"})

    def test_same_night_rerun_is_idempotent(self):
        model = FakeModel(now=lambda: self.sim["now"])
        ctx = self.ctx(model)
        self.run_to(ctx, START + 2)
        n_days = len(daily._read(ctx.ledger_dir / "days.jsonl"))
        n_dec, n_calls = len(daily._read(ctx.ledger_dir / "vetoes.jsonl")), len(model.calls)
        out = daily.run(ctx, CAL[START + 2])
        self.assertEqual(out["appended"], [])
        self.assertEqual(len(daily._read(ctx.ledger_dir / "days.jsonl")), n_days)
        self.assertEqual((len(daily._read(ctx.ledger_dir / "vetoes.jsonl")), len(model.calls)), (n_dec, n_calls))

    def test_interrupted_monday_is_missed_once_and_never_recalled(self):
        calls = []

        def broken(msg, wd, tag):
            raise KeyboardInterrupt                                   # dies after the day record was appended
        ctx = self.ctx(broken)
        self.at_evening(START)
        daily.run(ctx, CAL[START])
        self.at_evening(START + 1)
        with self.assertRaises(KeyboardInterrupt):
            daily.run(ctx, CAL[START + 1])                            # "Monday": recorded, no decision
        model = FakeModel(now=lambda: self.sim["now"])
        ctx2 = self.ctx(model)
        self.at_evening(START + 2)                                   # resume on "Tuesday" evening
        daily.run(ctx2, CAL[START + 2])
        dec = daily._read(ctx2.ledger_dir / "vetoes.jsonl")
        monday = [r for r in dec if r["decision_day"] == CAL[START + 1]]
        self.assertEqual([r["status"] for r in monday], ["MISSED"])
        self.assertNotIn(("SAA", "run1"), model.calls)               # no model call after the fact
        days = daily._read(ctx2.ledger_dir / "days.jsonl")
        tue = [e for e in days[2]["shadow"]["events"] if e["ticker"] == "SAA"]
        self.assertEqual(tue[0]["status"], "filled")                  # MISSED = KEEP
        del calls

    def test_history_revision_stops_without_overwriting(self):
        ctx = self.ctx(FakeModel(now=lambda: self.sim["now"]))
        self.run_to(ctx, START + 3)
        before = (ctx.ledger_dir / "days.jsonl").read_text()

        def revised(d):
            p = FULL.truncated(CAL.index(d))
            p.data["SAA"]["o"][START + 2] *= 1.05                     # a provider revises a past open
            return p
        ctx2 = self.ctx(FakeModel(now=lambda: self.sim["now"]), panel_for=revised)
        self.at_evening(START + 4)
        out = daily.run(ctx2, CAL[START + 4])
        self.assertTrue(out["stopped"].startswith("REPLAY_MISMATCH"))
        self.assertEqual((ctx.ledger_dir / "days.jsonl").read_text(), before)

    def test_not_yet_and_data_not_ready_write_nothing(self):
        ctx = self.ctx(FakeModel(now=lambda: self.sim["now"]))
        _, early = clock.sessions(CAL[START], CAL[START])
        self.sim["now"] = clock.close_utc(CAL[START], early) + timedelta(minutes=30)
        self.assertTrue(daily.run(ctx, CAL[START])["stopped"].startswith("NOT_YET"))

        def gutted(d):
            p = FULL.truncated(CAL.index(d))
            del p.data["SAA"]                                         # a whole price history failed: 1/6 > 1%
            return p
        ctx2 = self.ctx(FakeModel(now=lambda: self.sim["now"]), panel_for=gutted)
        self.at_evening(START)
        self.assertTrue(daily.run(ctx2, CAL[START])["stopped"].startswith("DATA_NOT_READY"))
        self.assertFalse((ctx2.ledger_dir / "days.jsonl").exists())

    # ------------------------------------------------------------ readiness and inputs
    def test_readiness_counterexamples(self):
        i = START
        p = FULL.truncated(i)
        snap = readiness.snapshot(FULL, i - 1)
        self.assertEqual(readiness.check(p, CAL[i], snap, readiness.required_etfs()), [])
        q = FULL.truncated(i)
        q.data["XLK"]["h"][i] = math.nan                             # the calendar has the day, the ETF bar does not
        self.assertTrue(any("ETF_BAR_MISSING: XLK" in x for x in readiness.check(q, CAL[i], snap,
                                                                               readiness.required_etfs())))
        r = FULL.truncated(i)
        r.data["SAB"]["c"][i] = math.nan                             # 1 of 6 names: above 1%
        self.assertTrue(any(x.startswith("STOCK_BARS_MISSING") for x in readiness.check(r, CAL[i], snap,
                                                                                         readiness.required_etfs())))
        self.assertTrue(readiness.check(FULL.truncated(i - 1), CAL[i], snap, [])[0].startswith("CALENDAR_END"))

    def test_package_time_rules(self):
        day = "2021-11-26"                                           # early close 13:00 New York
        close_at = clock.close_utc(day, {day})
        at = lambda h, m=0, s=0: clock.to_ms(datetime(2021, 11, 26, h, m, s, tzinfo=clock.NY))   # noqa: E731

        class Fetch:
            def filings(self, ticker, as_of):
                return [{"accession": "a1", "items_8k": "2.02", "published_at": at(14)},       # after a half-day close
                        {"accession": "a2", "items_8k": "8.01", "published_at": at(13)},       # exactly at the close
                        {"accession": "a3", "items_8k": "7.01", "published_at": at(12, 59, 59)}]

            def filing_text(self, ticker, accession, as_of):
                return {"text": "x", "published_at": at(14)}

            def news(self, ticker, as_of):
                return [{"seen_at": at(13, 5)[:16], "published": "2021-11-20", "title": "revised later"},
                        {"seen_at": at(13)[:16], "title": "at the close"},
                        {"seen_at": at(12, 30)[:16], "title": "before"}]
        order = {"signal_id": "s", "ticker": "SAA", "side": 1, "shares": 10, "ref": 50.0, "tag": "t"}
        pkg = package.build(order, FULL, START, close_at, Fetch())
        kept = [(x["kind"], x.get("accession") or x.get("title")) for x in pkg["external"]]
        self.assertEqual(kept, [("8-K", "a3"), ("news", "before")])
        self.assertEqual(pkg["rejected_after_decision"], 5)
        self.assertEqual(pkg["order"]["ticker"], "SAA")             # the queued order is kept
        self.assertEqual(pkg["input_sha256"], package.sha(pkg))

    def test_model_isolation_and_time_rounding(self):
        dirty = [json.dumps({"type": "system", "subtype": "init", "tools": ["Bash"], "mcp_servers": [], "skills": []})]
        clean = [json.dumps({"type": "system", "subtype": "init", "tools": [], "mcp_servers": [], "skills": []})]
        self.assertFalse(llm.init_clean(dirty))
        self.assertTrue(llm.init_clean(clean))
        self.assertFalse(llm.init_clean([]))
        t = datetime(2026, 12, 10, 14, 30, 0, 400000, tzinfo=UTC)
        self.assertEqual(clock.to_engine(t), "2026-12-10T14:30:01Z")
        self.assertEqual(clock.to_engine(t.replace(microsecond=0)), "2026-12-10T14:30:00Z")
        v = {"valid": True, "decision": "VETO", "returned_at": t}
        k = {"valid": True, "decision": "KEEP", "returned_at": t}
        bad = {"valid": False, "decision": "KEEP", "returned_at": t}
        self.assertEqual(llm.final(v, v)["decision"], "VETO")
        self.assertEqual((llm.final(v, k)["decision"], llm.final(v, k)["unstable"]), ("KEEP", True))
        self.assertEqual((llm.final(v, bad)["decision"], llm.final(v, bad)["invalid_runs"]), ("KEEP", 1))
        now = datetime(2026, 12, 9, tzinfo=UTC)
        limit = clean + [json.dumps({"type": "result", "is_error": True, "result": "You've hit your 5-hour limit"})]
        r = llm.classify(limit, now)
        self.assertEqual((r["valid"], r["decision"]), (False, "KEEP"))
        self.assertTrue(r["error"].startswith("MODEL_ERROR"))
        ok = clean + [json.dumps({"type": "result", "is_error": False, "result": '{"decision": "VETO"}'})]
        self.assertEqual(llm.classify(ok, now)["decision"], "VETO")
        self.assertEqual(llm.classify(dirty + ok[1:], now)["error"], "INIT_NOT_CLEAN")
        self.assertIsNone(llm.parse_reply("no json"))
        self.assertEqual(llm.parse_reply('x {"decision": "VETO", "reason": "r"} y')["decision"], "VETO")


class SandboxDeterminism(unittest.TestCase):
    def test_two_fresh_sandbox_replays_match_and_extend(self):
        from tests.test_harness_invariants import sandbox_available
        if not sandbox_available():
            self.skipTest("sandbox-exec unavailable")
        from product.harness import gatekeeper as gk
        end = START + 4
        a = accounts.official(FULL.truncated(end), SPEC, SCRIPT, CFG, PARAMS, START, end, gk._decider(True))[1]
        b = accounts.official(FULL.truncated(end), SPEC, SCRIPT, CFG, PARAMS, START, end, gk._decider(True))[1]
        self.assertEqual(a, b)
        c2 = accounts.official(FULL.truncated(end + 1), SPEC, SCRIPT, CFG, PARAMS, START, end + 1, gk._decider(True))[1]
        self.assertEqual(c2[:len(a)], a)


if __name__ == "__main__":
    unittest.main()

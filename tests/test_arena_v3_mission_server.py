"""stock-mission server in process (design harness-v3-mission.md §3, §13 item 1): lock and release, input first,
universe and argument refusals, evidence ids, the same query across routes, submission through a stand-in host,
pending and duplicate submissions. A synthetic frozen version; no model, no network."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

from mcp.server.mcpserver.exceptions import ToolError

from product.arena_v3 import daily, snapshot as sn
from product.arena_v3.mission import session as ss
from product.arena_v3.store import canonical, sha256_hex
from product.mcp import mission_server as ms
from tests.test_arena_v3_daily import DAYS, ETFS, PANEL, Base


def call(server, name, args=None):
    res = asyncio.run(server.call_tool(name, args or {}))
    texts = [c.text for c in res.content if getattr(c, "type", "") == "text"]
    images = [c for c in res.content if getattr(c, "type", "") == "image"]
    return (json.loads(texts[-1]) if texts else None), images


class Fixture(Base):
    def setUp(self):
        super().setUp()
        self.c = self.ctx()
        daily.run(self.c, DAYS[:2])
        self.version = self.ledgers(self.c)["versions"][-1]["version"]
        self.view = sn.SnapshotView(self.c.store, self.version)

    def mission(self, route="B", attempt="att1", name="r1"):
        store = self.c.store
        qs = self.view.questions()
        ident = {"experiment_version": "exp1", "data_version": self.version, "decision_day": self.view.decision_day}
        public = {"schema": "mission_input_public/v1", **ident,
                  "questions": [{"question_id": q["question_id"], "ticker": q["ticker"], "sources": q["sources"]}
                                for q in qs],
                  "tape_t0006": [{"cand_id": "cand-" + q["ticker"], "ticker": q["ticker"]} for q in qs[:2]]}
        from product.arena_v3.mission.rehearsal import account_from
        b_state = {"equity": 1e6, "cash": 1e6, "long_exposure": 0.0, "short_exposure": 0.0, "positions": [],
                   "pending": [], "free_long_slots": 16, "sector_counts": {}, "sector_cap": 6, "exiting": []}
        private = {"schema": "mission_input_private/v1", "route": route, **ident, "account": account_from(b_state),
                   "waits": [], **({"b_state_sha256": "s" * 64} if route == "B" else {})}
        cfg = {"schema": "mission_config/v1", "experiment": "exp1", "route": route, "route_version": "rv-" + route,
               "decision_day": self.view.decision_day, "cutoff_utc": self.view.manifest["cutoff_utc"],
               "next_open_utc": "2099-01-01T14:30:00Z", "attempt_id": attempt, "version": self.version,
               "input": {"public": store.put_json(public), "private": store.put_json(private)},
               "b_state": store.put_json(b_state), "b_state_sha256": "s" * 64,
               "universe": {"stocks": PANEL.tickers(), "menu": ["SPY"], "extra": ["BIL"]},
               "sessions_after": PANEL.calendar[PANEL.index[self.view.decision_day] + 1:][:12]}
        sha = store.put_json(cfg)
        rundir = self.tmp / "runs" / name
        rundir.mkdir(parents=True)
        m = ms.Mission(store, rundir, sha)
        server = ms.build(m)
        schemas = ms.tool_schemas(server)
        lc = m.lifecycle([s["name"] for s in schemas], sha256_hex(canonical(schemas)))
        return m, server, lc, rundir, sha

    def open(self, m, lc, rundir, sha):
        ss.write_heartbeat(rundir, attempt_id=m.cfg["attempt_id"], launcher_pid=os.getpid(), seq=1,
                           at=datetime.now(UTC))
        ss.write_release(rundir, attempt_id=m.cfg["attempt_id"], instance_id=lc.instance_id, challenge=lc.challenge,
                         config_sha256=sha)

    def refused(self, server, name, args, code):
        with self.assertRaises(ToolError) as e:
            call(server, name, args)
        msg = str(e.exception)
        if msg.startswith("Error executing tool "):
            msg = msg.split(": ", 1)[1]
        self.assertTrue(msg.startswith(code), msg)


class Gate(Fixture):
    def test_locked_then_input_first(self):
        m, server, lc, rundir, sha = self.mission()
        self.refused(server, "get_mission_input", {}, "LOCKED")
        self.open(m, lc, rundir, sha)
        tk = PANEL.tickers()[0]
        self.refused(server, "get_price_history", {"ticker": tk}, "MISSION_INPUT_FIRST")
        out, _ = call(server, "get_mission_input")
        self.assertEqual(len(out["public"]["questions"]), len(self.view.questions()))
        out, _ = call(server, "get_price_history", {"ticker": tk, "sessions": 5})
        self.assertEqual(len(out["result"]["rows"]), 5)
        self.assertEqual(out["result"]["rows"][-1][0], self.view.decision_day)
        calls = m.reg.calls.records()
        self.assertEqual([c["error"] for c in calls][:2], ["LOCKED", "MISSION_INPUT_FIRST"])

    def test_refusals(self):
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        call(server, "get_mission_input")
        tk = PANEL.tickers()[0]
        self.refused(server, "get_price_history", {"ticker": "ZZZZ"}, "OUT_OF_UNIVERSE")
        self.refused(server, "technical_stats", {"ticker": tk, "benchmark": "ZZZZ"}, "OUT_OF_UNIVERSE")
        self.refused(server, "get_price_history", {"ticker": tk, "as_of": "2020-01-01"}, "PARAM_UNKNOWN")
        self.refused(server, "get_news", {"ticker": tk, "version": "x"}, "PARAM_UNKNOWN")
        self.refused(server, "forward_returns", {"ticker": tk}, "TOOL_UNKNOWN")
        self.refused(server, "ratio", {"numerator": {"evidence_id": "f" * 64, "path": "/x"},
                                       "denominator": {"assumption": 1, "why": "w"}}, "EVIDENCE_UNKNOWN")

    def test_a_calculation_shows_what_the_host_read(self):
        """The path format the prompt, the instructions and the refusal teach works through the server, and the values
        read are beside the result."""
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        call(server, "get_mission_input")
        tk = PANEL.tickers()[0]
        out, _ = call(server, "get_price_history", {"ticker": tk, "sessions": 5})
        eid, rows = out["evidence_id"], out["result"]["rows"]
        self.assertNotIn("inputs_read", out)
        self.refused(server, "ratio", {"numerator": {"evidence_id": eid, "path": "rows[4][4]"},
                                       "denominator": {"assumption": 2, "why": "w"}}, "PATH_INVALID")
        res, _ = call(server, "ratio", {"numerator": {"evidence_id": eid, "path": "/rows/4/4"},
                                        "denominator": {"evidence_id": eid, "path": "/rows/0/4"},
                                        "numerator_period": "a", "denominator_period": "a", "numerator_unit": "USD",
                                        "denominator_unit": "USD"})
        self.assertEqual({k: float(v) for k, v in res["inputs_read"].items()},
                         {"numerator": rows[4][4], "denominator": rows[0][4]})
        texts = ms.tool_texts(server)
        for metric in ms.T.SCREEN_METRICS:
            self.assertIn(metric, texts["screen_universe"][0])
        self.assertIn("/rows/24/4", ms.INSTRUCTIONS)

    def test_the_input_does_not_name_the_experiment(self):
        """The experiment's name says whether a day is a rehearsal, a warm-up or live; the model gets the day, the
        cutoff and everything it decides on, the stored objects keep the identities the host checks."""
        for route in ("B", "C"):
            m, server, lc, rundir, sha = self.mission(route, attempt="a-" + route, name="id-" + route)
            self.open(m, lc, rundir, sha)
            out, _ = call(server, "get_mission_input")
            shown = json.dumps(out)
            for hidden in ("experiment_version", "exp1", "data_version", self.version, "b_state_sha256"):
                self.assertNotIn(hidden, shown)
            for part in ("public", "private"):
                stored = self.c.store.get_json(m.cfg["input"][part])
                self.assertEqual(stored["experiment_version"], "exp1")
                self.assertEqual(out[part], {k: v for k, v in stored.items() if k not in ms.HOST_ONLY})
                self.assertEqual(m.reg.result(out["evidence"][part]), stored)
            self.assertEqual(out["public"]["decision_day"], self.view.decision_day)
            again, _ = call(server, "get_mission_input")
            self.assertEqual(again, out)

    def test_no_time_after_the_cutoff_leaves_the_server(self):
        """Whatever tool lets one through: refused, logged by its path without the time, and never evidence."""
        from unittest import mock
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        call(server, "get_mission_input")
        tk, cut = PANEL.tickers()[0], m.cfg["cutoff_utc"]
        n = len(m.reg.ledger.records())
        real = m.tools.technical_stats
        just = cut.replace("Z", ".0000001Z")                          # a tenth of a microsecond later (audit r1 B1)
        for stamp, ok in ((cut, True), ("2099-01-01T00:00:00Z", False), ("20990101T000000Z", False), (just, False)):
            def leaky(ticker, benchmark=None, stamp=stamp):
                out = real(ticker, benchmark)
                return dict(out[0], provenance={"retrieved_at": stamp}), *out[1:]
            with mock.patch.object(m.tools, "technical_stats", leaky):
                if ok:
                    call(server, "technical_stats", {"ticker": tk})
                else:
                    self.refused(server, "technical_stats", {"ticker": tk}, "TIME_AFTER_CUTOFF: /provenance/retrieved_at")
        self.assertEqual(len(m.reg.ledger.records()), n + 1)
        log = (rundir / "calls.jsonl").read_text()
        for stamp in ("2099-01-01T00", "20990101T", just):
            self.assertNotIn(stamp, log)

    def test_same_public_query_same_evidence_across_routes(self):
        ids = []
        for route, name in (("B", "rb"), ("C", "rc")):
            m, server, lc, rundir, sha = self.mission(route, attempt="a-" + route, name=name)
            self.open(m, lc, rundir, sha)
            call(server, "get_mission_input")
            out, _ = call(server, "technical_stats", {"ticker": PANEL.tickers()[1]})
            ids.append((out["evidence_id"], sha256_hex(canonical(out["result"]))))
            time.sleep(0.01)
        self.assertEqual(ids[0], ids[1])

    def test_inputs_of_another_day_or_without_identity_are_refused(self):
        """r2 B3: a private input naming another day (or route), or a public input stripped of its identity, never
        reaches a session."""
        store = self.c.store
        m, *_ = self.mission()
        cfg = dict(store.get_json(m.config_sha))
        pub, priv = store.get_json(cfg["input"]["public"]), store.get_json(cfg["input"]["private"])
        for public, private, code in (
                (pub, dict(priv, decision_day="2000-01-03"), "private"),
                (pub, dict(priv, route="C"), "private"),
                ({k: v for k, v in pub.items() if k not in ("data_version", "decision_day")}, priv, "public"),
                # confirmation B3: identity right, content wrong - another account, no state digest
                (pub, dict(priv, account=dict(priv["account"], cash=-1)), "B account"),
                (pub, {k: v for k, v in priv.items() if k != "b_state_sha256"}, "B account")):
            bad = dict(cfg, input={"public": store.put_json(public), "private": store.put_json(private)})
            rundir = self.tmp / "runs" / f"bad-{code}-{len(list((self.tmp / 'runs').glob('*')))}"
            rundir.mkdir(parents=True)
            with self.assertRaisesRegex(RuntimeError, f"MISSION_INPUT_FOREIGN: {code}"):
                ms.Mission(store, rundir, store.put_json(bad))
        rundir = self.tmp / "runs" / "no-input"
        rundir.mkdir(parents=True)
        with self.assertRaisesRegex(RuntimeError, "MISSION_INPUT_MISSING"):
            ms.Mission(store, rundir, store.put_json({k: v for k, v in cfg.items() if k != "input"}))

    def test_chart_returns_an_image(self):
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        call(server, "get_mission_input")
        out, images = call(server, "get_chart", {"ticker": PANEL.tickers()[0], "period": "weekly", "bars": 20})
        self.assertEqual(len(images), 1)
        import base64
        import hashlib
        self.assertEqual(hashlib.sha256(base64.b64decode(images[0].data)).hexdigest(), out["result"]["png_sha256"])


class Submit(Fixture):
    def host(self, rundir, accept=True, delay=0.0):
        """A stand-in host: answers every request file with a receipt."""
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                for p in sorted((rundir / "requests").glob("*.json")) if (rundir / "requests").exists() else []:
                    r = rundir / "receipts" / p.name
                    if not r.exists():
                        time.sleep(delay)
                        r.parent.mkdir(exist_ok=True)
                        r.write_text(json.dumps({"accepted": accept, "request_id": p.stem, "reason": None if accept
                                                 else "refused"}))
                time.sleep(0.05)
        t = threading.Thread(target=loop, daemon=True)
        t.start()
        self.addCleanup(stop.set)

    def decision(self, out):
        pub_ev = out["evidence"]["public"]
        return {"schema": "mission_decision/v1",
                "scores": [{"question_id": q["question_id"], "p": 0.5, "reason": "r", "evidence": [pub_ev]}
                           for q in out["public"]["questions"]],
                "take": [{"cand_id": c["cand_id"], "take": True, "reason": "r"} for c in out["public"]["tape_t0006"]]}

    def test_validate_only_then_final_then_closed(self):
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        self.host(rundir)
        out, _ = call(server, "get_mission_input")
        d = self.decision(out)
        bad = dict(d, scores=d["scores"][:-1])
        res, _ = call(server, "submit_decision", {"decision": bad, "validate_only": False})
        self.assertFalse(res["ok"])                              # a failed check does not use up the final right
        res, _ = call(server, "submit_decision", {"decision": d, "validate_only": True})
        self.assertTrue(res["ok"])
        self.assertEqual(lc.state, ss.ACTIVE)
        res, _ = call(server, "submit_decision", {"decision": d})
        self.assertEqual(res["status"], "SUBMITTED")
        self.refused(server, "get_news", {"ticker": PANEL.tickers()[0]}, "SUBMITTED")
        res2, _ = call(server, "submit_decision", {"decision": dict(d, scores=list(reversed(d["scores"])))})
        self.assertEqual(res2["status"], "SUBMITTED")            # duplicate after acceptance: original receipt
        reqs = list((rundir / "requests").glob("*.json"))
        self.assertEqual(len(reqs), 1)
        frozen = json.loads(reqs[0].read_bytes())
        n, head = frozen["log_head"]
        self.assertEqual(m.reg.calls.digest_at(n), head)         # the frozen prefix is a real prefix of the log

    def test_pending_blocks_research_and_retransmits(self):
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        out, _ = call(server, "get_mission_input")
        d = self.decision(out)
        m_wait = ms.SUBMIT_WAIT
        ms.SUBMIT_WAIT = 0.3
        try:
            m.wait_receipt.__func__.__defaults__ = (0.3,)
            res, _ = call(server, "submit_decision", {"decision": d})
            self.assertEqual(res["status"], "SUBMIT_PENDING")
            self.refused(server, "get_price_history", {"ticker": PANEL.tickers()[0]}, "SUBMIT_PENDING")
            other = dict(d, scores=[dict(s, p=0.6) for s in d["scores"]])
            # pending: another decision gets no validation at all, not even validate_only (audit r1 B10)
            self.refused(server, "submit_decision", {"decision": other}, "PENDING_ONLY_THE_SAME_DECISION")
            self.refused(server, "submit_decision", {"decision": other, "validate_only": True},
                         "PENDING_ONLY_THE_SAME_DECISION")
            self.refused(server, "submit_decision", {"decision": d, "validate_only": True},
                         "PENDING_ONLY_THE_SAME_DECISION")
            bad = dict(d, scores=d["scores"][:-1])
            self.refused(server, "submit_decision", {"decision": bad}, "PENDING_ONLY_THE_SAME_DECISION")
            self.host(rundir)
            res, _ = call(server, "submit_decision", {"decision": d})
            self.assertEqual(res["status"], "SUBMITTED")
            self.assertEqual(len(list((rundir / "requests").glob("*.json"))), 1)
        finally:
            ms.SUBMIT_WAIT = m_wait
            m.wait_receipt.__func__.__defaults__ = (m_wait,)

    def test_research_in_flight_finishes_inside_the_frozen_prefix(self):
        """A research call admitted before the final submission completes (logged, evidence registered) before the
        freeze reads the prefixes; the freeze waits for it (implementation audit r1 B10)."""
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        self.host(rundir)
        out, _ = call(server, "get_mission_input")
        d = self.decision(out)
        started, release = threading.Event(), threading.Event()

        def slow():
            started.set()
            release.wait(5)
            return {"x": 1}, "public", []
        t = threading.Thread(target=lambda: m.research("market_state", {}, slow))
        t.start()
        started.wait(5)
        res: dict = {}
        s = threading.Thread(target=lambda: res.update(m.submit(d, False)))
        s.start()
        time.sleep(0.3)
        self.assertEqual(lc.state, ss.ACTIVE)                  # the freeze has not run while research is in flight
        release.set()
        t.join(5)
        s.join(10)
        frozen = lc.frozen
        calls = m.reg.calls.records()
        research_seq = next(r["seq"] for r in calls if r["tool"] == "market_state")
        self.assertLessEqual(research_seq, frozen["log_head"][0])
        self.assertEqual(res.get("status"), "SUBMITTED")

    def test_host_refusal_closes(self):
        m, server, lc, rundir, sha = self.mission()
        self.open(m, lc, rundir, sha)
        self.host(rundir, accept=False)
        out, _ = call(server, "get_mission_input")
        res, _ = call(server, "submit_decision", {"decision": self.decision(out)})
        self.assertEqual(res["status"], "REFUSED")
        self.refused(server, "get_mission_input", {}, "CLOSED_FAILED")


if __name__ == "__main__":
    import unittest
    unittest.main()

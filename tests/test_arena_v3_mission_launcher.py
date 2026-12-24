"""Launcher end to end with the stand-in CLI (tests/fake_claude.py, chosen by the stand-in mode) and the real server
process over stdio: init check, instance check (schema and implementation digest), one-time release, heartbeat,
acceptance while the session runs, closeout from the stream, the open cross-section; refusals when the init event
shows an extra tool, another model or omits a field; a success event followed by a failed process, or no evidence
of the model used, is not a normal exit; a real run without approval never starts a process (implementation audit
r1 B7, B9). No model, no network."""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from product.arena_v3.mission import attempts as at, launcher as ln, prompts
from product.arena_v3.status import Anchors, ChainLedger
from product.mcp import mission_server as ms
from tests.test_arena_v3_daily import PANEL
from tests.test_arena_v3_mission_server import Fixture

REPO = Path(__file__).resolve().parents[1]
MODEL = "claude-opus-5-5"


class Launch(Fixture):
    def setUp(self):
        super().setUp()
        self.host = at.Host(self.tmp / "exp", self.c.store, Anchors(self.tmp / "anchors"), "exp1", mode="stand_in")
        self.env = {k: os.environ.get(k) for k in ("FAKE_CLAUDE_MODE", "FAKE_ROUTE")}

    def tearDown(self):
        for k, v in self.env.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        super().tearDown()

    def plan(self, route="B", name="r1", mode="normal", **kw):
        os.environ["FAKE_CLAUDE_MODE"], os.environ["FAKE_ROUTE"] = mode, route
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
        rundir = self.tmp / "runs" / name
        rundir.mkdir(parents=True)
        pub, priv = store.put_json(public), store.put_json(private)
        aid = self.host.new_attempt_id()
        cfg = {"schema": "mission_config/v1", "experiment": "exp1", "route": route, "route_version": "rv-" + route,
               "decision_day": self.view.decision_day, "cutoff_utc": self.view.manifest["cutoff_utc"],
               "next_open_utc": "2099-01-01T14:30:00Z", "attempt_id": aid, "version": self.version,
               "input": {"public": pub, "private": priv},
               "b_state": store.put_json(b_state), "b_state_sha256": "s" * 64,
               "universe": {"stocks": PANEL.tickers(), "menu": ["SPY"], "extra": ["BIL"]},
               "sessions_after": PANEL.calendar[PANEL.index[self.view.decision_day] + 1:][:12]}
        sha = store.put_json(cfg)
        row = self.host.preregister(attempt_id=aid, route=route, route_version="rv-" + route,
                                    decision_day=self.view.decision_day, version=self.version, mission_config=sha,
                                    input_public=pub, input_private=priv,
                                    prompt_sha256=prompts.render(route)["registration"]["sha256"],
                                    tools_sha256="t", model=MODEL, reserve_usd=2.0, rundir=str(rundir),
                                    impl_sha256=ms.impl_digest())
        probe = ms.build(ms.Mission(store, rundir / "probe", sha)) if (rundir / "probe").mkdir() is None else None
        schemas = ms.tool_schemas(probe)
        from product.arena_v3.store import canonical, sha256_hex
        return ln.Plan(attempt=row, store_root=self.tmp / "store", rundir=rundir, prompt=prompts.render(route)["text"],
                       message="Begin.", model=MODEL, reserve_usd=2.0, tools=[s["name"] for s in schemas],
                       schema_sha256=sha256_hex(canonical(schemas)), next_open_utc="2099-01-01T14:30:00Z",
                       deadline_utc=datetime.now(UTC) + timedelta(minutes=2),
                       **dict({"mode": "stand_in", "impl_sha256": ms.impl_digest(), "tool_texts": ms.tool_texts(probe)}, **kw))

    def test_full_session(self):
        p = self.plan()
        out = ln.run(self.host, p)
        self.assertTrue(out["released"], out)
        self.assertIsNone(out["refusal"])
        self.assertEqual((out["exit_kind"], out["model_observed"], out["cost_usd"]), ("normal", MODEL, 0.42))
        subs = [r for r in self.host.subs.records() if r["kind"] == "submission"]
        self.assertEqual(len(subs), 1)
        t = self.host.settle(route="B", route_version="rv-B", decision_day=self.view.decision_day,
                             next_open_utc="2099-01-01T14:30:00Z")
        self.assertEqual(t["state"], "OK")
        calls = ChainLedger(p.rundir / "calls.jsonl").records()
        self.assertEqual(calls[0]["tool"], "get_mission_input")

    def test_init_with_an_extra_tool_is_never_released(self):
        p = self.plan(mode="extra_tool")
        out = ln.run(self.host, p)
        self.assertFalse(out["released"])
        self.assertEqual(out["exit_kind"], "init_mismatch: INIT_TOOLS")
        self.assertFalse(any(r.get("event") == "released" for r in ChainLedger(p.rundir / "host-log.jsonl").records()))
        self.assertEqual([r for r in self.host.subs.records()], [])

    def test_wrong_model(self):
        out = ln.run(self.host, self.plan(mode="wrong_model"))
        self.assertEqual(out["exit_kind"], "init_mismatch: INIT_MODEL")

    def test_missing_init_fields_and_wrong_implementation(self):
        self.assertEqual(ln.run(self.host, self.plan(mode="missing_fields"))["exit_kind"],
                         "init_mismatch: INIT_SKILLS_MISSING")
        out = ln.run(self.host, self.plan(route="C", name="r2", impl_sha256="0" * 64))
        self.assertEqual(out["exit_kind"], "init_mismatch: INSTANCE_IMPL")
        self.assertFalse(out["released"])

    def test_failed_process_or_no_model_evidence_is_not_ok(self):
        p = self.plan(mode="exit_nonzero")
        out = ln.run(self.host, p)
        self.assertEqual((out["exit_kind"], out["returncode"]), ("process_exit_3", 3))
        q = self.plan(route="C", name="r2", mode="no_model_evidence")
        out = ln.run(self.host, q)
        self.assertIsNone(out["model_observed"])                         # the init event's claim is not evidence
        after = at.Host(self.tmp / "exp", self.c.store, Anchors(self.tmp / "anchors"), "exp1", mode="stand_in",
                        now=lambda: datetime(2100, 1, 1, tzinfo=UTC))
        for route, reason in (("B", "ABNORMAL_EXIT: process_exit_3"), ("C", "MODEL_MISMATCH")):
            t = after.settle(route=route, route_version="rv-" + route, decision_day=self.view.decision_day,
                             next_open_utc="2099-01-01T14:30:00Z")
            self.assertEqual(t["detail"]["reason"], reason)

    def test_real_mode_needs_approval_before_any_process(self):
        p = self.plan()
        p.mode, p.approved = "real", False
        with self.assertRaisesRegex(ln.NotApproved, "MODEL_CALL_NOT_APPROVED"):
            ln.run(self.host, p)
        self.assertFalse((p.rundir / "stream.jsonl").exists())
        q = self.plan(route="C", name="r2")
        cmd, _ = ln.command(q, ln.resolve(q))
        self.assertEqual(cmd[:3], [sys.executable, "-I", str(REPO / "tests" / "fake_claude.py")])

    def test_real_release_needs_a_passing_isolation_probe(self):
        """r2 B9, confirmation B9 and C2: a real session needs a passing real-mode probe of the same plan in the
        shared registry, for this CLI version, these flags and the same host-verified configuration; a stand-in
        probe, another plan's probe or a changed managed configuration never counts. The probe is killed at its
        init event and never releases."""
        import json
        from unittest import mock
        iso = {"root": str(self.tmp / "plans"), "anchors": str(self.tmp / "anchors-plans"), "plan": "P1"}
        p = self.plan(isolation=iso)
        out = ln.probe(p, plan_sha256="P1")                              # stand-in: recorded as mode stand_in
        self.assertTrue(out["ok"], out)
        self.assertFalse((p.rundir / "release.json").exists())
        bad = ln.probe(self.plan(route="C", name="r2", mode="missing_fields", isolation=iso), plan_sha256="P1")
        self.assertEqual((bad["ok"], bad["refusal"]), (False, "INIT_SKILLS_MISSING"))
        real = self.plan(route="D", name="r3", isolation=iso)
        real.mode, real.approved = "real", True
        reg = ln.probe_registry(iso["root"], iso["anchors"])
        with mock.patch.object(ln, "cli_version", return_value="9.9.9 (Claude Code)"), \
                mock.patch.object(ln, "cli_path", return_value="/x/versions/9.9.9"):
            with self.assertRaisesRegex(ln.NotApproved, "ISOLATION_EVIDENCE_MISSING"):
                ln.run(self.host, real)                                # only a stand-in probe so far
            self.assertFalse((real.rundir / "stream.jsonl").exists())
            start = ln.resolve(real)
            cfg = ln.host_config_evidence(real.setting_sources, start)
            row = {"kind": "isolation_probe", "plan": "P2", "mode": "real", "cli_version": "9.9.9 (Claude Code)",
                   "flags_sha256": ln.flags_sha256(""), "config_sha256": cfg["evidence_sha256"], "ok": True, "at": "t",
                   "context": {"code": None, "requests": 2, "extra": [], "sha256": "e" * 64}}
            reg.append(row)                                             # another plan's probe
            with self.assertRaisesRegex(ln.NotApproved, "ISOLATION_EVIDENCE_MISSING"):
                ln.isolation_evidence(real, start)
            for context in (None, {}, {"code": None}, dict(row["context"], code="CONTEXT_MESSAGES"),
                            dict(row["context"], requests=0), dict(row["context"], sha256=None),
                            {k: v for k, v in row["context"].items() if k != "code"}):   # never read, or not clean
                reg.append(dict(row, plan="P1", context=context))
                with self.assertRaisesRegex(ln.NotApproved, "ISOLATION_EVIDENCE_MISSING"):
                    ln.isolation_evidence(real, start)
            reg.append(dict(row, plan="P1"))
            self.assertTrue(ln.isolation_evidence(real, start)["ok"])
            with mock.patch.object(ln, "cli_path", return_value="/y/versions/9.9.9"):    # the same version elsewhere
                with self.assertRaisesRegex(ln.NotApproved, "ISOLATION_EVIDENCE_MISSING"):
                    ln.isolation_evidence(real, ln.resolve(real))
            managed = self.tmp / "managed-settings.json"
            managed.write_text(json.dumps({"hooks": {"PreToolUse": []}}))
            with mock.patch.object(ln, "MANAGED", (str(managed),)):
                self.assertFalse(ln.host_config_evidence("", start)["ok"])
                with self.assertRaisesRegex(ln.NotApproved, "ISOLATION_EVIDENCE_MISSING"):
                    ln.isolation_evidence(real, start)                  # the configuration changed since

    def test_the_probe_reads_what_the_session_really_sends(self):
        """First real probe, 2026-12-24: the CLI loads built-in plugins and adds the real date and the working
        directory to the context - on a historical day the model would know it is replayed. The probe starts a session
        like a real one against a local server and reads its first request and its differently built retry."""
        import dataclasses
        from unittest import mock
        iso = {"root": str(self.tmp / "plans"), "anchors": str(self.tmp / "anchors-plans"), "plan": "P1"}
        reg = ln.probe_registry(iso["root"], iso["anchors"])
        want = {"normal": None, "builtin_plugin": "INIT_PLUGINS", "context_date": "CONTEXT_MESSAGES",
                "context_tool": "CONTEXT_TOOLS", "context_model": "CONTEXT_MODEL", "context_effort": "CONTEXT_EFFORT",
                "context_unreadable": "CONTEXT_UNREADABLE", "context_silent": "CONTEXT_NOT_SEEN"}
        base = self.plan(route="C", name="ctx", isolation=iso)
        for mode, code in want.items():
            with self.subTest(mode=mode), mock.patch.dict(os.environ, {"FAKE_CLAUDE_MODE": mode}):
                p = dataclasses.replace(base, rundir=self.tmp / "runs" / ("ctx-" + mode))
                p.rundir.mkdir()
                out = ln.probe(p, plan_sha256="P1")
                self.assertEqual((out["ok"], out["refusal"]), (code is None, code))
                row = reg.rows()[-1]
                self.assertEqual((row["ok"], row["context"] is None), (code is None, mode == "builtin_plugin"))
                if mode == "normal":
                    self.assertEqual((row["context"]["requests"], len(row["context"]["sha256"])), (2, 64))
                if mode == "context_date":
                    self.assertIn("Today's date is 2026-12-24.", row["context"]["extra"][0])
                self.assertFalse((p.rundir / "release.json").exists() or (p.rundir / "context" / "release.json").exists())

    def test_only_the_registered_request_passes(self):
        """Launch-isolation audit r1 B1, B2, A2: every line, block and role of the request is compared with the
        registered one. Starting from the two requests a clean session sends, each single change is refused: text or
        a field smuggled into the CLI's own header or budget line, instructions missing or doubled, the prompt and
        the message in each other's place, a tool described or shaped otherwise, a second budget, another version."""
        import copy
        from unittest import mock
        seen = []
        real = ln.context_code
        with mock.patch.object(ln, "context_code", lambda *a: seen.append(a) or real(*a)):
            p = self.plan(route="C", name="clean")
            start = ln.resolve(p)
            self.assertIsNone(ln.context_evidence(p, start, ln.cli_version(start))["code"])
        (first, retry), plan, version = seen[0]
        self.assertEqual((len(first["messages"]), len(retry["messages"])), (2, 1))
        self.assertIsNone(real([retry], plan, version)[0])
        head, budget = first["system"][0]["text"], "USD budget: $0/$2; $2 remaining"
        tail = first["messages"][1]["content"][0]["text"]
        server = tail.removesuffix("\n\n" + budget)
        self.assertNotEqual(server, tail)
        self.assertIsNone(real([dict(first, messages=[first["messages"][0], {"role": "system", "content": [
            {"type": "text", "text": tail.replace("$2", "$2.00")}]}])], plan, version)[0])      # the same amount

        def header(new):
            return lambda b: b["system"][0].update(text=new)

        def late(new):                                                # the first form's second message
            return lambda b: b["messages"][1]["content"][0].update(text=new)

        def swapped(b):
            b["system"][2]["text"], b["messages"][0]["content"] = p.message, p.prompt

        def reminder(i, change):                                      # the retry's blocks
            return lambda b: change(b["messages"][0]["content"], i)
        cases = {
            "date in the header": (first, header(head + " Today is 2026-12-24."), "CONTEXT_SYSTEM"),
            "unknown header field": (first, header(head + " cc_date=2026-12-24;"), "CONTEXT_SYSTEM"),
            "date as the version": (first, header(head.replace("0.0.0.a1f", "2026.12.24")), "CONTEXT_SYSTEM"),
            "another version": (first, header(head.replace("0.0.0.", "0.0.1.")), "CONTEXT_SYSTEM"),
            "no header": (first, lambda b: b["system"].pop(0), "CONTEXT_SYSTEM"),
            "prompt twice": (first, lambda b: b["system"].append(b["system"][2]), "CONTEXT_SYSTEM"),
            "swapped": (first, swapped, "CONTEXT_SYSTEM"),
            "illegal amounts": (first, late(f"{server}\n\nUSD budget: $0/$2026.12.24; $... remaining"), "CONTEXT_MESSAGES"),
            "another budget": (first, late(tail.replace("$2", "$5")), "CONTEXT_MESSAGES"),
            "part of it spent": (first, late(tail.replace("$2 remaining", "$1.5 remaining")), "CONTEXT_MESSAGES"),
            "text after the budget": (first, late(tail + " Today is 2026-12-24."), "CONTEXT_MESSAGES"),
            "no instructions": (first, late(budget), "CONTEXT_MESSAGES"),
            "instructions twice": (first, late(f"{server}\n\n{server}\n\n{budget}"), "CONTEXT_MESSAGES"),
            "another message": (first, lambda b: b["messages"].append({"role": "user", "content": "x"}), "CONTEXT_MESSAGES"),
            "another role": (first, lambda b: b["messages"][1].update(role="user"), "CONTEXT_MESSAGES"),
            "an image": (first, lambda b: b["messages"][1]["content"].append({"type": "image"}), "CONTEXT_MESSAGES"),
            "retry without instructions": (retry, reminder(0, list.pop), "CONTEXT_MESSAGES"),
            "retry with them twice": (retry, reminder(0, lambda c, i: c.insert(i, c[i])), "CONTEXT_MESSAGES"),
            "retry not wrapped": (retry, reminder(0, lambda c, i: c[i].update(text=server)), "CONTEXT_MESSAGES"),
            "retry in another order": (retry, reminder(0, lambda c, i: c.reverse()), "CONTEXT_MESSAGES"),
            "a tool described otherwise": (first, lambda b: b["tools"][0].update(description="Today is 2026-12-24."),
                                           "CONTEXT_TOOLS"),
            "a tool shaped otherwise": (first, lambda b: b["tools"][0].update(input_schema={}), "CONTEXT_TOOLS"),
            "a tool twice": (first, lambda b: b["tools"].append(b["tools"][0]), "CONTEXT_TOOLS"),
            "a tool gone": (first, lambda b: b["tools"].pop(), "CONTEXT_TOOLS")}
        for name, (body, change, code) in cases.items():
            with self.subTest(name):
                bad = copy.deepcopy(body)
                change(bad)
                self.assertEqual(real([bad], plan, version)[0], code)
                self.assertEqual(real([first, bad], plan, version)[0], code)         # a later request counts too
        for odd in (None, [], "x", dict(first, tools=["x"]), dict(first, messages=["x"]), dict(first, output_config=["x"])):
            self.assertEqual(real([odd, first], plan, version)[0], "CONTEXT_UNREADABLE", odd if odd is None else type(odd))
        import dataclasses
        self.assertEqual(real([first], dataclasses.replace(plan, tool_texts=None), version)[0], "CONTEXT_TOOLS_UNREGISTERED")

    def test_nothing_of_the_starting_environment_reaches_a_session(self):
        """Another agent session, a scheduler or a shell starts it alike (audit r1 B3): the environment is built from
        the account's record and fixed values, with the variables a terminal has or none at all; the CLI is the
        account's own, never one found on the caller's PATH; all of it, by value, is in the bound evidence."""
        import json
        import pwd
        from unittest import mock
        foreign = {"CLAUDE_EFFORT": "max", "CLAUDE_CODE_SESSION_ID": "s", "ANTHROPIC_API_KEY": "k", "ANTHROPIC_BASE_URL": "u",
                   "HTTPS_PROXY": "p", "SEC_USER_AGENT": "x", "HOME": "/A", "PATH": "/A", "USER": "a", "LOGNAME": "a",
                   "LANG": "ja_JP.UTF-8", "SHELL": "/A/sh", "TMPDIR": "/A/t", "CLAUDE_CODE_DISABLE_CURRENT_DATE": "0"}
        env, cli = ln.child_env("real"), ln.cli_path()
        me = pwd.getpwuid(os.getuid())
        self.assertEqual({k: v for k, v in env.items() if k != "TMPDIR"},
                         {"HOME": me.pw_dir, "LOGNAME": me.pw_name, "USER": me.pw_name, **ln.ENV_FIXED})
        self.assertEqual((env["CLAUDE_CODE_DISABLE_CURRENT_DATE"], env["CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO"]), ("1", "1"))
        for clear in (False, True):                                   # another terminal; a scheduler with nothing set
            with mock.patch.dict(os.environ, {} if clear else foreign, clear=clear):
                self.assertEqual((ln.child_env("real"), ln.cli_path()), (env, cli))
        with mock.patch.dict(os.environ, foreign):
            iso = {"root": str(self.tmp / "plans"), "anchors": str(self.tmp / "anchors-plans"), "plan": "P1"}
            started = []
            real = ln.subprocess.Popen
            with mock.patch.object(ln.subprocess, "Popen", lambda *a, **k: started.append(k["env"]) or real(*a, **k)):
                out = ln.probe(self.plan(route="C", name="env", mode="context_env", isolation=iso), plan_sha256="P1")
                self.assertEqual(out["refusal"], "CONTEXT_MESSAGES")
                self.assertTrue(ln.run(self.host, self.plan(name="run"))["released"])
        self.assertEqual(len(started), 4)                             # the probe: version, session, request; the run
        for e in started:
            extra = {k: v for k, v in e.items() if env.get(k) != v}
            self.assertLessEqual(set(extra), {"FAKE_CLAUDE_MODE", "FAKE_ROUTE", "ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"})
            self.assertEqual(extra.get("ANTHROPIC_API_KEY", "local-capture-only"), "local-capture-only")
            self.assertNotIn(extra.get("ANTHROPIC_BASE_URL"), foreign.values())
        flags = ln.fixed_flags("")
        settings = json.loads(flags[flags.index("--settings") + 1])
        self.assertEqual(set(settings["enabledPlugins"].values()), {False})
        self.assertEqual(flags[flags.index("--effort") + 1], "medium")

    def test_another_home_or_cli_makes_the_probe_stale(self):
        """Audit r1 B3: the same version string under another home directory or at another path is another program;
        the evidence holds the digest, not the values."""
        import json
        from unittest import mock
        env = ln.child_env("real")
        digest = lambda head, e: ln.host_config_evidence("", ln.Start((head,), e))["evidence_sha256"]  # noqa: E731
        ev = ln.host_config_evidence("", ln.Start(("/x/versions/1",), env))
        self.assertFalse(any(v in json.dumps(ev["evidence"]["start"]) for v in (env["HOME"], "/x/versions/1")))
        self.assertEqual(digest("/x/versions/1", dict(env)), ev["evidence_sha256"])
        for head, e in (("/y/versions/1", env), ("/x/versions/1", dict(env, HOME="/B")),
                        ("/x/versions/1", dict(env, CLAUDE_CODE_DISABLE_CURRENT_DATE="0"))):
            self.assertNotEqual(digest(head, e), ev["evidence_sha256"])
        p = self.plan(route="D", name="nocli")
        p.mode, p.approved = "real", True
        with mock.patch.object(ln, "cli_path", lambda: None), self.assertRaisesRegex(ln.NotApproved, "CLI_NOT_FOUND"):
            ln.resolve(p)

    def test_the_program_checked_is_the_program_started(self):
        """Audit r2 N1: the CLI's link moves while a session is being started - the evidence is asked for the program
        in the command, not for the one the link shows by then; a link moved after the first check refuses the
        release; a probe whose link moved does not pass. Every process of a probe or a run has the one start."""
        import dataclasses
        from unittest import mock
        iso = {"root": str(self.tmp / "plans"), "anchors": str(self.tmp / "anchors-plans"), "plan": "P1"}
        real = self.plan(route="D", name="moved", isolation=iso)
        real.mode, real.approved = "real", True
        reg = ln.probe_registry(iso["root"], iso["anchors"])
        with mock.patch.object(ln, "cli_version", return_value="9.9.9"), \
                mock.patch.object(ln, "cli_path", side_effect=["/A/9.9.9"] + ["/B/9.9.9"] * 9):
            b = ln.Start(("/B/9.9.9",), ln.child_env("real"))
            reg.append({"kind": "isolation_probe", "plan": "P1", "mode": "real", "cli_version": "9.9.9", "ok": True, "at": "t",
                        "config_sha256": ln.host_config_evidence("", b)["evidence_sha256"],
                        "context": {"code": None, "requests": 2, "extra": [], "sha256": "e" * 64}})
            self.assertTrue(ln.isolation_evidence(real, b)["ok"])    # only the program at B was probed
            with mock.patch.object(ln.subprocess, "Popen") as started, \
                    self.assertRaisesRegex(ln.NotApproved, "ISOLATION_EVIDENCE_MISSING"):
                ln.run(self.host, real)
            started.assert_not_called()
        resolve, row = ln.resolve, {"ok": True, "cli_version": "9", "config_sha256": "c" * 64}
        for name, moves, released in (("later", 1, False), ("still", 9, True)):
            self.host = at.Host(self.tmp / f"exp-{name}", self.c.store, Anchors(self.tmp / f"anchors-{name}"), "exp1",
                                mode="stand_in")
            p = self.plan(route="C", name=name)
            here = resolve(p)
            p.mode, p.approved = "real", True
            seen, asked = iter([here] * moves + [dataclasses.replace(here, env=dict(here.env, HOME="/B"))] * 9), []
            with mock.patch.object(ln, "resolve", lambda plan: next(seen)), \
                    mock.patch.object(ln, "isolation_evidence", lambda plan, start: asked.append(start) or dict(row)):
                out = ln.run(self.host, p)
            self.assertEqual((out["released"], out["refusal"]), (released, None if released else "ISOLATION_CHANGED"), name)
            self.assertTrue(all(x is here for x in asked), name)
        p = self.plan(route="B", name="probe", isolation=iso)
        here = resolve(p)
        for moves, code in ((1, "HOST_CONFIG_CHANGED"), (9, None)):
            q = dataclasses.replace(p, rundir=self.tmp / "runs" / f"probe-{moves}")
            q.rundir.mkdir()
            seen, used = iter([here] * moves + [ln.Start(here.head, dict(here.env, HOME="/B"))] * 9), []
            popen = ln.subprocess.Popen
            with mock.patch.object(ln, "resolve", lambda plan: next(seen)), \
                    mock.patch.object(ln.subprocess, "Popen", lambda *a, **k: used.append((a[0][:3], k["env"])) or popen(*a, **k)):
                self.assertEqual(ln.probe(q, plan_sha256="P1")["refusal"], code)
            self.assertEqual(len(used), 3)                            # the version, the init event, the captured request
            for head, env in used:
                self.assertEqual((head, {k: env.get(k) for k in here.env}), (list(here.head), here.env))

    def test_isolation_is_checked_again_right_before_the_release(self):
        """Confirmation-2 D1: a real session is released only if, after its init and instance checks, the isolation
        evidence is still exactly the one checked before the process started (a configuration changed or a probe
        gone in between refuses the release); the closeout records the probe it relied on. The probe itself re-reads
        the host configuration after the init event."""
        import dataclasses
        from unittest import mock
        real_resolve = ln.resolve
        row = {"kind": "isolation_probe", "plan": "P1", "mode": "real", "cli_version": "9", "flags_sha256": "f",
               "config_sha256": "c" * 64, "ok": True, "at": "t"}
        cases = (("gone", [row, ln.NotApproved("ISOLATION_EVIDENCE_MISSING")], False),
                 ("changed", [row, dict(row, config_sha256="d" * 64)], False),
                 ("same", [row, dict(row)], True))
        for name, effects, released in cases:                         # one launch per route-day: a host each
            self.host = at.Host(self.tmp / f"exp-{name}", self.c.store, Anchors(self.tmp / f"anchors-{name}"), "exp1",
                                mode="stand_in")
            p = self.plan(route="C", name=name)
            p.mode, p.approved = "real", True
            stand_in = lambda plan: real_resolve(dataclasses.replace(plan, mode="stand_in"))  # noqa: E731
            with mock.patch.object(ln, "resolve", stand_in), \
                    mock.patch.object(ln, "isolation_evidence", side_effect=effects):
                out = ln.run(self.host, p)
            self.assertEqual(out["released"], released, (name, out))
            self.assertEqual(self.host.submission(out["attempt_id"]) is not None, released, name)
            close = self.host.closeout_row(out["attempt_id"])
            if released:
                from product.arena_v3.store import canonical, sha256_hex
                self.assertEqual(close["session"]["isolation"]["probe_sha256"], sha256_hex(canonical(row)))
            else:
                self.assertEqual(out["refusal"], "ISOLATION_CHANGED", name)
                self.assertFalse((p.rundir / "release.json").exists())
        iso = {"root": str(self.tmp / "plans"), "anchors": str(self.tmp / "anchors-plans"), "plan": "P1"}
        good = ln.host_config_evidence("", ln.Start(("x",), {}))
        moved = dict(good, evidence_sha256="e" * 64)
        with mock.patch.object(ln, "host_config_evidence", side_effect=[good, moved]):
            out = ln.probe(self.plan(route="D", name="probe", isolation=iso), plan_sha256="P1")
        self.assertEqual((out["ok"], out["refusal"]), (False, "HOST_CONFIG_CHANGED"))

    def test_invalid_only_is_a_validation_failure(self):
        p = self.plan(route="C", mode="invalid_only")
        ln.run(self.host, p)
        t = self.host.settle(route="C", route_version="rv-C", decision_day=self.view.decision_day,
                             next_open_utc="2000-01-01T14:30:00Z")
        self.assertEqual(t["state"], "VALIDATION_FAILED")


if __name__ == "__main__":
    import unittest
    unittest.main()

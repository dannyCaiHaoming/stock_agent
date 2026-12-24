"""Session launcher (design harness-v3-mission.md §4; §3.1 release and lifecycle; §5 closeout).

Runs `claude -p` in an empty working directory and a fixed environment with only the `stock-mission` server, no
built-in tools, skills, slash commands or plugins, no memory, no persisted session, and nothing in the context but the
registered prompt, message and tools: the isolation probe reads the request the CLI really sends. It reads the stream in real time: the init event must show
exactly the registered server, tool set and model; the server instance's self-report (host log) must show the
registered tool names and schema digest. Only then is the one-time release written. A heartbeat is rewritten every
second while the launcher lives; requests are accepted by the host as they appear; after the session the host
closes the attempt out from the stream's own result event.
"""

from __future__ import annotations

import dataclasses
import http.server
import json
import os
import pwd
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from product.arena_v3.mission import attempts as at, session as ss
from product.arena_v3.status import ChainLedger
from product.arena_v3.store import canonical, sha256_hex

REPO = Path(__file__).resolve().parents[3]
SERVER = REPO / "product" / "mcp" / "mission_server.py"
STAND_IN = REPO / "tests" / "fake_claude.py"        # the only stand-in the host launches (audit r1 B7)
INIT_EMPTY = ("skills", "slash_commands", "plugins")
# the plugins built into the CLI (2.1.357) are switched off by name; one a later version adds shows in the init event
# and fails the probe
BUILTIN_PLUGINS = ("agents-md", "flag", "flag-gate", "plugin-authoring", "privacy", "telemetry", "verbs")
SETTINGS = {"autoMemoryEnabled": False, "claudeMdExcludes": ["**/CLAUDE.md", "**/AGENTS.md", "**/CLAUDE.local.md"],
            "enabledPlugins": {f"cc-plugin-{x}@builtin": False for x in BUILTIN_PLUGINS}}
EFFORT = "medium"                                  # the CLI's own default for the model, registered
# The session's whole environment is built here, from the account's own record and fixed values; nothing of the starting
# shell, scheduler or agent session reaches it (audit r1 B3). A historical day must not show the real date.
ENV_FIXED = {"CLAUDE_CODE_DISABLE_CURRENT_DATE": "1", "CLAUDE_CODE_DISABLE_ENVIRONMENT_INFO": "1",
             "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1", "DISABLE_ERROR_REPORTING": "1", "DISABLE_TELEMETRY": "1",
             "ENABLE_TOOL_SEARCH": "false",                # every tool in the first request, no placeholder tool
             "LANG": "en_US.UTF-8", "PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "SHELL": "/bin/zsh"}
STAND_IN_ENV = ("FAKE_CLAUDE_MODE", "FAKE_ROUTE")  # the caller's, read by tests/fake_claude.py only
CONTEXT_WAIT = 60.0
INSTANCE_WAIT = 30.0
PREFIX = "mcp__stock-mission__"


@dataclass
class Plan:
    attempt: dict                          # the preregistered row
    store_root: Path
    rundir: Path
    prompt: str
    message: str
    model: str
    reserve_usd: float
    tools: list[str]                       # registered tool names
    schema_sha256: str                     # registered parameter-schema digest
    next_open_utc: str
    deadline_utc: datetime
    mode: str = "stand_in"                 # "real" (the Claude CLI, only with approval) | "stand_in"
    approved: bool = False                 # the user confirmed the experiment card (real mode only)
    impl_sha256: str | None = None         # the server implementation digest registered at preregistration
    setting_sources: str = ""              # the registered minimal setting sources (confirmed by the CLI probe)
    isolation: dict | None = None          # {"root", "anchors", "plan"}: where the plan's probes are registered
    tool_texts: dict | None = None         # registered tool name -> [description, parameters], for the isolation probe


class NotApproved(RuntimeError):
    pass


@dataclass(frozen=True)
class Start:
    """What a process is really started with, decided once per probe or session (launch-isolation audit r2 N1): the
    command, the version check, the evidence and the process all use this object, and a second look must equal it."""
    head: tuple[str, ...]                  # the CLI's resolved path, or the interpreter and the stand-in
    env: dict[str, str]


def resolve(plan: Plan) -> Start:
    """The binary is chosen by the mode, never passed in: the real CLI only with approval, otherwise the repository's
    stand-in (implementation audit r1 B7)."""
    if plan.mode == "real":
        if not plan.approved:
            raise NotApproved("MODEL_CALL_NOT_APPROVED: a real model run needs the user's approval")
        cli = cli_path()
        if cli is None:
            raise NotApproved("CLI_NOT_FOUND")
        head = (cli,)
    elif plan.mode == "stand_in":
        head = (sys.executable, "-I", str(STAND_IN))
    else:
        raise NotApproved(f"MODE: {plan.mode}")
    return Start(head, child_env(plan.mode))


def command(plan: Plan, start: Start) -> tuple[list[str], dict]:
    """The command line of this start, with the one MCP server's configuration."""
    mcp = {"mcpServers": {"stock-mission": {
        "type": "stdio", "command": sys.executable, "args": ["-I", str(SERVER)],
        "env": {"V3_STORE": str(plan.store_root), "V3_RUNDIR": str(plan.rundir),
                "V3_MISSION_CONFIG": plan.attempt["mission_config"]}}}}
    cmd = [*start.head, "-p", plan.message, "--model", plan.model, "--system-prompt", plan.prompt,
           "--mcp-config", str(plan.rundir / "mcp.json"), *fixed_flags(plan.setting_sources),
           "--max-budget-usd", f"{plan.reserve_usd:.2f}"]
    return cmd, mcp


def fixed_flags(setting_sources: str) -> list[str]:
    """The isolation flags every session uses; their digest is what the isolation probe vouches for."""
    return ["--strict-mcp-config", "--tools", "", "--allowedTools", PREFIX + "*", "--permission-mode", "dontAsk",
            "--setting-sources", setting_sources, "--settings", json.dumps(SETTINGS, sort_keys=True), "--effort", EFFORT,
            "--disable-slash-commands", "--no-session-persistence", "--output-format", "stream-json", "--verbose"]


def flags_sha256(setting_sources: str) -> str:
    return sha256_hex(json.dumps(fixed_flags(setting_sources)).encode())


def child_env(mode: str) -> dict[str, str]:
    """The same for every start by this account: home, names and the per-user temporary directory from the system."""
    me = pwd.getpwuid(os.getuid())
    env = {"HOME": me.pw_dir, "LOGNAME": me.pw_name, "USER": me.pw_name, **ENV_FIXED}
    try:
        env["TMPDIR"] = os.confstr(65537) or me.pw_dir               # macOS _CS_DARWIN_USER_TEMP_DIR
    except (OSError, ValueError):
        pass                                                         # another system: its own default
    if mode == "stand_in":
        env.update({k: os.environ[k] for k in STAND_IN_ENV if k in os.environ})
    return env


def cli_path() -> str | None:
    """The account's installed CLI, resolved to the version it points at now; never looked up on a PATH."""
    p = Path(child_env("real")["HOME"]) / ".local" / "bin" / "claude"
    return str(p.resolve()) if p.exists() else None


def cli_version(start: Start) -> str:
    """The CLI's own version string (no model call)."""
    out = subprocess.run([*start.head, "--version"], capture_output=True, text=True, timeout=60, env=start.env)
    if out.returncode != 0 or not out.stdout.strip():
        raise NotApproved("CLI_VERSION_UNKNOWN")
    return out.stdout.strip()


MANAGED = ("/Library/Application Support/ClaudeCode/managed-settings.json",
           "/Library/Application Support/ClaudeCode/managed-mcp.json",
           "/etc/claude-code/managed-settings.json", "/etc/claude-code/managed-mcp.json")
MANAGED_FORBIDDEN = ("hooks", "mcpServers", "enabledPlugins", "extraKnownMarketplaces", "enableAllProjectMcpServers")


def host_config_evidence(setting_sources: str, start: Start) -> dict:
    """What the host can verify on its own about the session's effective configuration (implementation audit
    confirmation B9): the setting sources passed (none of user, project, local), the fixed flags' digest, the
    program's path and environment as really started (one digest), and the managed-settings files the CLI always
    loads - absent, or present without hooks, MCP servers or plugins. The digests make a later change of any of them
    invalidate the probe."""
    files = {}
    ok = setting_sources == ""
    for f in MANAGED:
        pth = Path(f)
        if not pth.exists():
            files[f] = None
            continue
        raw = pth.read_bytes()
        files[f] = sha256_hex(raw)
        try:
            body = json.loads(raw)
        except ValueError:
            ok = False
            continue
        if not isinstance(body, dict) or any(k in body for k in MANAGED_FORBIDDEN):
            ok = False
    ev = {"setting_sources": setting_sources, "flags_sha256": flags_sha256(setting_sources), "managed": files,
          "start": {"env_names": sorted(start.env),
                    "sha256": sha256_hex(canonical({"env": start.env, "head": list(start.head)}))}}
    return {"ok": ok, "evidence": ev, "evidence_sha256": sha256_hex(json.dumps(ev, sort_keys=True).encode())}


PROBES = "v3-isolation-probes"


def probe_registry(root: Path, anchors_root: Path):
    """The shared, protected registry of isolation probes (one for every experiment of a plan; confirmation C2)."""
    from product.arena_v3.status import Anchors, ProtectedLedger
    return ProtectedLedger(Path(root) / "probes.jsonl", Anchors(Path(anchors_root)), PROBES)


def isolation_evidence(plan: Plan, start: Start) -> dict:
    """A real session is released only after a passing isolation probe of the same rehearsal plan, in real mode,
    for this start's CLI version, these exact flags and the same host-verified configuration (design §3.1, §4;
    implementation audit r2 B9, confirmation B9 and C2). The probe's own session was killed at its init event."""
    if not plan.isolation:
        raise NotApproved("ISOLATION_EVIDENCE_MISSING: no probe registry given")
    version = cli_version(start)
    cfg = host_config_evidence(plan.setting_sources, start)

    def clean(ctx: Any) -> bool:                                     # the request was read, and held nothing else
        return isinstance(ctx, dict) and ctx.get("code", "") is None and int(ctx.get("requests") or 0) >= 1 \
            and bool(ctx.get("sha256"))
    rows = probe_registry(plan.isolation["root"], plan.isolation["anchors"]).rows()
    ok = [r for r in rows if r.get("ok") is True and r.get("mode") == "real" and r.get("plan") == plan.isolation["plan"]
          and r.get("cli_version") == version and r.get("config_sha256") == cfg["evidence_sha256"]
          and clean(r.get("context"))]
    if not cfg["ok"] or not ok:
        raise NotApproved(f"ISOLATION_EVIDENCE_MISSING: no passing probe for {version!r}, these flags and this "
                          "configuration under this plan")
    return ok[-1]


def check_init(ev: dict, plan: Plan) -> str | None:
    """None when the init event shows exactly the registered session, else the mismatch code. A missing field is not
    an empty one (implementation audit r1 B9)."""
    tools = ev.get("tools")
    if not isinstance(tools, list) or sorted(tools) != sorted(PREFIX + t for t in plan.tools):
        return "INIT_TOOLS"
    servers = ev.get("mcp_servers")
    if not isinstance(servers, list) or [(s.get("name"), s.get("status")) for s in servers] != [("stock-mission", "connected")]:
        return "INIT_SERVERS"
    if ev.get("model") != plan.model:
        return "INIT_MODEL"
    for k in INIT_EMPTY:
        if k not in ev:
            return f"INIT_{k.upper()}_MISSING"
        if ev[k] != []:
            return f"INIT_{k.upper()}"
    return None


def check_instance(plan: Plan) -> dict | str:
    """The single server instance of this attempt, with the registered tool names and schema digest."""
    end = time.monotonic() + INSTANCE_WAIT
    while time.monotonic() < end:
        rows = ss.instances(plan.rundir) if (plan.rundir / "host-log.jsonl").exists() else []
        if rows:
            if len(rows) != 1:
                return "INSTANCE_DUPLICATE"
            r = rows[0]
            if r["attempt_id"] != plan.attempt["attempt_id"]:
                return "INSTANCE_FOREIGN"
            if r["tools"] != sorted(plan.tools) or r["schema_sha256"] != plan.schema_sha256:
                return "INSTANCE_SCHEMA"
            if plan.impl_sha256 is None or r.get("impl_sha256") != plan.impl_sha256:
                return "INSTANCE_IMPL"
            return r
        time.sleep(0.1)
    return "INSTANCE_MISSING"


def summarize(lines: list[str]) -> dict[str, Any]:
    """Observed models, usage, cost and the result's kind from the stream itself."""
    models: set[str] = set()
    result = None
    init_model = None
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            init_model = ev.get("model")
        if ev.get("type") == "assistant":
            m = (ev.get("message") or {}).get("model")
            if m:
                models.add(m)
        if ev.get("type") == "result":
            result = ev
    models |= set(((result or {}).get("modelUsage") or {}).keys())
    if result is None:
        kind = "no_result"
    elif result.get("subtype") == "success" and not result.get("is_error"):
        kind = "normal"
    elif "budget" in str(result.get("subtype", "")).lower():
        kind = "budget_exceeded"
    else:
        kind = f"error: {result.get('subtype')}"
    if models:
        observed = next(iter(models)) if len(models) == 1 else "MULTIPLE:" + ",".join(sorted(models))
    else:
        observed = None                     # the init event's claim is not evidence of the model used (B9)
    return {"model_observed": observed, "init_model": init_model, "usage": (result or {}).get("usage"),
            "cost_usd": (result or {}).get("total_cost_usd"), "exit_kind": kind}


def final_stats(rundir: Path) -> dict[str, Any]:
    """The session's final-submission statistics, fixed at the closeout together with the call log's head (the
    report reads these, never the log file later; implementation audit r2 N4). Gate refusals and pending repeats are
    not final checks."""
    p = Path(rundir) / "calls.jsonl"
    led = ChainLedger(p)
    rows = led.records() if p.exists() else []
    finals = [r for r in rows if r.get("tool") == ss.SUBMIT_TOOL and not (r.get("params") or {}).get("validate_only")
              and (r.get("ok") or r.get("error") == "FINAL_INVALID")]
    return {"calls_head": list(led.head()) if p.exists() else [0, None], "final_requests": bool(finals),
            "final_format_ok": any(r.get("ok") for r in finals),
            "first_final_ok": (finals[0].get("ok") is True) if finals else None,
            "final_checks_failed": sum(1 for r in finals if r.get("error") == "FINAL_INVALID")}


# ---------------------------------------------------------------- what the model's context holds besides our own text

CLI_HEADER = r"x-anthropic-billing-header: cc_version=([0-9]+\.[0-9]+\.[0-9]+)\.[0-9a-f]{3}; cc_entrypoint=sdk-cli;"
CLI_IDENTITY = "You are a Claude agent, built on Anthropic's Claude Agent SDK."
CLI_BUDGET = r"USD budget: \$0/\$([0-9]+(?:\.[0-9]+)?); \$([0-9]+(?:\.[0-9]+)?) remaining"
SERVER_LINES = ("# MCP Server Instructions\n\nThe following MCP servers have provided instructions for how to use their "
                "tools and resources:\n\n## stock-mission\n")
WRAPPED = r"<system-reminder>\n(.*)\n</system-reminder>\n?"


def _texts(content: Any) -> list[str]:
    """The text blocks of a system prompt or a message; any other block as its JSON, which matches nothing."""
    blocks = [{"type": "text", "text": content}] if isinstance(content, str) else list(content or [])
    return [b["text"] if isinstance(b, dict) and b.get("type") == "text" else json.dumps(b) for b in blocks]


def context_code(bodies: list[dict | None], plan: Plan, version: str) -> tuple[str | None, list[str]]:
    """None when there is a request and each one is exactly a registered one, else the first mismatch and its text."""
    if not bodies:
        return "CONTEXT_NOT_SEEN", []
    for b in bodies:
        try:
            code, extra = request_code(b, plan, version)
        except (AttributeError, KeyError, TypeError):                # a shape this check does not know
            code, extra = "CONTEXT_UNREADABLE", []
        if code is not None:
            return code, extra
    return None, []


def request_code(b: dict | None, plan: Plan, version: str) -> tuple[str | None, list[str]]:
    """None when the request is exactly a registered one: the model, the effort and the tools with their registered
    descriptions and parameters; the system prompt [CLI header of this version, CLI identity, our prompt]; the
    messages in one of the two forms this CLI sends - [ours], [tool-server instructions and budget] or, on its retry
    after an error, one user message [instructions], [budget], [ours] with the first two wrapped as reminders. The
    budget must be the plan's, nothing spent. Anything more, less or elsewhere in these fields is the mismatch
    returned with its text (audit r1 B1, B2)."""
    from product.mcp.mission_server import INSTRUCTIONS
    server = SERVER_LINES + INSTRUCTIONS
    number = re.match(r"[0-9.]+", version)

    def budget(text: str) -> bool:
        m = re.fullmatch(CLI_BUDGET, text)
        return bool(m) and Decimal(m[1]) == Decimal(m[2]) == Decimal(f"{plan.reserve_usd:.2f}")

    def unwrap(text: str) -> str:
        m = re.fullmatch(WRAPPED, text, re.DOTALL)
        return m[1] if m else "NOT WRAPPED: " + text
    want = {PREFIX + k: canonical(list(v)) for k, v in (plan.tool_texts or {}).items()}
    if not want or set(want) != {PREFIX + t for t in plan.tools}:
        return "CONTEXT_TOOLS_UNREGISTERED", []
    if not isinstance(b, dict):
        return "CONTEXT_UNREADABLE", []
    if b.get("model") != plan.model:
        return "CONTEXT_MODEL", [str(b.get("model"))]
    if (b.get("output_config") or {}).get("effort") != EFFORT:
        return "CONTEXT_EFFORT", [str(b.get("output_config"))]
    got = [(str(t.get("name")), canonical([t.get("description"), t.get("input_schema")])) for t in b.get("tools") or []]
    if sorted(got) != sorted(want.items()):
        return "CONTEXT_TOOLS", [k for k, v in got if want.get(k) != v]
    system = _texts(b.get("system"))
    header = re.fullmatch(CLI_HEADER, system[0]) if system else None
    if not header or not number or header[1] != number[0] or system[1:] != [CLI_IDENTITY, plan.prompt]:
        return "CONTEXT_SYSTEM", [t for t in system if t != plan.prompt]
    rows = [(m.get("role"), _texts(m.get("content"))) for m in b.get("messages") or []]
    first = len(rows) == 2 and rows[0] == ("user", [plan.message]) and rows[1][0] == "system" and \
        len(rows[1][1]) == 1 and rows[1][1][0].startswith(server + "\n\n") and \
        budget(rows[1][1][0][len(server) + 2:])
    retry = len(rows) == 1 and rows[0][0] == "user" and len(rows[0][1]) == 3 and \
        unwrap(rows[0][1][0]) == server and budget(unwrap(rows[0][1][1])) and rows[0][1][2] == plan.message
    if not (first or retry):
        return "CONTEXT_MESSAGES", [f"{role}: {t}" for role, ts in rows for t in ts if t != plan.message]
    return None, []


def context_evidence(plan: Plan, start: Start, version: str) -> dict[str, Any]:
    """The first request of a session started exactly like a real one - same command, environment and tool server -
    but pointed at a server on this machine that keeps the request bodies and answers with an error: no model is
    called, and the key it is given is a dummy. (With the account's own login the CLI also attaches the account's
    e-mail address, which no switch removes: constant, and nothing of the market; design §4.)"""
    bodies: list[dict | None] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def reply(self, status: int, body: bytes) -> None:
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
            except (OSError, ValueError):
                body = None                                          # refused, never skipped for a later retry
            if self.path.split("?")[0] == "/v1/messages":
                bodies.append(body)
            self.reply(400, b'{"type":"error","error":{"type":"invalid_request_error","message":"captured"}}')

        def do_GET(self) -> None:  # noqa: N802
            self.reply(404, b"{}")

        def log_message(self, *a: Any) -> None:
            pass
    sub = dataclasses.replace(plan, rundir=plan.rundir / "context")
    (sub.rundir / "cwd").mkdir(parents=True)
    cmd, mcp = command(sub, start)
    (sub.rundir / "mcp.json").write_text(json.dumps(mcp))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    env = {**start.env, "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
           "ANTHROPIC_API_KEY": "local-capture-only"}
    try:
        subprocess.run(cmd, cwd=sub.rundir / "cwd", env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=CONTEXT_WAIT)
    except subprocess.TimeoutExpired:
        pass                                                         # judged by what it sent
    finally:
        server.shutdown()
        server.server_close()
    code, extra = context_code(list(bodies), plan, version)
    return {"code": code, "requests": len(bodies), "extra": [t if len(t) <= 600 else t[:300] + " ... " + t[-300:] for t in extra],
            "sha256": sha256_hex(json.dumps(bodies[0], sort_keys=True).encode()) if bodies and bodies[0] else None}


def probe(plan: Plan, *, plan_sha256: str) -> dict[str, Any]:
    """The isolation probe (the experiment card's first step): start the session with the fixed flags, read the init
    event, check it together with the host-verified configuration, record the outcome in the plan's shared probe
    registry, and kill the session at its init event - no release is ever written, so the model cannot call a tool;
    then read what such a session sends (`context_evidence`). Real mode needs approval."""
    start = resolve(plan)
    cmd, mcp = command(plan, start)
    version = cli_version(start)
    cfg = host_config_evidence(plan.setting_sources, start)
    rundir = plan.rundir
    cwd = rundir / "cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    (rundir / "mcp.json").write_text(json.dumps(mcp))
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, text=True, bufsize=1, env=start.env)
    init, code = None, "NO_INIT_EVENT"
    silent = threading.Timer(CONTEXT_WAIT, proc.kill)                # a CLI that never speaks does not hold the probe
    silent.start()
    try:
        for line in proc.stdout:                                     # type: ignore[union-attr]
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "system" and ev.get("subtype") == "init":
                init = ev
                code = check_init(ev, plan)
                if code is None and ev.get("permissionMode") not in (None, "dontAsk"):
                    code = "INIT_PERMISSION_MODE"
                if code is None and ev.get("cwd") not in (None, str(cwd), str(cwd.resolve())):
                    code = "INIT_CWD"
                break
    finally:
        silent.cancel()
        ss.revoke(rundir)
        proc.kill()
        proc.wait()
        if proc.stdout is not None:
            proc.stdout.close()
    context = context_evidence(plan, start, version) if code is None else None
    if context is not None:
        code = context["code"]
    after = host_config_evidence(plan.setting_sources, resolve(plan))    # read anew: the program, environment and files
    if code is None and not cfg["ok"]:
        code = "HOST_CONFIG"
    if code is None and (not after["ok"] or after["evidence_sha256"] != cfg["evidence_sha256"]):
        code = "HOST_CONFIG_CHANGED"                                  # confirmation-2 D1
    from datetime import UTC as _UTC
    row = {"kind": "isolation_probe", "plan": plan_sha256, "mode": plan.mode, "cli_version": version,
           "flags_sha256": flags_sha256(plan.setting_sources), "config": cfg["evidence"],
           "config_sha256": cfg["evidence_sha256"], "config_after_sha256": after["evidence_sha256"],
           "ok": code is None, "refusal": code,
           "init_sha256": sha256_hex(json.dumps(init, sort_keys=True).encode()) if init else None,
           "init_fields": sorted(init) if init else None, "context": context, "at": datetime.now(_UTC).isoformat()}
    if not plan.isolation:
        raise NotApproved("ISOLATION_REGISTRY_MISSING")
    probe_registry(plan.isolation["root"], plan.isolation["anchors"]).append(row)
    return {"ok": code is None, "refusal": code, "cli_version": version,
            **({"context_extra": context["extra"]} if context and context["extra"] else {})}


def run(host: at.Host, plan: Plan, *, now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> dict[str, Any]:
    rundir = plan.rundir
    cwd = rundir / "cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    if any(cwd.iterdir()):
        raise at.HostError("CWD_NOT_EMPTY")
    start = resolve(plan)                                            # refuses an unapproved real run first
    cmd, mcp = command(plan, start)
    isolation = isolation_evidence(plan, start) if plan.mode == "real" else None    # before any process starts
    (rundir / "mcp.json").write_text(json.dumps(mcp))
    t0 = time.monotonic()
    aid = plan.attempt["attempt_id"]
    stop = threading.Event()
    status: dict[str, Any] = {"released": False, "refusal": None}

    def heartbeat() -> None:
        seq = 0
        while not stop.is_set():
            seq += 1
            ss.write_heartbeat(rundir, attempt_id=aid, launcher_pid=os.getpid(), seq=seq, at=now())
            stop.wait(1.0)

    def accept() -> None:
        while not stop.is_set():
            try:
                host.process(rundir, next_open_utc=plan.next_open_utc)
            except Exception as exc:  # noqa: BLE001 - recorded; the session's requests stay unanswered
                status["host_error"] = f"{type(exc).__name__}: {exc}"
            stop.wait(0.5)

    threads = [threading.Thread(target=heartbeat, daemon=True), threading.Thread(target=accept, daemon=True)]
    for t in threads:
        t.start()
    stream = open(rundir / "stream.jsonl", "w", encoding="utf-8")
    err = open(rundir / "stderr.log", "w")
    proc = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=err, text=True, bufsize=1, env=start.env)
    lines: list[str] = []

    def watchdog() -> None:
        while proc.poll() is None:
            if now() >= plan.deadline_utc:
                status["refusal"] = status["refusal"] or "DEADLINE"
                proc.kill()
                return
            time.sleep(0.5)
    threading.Thread(target=watchdog, daemon=True).start()
    try:
        for line in proc.stdout:                                     # type: ignore[union-attr]
            stream.write(line)
            stream.flush()
            lines.append(line)
            try:
                ev = json.loads(line)
            except ValueError:
                continue
            if ev.get("type") == "system" and ev.get("subtype") == "init" and not status["released"]:
                code = check_init(ev, plan)
                inst = check_instance(plan) if code is None else code
                if not isinstance(inst, str) and isolation is not None:
                    # checked again right before the release: the program, the environment, the configuration and the
                    # probe they match must be unchanged since the process started (confirmation-2 D1; r2 N1)
                    try:
                        again = isolation_evidence(plan, start) if resolve(plan) == start else None
                    except NotApproved:
                        again = None
                    if again is None or canonical(again) != canonical(isolation):
                        inst = "ISOLATION_CHANGED"
                if isinstance(inst, str):
                    status["refusal"] = inst
                    ss.revoke(rundir)
                    proc.kill()
                    break
                ss.write_release(rundir, attempt_id=aid, instance_id=inst["instance_id"],
                                 challenge=inst["challenge"], config_sha256=plan.attempt["mission_config"])
                status["released"] = True
        proc.wait()
    finally:
        stream.close()
        err.close()
        if proc.stdout is not None:
            proc.stdout.close()
        ss.revoke(rundir)
        stop.set()
        for t in threads:
            t.join(timeout=5)
    host.process(rundir, next_open_utc=plan.next_open_utc)
    summary = summarize(lines)
    if status["refusal"]:
        summary["exit_kind"] = "init_mismatch: " + status["refusal"] if status["refusal"] != "DEADLINE" else "deadline"
    elif summary["exit_kind"] == "normal" and (proc.returncode != 0 or status.get("host_error")):
        # a success event is not a normal exit when the process failed or the host could not accept (B9)
        summary["exit_kind"] = f"process_exit_{proc.returncode}" if proc.returncode != 0 else "host_error"
    stats = final_stats(rundir)
    close = host.closeout(aid, model_observed=summary["model_observed"], usage=summary["usage"],
                          cost_usd=summary["cost_usd"], exit_kind=summary["exit_kind"],
                          stream_sha256=sha256_hex((rundir / "stream.jsonl").read_bytes()),
                          final_checks_failed=stats["final_checks_failed"], seconds=round(time.monotonic() - t0, 1),
                          session={"process_started": True, "released": status["released"],
                                   "returncode": proc.returncode, **stats,
                                   "isolation": None if isolation is None else {
                                       "probe_sha256": sha256_hex(canonical(isolation)),
                                       "config_sha256": isolation["config_sha256"]}})
    return {"attempt_id": aid, "released": status["released"], "refusal": status["refusal"],
            "host_error": status.get("host_error"), "returncode": proc.returncode, **summary,
            "closeout_seq": close["seq"]}

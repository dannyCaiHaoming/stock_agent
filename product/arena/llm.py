"""Shadow LLM filter: isolated model calls and the final decision (design harness-llm.md 2.4).

Each call runs `claude -p` in an empty directory with a fixed system prompt, no tools, an empty strict MCP config,
auto-memory off, every CLAUDE.md / AGENTS.md excluded, skills and slash commands disabled and no session persistence;
the input package is the only user message. The transcript's init event must show no tools, MCP servers or skills,
otherwise the call is void (KEEP). Two calls per package: final VETO only if both are valid VETOs; decided_at is the
later real return time, kept at millisecond precision.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from product.arena import clock

MODEL = "claude-sonnet-5-5"
SYSTEM_PROMPT = """You are a risk filter for a mechanical US equity strategy. The user message is a JSON input package
for one order the strategy will place at the next regular open. Judge in two steps:
1. Non-price facts only (step1_non_price_facts): is there a concrete, public, company-specific fact (a filing, an
   accounting or legal problem, a failed deal, guidance withdrawn, a fraud or delisting risk) that makes this order
   clearly unwise regardless of price? Do not infer facts that are not in the package.
2. Then price and order (step2_price_and_order): does the price context change your step-1 view?
Veto only when step 1 found such a fact. Missing or noisy news is not a reason to veto.
Reply with one JSON object and nothing else:
{"decision": "KEEP" or "VETO", "step1": "...", "step2": "...", "reason": "..."}"""
SETTINGS = {"autoMemoryEnabled": False, "claudeMdExcludes": ["**/CLAUDE.md", "**/AGENTS.md", "**/CLAUDE.local.md"]}
FLAGS = ["--tools", "", "--strict-mcp-config", "--disable-slash-commands", "--no-session-persistence",
         "--output-format", "stream-json", "--verbose"]


def model_config_sha() -> str:
    body = {"model": MODEL, "system_prompt": SYSTEM_PROMPT, "settings": SETTINGS, "flags": FLAGS}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def parse_reply(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if obj.get("decision") not in ("KEEP", "VETO"):
        return None
    return obj


def init_clean(transcript_lines: list[str]) -> bool:
    for line in transcript_lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            return not ev.get("tools") and not ev.get("mcp_servers") and not ev.get("skills")
    return False


def call_cli(message: str, workdir: Path, tag: str, timeout: float = 300.0) -> dict[str, Any]:
    """One isolated model call. Returns {valid, decision, reply, returned_at (datetime), init_clean, error}."""
    workdir = workdir.resolve()                      # the model runs in cwd/, so every path must be absolute
    workdir.mkdir(parents=True, exist_ok=True)
    cwd = workdir / "cwd"
    cwd.mkdir(exist_ok=True)
    (workdir / "mcp.json").write_text('{"mcpServers": {}}')
    cmd = ["claude", "-p", message, "--model", MODEL, "--system-prompt", SYSTEM_PROMPT,
           "--mcp-config", str(workdir / "mcp.json"), "--settings", json.dumps(SETTINGS), *FLAGS]
    out_path = workdir / f"{tag}.jsonl"
    try:
        proc = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              timeout=timeout)
        returned_at = datetime.now(UTC)
        out_path.write_text(proc.stdout)
        (workdir / f"{tag}.stderr.log").write_text(proc.stderr)
        lines = proc.stdout.splitlines()
        if proc.returncode != 0 and not lines:
            return {"valid": False, "decision": "KEEP", "reply": None, "returned_at": returned_at, "init_clean": None,
                    "error": "CLI_FAILED: " + proc.stderr.strip()[:120]}
    except subprocess.TimeoutExpired:
        return {"valid": False, "decision": "KEEP", "error": "TIMEOUT", "returned_at": datetime.now(UTC),
                "init_clean": None}
    return classify(lines, returned_at)


def classify(lines: list[str], returned_at: datetime) -> dict[str, Any]:
    """Valid only with a clean init event, a non-error result and a parseable decision."""
    result_ev = None
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            result_ev = ev
    clean = init_clean(lines)
    text = str((result_ev or {}).get("result") or "")
    if not clean:
        error = "INIT_NOT_CLEAN"
    elif result_ev is None:
        error = "NO_RESULT"
    elif result_ev.get("is_error"):
        error = "MODEL_ERROR: " + text[:120]           # e.g. a usage limit; recorded, never treated as a decision
    else:
        error = None
    obj = parse_reply(text) if error is None else None
    if error is None and obj is None:
        error = "UNPARSEABLE"
    valid = error is None
    return {"valid": valid, "decision": obj["decision"] if valid else "KEEP", "reply": obj, "returned_at": returned_at,
            "init_clean": clean, "error": error}


def final(r1: Mapping[str, Any], r2: Mapping[str, Any]) -> dict[str, Any]:
    both_veto = r1["valid"] and r2["valid"] and r1["decision"] == "VETO" and r2["decision"] == "VETO"
    unstable = r1["valid"] and r2["valid"] and r1["decision"] != r2["decision"]
    later = max(r1["returned_at"], r2["returned_at"])
    return {"decision": "VETO" if both_veto else "KEEP", "unstable": unstable,
            "invalid_runs": int(not r1["valid"]) + int(not r2["valid"]),
            "decided_at_raw": clock.to_ms(later), "decided_at": clock.to_engine(later)}


Caller = Callable[[str, Path, str], dict]

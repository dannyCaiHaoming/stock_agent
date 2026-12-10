"""Isolated model calls for position events (design harness-v2-llm-events.md 2.2).

Same isolation as the v1 arena (product.arena.llm: no tools, empty strict MCP config, auto-memory off, CLAUDE.md /
AGENTS.md excluded, slash commands off, no session persistence, init event checked); a position-management system
prompt; two calls; the final action is executed only when both calls are valid and agree on a non-default action
(EXIT + REDUCE -> REDUCE, the milder one).
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Mapping

from product.arena import clock
from product.arena import llm as v1

MODEL = v1.MODEL
SYSTEM_PROMPT = """You manage one open position of a mechanical US equity strategy between two trading sessions. The
user message is a JSON input package. Judge in two steps:
1. Non-price facts only (step1_non_price_facts): is there a concrete, public, company-specific fact in the package -
   a filing such as a late-filing notice (NT 10-Q / NT 10-K), non-reliance on past financial statements, an auditor
   change, an impairment, a bankruptcy or delisting notice, guidance withdrawn or cut, or a clear estimate cut - that
   materially raises the risk of holding? Or, for a winning position, a concrete positive fact (raised guidance,
   estimates revised up)? Use only facts in the package; do not infer facts that are not there.
2. Then position and price (step2_position_and_price): does the price context change your step-1 view?
Choose one action from allowed_actions:
- HOLD: no material new fact (the default; noise, routine filings and missing news are not reasons to act);
- REDUCE: sell half at the next open; EXIT: sell everything at the next open (only for a material negative fact);
- FOLLOW: let the mechanical exit happen (the default when a winning position has a pending mechanical exit);
- PROTECT_WINNER: cancel tonight's pending non-hard exit once (only with a concrete positive fact).
Reply with one JSON object and nothing else:
{"action": "<one of allowed_actions>", "step1": "...", "step2": "...", "reason": "..."}"""
SETTINGS = v1.SETTINGS
FLAGS = v1.FLAGS
NON_DEFAULT = ("REDUCE", "EXIT", "PROTECT_WINNER")


def model_config_sha() -> str:
    body = {"model": MODEL, "system_prompt": SYSTEM_PROMPT, "settings": SETTINGS, "flags": FLAGS, "kind": "position"}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def parse_reply(text: str, allowed: list[str]) -> dict | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if obj.get("action") not in allowed:
        return None
    if not all(isinstance(obj.get(k), str) and obj[k].strip() for k in ("step1", "step2", "reason")):
        return None                                   # the two steps must both be written out
    return obj


def classify(lines: list[str], returned_at: datetime, allowed: list[str]) -> dict[str, Any]:
    base = v1.classify(lines, returned_at)               # init and result checks; its decision field is ignored
    if base["error"] not in (None, "UNPARSEABLE"):
        return {**base, "action": None}
    text = ""
    for line in lines:
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            text = str(ev.get("result") or "")
    obj = parse_reply(text, allowed)
    if obj is None:
        return {**base, "valid": False, "action": None, "error": "UNPARSEABLE", "reply": None}
    return {**base, "valid": True, "action": obj["action"], "reply": obj, "error": None}


def call_cli(message: str, workdir: Path, tag: str, allowed: list[str], timeout: float = 300.0) -> dict[str, Any]:
    workdir = workdir.resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    cwd = workdir / "cwd"
    cwd.mkdir(exist_ok=True)
    (workdir / "mcp.json").write_text('{"mcpServers": {}}')
    cmd = ["claude", "-p", message, "--model", MODEL, "--system-prompt", SYSTEM_PROMPT,
           "--mcp-config", str(workdir / "mcp.json"), "--settings", json.dumps(SETTINGS), *FLAGS]
    try:
        proc = subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"valid": False, "action": None, "error": "TIMEOUT", "returned_at": datetime.now(UTC)}
    returned_at = datetime.now(UTC)
    (workdir / f"{tag}.jsonl").write_text(proc.stdout)
    (workdir / f"{tag}.stderr.log").write_text(proc.stderr)
    lines = proc.stdout.splitlines()
    if proc.returncode != 0 and not lines:
        return {"valid": False, "action": None, "error": "CLI_FAILED: " + proc.stderr.strip()[:120],
                "returned_at": returned_at}
    return classify(lines, returned_at, allowed)


def final(r1: Mapping[str, Any], r2: Mapping[str, Any], default: str) -> dict[str, Any]:
    acts = (r1.get("action"), r2.get("action"))
    both = bool(r1.get("valid") and r2.get("valid"))
    action = default
    if both and acts[0] == acts[1] and acts[0] in NON_DEFAULT:
        action = acts[0]
    elif both and set(acts) == {"EXIT", "REDUCE"}:
        action = "REDUCE"
    later = max(r1["returned_at"], r2["returned_at"])
    return {"action": action, "unstable": both and acts[0] != acts[1],
            "invalid_runs": int(not r1.get("valid")) + int(not r2.get("valid")),
            "decided_at_raw": clock.to_ms(later), "decided_at": clock.to_engine(later), "runs": list(acts)}

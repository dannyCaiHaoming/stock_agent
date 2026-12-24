"""A stand-in for `claude -p` in launcher tests: starts the MCP servers of --mcp-config over the real stdio protocol,
prints an init event, waits for the release, does a little research, submits and prints a result event.
FAKE_CLAUDE_MODE: normal | extra_tool | wrong_model | no_submit | invalid_only | hang | missing_fields | exit_nonzero |
no_model_evidence | builtin_plugin. With ANTHROPIC_BASE_URL set (the launcher's context check) it sends its first request
there instead, as the CLI would: clean, or wrong in one way (context_date, context_env, context_tool, context_model,
context_effort, context_unreadable, context_silent)."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import time

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


def arg(name: str) -> str | None:
    a = sys.argv
    return a[a.index(name) + 1] if name in a else None


def send_request(mode: str, model: str, tools: list, instructions: str) -> None:
    """The CLI's first request and its differently built retry after an error (2.1.357, 2026-12-24)."""
    import urllib.error
    import urllib.request
    if mode == "context_silent":
        return
    if mode == "context_env":                              # the whole environment this process was started with
        instructions = json.dumps(dict(os.environ), sort_keys=True)
    server = ("# MCP Server Instructions\n\nThe following MCP servers have provided instructions for how to use their "
              "tools and resources:\n\n## stock-mission\n" + instructions)
    left = f"{float(arg('--max-budget-usd')):g}"
    budget = f"USD budget: $0/${left}; ${left} remaining"
    if mode == "context_date":
        budget += "\n\nToday's date is 2026-12-24."
    text = lambda t: {"type": "text", "text": t}  # noqa: E731
    body = {"model": "claude-other" if mode == "context_model" else model,
            "output_config": {"effort": "high" if mode == "context_effort" else arg("--effort")},
            "tools": [{"name": "mcp__stock-mission__" + t.name, "description": t.description, "input_schema": t.input_schema}
                      for t in tools] + ([{"name": "Bash", "description": "", "input_schema": {}}]
                                         if mode == "context_tool" else []),
            "system": [text("x-anthropic-billing-header: cc_version=0.0.0.a1f; cc_entrypoint=sdk-cli;"),
                       text("You are a Claude agent, built on Anthropic's Claude Agent SDK."),
                       text(arg("--system-prompt"))]}
    wrapped = [text(f"<system-reminder>\n{t}\n</system-reminder>\n") for t in (server, budget)]
    first = [{"role": "user", "content": arg("-p")}, {"role": "system", "content": [text(server + "\n\n" + budget)]}]
    retry = [{"role": "user", "content": [*wrapped, text(arg("-p"))]}]
    sent = [json.dumps(dict(body, messages=m)).encode() for m in (first, retry)]
    if mode == "context_unreadable":
        sent[0] = sent[0][:-1]
    for data in sent:
        req = urllib.request.Request(os.environ["ANTHROPIC_BASE_URL"] + "/v1/messages?beta=true", data=data,
                                     headers={"content-type": "application/json"})
        try:
            urllib.request.urlopen(req, timeout=10)
        except urllib.error.HTTPError:
            pass


def emit(obj: dict) -> None:
    print(json.dumps(obj), flush=True)


def text_of(res) -> dict | None:
    for c in res.content:
        if getattr(c, "type", "") == "text":
            try:
                return json.loads(c.text)
            except ValueError:
                return {"error": c.text}
    return None


async def main() -> None:
    mode = os.environ.get("FAKE_CLAUDE_MODE", "normal")
    model = arg("--model")
    cfg = json.loads(open(arg("--mcp-config")).read())["mcpServers"]["stock-mission"]
    params = StdioServerParameters(command=cfg["command"], args=cfg["args"], env=cfg["env"])
    async with stdio_client(params) as (r, w), ClientSession(r, w) as s:
        hello = await s.initialize()
        tools = (await s.list_tools()).tools
        names = ["mcp__stock-mission__" + t.name for t in tools] + (["Bash"] if mode == "extra_tool" else [])
        init = {"type": "system", "subtype": "init", "tools": names,
                "mcp_servers": [{"name": "stock-mission", "status": "connected"}],
                "model": "claude-other" if mode == "wrong_model" else model, "skills": [], "slash_commands": [],
                "plugins": []}
        if mode == "missing_fields":
            for k in ("skills", "slash_commands", "plugins"):
                init.pop(k)
        if mode == "builtin_plugin":
            init["plugins"] = [{"name": "cc-plugin-new", "path": "builtin", "source": "cc-plugin-new@builtin"}]
        if os.environ.get("ANTHROPIC_BASE_URL"):                # the launcher's context check: only the request matters
            send_request(mode, model, tools, hello.instructions or "")
            return
        emit(init)
        out = None
        for _ in range(100):
            res = await s.call_tool("get_mission_input", {})
            out = text_of(res)
            if not res.is_error:
                break
            time.sleep(0.2)
        if out is None or "public" not in out:
            emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "total_cost_usd": 0.01})
            return
        if mode == "hang":
            time.sleep(60)
        qs = out["public"]["questions"]
        res = text_of(await s.call_tool("technical_stats", {"ticker": qs[0]["ticker"]}))
        ev = res["evidence_id"]
        route = (out.get("private") or {}).get("route") or os.environ.get("FAKE_ROUTE", "B")
        d = {"schema": "mission_decision/v1",
             "scores": [{"question_id": q["question_id"], "p": 0.55 if q["ticker"] == qs[0]["ticker"] else 0.5,
                         "reason": "r", "evidence": [ev if q["ticker"] == qs[0]["ticker"] else out["evidence"]["public"]]}
                        for q in qs],
             "research": [{"ticker": qs[0]["ticker"], "p": 0.55, "status": "selected"}]}
        if route == "B":
            d["take"] = [{"cand_id": c["cand_id"], "take": True, "reason": "r"} for c in out["public"]["tape_t0006"]]
        else:
            d.update(market_view="neutral", positions=[], actions=[{"ref": "n", "type": "NO_TRADE", "reason": "none"}])
        if mode == "invalid_only":
            d["scores"] = d["scores"][:-1]
        if mode != "no_submit":
            await s.call_tool("submit_decision", {"decision": d, "validate_only": True})
            for _ in range(50):
                res = text_of(await s.call_tool("submit_decision", {"decision": d}))
                if res.get("status") != "SUBMIT_PENDING":
                    break
        if mode != "no_model_evidence":
            emit({"type": "assistant", "message": {"model": model, "content": []}})
        emit({"type": "result", "subtype": "success", "is_error": False, "total_cost_usd": 0.42,
              "usage": {"input_tokens": 100, "output_tokens": 20},
              **({} if mode == "no_model_evidence" else {"modelUsage": {model: {"costUSD": 0.42}}})})
    if mode == "exit_nonzero":
        sys.exit(3)


if "--version" in sys.argv:
    print("0.0.0 (stand-in)")
    sys.exit(0)
asyncio.run(main())

"""stock-mission MCP server (design harness-v3-mission.md §3): one frozen version, read-only, launched only by
`scripts/harness-v3.py mission`.

The host gives everything through the environment: `V3_STORE` (content store root), `V3_RUNDIR` (this attempt's run
directory) and `V3_MISSION_CONFIG` (digest of the immutable `mission_config/v1` object: experiment, configuration,
route, route version, decision day, cutoff, next open, attempt, version, input digests, universe, sessions). No tool
takes a version, date or path. The process never builds an online client and refuses outbound connections. It starts
LOCKED and serves research only after the launcher's release (session.Lifecycle). The only write a model can cause
is a request file for the host (`requests/`); the host decides acceptance and writes the receipt (`receipts/`).
"""

from __future__ import annotations

import hashlib
import json
import os
import socket
import sys
import threading
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:                      # launched as a script by the CLI
    sys.path.insert(0, str(REPO))


def _no_network(*_a: Any, **_k: Any) -> None:
    raise OSError("NETWORK_DISABLED_IN_MISSION")


def disable_network() -> None:
    """Process-level line of defense in the server process (main); importing this module changes nothing."""
    socket.socket.connect = _no_network            # type: ignore[method-assign]
    socket.socket.connect_ex = _no_network         # type: ignore[method-assign]
    socket.create_connection = _no_network         # type: ignore[assignment]

from mcp.server.mcpserver import MCPServer  # noqa: E402
from mcp.server.mcpserver.exceptions import ToolError  # noqa: E402
from mcp.server.mcpserver.utilities.types import Image  # noqa: E402
from mcp_types import ToolAnnotations  # noqa: E402

from product.arena_v3 import snapshot as sn  # noqa: E402
from product.arena_v3.mission import calc, reconcile as rc, session as ss, tools as T, validate as vd, visible  # noqa: E402
from product.arena_v3.mission.evidence import HOST_ONLY, Registry  # noqa: E402
from product.arena_v3.sec import frozen as fz  # noqa: E402
from product.mcp.data_tools import DataToolError  # noqa: E402
from product.arena_v3.store import Store, canonical, sha256_hex  # noqa: E402

RO = ToolAnnotations(readOnlyHint=True, idempotentHint=True, openWorldHint=False)
SUBMIT_WAIT = 60.0


def impl_digest() -> str:
    h = hashlib.sha256()
    files = sorted((REPO / "product" / "arena_v3").rglob("*.py")) + [Path(__file__)]
    for p in files:
        h.update(str(p.relative_to(REPO)).encode() + b"\0" + p.read_bytes())
    return h.hexdigest()


def now_iso() -> str:
    return ss.iso(datetime.now(UTC))


def check_inputs(store: Store, cfg: dict) -> None:
    """Both inputs exist and name exactly this experiment, version, day (and route): no empty identity is accepted
    (implementation audit r2 B3)."""
    inp = cfg.get("input") or {}
    if not inp.get("public") or not inp.get("private"):
        raise RuntimeError("MISSION_INPUT_MISSING")
    pub, priv = store.get_json(inp["public"]), store.get_json(inp["private"])
    want = {"experiment_version": cfg["experiment"], "data_version": cfg["version"],
            "decision_day": cfg["decision_day"]}
    if pub.get("schema") != "mission_input_public/v1" or any(pub.get(k) != v for k, v in want.items()):
        raise RuntimeError("MISSION_INPUT_FOREIGN: public")
    if priv.get("schema") != "mission_input_private/v1" or priv.get("route") != cfg["route"] or \
            any(priv.get(k) != v for k, v in want.items()):
        raise RuntimeError("MISSION_INPUT_FOREIGN: private")
    if cfg["route"] == "B":
        # route B's account is the projection of the pre-queue state the day plan binds (confirmation B3): the
        # configuration carries that state object and digest, the input must repeat the digest and equal the
        # projection exactly
        from product.arena_v3.mission.rehearsal import account_from
        if not cfg.get("b_state") or not cfg.get("b_state_sha256") or \
                priv.get("b_state_sha256") != cfg["b_state_sha256"] or \
                priv.get("account") != account_from(store.get_json(cfg["b_state"])):
            raise RuntimeError("MISSION_INPUT_FOREIGN: B account")
    formal = cfg.get("formal")
    if formal is not None:
        # a live session's public input is exactly what the issued version gives (confirmation B3)
        from product.arena.clock import next_session
        from product.arena_v3.mission import inputs as inp_mod
        from product.arena_v3.mission.issuance import next_open_utc
        regen = inp_mod.public(sn.SnapshotView(store, cfg["version"]), experiment=cfg["experiment"],
                               next_open_utc=next_open_utc(cfg["decision_day"]),
                               exec_day=next_session(cfg["decision_day"]))
        if canonical(regen) != canonical(pub):
            raise RuntimeError("MISSION_INPUT_FOREIGN: public input is not the issued version's")


class Mission:
    """Everything a tool call needs; built once per server process."""

    def __init__(self, store: Store, rundir: Path, config_sha: str):
        self.store, self.root, self.config_sha = store, rundir, config_sha
        self.cfg = store.get_json(config_sha)
        if self.cfg.get("schema") != "mission_config/v1":
            raise RuntimeError("MISSION_CONFIG_SCHEMA")
        formal = self.cfg.get("formal")
        if formal is None and store.get_json(self.cfg["version"]).get("availability") == "contemporaneous":
            # a live version is never read informally (implementation audit r1 B3)
            raise sn.SnapshotError("FORMAL_REQUIRED: a contemporaneous version needs the formal identity")
        if formal is not None:
            # a live day: the version must be the one the host issuer accepted for this experiment, configuration,
            # purpose and day (design harness-v3-mission.md §2); anything else refuses to start
            from product.arena_v3.mission.issuance import Issuer
            from product.arena_v3.status import Anchors
            issuer = Issuer(Path(formal["issuance_root"]), store, Anchors(Path(formal["anchors_root"])),
                            self.cfg["experiment"], config_sha256=formal["config_sha256"])
            self.view = sn.SnapshotView(store, self.cfg["version"], formal=True, issuer=issuer, expected={
                "experiment": self.cfg["experiment"], "config_sha256": formal["config_sha256"],
                "decision_day": self.cfg["decision_day"], "cutoff_utc": self.cfg["cutoff_utc"],
                "purpose": formal["purpose"]})
            if self.cfg.get("sec_urls") != issuer.receipt_categories(self.cfg["version"]).get("sec"):
                raise sn.SnapshotError("SEC_MAP_NOT_ISSUED: the SEC map must be the issued receipts' own")
        else:
            self.view = sn.SnapshotView(store, self.cfg["version"])
        check_inputs(store, self.cfg)
        self.universe = T.Universe(stocks=frozenset(self.cfg["universe"]["stocks"]),
                                   menu=frozenset(self.cfg["universe"]["menu"]),
                                   extra=frozenset(self.cfg["universe"]["extra"]))
        self.tools = T.Tools(self.view, self.universe)
        urls = store.get_json(self.cfg["sec_urls"]) if self.cfg.get("sec_urls") else {}
        self.sec = fz.Frozen(store, urls, self.cfg["cutoff_utc"])
        self.reg = Registry(rundir, self.cfg["version"])
        self.input: dict | None = None
        self.input_evidence: dict[str, str] = {}
        self.call_lock = threading.RLock()

    def lifecycle(self, tool_names: list[str], schema_sha: str) -> ss.Lifecycle:
        self.lc = ss.Lifecycle(self.root, attempt_id=self.cfg["attempt_id"], config_sha256=self.config_sha,
                               tools=tool_names, schema_sha256=schema_sha, impl_sha256=impl_digest())
        return self.lc

    # ------------------------------------------------------------ wrappers
    def _refuse(self, tool: str, params: dict, code: str) -> None:
        self.reg.record_call(tool, params, ok=False, at=now_iso(), error=code)
        raise ToolError(code)

    def research(self, tool: str, params: dict, fn) -> Any:
        # one lock over admission, the call and its registration, shared with the submission freeze: a research
        # call either completes (logged, evidence registered) before the freeze or is refused after it
        # (implementation audit r1 B10)
        with self.call_lock:
            try:
                self.lc.admit(tool)
            except ss.GateError as exc:
                self._refuse(tool, params, str(exc))
            try:
                out = fn()
            except (T.ToolError, sn.Unavailable, calc.CalcError, fz.SecUnavailable, DataToolError) as exc:
                self._refuse(tool, params, str(exc))
            if tool in calc.NUMERIC:
                result, eid = out
            else:
                result, category, tickers = out[:3]
                late = visible.later_time(result, sn.parse_ts(self.cfg["cutoff_utc"]), visible.QUOTED.get(tool, ()))
                if late is not None:                             # never shown, whatever the tool (design §9.4 rule 5)
                    self._refuse(tool, params, f"TIME_AFTER_CUTOFF: {late}")
                eid = self.reg.add(tool, params, result, category=category, tickers=tickers)
            self.reg.record_call(tool, params, ok=True, at=now_iso(), result=result, evidence_id=eid)
        payload = {"evidence_id": eid, "result": result}
        if tool in calc.NUMERIC:
            payload["inputs_read"] = calc.inputs_read(self.reg, tool, params, eid)
        if tool == "get_chart":
            return [Image(data=out[3], format="png"), payload]
        return payload

    def mission_input(self) -> dict:
        tool, params = ss.INPUT_TOOL, {}
        try:
            state = self.lc.admit(tool)
        except ss.GateError as exc:
            self._refuse(tool, params, str(exc))
        if state == ss.INPUT_GENERATING:
            try:
                public = self.store.get_json(self.cfg["input"]["public"])
                private = self.store.get_json(self.cfg["input"]["private"])
                qt = sorted({q["ticker"] for q in public.get("questions", [])}
                            | {c["ticker"] for c in public.get("tape_t0006", [])})
                pt = sorted({p["ticker"] for p in private.get("account", {}).get("positions", [])}
                            | {o["ticker"] for o in private.get("account", {}).get("pending", [])})
                self.input_evidence = {
                    "public": self.reg.add("mission_input.public", {}, public, category="batch", tickers=qt),
                    "private": self.reg.add("mission_input.private", {}, private, category="batch", tickers=pt)}
                self.input = {"public": public, "private": private}
            except Exception as exc:  # noqa: BLE001 - an input that cannot be built closes the attempt
                self.lc.input_done(False)
                self._refuse(tool, params, f"INPUT_FAILED: {type(exc).__name__}")
            self.lc.input_done(True)
        result = {**{part: {k: v for k, v in body.items() if k not in HOST_ONLY} for part, body in self.input.items()},
                  "evidence": self.input_evidence}
        self.reg.record_call(tool, params, ok=True, at=now_iso(), result=result,
                             evidence_id=self.input_evidence.get("public"))
        return result

    def context(self) -> vd.Context:
        pub, priv = self.input["public"], self.input["private"]
        acct = priv.get("account", {})
        return vd.Context(
            route=self.cfg["route"], decision_day=self.cfg["decision_day"], sessions_after=self.cfg["sessions_after"],
            questions={q["question_id"]: q["ticker"] for q in pub.get("questions", [])},
            universe=self.universe.all, long_ok=self.universe.stocks | self.universe.menu,
            hedge_ok=self.universe.menu, evidence=self.reg.context(),
            candidates=[c["cand_id"] for c in pub.get("tape_t0006", [])] if self.cfg["route"] == "B" else (),
            positions={p["position_id"]: {"ticker": p["ticker"], "exit_pending": bool(p.get("exit_pending"))}
                       for p in acct.get("positions", [])},
            waits={w["wait_id"]: w for w in priv.get("waits", [])})

    def submit(self, decision: Any, validate_only: bool) -> dict:
        tool = ss.SUBMIT_TOOL
        raw_sha = sha256_hex(canonical(decision))
        params = {"validate_only": bool(validate_only), "decision_sha256": raw_sha}
        with self.call_lock:
            try:
                state = self.lc.admit(tool)
            except ss.GateError as exc:
                self._refuse(tool, params, str(exc))
            if state == ss.SUBMITTED:
                self.reg.record_call(tool, params, ok=False, at=now_iso(), error="DUPLICATE_AFTER_SUBMITTED")
                return {"status": "SUBMITTED", "receipt": self.lc.receipt, "note": "already accepted; nothing changed"}
            if state == ss.SUBMIT_PENDING:
                # pending: only the identical final decision again (a status query or retransmission); no new
                # validation of another decision, no validate_only (implementation audit r1 B10)
                frozen = self.lc.frozen or {}
                if validate_only or frozen.get("raw_decision_sha256") != raw_sha:
                    self._refuse(tool, params, "PENDING_ONLY_THE_SAME_DECISION")
                first = False
            else:
                res = vd.validate(decision, self.context())
                if validate_only or not res["ok"]:
                    checked = {"ok": res["ok"], "errors": res["errors"]}
                    if validate_only:
                        self.reg.record_call(tool, params, ok=True, at=now_iso(), result=checked)
                    else:
                        self.reg.record_call(tool, params, ok=False, at=now_iso(), error="FINAL_INVALID")
                    return {"ok": res["ok"], "errors": res["errors"], "final": False,
                            "note": "validation only" if validate_only else "not accepted; fix the errors and submit again"}
                norm = res["normalized"]
                cited = sorted({e for sec in ("scores", "take", "positions", "actions") for item in norm.get(sec, [])
                                for e in (item.get("evidence") or []) + ((item.get("buy") or {}).get("evidence") or [])})

                def make() -> dict:
                    n, head = self.reg.log_head()
                    return {"schema": "mission_request/v1", "attempt_id": self.cfg["attempt_id"],
                            "instance_id": self.lc.instance_id, "config_sha256": self.config_sha,
                            "decision": norm, "raw_decision": decision, "raw_decision_sha256": raw_sha,
                            "evidence": cited, "evidence_head": list(self.reg.ledger.head()), "log_head": [n, head],
                            "reconciliation": self.reconcile(norm)}
                try:
                    frozen, first = self.lc.freeze(sha256_hex(canonical(norm)), make)
                except ss.GateError as exc:
                    self._refuse(tool, params, str(exc))
            rid = sha256_hex(canonical(frozen))
            req = self.root / "requests" / f"{rid}.json"
            if first:
                req.parent.mkdir(parents=True, exist_ok=True)
                tmp = req.with_name(f".{rid}.tmp")
                tmp.write_bytes(canonical(frozen))
                os.replace(tmp, req)
                req.chmod(0o444)
            self.reg.record_call(tool, params, ok=True, at=now_iso(), result={"request_id": rid})
        receipt = self.wait_receipt(rid)
        if receipt is None:
            return {"status": "SUBMIT_PENDING", "request_id": rid,
                    "note": "the host has not answered yet; call submit_decision again with the same decision"}
        if receipt.get("accepted"):
            self.lc.submitted(receipt)
            return {"status": "SUBMITTED", "receipt": receipt}
        self.lc.refused_by_host(str(receipt.get("reason")))
        return {"status": "REFUSED", "receipt": receipt}

    def wait_receipt(self, rid: str, timeout: float = SUBMIT_WAIT) -> dict | None:
        p = self.root / "receipts" / f"{rid}.json"
        end = time.monotonic() + timeout
        while True:
            if p.exists():
                try:
                    return json.loads(p.read_bytes())
                except ValueError:
                    pass
            if time.monotonic() >= end:
                return None
            time.sleep(0.2)

    def reconcile(self, norm: dict) -> dict:
        """Single-ticker research from the call log against research[] and the decision (the host classifies)."""
        pub = self.input["public"]
        return rc.reconcile(self.reg.calls.records(), norm, route=self.cfg["route"],
                            question_tickers=[q["ticker"] for q in pub.get("questions", [])],
                            candidates={c["cand_id"]: c["ticker"] for c in pub.get("tape_t0006", [])},
                            deep_tools=tuple(T.DEEP) + SEC_TOOLS, batch_tools=tuple(T.BATCH))


SEC_TOOLS: tuple[str, ...] = rc.SEC_TOOLS


class MissionServer(MCPServer):
    """Unknown tools and unknown argument names (for example `as_of`, a version or a path) are refused and logged;
    the SDK's argument model would otherwise drop them silently."""

    mission: Mission

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Any = None) -> Any:
        tool = self._tool_manager.get_tool(name)
        args = arguments or {}
        if tool is None:
            self.mission.reg.record_call(str(name)[:80], {}, ok=False, at=now_iso(), error="TOOL_UNKNOWN")
            raise ToolError(f"TOOL_UNKNOWN: {name}")
        extra = sorted(set(args) - set(tool.parameters.get("properties", {})))
        if extra:
            self.mission.reg.record_call(name, {"unknown": extra}, ok=False, at=now_iso(), error="PARAM_UNKNOWN")
            raise ToolError(f"PARAM_UNKNOWN: {', '.join(extra)}")
        return await super().call_tool(name, args, context)


INSTRUCTIONS = (                                  # the CLI shows them to the model; the isolation probe expects exactly these
    "Read-only research over one frozen data version for a single decision day. Call get_mission_input first. "
    "Every successful research result carries an evidence_id to cite. Use the calculation tools for arithmetic; "
    "every numeric input is {evidence_id, path} or {assumption, why}, where path is a JSON pointer inside that result's "
    "`result` object, for example /rows/24/4 or /ttm/values/revenue. Finish with submit_decision.")


def build(mission: Mission) -> MCPServer:
    server = MissionServer(name="stock-mission", instructions=INSTRUCTIONS)
    server.mission = mission
    m, t = mission, mission.tools

    @server.tool(annotations=RO, structured_output=False)
    def get_mission_input() -> dict:
        """Today's mission: questions, T0006 candidates, this route's account, policy, history and budget."""
        return m.mission_input()

    @server.tool(annotations=RO, structured_output=False)
    def get_price_history(ticker: str, sessions: int = 120) -> dict:
        """Daily OHLCV and adjusted close (equal to the close on the last session) of completed sessions (at most 520)."""
        return m.research("get_price_history", {"ticker": ticker, "sessions": sessions},
                          lambda: t.get_price_history(ticker, sessions))

    @server.tool(annotations=RO, structured_output=False)
    def technical_stats(ticker: str, benchmark: str | None = None) -> dict:
        """Returns, relative returns, volatility, distance to the 52-week high, drawdown and moving averages."""
        return m.research("technical_stats", {"ticker": ticker, "benchmark": benchmark},
                          lambda: t.technical_stats(ticker, benchmark))

    @server.tool(annotations=RO, structured_output=False)
    def get_chart(ticker: str, period: str = "daily", bars: int = 120) -> list:
        """K-line chart (PNG) with 20/50 moving averages; weekly/monthly bars aggregate days; incomplete bars marked."""
        return m.research("get_chart", {"ticker": ticker, "period": period, "bars": bars},
                          lambda: t.get_chart(ticker, period, bars))

    @server.tool(annotations=RO, structured_output=False)
    def screen_universe(metric: str, top: int = 20, sector: str | None = None) -> dict:
        """Rank the stock universe by one metric: rel_strength_20, rel_strength_60, return_5, return_20,
        breakout_distance, volume_surge or drawdown_from_high; optionally only one sector SPDR's stocks."""
        return m.research("screen_universe", {"metric": metric, "top": top, "sector": sector},
                          lambda: t.screen_universe(metric, top, sector))

    @server.tool(annotations=RO, structured_output=False)
    def get_market_state() -> dict:
        """Volatility, term structure, credit, ETF relative strength and breadth on the decision day."""
        return m.research("get_market_state", {}, t.get_market_state)

    @server.tool(annotations=RO, structured_output=False)
    def get_peers(ticker: str) -> dict:
        """Same-sector members with the same statistics."""
        return m.research("get_peers", {"ticker": ticker}, lambda: t.get_peers(ticker))

    @server.tool(annotations=RO, structured_output=False)
    def get_estimates(ticker: str, days: int = 30) -> dict:
        """Locally archived consensus estimates and price targets captured before the cutoff (days <= 60)."""
        return m.research("get_estimates", {"ticker": ticker, "days": days}, lambda: t.get_estimates(ticker, days))

    @server.tool(annotations=RO, structured_output=False)
    def get_news(ticker: str, days: int = 7) -> dict:
        """Locally archived news headlines first seen before the cutoff (days <= 30)."""
        return m.research("get_news", {"ticker": ticker, "days": days}, lambda: t.get_news(ticker, days))

    @server.tool(annotations=RO, structured_output=False)
    def get_attention(ticker: str, days: int = 7) -> dict:
        """Locally archived community post counts and samples (days <= 7)."""
        return m.research("get_attention", {"ticker": ticker, "days": days}, lambda: t.get_attention(ticker, days))

    def sec(name: str, ticker: str, params: dict, fn):
        def run():
            tk = m.universe.check(ticker)
            return fn(tk), "single", [tk]
        return m.research(name, {"ticker": ticker, **params}, run)

    @server.tool(annotations=RO, structured_output=False)
    def list_filings(ticker: str, forms: list[str] | None = None, limit: int = 20) -> dict:
        """SEC filings accepted at or before the cutoff: accession, form, exact acceptance time, 8-K items and the
        frozen documents readable with get_filing_text."""
        return sec("list_filings", ticker, {"forms": forms, "limit": limit},
                   lambda tk: m.sec.list_filings(tk, forms, limit))

    @server.tool(annotations=RO, structured_output=False)
    def get_filing_text(ticker: str, accession: str, document: str | None = None, section: str = "full_text",
                        query: str | None = None, offset: int = 0, max_chars: int = 8000) -> dict:
        """Text of a frozen filing document (from list_filings); section is one of business, risk_factors,
        management_discussion, full_text; query searches within it."""
        return sec("get_filing_text", ticker, {"accession": accession, "document": document, "section": section,
                                               "query": query, "offset": offset, "max_chars": max_chars},
                   lambda tk: m.sec.filing_text(tk, accession, document, section, query, offset, max_chars))

    @server.tool(annotations=RO, structured_output=False)
    def get_financial_statements(ticker: str, period: str = "quarterly", limit: int = 6) -> dict:
        """XBRL financial statements from facts with verified acceptance times at or before the cutoff."""
        return sec("get_financial_statements", ticker, {"period": period, "limit": limit},
                   lambda tk: m.sec.financial_statements(tk, period, limit))

    @server.tool(annotations=RO, structured_output=False)
    def get_sec_concept(ticker: str, tag: str, taxonomy: str = "us-gaap", limit: int = 12) -> dict:
        """One XBRL concept over time (latest version of each period at the cutoff); the tag without its prefix:
        tag Assets with taxonomy us-gaap, or tag EntityCommonStockSharesOutstanding with taxonomy dei."""
        return sec("get_sec_concept", ticker, {"tag": tag, "taxonomy": taxonomy, "limit": limit},
                   lambda tk: m.sec.concept(tk, tag, taxonomy, limit))

    @server.tool(annotations=RO, structured_output=False)
    def get_insider_transactions(ticker: str, days: int = 180) -> dict:
        """Form 4 transactions accepted in the window (days <= 180), or missing / incomplete with the reason."""
        return sec("get_insider_transactions", ticker, {"days": days}, lambda tk: m.sec.insider(tk, days))

    @server.tool(annotations=RO, structured_output=False)
    def get_fund_holdings(ticker: str) -> dict:
        """Tracked funds' latest two 13F-HR positions accepted before the cutoff, or missing / uncertain."""
        return sec("get_fund_holdings", ticker, {}, lambda tk: m.sec.fund_holdings(tk))

    cut = m.cfg["cutoff_utc"]

    def calc_tool(name: str):
        def fn(**params: Any) -> dict:
            p = {k: v for k, v in params.items() if v is not None}
            return m.research(name, p, lambda: calc.run(m.reg, name, p, cutoff_utc=cut))
        return fn

    @server.tool(annotations=RO, structured_output=False)
    def percent_change(earlier_value: dict, later_value: dict, earlier_period: str, later_period: str,
                       unit: str) -> dict:
        """Change between two comparable periods; numeric inputs are {evidence_id, path} or {assumption, why}."""
        return calc_tool("percent_change")(earlier_value=earlier_value, later_value=later_value,
                                           earlier_period=earlier_period, later_period=later_period, unit=unit)

    @server.tool(annotations=RO, structured_output=False)
    def ratio(numerator: dict, denominator: dict, numerator_period: str | None = None,
              denominator_period: str | None = None, numerator_unit: str | None = None,
              denominator_unit: str | None = None) -> dict:
        """A ratio with compatible periods and units."""
        return calc_tool("ratio")(numerator=numerator, denominator=denominator, numerator_period=numerator_period,
                                  denominator_period=denominator_period, numerator_unit=numerator_unit,
                                  denominator_unit=denominator_unit)

    @server.tool(annotations=RO, structured_output=False)
    def scenario_value(revenue: dict, operating_margin: dict, valuation_multiple: dict, net_cash: dict,
                       shares: dict, period: str, assumptions: list[str]) -> dict:
        """One explicit scenario: (revenue x margin x EV/EBIT multiple + net cash) / shares."""
        return calc_tool("scenario_value")(revenue=revenue, operating_margin=operating_margin,
                                           valuation_multiple=valuation_multiple, net_cash=net_cash, shares=shares,
                                           period=period, assumptions=assumptions)

    @server.tool(annotations=RO, structured_output=False)
    def implied_assumption(price: dict, shares: dict, net_cash: dict, revenue: dict, period: str,
                           operating_margin: dict | None = None, valuation_multiple: dict | None = None) -> dict:
        """What EV/EBIT multiple (or margin) the price implies."""
        return calc_tool("implied_assumption")(price=price, shares=shares, net_cash=net_cash, revenue=revenue,
                                               period=period, operating_margin=operating_margin,
                                               valuation_multiple=valuation_multiple)

    @server.tool(annotations=RO, structured_output=False)
    def probability_weighted_value(values: list[dict], probabilities: list[dict], price: dict,
                                   labels: list[str] | None = None) -> dict:
        """Probability-weighted value of explicit scenarios versus the price."""
        return calc_tool("probability_weighted_value")(values=values, probabilities=probabilities, price=price,
                                                       labels=labels)

    @server.tool(annotations=RO, structured_output=False)
    def valuation_multiples(price: dict, shares_outstanding: dict, financial_period: str,
                            ttm_eps: dict | None = None, ttm_revenue: dict | None = None,
                            common_equity: dict | None = None, ttm_operating_cash_flow: dict | None = None,
                            ttm_capex: dict | None = None, debt: dict | None = None, cash: dict | None = None,
                            preferred_stock: dict | None = None, noncontrolling_interest: dict | None = None,
                            ttm_ebitda: dict | None = None, forward_eps: dict | None = None,
                            forward_period: str | None = None, forward_basis: str | None = None) -> dict:
        """Current valuation multiples; missing EV components are never treated as zero."""
        return calc_tool("valuation_multiples")(
            price=price, shares_outstanding=shares_outstanding, financial_period=financial_period, ttm_eps=ttm_eps,
            ttm_revenue=ttm_revenue, common_equity=common_equity, ttm_operating_cash_flow=ttm_operating_cash_flow,
            ttm_capex=ttm_capex, debt=debt, cash=cash, preferred_stock=preferred_stock,
            noncontrolling_interest=noncontrolling_interest, ttm_ebitda=ttm_ebitda, forward_eps=forward_eps,
            forward_period=forward_period, forward_basis=forward_basis)

    @server.tool(annotations=RO, structured_output=False)
    def financial_ratios(ttm_net_income: dict, ending_equity: dict, ending_assets: dict, current_assets: dict,
                         current_liabilities: dict, cash_and_equivalents: dict, marketable_securities: dict,
                         net_receivables: dict, restricted_cash: dict, interest_bearing_debt: dict, ttm_ebit: dict,
                         ttm_operating_cash_flow: dict, ttm_sbc: dict, ttm_revenue: dict,
                         beginning_equity: dict | None = None, beginning_assets: dict | None = None,
                         ttm_interest_expense: dict | None = None) -> dict:
        """Return, liquidity, leverage and quality ratios."""
        return calc_tool("financial_ratios")(
            ttm_net_income=ttm_net_income, ending_equity=ending_equity, ending_assets=ending_assets,
            current_assets=current_assets, current_liabilities=current_liabilities,
            cash_and_equivalents=cash_and_equivalents, marketable_securities=marketable_securities,
            net_receivables=net_receivables, restricted_cash=restricted_cash,
            interest_bearing_debt=interest_bearing_debt, ttm_ebit=ttm_ebit,
            ttm_operating_cash_flow=ttm_operating_cash_flow, ttm_sbc=ttm_sbc, ttm_revenue=ttm_revenue,
            beginning_equity=beginning_equity, beginning_assets=beginning_assets,
            ttm_interest_expense=ttm_interest_expense)

    @server.tool(structured_output=False)
    def submit_decision(decision: dict, validate_only: bool = False) -> dict:
        """Check (validate_only=true) or finally submit the mission_decision/v1 object. One final acceptance."""
        return m.submit(decision, validate_only)

    return server


def tool_schemas(server: MCPServer) -> list[dict]:
    return sorted(({"name": t.name, "parameters": t.parameters} for t in server._tool_manager.list_tools()),
                  key=lambda x: x["name"])


def tool_texts(server: MCPServer) -> dict[str, list]:
    """Registered tool name -> [description, parameters]: what the model reads of a tool."""
    return {t.name: [t.description, t.parameters] for t in server._tool_manager.list_tools()}


def main() -> None:
    disable_network()
    store = Store(Path(os.environ["V3_STORE"]))
    mission = Mission(store, Path(os.environ["V3_RUNDIR"]), os.environ["V3_MISSION_CONFIG"])
    server = build(mission)
    schemas = tool_schemas(server)
    mission.lifecycle([s["name"] for s in schemas], sha256_hex(canonical(schemas)))
    server.run()


if __name__ == "__main__":
    main()

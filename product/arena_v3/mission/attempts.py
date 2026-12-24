"""Host transactions for Mission attempts (design harness-v3-mission.md §5; first-round B5, B6; second-round N4, N5;
implementation audit r1 B1, B8, B9, B11).

Ledgers in the host root, under one blocking `mission.lock`, anchored as `<experiment>-mission` (or
`<experiment>-mission-stand-in` for stand-in runs, which never share a ledger with real ones):
- `attempts.jsonl`: `reservation` (a day's budget for all its routes, before any launch), `day_plan` (the day's
  version, public input, next open from the XNYS calendar, route B's pre-queue state and the routes' attempts),
  `preregistered` (one per acceptance key, before launch), `closeout`, `eligibility_proof`, events
  (`duplicate_request`, `refused_request`, `budget_paused`, `data_not_ready`), `recovered_proof`, `route_day_rows`;
- `submissions.jsonl`: `submission` (the accepted request) and its `commit_proof`;
- `status.jsonl`: one terminal per route-day; `days-B.jsonl`: route B's settled day (queue input and day object).
Every row is its own transaction (intent, append, anchor). A completion proof (`commit_proof`, `eligibility_proof`)
is written only after its business row and the anchor are persisted, with the host clock read then; a proof whose
own anchoring was interrupted is anchored only together with the `recovered_proof` marker that voids it (one
recoverable intent, one anchor move). Authoritative reads use the anchored prefix only. The acceptance key is
`(experiment, route, route_version, decision_day)`; one launch per key. Execution eligibility is judged on one
cross-section: commit and eligibility proofs strictly before the next open, the closeout bound to the accepted
submission, the model observed, usage and cost verified, the stream digested and a normal exit.
"""

from __future__ import annotations

import fcntl
import json
import math
import secrets
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from product.arena_v3.mission import session as ss, validate as vd
from product.arena_v3.mission.evidence import Registry
from product.arena_v3.status import Anchors, ChainLedger, LedgerError, StatusBook, same_rows
from product.arena_v3.store import Store, canonical, sha256_hex

PROOFS = ("commit_proof", "eligibility_proof")
MODES = ("real", "stand_in")


class HostError(RuntimeError):
    """A host transaction failure; the message starts with a code."""


def _t(text: str) -> datetime:
    return datetime.strptime(text.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S.%f%z") if "." in text else \
        datetime.strptime(text.replace("Z", "+0000"), "%Y-%m-%dT%H:%M:%S%z")


def _strip(r: Mapping[str, Any]) -> dict:
    return {k: v for k, v in r.items() if k not in ("seq", "prev_sha256", "sha256")}


class Host:
    def __init__(self, root: Path, store: Store, anchors: Anchors, experiment: str, *, mode: str = "real",
                 now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        if mode not in MODES:
            raise HostError(f"MODE: {mode}")
        self.root, self.store, self.anchors, self.experiment, self.now = Path(root), store, anchors, experiment, now
        self.mode = mode
        self.attempts = ChainLedger(self.root / "attempts.jsonl")
        self.subs = ChainLedger(self.root / "submissions.jsonl")
        self.status = StatusBook(self.root / "status.jsonl")
        self.bdays = ChainLedger(self.root / "days-B.jsonl")
        self.anchor_name = f"{experiment}-mission" + ("" if mode == "real" else "-stand-in")

    def ledgers(self) -> dict[str, ChainLedger]:
        return {"attempts": self.attempts, "submissions": self.subs, "status": self.status.ledger,
                "days-B": self.bdays}

    @contextmanager
    def lock(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / "mission.lock", "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                self.recover()
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _anchor(self) -> None:
        self.anchors.write(self.anchor_name, self.ledgers(), at=ss.iso(self.now()))

    def _anchored(self) -> dict[str, int]:
        self.anchors.check(self.anchor_name, self.ledgers())
        state = (self.anchors.read(self.anchor_name) or {}).get("ledgers", {})
        return {k: state.get(k, {}).get("n", 0) for k in self.ledgers()}

    # ------------------------------------------------------------ recovery and transactions
    def recover(self) -> None:
        """Complete an interrupted transaction from its pending intent (one ledger, one row). An interrupted proof
        is voided before the anchor moves: the intent grows to [proof, recovered_proof], the marker is appended
        under the old anchor and both are anchored at once, so no further interruption can leave the proof anchored
        without its marker (implementation audit r2 N1). Any other unanchored row stops everything."""
        pending = self.anchors.get_pending(self.anchor_name)
        anchored = self._anchored()
        tails = {k: v.records()[anchored[k]:] for k, v in self.ledgers().items()}
        if not any(tails.values()):
            if pending:
                self.anchors.clear_pending(self.anchor_name)
            return
        if pending is None:
            raise HostError(f"TAIL_NOT_PENDING: {sorted(k for k, v in tails.items() if v)}")
        want = {k: list(v) for k, v in pending["rows"].items()}
        for name, rows in tails.items():
            got = [_strip(r) for r in rows]
            if len(got) > len(want.get(name, [])) or not same_rows(got, want.get(name, [])[:len(got)]):
                raise HostError(f"TAIL_NOT_PENDING: {name}")
        for name, rows in tails.items():
            w = want.get(name, [])
            if not rows:
                continue
            led = self.ledgers()[name]
            if w[0].get("kind") in PROOFS:
                marker = {"kind": "recovered_proof", "row_sha256": sha256_hex(led.lines()[anchored[name]]),
                          "reason": "the proof's own anchoring was interrupted"}
                if len(w) == 1:
                    want[name] = w = [w[0], marker]
                    self.anchors.set_pending(self.anchor_name, {"rows": want})
                if not same_rows(w[1:], [marker]):
                    raise HostError(f"TAIL_NOT_PENDING: {name}")
                if len(rows) == 1:
                    led.append(marker)
            elif len(rows) != len(w):
                raise HostError(f"TAIL_NOT_PENDING: {name}")
        self._anchor()
        self.anchors.clear_pending(self.anchor_name)

    def _commit(self, name: str, body: dict) -> dict:
        led = self.ledgers()[name]
        self.anchors.set_pending(self.anchor_name, {"rows": {name: [body]}})
        row = led.append(body)
        self._anchor()
        self.anchors.clear_pending(self.anchor_name)
        return row

    def _append(self, name: str, body: dict, proof: Callable[[dict], dict] | None = None) -> tuple[dict, dict | None]:
        """The row in one transaction; then, with the clock read only after the row and its anchor persist, its
        proof in another (implementation audit r1 B1, B9)."""
        row = self._commit(name, body)
        if proof is None:
            return row, None
        head = self.ledgers()[name].head()
        if head != (row["seq"], row["sha256"]):
            raise HostError("PROOF_HEAD_MOVED")
        p = dict(proof(row), position=row["seq"], anchored_head=row["sha256"])
        return row, self._commit(name, p)

    def _rows(self, name: str) -> list[dict]:
        """The anchored prefix only: an unanchored row is never authoritative (implementation audit r2 N1)."""
        n = self._anchored()[name]
        led = self.ledgers()[name]
        lines = led.lines()[:n]
        return [dict(r, sha256=sha256_hex(lines[i])) for i, r in enumerate(led.records()[:n])]

    def _proof(self, name: str, kind: str, field: str, row: Mapping[str, Any]) -> dict | None:
        rows = self._rows(name)
        voided = {r["row_sha256"] for r in rows if r.get("kind") == "recovered_proof"}
        found = [r for r in rows if r.get("kind") == kind and r.get(field) == row["sha256"]
                 and r["sha256"] not in voided]
        if len(found) > 1:
            raise HostError(f"DUPLICATE_PROOF: {kind}")
        if not found:
            return None
        p = found[0]
        if (p.get("position"), p.get("anchored_head")) != (row["seq"], row["sha256"]):
            raise HostError(f"PROOF_BINDING: {kind}")
        return p

    def event(self, kind: str, **fields: Any) -> dict:
        with self.lock():
            return self._commit("attempts", {"kind": kind, "experiment": self.experiment, "mode": self.mode,
                                             **fields, "at": ss.iso(self.now())})

    def events(self, kind: str) -> list[dict]:
        """Anchored event rows of one kind (after recovery)."""
        with self.lock():
            pass
        return [r for r in self._rows("attempts") if r.get("kind") == kind]

    def ensure(self) -> None:
        """Recover any interrupted transaction first, so every later read sees one verified ledger view (r2 N3)."""
        with self.lock():
            pass

    # ------------------------------------------------------------ the day: budget and plan (B8, B11)
    def reserve(self, *, day: str, routes: Sequence[str], per_route_usd: float, cap_usd: float) -> dict | None:
        """Reserve the whole day's budget for every route at once, before any launch; if the experiment's cap cannot
        hold it, every route of the day gets `budget_paused` and nothing is launched. A reservation is never
        released (unverified cost keeps it)."""
        with self.lock():
            recs = self.attempts.records()
            if any(r.get("kind") == "reservation" and r["day"] == day for r in recs):
                raise HostError(f"DAY_ALREADY_RESERVED: {day}")
            used = sum(float(r["amount_usd"]) for r in recs if r.get("kind") == "reservation")
            amount = per_route_usd * len(routes)
            if used + amount > cap_usd + 1e-9:
                for r in routes:
                    self._commit("attempts", {"kind": "budget_paused", "experiment": self.experiment,
                                              "mode": self.mode, "route": r, "decision_day": day,
                                              "reason": f"CAP: {used:.2f} + {amount:.2f} > {cap_usd:.2f}",
                                              "at": ss.iso(self.now())})
                return None
            return self._commit("attempts", {"kind": "reservation", "experiment": self.experiment, "mode": self.mode,
                                             "day": day, "routes": list(routes), "per_route_usd": per_route_usd,
                                             "amount_usd": amount, "cap_usd": cap_usd, "at": ss.iso(self.now())})

    def register_plan(self, body: Mapping[str, Any], *, not_before: str | None = None) -> dict:
        """The day's protected launch plan (route B settles from it, never from a file). Besides the business time
        (`at`, the host clock, simulated for historical days) it records the real registration time, which alone
        orders it against the rehearsal plan (confirmation C1). `not_before`: refuse before that instant (a day
        never run is recorded only after its open; confirmation C3). Route B's configuration must carry the plan's
        pre-queue state object and digest (confirmation B3)."""
        with self.lock():
            if any(r.get("kind") == "day_plan" and r["day"] == body["day"] for r in self.attempts.records()):
                raise HostError(f"DAY_PLAN_EXISTS: {body['day']}")
            if not_before is not None and self.now() < _t(not_before):
                raise HostError(f"BEFORE_THE_OPEN: {body['day']}")
            b = (body.get("routes") or {}).get("B")
            if b is not None:
                cfg = self.store.get_json(b["mission_config"])
                if cfg.get("b_state_sha256") != body.get("b_state_sha256") or \
                        self.store.get_json(cfg["b_state"]) != body.get("b_state"):
                    raise HostError("B_STATE_NOT_BOUND")
            return self._commit("attempts", {"kind": "day_plan", "experiment": self.experiment, "mode": self.mode,
                                             **dict(body), "at": ss.iso(self.now()),
                                             "registered_at_utc": ss.iso(datetime.now(UTC))})

    def plan(self, day: str) -> dict | None:
        n = self._anchored()["attempts"]
        rows = [r for r in self._rows("attempts")[:n] if r.get("kind") == "day_plan" and r["day"] == day]
        return rows[0] if rows else None

    def plans(self) -> list[dict]:
        n = self._anchored()["attempts"]
        return [r for r in self._rows("attempts")[:n] if r.get("kind") == "day_plan"]

    # ------------------------------------------------------------ attempts
    @staticmethod
    def new_attempt_id() -> str:
        """A fresh, never reused id; the mission configuration names it before preregistration."""
        return secrets.token_hex(12)

    def preregister(self, *, attempt_id: str, route: str, route_version: str, decision_day: str, version: str,
                    mission_config: str, input_public: str, input_private: str, prompt_sha256: str,
                    tools_sha256: str, model: str, reserve_usd: float, rundir: str,
                    impl_sha256: str | None = None) -> dict:
        cfg = self.store.get_json(mission_config)
        want = {"attempt_id": attempt_id, "route": route, "route_version": route_version,
                "decision_day": decision_day, "version": version, "experiment": self.experiment}
        if any(cfg.get(k) != v for k, v in want.items()) or cfg.get("input") != {"public": input_public,
                                                                                 "private": input_private}:
            raise HostError("CONFIG_DOES_NOT_MATCH_ATTEMPT")
        body = {"kind": "preregistered", "experiment": self.experiment, "mode": self.mode, "route": route,
                "route_version": route_version, "decision_day": decision_day, "attempt_id": attempt_id,
                "version": version, "mission_config": mission_config, "input_public": input_public,
                "input_private": input_private, "prompt_sha256": prompt_sha256, "tools_sha256": tools_sha256,
                "impl_sha256": impl_sha256, "model": model, "reserve_usd": reserve_usd, "rundir": rundir,
                "at": ss.iso(self.now())}
        with self.lock():
            recs = self.attempts.records()
            if any(r.get("attempt_id") == attempt_id for r in recs):
                raise HostError("ATTEMPT_ID_REUSED")
            if any(r.get("kind") == "preregistered" and self.key(r) == self.key(body) for r in recs):
                raise HostError("KEY_ALREADY_LAUNCHED")              # one model launch per route-day (B8)
            return self._commit("attempts", body)

    def _attempt(self, attempt_id: str) -> dict:
        rows = [r for r in self.attempts.records() if r.get("kind") == "preregistered" and r["attempt_id"] == attempt_id]
        if len(rows) != 1:
            raise HostError(f"ATTEMPT_UNKNOWN: {attempt_id}")
        return rows[0]

    @staticmethod
    def key(r: Mapping[str, Any]) -> tuple:
        return (r["experiment"], r["route"], r["route_version"], r["decision_day"])

    # ------------------------------------------------------------ acceptance
    def check_request(self, rundir: Path, path: Path, att: Mapping[str, Any]) -> dict:
        raw = path.read_bytes()
        rid = sha256_hex(raw)
        if path.stem != rid:
            raise HostError("REQUEST_DIGEST_MISMATCH")
        frozen = json.loads(raw)
        if canonical(frozen) != raw:
            raise HostError("REQUEST_NOT_CANONICAL")
        if frozen.get("attempt_id") != att["attempt_id"] or frozen.get("config_sha256") != att["mission_config"]:
            raise HostError("REQUEST_FOREIGN")
        released = [r for r in ChainLedger(rundir / "host-log.jsonl").records() if r.get("event") == "released"]
        if [r["instance_id"] for r in released] != [frozen.get("instance_id")]:
            raise HostError("REQUEST_INSTANCE_NOT_RELEASED")
        n, head = frozen["log_head"]
        if ChainLedger(rundir / "calls.jsonl").digest_at(n) != head:
            raise HostError("REQUEST_LOG_PREFIX_MISMATCH")
        reg = Registry(rundir, att["version"])
        en, ehead = frozen["evidence_head"]
        if reg.ledger.digest_at(en) != ehead:
            raise HostError("REQUEST_EVIDENCE_PREFIX_MISMATCH")
        cfg = self.store.get_json(att["mission_config"])
        pub, priv = self.store.get_json(att["input_public"]), self.store.get_json(att["input_private"])
        acct = priv.get("account", {})
        ctx = vd.Context(route=att["route"], decision_day=att["decision_day"], sessions_after=cfg["sessions_after"],
                         questions={q["question_id"]: q["ticker"] for q in pub.get("questions", [])},
                         universe=frozenset(cfg["universe"]["stocks"]) | frozenset(cfg["universe"]["menu"])
                         | frozenset(cfg["universe"]["extra"]),
                         long_ok=frozenset(cfg["universe"]["stocks"]) | frozenset(cfg["universe"]["menu"]),
                         hedge_ok=frozenset(cfg["universe"]["menu"]),
                         evidence=reg.context_upto(en),
                         candidates=[c["cand_id"] for c in pub.get("tape_t0006", [])] if att["route"] == "B" else (),
                         positions={p["position_id"]: {"ticker": p["ticker"], "exit_pending": bool(p.get("exit_pending"))}
                                    for p in acct.get("positions", [])},
                         waits={w["wait_id"]: w for w in priv.get("waits", [])})
        res = vd.validate(frozen["raw_decision"], ctx)
        if not res["ok"] or res["normalized"] != frozen["decision"]:
            raise HostError("REQUEST_REVALIDATION_FAILED")
        if frozen.get("raw_decision_sha256") != sha256_hex(canonical(frozen["raw_decision"])):
            raise HostError("REQUEST_RAW_DIGEST")
        # validation above saw only the frozen evidence prefix; the reconciliation is recomputed from the frozen
        # call-log prefix (implementation audit r1 B10, B13)
        from product.arena_v3.mission import reconcile as rc, tools as T
        again = rc.reconcile(ChainLedger(rundir / "calls.jsonl").records()[:n], frozen["decision"], route=att["route"],
                             question_tickers=[q["ticker"] for q in pub.get("questions", [])],
                             candidates={c["cand_id"]: c["ticker"] for c in pub.get("tape_t0006", [])},
                             deep_tools=tuple(T.DEEP) + rc.SEC_TOOLS, batch_tools=tuple(T.BATCH))
        if again != frozen.get("reconciliation"):
            raise HostError("REQUEST_RECONCILIATION_MISMATCH")
        return {"rid": rid, "raw": raw, "frozen": frozen}

    def accept(self, rundir: Path, path: Path, *, next_open_utc: str) -> dict:
        """Accept one request file; returns the receipt (also written for the server)."""
        rundir = Path(rundir)
        with self.lock():
            out = self._accept(rundir, path, next_open_utc)
        rpath = rundir / "receipts" / f"{path.stem}.json"
        rpath.parent.mkdir(exist_ok=True)
        if not rpath.exists():
            ss.write_atomic(rpath, out)
        return out

    def _accept(self, rundir: Path, path: Path, next_open_utc: str) -> dict:
        stem = path.stem
        try:
            att = next(r for r in self.attempts.records()
                       if r.get("kind") == "preregistered" and Path(r["rundir"]) == rundir)
        except StopIteration:
            return {"accepted": False, "request_id": stem, "reason": "ATTEMPT_UNKNOWN"}
        key = self.key(att)
        rows = self._rows("submissions")
        mine = [r for r in rows if r.get("kind") == "submission" and self.key(r) == key]
        if mine and mine[0]["request_id"] == stem:
            return self._receipt(mine[0], self._proof("submissions", "commit_proof", "submission_row_sha256", mine[0]),
                                 next_open_utc)
        if any(r.get("kind") == "closeout" and r["attempt_id"] == att["attempt_id"] for r in self.attempts.records()):
            # after the closeout nothing new is accepted (implementation audit r1 B9)
            self._commit("attempts", {"kind": "refused_request", "experiment": self.experiment, "mode": self.mode,
                                      "attempt_id": att["attempt_id"], "request_id": stem, "reason": "ATTEMPT_CLOSED",
                                      "at": ss.iso(self.now())})
            return {"accepted": False, "request_id": stem, "reason": "ATTEMPT_CLOSED"}
        try:
            req = self.check_request(rundir, path, att)
        except (HostError, LedgerError, ValueError, KeyError) as exc:
            self._commit("attempts", {"kind": "refused_request", "experiment": self.experiment, "mode": self.mode,
                                      "attempt_id": att["attempt_id"], "request_id": stem, "reason": str(exc),
                                      "at": ss.iso(self.now())})
            return {"accepted": False, "request_id": stem, "reason": str(exc)}
        if mine:
            self._commit("attempts", {"kind": "duplicate_request", "experiment": self.experiment, "mode": self.mode,
                                      "attempt_id": att["attempt_id"], "request_id": req["rid"],
                                      "accepted_request_id": mine[0]["request_id"], "at": ss.iso(self.now())})
            return {"accepted": False, "request_id": req["rid"], "reason": "KEY_ALREADY_ACCEPTED"}
        obj = self.store.put_bytes(req["raw"])
        body = {"kind": "submission", "experiment": key[0], "route": key[1], "route_version": key[2],
                "decision_day": key[3], "attempt_id": att["attempt_id"], "request_id": req["rid"], "object": obj,
                "decision_sha256": sha256_hex(canonical(req["frozen"]["decision"])),
                "log_head": req["frozen"]["log_head"]}

        def proof(row: dict) -> dict:
            return {"kind": "commit_proof", "submission_row_sha256": row["sha256"], "attempt_id": att["attempt_id"],
                    "committed_at": ss.iso(self.now())}
        row, prow = self._append("submissions", body, proof)
        return self._receipt(row, prow, next_open_utc)

    @staticmethod
    def _row_sha(led: ChainLedger, seq: int) -> str:
        return sha256_hex(led.lines()[seq - 1])

    @staticmethod
    def _receipt(row: Mapping[str, Any], proof: Mapping[str, Any] | None, next_open_utc: str) -> dict:
        if proof is None:
            return {"accepted": True, "request_id": row["request_id"], "proven": False,
                    "note": "recorded without a completion proof: never executable"}
        late = _t(proof["committed_at"]) >= _t(next_open_utc)
        return {"accepted": True, "request_id": row["request_id"], "proven": True,
                "committed_at": proof["committed_at"], "late": late}

    def process(self, rundir: Path, *, next_open_utc: str) -> list[dict]:
        out = []
        for p in sorted((Path(rundir) / "requests").glob("*.json")) if (Path(rundir) / "requests").exists() else []:
            if not (Path(rundir) / "receipts" / p.name).exists():
                out.append(self.accept(rundir, p, next_open_utc=next_open_utc))
        return out

    def submission(self, attempt_id: str) -> dict | None:
        rows = [r for r in self._rows("submissions") if r.get("kind") == "submission" and r["attempt_id"] == attempt_id]
        return rows[0] if rows else None

    def closeout_row(self, attempt_id: str) -> dict | None:
        rows = [r for r in self._rows("attempts") if r.get("kind") == "closeout" and r["attempt_id"] == attempt_id]
        return rows[0] if rows else None

    # ------------------------------------------------------------ closeout and eligibility
    def closeout(self, attempt_id: str, *, model_observed: str | None, usage: Mapping[str, Any] | None,
                 cost_usd: float | None, exit_kind: str, stream_sha256: str | None,
                 final_checks_failed: int = 0, seconds: float | None = None,
                 session: Mapping[str, Any] | None = None) -> dict:
        """Once per attempt, after the session ends; the materials' completion time is read after the closeout and
        its anchor persist. The closeout binds the attempt's accepted submission row (or none)."""
        with self.lock():
            att = self._attempt(attempt_id)
            if any(r.get("kind") == "closeout" and r["attempt_id"] == attempt_id for r in self.attempts.records()):
                raise HostError("CLOSEOUT_DUPLICATE")
            sub = self.submission(attempt_id)
            if isinstance(cost_usd, float) and not math.isfinite(cost_usd):
                cost_usd = None                                    # not a verifiable cost (and not storable)
            body = {"kind": "closeout", "experiment": self.experiment, "mode": self.mode, "attempt_id": attempt_id,
                    "route": att["route"], "decision_day": att["decision_day"], "model_observed": model_observed,
                    "usage": dict(usage) if isinstance(usage, Mapping) else None, "cost_usd": cost_usd,
                    "exit": exit_kind, "stream_sha256": stream_sha256, "final_checks_failed": final_checks_failed,
                    "seconds": seconds, "submission_row_sha256": sub["sha256"] if sub else None,
                    "session": dict(session or {})}

            def proof(row: dict) -> dict:
                return {"kind": "eligibility_proof", "attempt_id": attempt_id, "closeout_row_sha256": row["sha256"],
                        "materials_complete_at": ss.iso(self.now())}
            return self._append("attempts", body, proof)[0]

    def judge(self, att: Mapping[str, Any], *, next_open_utc: str) -> tuple[str, dict]:
        """Terminal state of one preregistered attempt's route-day on the open cross-section."""
        opening = _t(next_open_utc)
        aid = att["attempt_id"]
        sub = self.submission(aid)
        proof = None if sub is None else self._proof("submissions", "commit_proof", "submission_row_sha256", sub)
        close = self.closeout_row(aid)
        elig = None if close is None else self._proof("attempts", "eligibility_proof", "closeout_row_sha256", close)
        if sub is None:
            if close and close.get("exit") == "budget_exceeded":
                return "MODEL_FAILED", {"reason": "BUDGET_EXCEEDED", "attempt_id": aid}
            if close and close.get("final_checks_failed"):
                return "VALIDATION_FAILED", {"reason": "NO_VALID_FINAL_SUBMISSION", "attempt_id": aid}
            return "MODEL_FAILED", {"reason": "NO_SUBMISSION", "attempt_id": aid}
        if proof is None:
            return "MODEL_FAILED", {"reason": "COMMIT_UNPROVEN", "attempt_id": aid}
        if _t(proof["committed_at"]) >= opening:
            return "LATE", {"committed_at": proof["committed_at"], "attempt_id": aid}
        if close is None or elig is None or _t(elig["materials_complete_at"]) >= opening:
            return "MODEL_FAILED", {"reason": "ELIGIBILITY_INCOMPLETE_AT_OPEN", "attempt_id": aid}
        if close.get("submission_row_sha256") != sub["sha256"]:
            return "MODEL_FAILED", {"reason": "CLOSEOUT_SUBMISSION_MISMATCH", "attempt_id": aid}
        if close.get("model_observed") != att["model"]:
            return "MODEL_FAILED", {"reason": "MODEL_MISMATCH", "observed": close.get("model_observed"),
                                    "attempt_id": aid}
        usage = close.get("usage")
        if not (isinstance(usage, Mapping) and all(isinstance(usage.get(k), int) and not isinstance(usage.get(k), bool)
                                                   and usage[k] >= 0 for k in ("input_tokens", "output_tokens"))):
            return "MODEL_FAILED", {"reason": "USAGE_UNVERIFIED", "attempt_id": aid}
        cost = close.get("cost_usd")
        if not (isinstance(cost, (int, float)) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0):
            return "MODEL_FAILED", {"reason": "COST_UNVERIFIED", "attempt_id": aid}
        if cost > att["reserve_usd"]:
            return "MODEL_FAILED", {"reason": "BUDGET_EXCEEDED", "attempt_id": aid}
        if not close.get("stream_sha256"):
            return "MODEL_FAILED", {"reason": "STREAM_MISSING", "attempt_id": aid}
        if close.get("exit") != "normal":
            return "MODEL_FAILED", {"reason": f"ABNORMAL_EXIT: {close.get('exit')}", "attempt_id": aid}
        return "OK", {"committed_at": proof["committed_at"], "materials_complete_at": elig["materials_complete_at"],
                      "attempt_id": aid, "submission_row_sha256": sub["sha256"]}

    def settle(self, *, route: str, route_version: str, decision_day: str, next_open_utc: str) -> dict | None:
        """Write the route-day terminal. Before the open only OK can be final; at or after it every state is."""
        key = (self.experiment, route, route_version, decision_day)
        with self.lock():
            recs = self.attempts.records()
            atts = [r for r in recs if r.get("kind") == "preregistered" and self.key(r) == key]
            events = [r for r in recs if r.get("kind") in ("budget_paused", "data_not_ready")
                      and r.get("decision_day") == decision_day and r.get("route") in (route, "*")]
            if events:
                state, detail = ("BUDGET_PAUSED" if events[0]["kind"] == "budget_paused" else "DATA_NOT_READY",
                                 {"reason": events[0].get("reason")})
            elif not atts:
                state, detail = "MISSED", {}
            else:
                state, detail = self.judge(atts[0], next_open_utc=next_open_utc)   # one launch per key
            if state != "OK" and self.now() < _t(next_open_utc):
                return None
            if self.status.terminal(*key) is not None:
                return self.status.terminal(*key)
            row = self.status.terminal_row(*key, state, at=ss.iso(self.now()), detail=detail)
            self.anchors.set_pending(self.anchor_name, {"rows": {"status": [row]}})
            out = self.status.append_terminal_row(row)
            self._anchor()
            self.anchors.clear_pending(self.anchor_name)
            return out

    # ------------------------------------------------------------ route B's settled days (B11)
    def b_days(self) -> list[dict]:
        n = self._anchored()["days-B"]
        return self.bdays.records()[:n]

    def settle_b(self, day: str, body: Mapping[str, Any]) -> dict:
        """Route B's day, exactly once, inside the host lock (two settling processes cannot both append)."""
        with self.lock():
            if any(r["day"] == day for r in self.bdays.records()):
                raise HostError(f"ALREADY_SETTLED: {day}")
            return self._commit("days-B", {"day": day, **dict(body)})

    def record_rows(self, day: str, rows: Sequence[Mapping[str, Any]]) -> dict:
        """The day's report rows, protected with the ledgers (the report reads them, never a loose file)."""
        with self.lock():
            if any(r.get("kind") == "route_day_rows" and r["day"] == day for r in self.attempts.records()):
                raise HostError(f"ROWS_EXIST: {day}")
            return self._commit("attempts", {"kind": "route_day_rows", "experiment": self.experiment,
                                             "mode": self.mode, "day": day, "rows": [dict(r) for r in rows]})

    def report_rows_of(self, day: str) -> list[dict]:
        n = self._anchored()["attempts"]
        return [r for r in self.attempts.records()[:n] if r.get("kind") == "route_day_rows" and r["day"] == day]

    def report_rows(self) -> list[dict]:
        n = self._anchored()["attempts"]
        return [dict(x, mode=r["mode"], experiment=r["experiment"]) for r in self.attempts.records()[:n]
                if r.get("kind") == "route_day_rows" for x in r["rows"]]

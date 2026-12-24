"""Host issuance chain: the only source of `contemporaneous` versions (design harness-v3-mission.md §2; first-round B3;
second-round N2; implementation audit r1 B1-B3).

One ledger per experiment, `issuance.jsonl`, anchored as `<experiment>-issuance`; every row is one transaction (a
pending intent, the append, the anchor). Two transactions per fact:
- `receipt` (a collection before the cutoff: experiment, configuration, decision day, cutoff, the host's start and
  finish times and, per source category, the digest of its raw-object map) or `version` (the accepted version:
  manifest digest, its receipts, the registered program digest, the next open from the XNYS calendar and the derived
  objects with the raw inputs they came from, computed by the issuer from the manifest);
- then, only after that row **and its anchor** are persisted, the host clock is read and a `receipt_proof` /
  `version_proof` is written, binding the row's digest, its position and the anchored head it was protected by.
A receipt counts only when its proof time is strictly before the cutoff; a version only when its proof time falls in
[cutoff, next open). Recovery never confirms timeliness: an interrupted business row is anchored without a proof (not
formal), and an interrupted proof row is anchored only together with the `recovered_proof` marker that voids it (one
recoverable intent, one anchor move). Every read uses the anchored prefix only. A version is issued only when the
experiment's own daily cycle accepted it (the anchored versions ledger), so the issuer never vouches for a manifest
built elsewhere (implementation audit r2 B2). A simulated clock never issues.
"""

from __future__ import annotations

import fcntl
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from product.arena_v3 import snapshot as sn
from product.arena_v3.mission import session as ss
from product.arena_v3.status import Anchors, ChainLedger, same_rows
from product.arena_v3.store import Store, sha256_hex

EXPECTED_KEYS = ("experiment", "config_sha256", "purpose", "decision_day", "cutoff_utc")


class IssuanceError(RuntimeError):
    """Refused issuance or formal read; the message starts with a code."""


def _t(x: str) -> datetime:
    d = sn.parse_ts(x)
    if d is None:
        raise IssuanceError(f"TIME_UNVERIFIABLE: {x!r}")
    return d


def next_open_utc(day: str) -> str:
    """The XNYS open after the decision day: never a caller's parameter (implementation audit r1 B3)."""
    from product.arena.clock import next_session, open_utc
    return open_utc(next_session(day)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _strip(r: Mapping[str, Any]) -> dict:
    return {k: v for k, v in r.items() if k not in ("seq", "prev_sha256", "sha256")}


class Issuer:
    def __init__(self, root: Path, store: Store, anchors: Anchors, experiment: str, *, config_sha256: str,
                 program_sha256: str | None = None, required_categories: Sequence[str] = (),
                 clock: str = "host", now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        if clock not in ("host", "simulated"):
            raise IssuanceError(f"CLOCK_INVALID: {clock}")
        self.root, self.store, self.anchors, self.experiment = Path(root), store, anchors, experiment
        self.config_sha256, self.program_sha256 = config_sha256, program_sha256
        self.required = tuple(required_categories)
        self.clock, self.now = clock, now
        self.ledger = ChainLedger(self.root / "issuance.jsonl")
        self.name = f"{experiment}-issuance"

    # ------------------------------------------------------------ transactions
    @contextmanager
    def lock(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / "issuance.lock", "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                self._recover()
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    def _anchored(self) -> int:
        self.anchors.check(self.name, {"issuance": self.ledger})
        return (self.anchors.read(self.name) or {}).get("ledgers", {}).get("issuance", {}).get("n", 0)

    def _recover(self) -> None:
        """Complete an interrupted transaction from its pending intent. A business row is anchored without a proof
        (not formal). A proof row whose anchoring was interrupted is voided *before* the anchor moves: the intent
        grows to [proof, recovered_proof], the marker is appended under the old anchor and both are anchored at
        once, so no interruption at any point can leave the proof anchored without its marker (implementation
        audit r2 N1). The marker's content is deterministic, so a repeated recovery reaches the same rows."""
        anchored = self._anchored()
        tail = self.ledger.records()[anchored:]
        pending = self.anchors.get_pending(self.name)
        if not tail:
            if pending:
                self.anchors.clear_pending(self.name)
            return
        if pending is None:
            raise IssuanceError("TAIL_NOT_PENDING: issuance")
        want = list(pending.get("rows") or [pending["row"]])
        got = [_strip(r) for r in tail]
        if len(got) > len(want) or not same_rows(got, want[:len(got)]):
            raise IssuanceError("TAIL_NOT_PENDING: issuance")
        if str(want[0].get("kind", "")).endswith("_proof"):
            marker = {"kind": "recovered_proof", "row_sha256": sha256_hex(self.ledger.lines()[anchored]),
                      "reason": "the proof's own anchoring was interrupted"}
            if len(want) == 1:
                want = [want[0], marker]
                self.anchors.set_pending(self.name, {"rows": want})
            if not same_rows(want[1:], [marker]):
                raise IssuanceError("TAIL_NOT_PENDING: issuance")
            if len(got) == 1:
                self.ledger.append(marker)
        elif len(got) != len(want):
            raise IssuanceError("TAIL_NOT_PENDING: issuance")
        self.anchors.write(self.name, {"issuance": self.ledger}, at=ss.iso(self.now()))
        self.anchors.clear_pending(self.name)

    def _commit(self, body: dict) -> dict:
        self.anchors.set_pending(self.name, {"row": body})
        row = self.ledger.append(body)
        self.anchors.write(self.name, {"issuance": self.ledger}, at=ss.iso(self.now()))
        self.anchors.clear_pending(self.name)
        return row

    def _commit_with_proof(self, body: dict, proof_kind: str) -> tuple[dict, dict]:
        row = self._commit(body)                                    # the row and its anchor are persisted ...
        n, head = self.ledger.head()
        if (n, head) != (row["seq"], row["sha256"]):
            raise IssuanceError("PROOF_HEAD_MOVED")
        at = ss.iso(self.now())                                     # ... before the host clock is read
        proof = self._commit({"kind": proof_kind, "row_sha256": row["sha256"], "position": row["seq"],
                              "anchored_n": n, "anchored_head": head, "persisted_at": at})
        return row, proof

    # ------------------------------------------------------------ reads (anchored prefix only)
    def _rows(self) -> list[dict]:
        n = self._anchored()
        lines = self.ledger.lines()[:n]
        return [dict(r, sha256=sha256_hex(lines[i])) for i, r in enumerate(self.ledger.records()[:n])]

    def _proof_of(self, rows: list[dict], row: Mapping[str, Any], kind: str) -> dict | None:
        voided = {r["row_sha256"] for r in rows if r.get("kind") == "recovered_proof"}
        found = [r for r in rows if r.get("kind") == kind and r.get("row_sha256") == row["sha256"]
                 and r["sha256"] not in voided]
        if len(found) > 1:
            raise IssuanceError(f"DUPLICATE_PROOF: {row['sha256']}")
        if not found:
            return None
        p = found[0]
        if (p.get("position"), p.get("anchored_n"), p.get("anchored_head")) != (row["seq"], row["seq"], row["sha256"]):
            raise IssuanceError(f"PROOF_BINDING: {row['sha256']}")
        return p

    def _proven_receipt(self, rows: list[dict], row_sha: str, day: str, cutoff_utc: str) -> dict:
        rec = next((r for r in rows if r["sha256"] == row_sha and r.get("kind") == "receipt"), None)
        if rec is None:
            raise IssuanceError("RECEIPT_MISSING")
        if (rec["experiment"], rec["config_sha256"], rec["decision_day"], rec["cutoff_utc"]) != \
                (self.experiment, self.config_sha256, day, cutoff_utc):
            raise IssuanceError("RECEIPT_FOREIGN")
        missing = [c for c in self.required if c not in rec["categories"]]
        if missing:
            raise IssuanceError(f"RECEIPT_INCOMPLETE: {missing}")
        proof = self._proof_of(rows, rec, "receipt_proof")
        if proof is None:
            raise IssuanceError("RECEIPT_UNPROVEN")
        if not _t(proof["persisted_at"]) < _t(cutoff_utc):
            raise IssuanceError("RECEIPT_COMPLETED_AFTER_CUTOFF")
        return rec

    def check_receipt(self, row_sha256: str, decision_day: str, cutoff_utc: str) -> dict:
        """A receipt row of this experiment and day, anchored, complete and proven before the cutoff."""
        with self.lock():
            return self._proven_receipt(self._rows(), row_sha256, decision_day, cutoff_utc)

    def proven_receipts(self, decision_day: str, cutoff_utc: str) -> list[str]:
        """Digests of this experiment's anchored receipts for the day proven before the cutoff, in ledger order."""
        with self.lock():
            rows = self._rows()
        out = []
        for r in rows:
            if r.get("kind") == "receipt" and r.get("decision_day") == decision_day:
                try:
                    self._proven_receipt(rows, r["sha256"], decision_day, cutoff_utc)
                    out.append(r["sha256"])
                except IssuanceError:
                    continue
        return out

    # ------------------------------------------------------------ receipts (before the cutoff)
    def receipt(self, *, decision_day: str, cutoff_utc: str, started_at: str, finished_at: str,
                categories: Mapping[str, Mapping[str, Any]]) -> tuple[dict, dict]:
        """`categories`: name -> {key: {"sha256", ...}} raw-object maps; each map is stored and bound by digest."""
        if self.clock != "host":
            raise IssuanceError("SIMULATED_CLOCK_NEVER_ISSUES")
        missing = [c for c in self.required if c not in categories]
        if missing:
            raise IssuanceError(f"RECEIPT_INCOMPLETE: {missing}")
        for name, objs in categories.items():
            for k, v in objs.items():
                self.store.get_bytes(v["sha256"])                  # every raw object exists before it is bound
        body = {"kind": "receipt", "experiment": self.experiment, "config_sha256": self.config_sha256,
                "decision_day": decision_day, "cutoff_utc": cutoff_utc, "started_at": started_at,
                "finished_at": finished_at,
                "categories": {n: self.store.put_json(dict(sorted(o.items()))) for n, o in sorted(categories.items())}}
        with self.lock():
            return self._commit_with_proof(body, "receipt_proof")

    # ------------------------------------------------------------ version (after the cutoff)
    def _cycle_row(self, version: str, day: str) -> dict:
        """The experiment's own daily cycle accepted this exact manifest for this day as a contemporaneous version
        (its anchored versions ledger in the same root): only that transaction builds a live day's derived objects,
        from the day's receipt and the anchored history (daily._Sources), so the issuer never vouches for a manifest
        assembled anywhere else (implementation audit r2 B2)."""
        led = {k: ChainLedger(self.root / f"{k}.jsonl") for k in ("versions", "days-A", "status")}
        self.anchors.check(self.experiment, led)
        n = ((self.anchors.read(self.experiment) or {}).get("ledgers", {}).get("versions", {}) or {}).get("n", 0)
        rows = [r for r in led["versions"].records()[:n] if r.get("version") == version]
        if len(rows) != 1 or (rows[0].get("decision_day"), rows[0].get("availability"), rows[0].get("experiment_version"),
                              rows[0].get("config_sha256")) != (day, "contemporaneous", self.experiment,
                                                                self.config_sha256):
            raise IssuanceError("VERSION_NOT_FROZEN_BY_THE_CYCLE")
        return rows[0]

    def _version_body(self, rows: list[dict], version: str) -> dict:
        """The version row the issuer itself derives from the manifest (nothing taken from a caller)."""
        m = self.store.get_json(version)
        day, cutoff = m.get("decision_day"), m.get("cutoff_utc")
        self._cycle_row(version, day)
        meta = m.get("meta") or {}
        if m.get("availability") != "contemporaneous" or not m.get("purpose"):
            raise IssuanceError("MANIFEST_NOT_CONTEMPORANEOUS")
        if (meta.get("experiment"), meta.get("config_sha256")) != (self.experiment, self.config_sha256):
            raise IssuanceError("MANIFEST_FOREIGN")
        if cutoff != sn.cutoff_utc(day):
            raise IssuanceError("MANIFEST_CUTOFF")
        receipts = list(m.get("receipts") or [])
        if not receipts or len(set(receipts)) != len(receipts):
            raise IssuanceError("MANIFEST_RECEIPTS")
        inputs: dict[str, str] = {}
        for r in receipts:
            rec = self._proven_receipt(rows, r, day, cutoff)
            for c, sha in rec["categories"].items():
                if inputs.setdefault(c, sha) != sha:
                    raise IssuanceError(f"RECEIPTS_DISAGREE: {c}")
        if self.program_sha256 is None:
            raise IssuanceError("PROGRAM_NOT_REGISTERED")
        return {"kind": "version", "experiment": self.experiment, "config_sha256": self.config_sha256,
                "version": version, "decision_day": day, "cutoff_utc": cutoff, "purpose": m["purpose"],
                "next_open_utc": next_open_utc(day), "receipts": receipts, "program_sha256": self.program_sha256,
                "derived": sn.derived_bindings(self.store, m, inputs)}

    def issue(self, *, version: str) -> tuple[dict, dict]:
        """Accept a version frozen from proven receipts. Idempotent: an already accepted and proven version returns
        its rows; one accepted without a proof stays unproven (a later proof would not show the time it was made)."""
        if self.clock != "host":
            raise IssuanceError("SIMULATED_CLOCK_NEVER_ISSUES")
        sn.object_closure(self.store, version)
        with self.lock():
            rows = self._rows()
            done = [r for r in rows if r.get("kind") == "version" and r.get("version") == version]
            if done:
                proof = self._proof_of(rows, done[0], "version_proof")
                if proof is None:
                    raise IssuanceError("VERSION_ACCEPTED_UNPROVEN")
                return done[0], proof
            body = self._version_body(rows, version)
            now = self.now()
            if not _t(body["cutoff_utc"]) <= now < _t(body["next_open_utc"]):
                raise IssuanceError("FREEZE_OUTSIDE_WINDOW")
            return self._commit_with_proof(body, "version_proof")

    # ------------------------------------------------------------ formal read
    def verify(self, version: str, *, expected: Mapping[str, str]) -> dict:
        """The version's anchored accepted row, its proof, its receipts' proofs, the derived bindings recomputed from
        the manifest and the manifest's object closure; every expected identity field is required."""
        missing = [k for k in EXPECTED_KEYS if not expected.get(k)]
        if missing:
            raise IssuanceError(f"EXPECTED_INCOMPLETE: {missing}")
        rows = self._rows()
        found = [r for r in rows if r.get("kind") == "version" and r["version"] == version]
        if len(found) != 1:
            raise IssuanceError("VERSION_NOT_ISSUED" if not found else "VERSION_ISSUED_TWICE")
        v = found[0]
        for k in EXPECTED_KEYS:
            if v[k] != expected[k]:
                raise IssuanceError(f"VERSION_FOREIGN: {k}")
        m = self.store.get_json(version)
        if (m.get("decision_day"), m.get("cutoff_utc"), m.get("purpose"), m.get("availability"),
                list(m.get("receipts") or [])) != (v["decision_day"], v["cutoff_utc"], v["purpose"],
                                                   "contemporaneous", v["receipts"]):
            raise IssuanceError("MANIFEST_MISMATCH")
        if v["next_open_utc"] != next_open_utc(v["decision_day"]):
            raise IssuanceError("NEXT_OPEN_MISMATCH")
        self._cycle_row(version, v["decision_day"])
        proof = self._proof_of(rows, v, "version_proof")
        if proof is None:
            raise IssuanceError("VERSION_UNPROVEN")
        if not _t(v["cutoff_utc"]) <= _t(proof["persisted_at"]) < _t(v["next_open_utc"]):
            raise IssuanceError("VERSION_PROOF_OUTSIDE_WINDOW")
        inputs: dict[str, str] = {}
        for r in v["receipts"]:
            rec = self._proven_receipt(rows, r, v["decision_day"], v["cutoff_utc"])
            for c, sha in rec["categories"].items():
                inputs.setdefault(c, sha)
                for e in self.store.get_json(sha).values():
                    self.store.get_bytes(e["sha256"])
        if sn.derived_bindings(self.store, m, inputs) != v["derived"]:
            raise IssuanceError("DERIVED_MISMATCH")
        sn.object_closure(self.store, version)
        return v

    def receipt_categories(self, version: str) -> dict[str, str]:
        """Category -> map digest of the receipts an issued version was frozen from (the SEC map of a formal session
        comes from here, never from a separate configuration field)."""
        rows = self._rows()
        v = next((r for r in rows if r.get("kind") == "version" and r["version"] == version), None)
        if v is None:
            raise IssuanceError("VERSION_NOT_ISSUED")
        out: dict[str, str] = {}
        for r in v["receipts"]:
            rec = next(x for x in rows if x["sha256"] == r)
            out.update(rec["categories"])
        return out

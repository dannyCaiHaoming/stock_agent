"""Live days: one trading day in two phases (design harness-v3-mission.md §2, §11).

Before the cutoff (`capture`, host clock): the forward panel through the decision day, the macro rows, the node file's
bytes, every local archive file's bytes and the SEC URL map are stored as immutable objects; one issuer receipt binds
them by category (panel, regime, nodes, archives, sec) and is proven before the cutoff.

After the cutoff (`ReceiptInputs`): the daily cycle reads only those objects - `fresh_for`, `regime_for`, `nodes_for`
and `archives_for` never touch the network, a cache or a live file - freezes a `contemporaneous` version and asks the
issuer to accept it inside [cutoff, next open). Prices obtained after the cutoff never reach that version. Research
readiness is recomputed from the same objects (`research_readiness`); B, C and D run only when it holds.

Registered difference (implementation audit r1 B4): the first live day's panel history is the receipt's own fetch;
the trusted earlier version (another V3 experiment, anchored) supplies the readiness names of the session before the
start, and the live configuration records it. From the second day on, history is the previous accepted version.
"""

from __future__ import annotations

import json
import zlib
from pathlib import Path
from typing import Any, Mapping, Sequence

from product.arena_v3 import snapshot as sn
from product.arena_v3.store import Store, canonical
from product.harness.data import Panel

ARCHIVE_KINDS = ("estimates", "news", "community")
CATEGORIES = ("panel", "regime", "nodes", "archives", "sec", "reports")


class LiveError(RuntimeError):
    pass


def capture(store: Store, *, panel: Panel, regime_rows: Mapping[str, Any], node_path: Path, node_name: str,
            archive_root: Path, sec_urls: Mapping[str, Mapping[str, Any]],
            sec_report: Mapping[str, Any]) -> dict[str, dict[str, dict]]:
    """Store every raw input of the night; returns the receipt's categories (name -> {key: {"sha256", ...}})."""
    node_raw = Path(node_path).read_bytes()
    archives = {}
    for kind in ARCHIVE_KINDS:
        for p in sn.archive_files(kind, archive_root):
            archives[f"{kind}/{p.name}"] = {"sha256": store.put_bytes(p.read_bytes())}
    return {
        "panel": {"panel.zlib": {"sha256": store.put_bytes(zlib.compress(sn.panel_bytes(panel), 6)),
                                 "last_session": panel.calendar[-1], "fingerprint": panel.fingerprint()}},
        "regime": {"rows.json": {"sha256": store.put_bytes(canonical(dict(regime_rows)))}},
        "nodes": {node_name: {"sha256": store.put_bytes(node_raw), "bytes": len(node_raw)}},
        "archives": archives,
        "sec": {u: dict(v) for u, v in sec_urls.items()},
        # the collection verdict (ready, temporary failures, conflicts) is bound with the bytes it describes
        "reports": {"sec.json": {"sha256": store.put_bytes(canonical(dict(sec_report)))}},
    }


class ReceiptInputs:
    """The daily cycle's inputs for one live day, from its proven receipt only."""

    def __init__(self, store: Store, issuer: Any, receipt_sha: str, day: str):
        self.store, self.day, self.receipt_sha = store, day, receipt_sha
        self.rec = issuer.check_receipt(receipt_sha, day, sn.cutoff_utc(day))     # proven before the cutoff
        missing = [c for c in CATEGORIES if c not in self.rec["categories"]]
        if missing:
            raise LiveError(f"RECEIPT_INCOMPLETE: {missing}")
        self.maps = {c: store.get_json(self.rec["categories"][c]) for c in CATEGORIES}
        self._panel: Panel | None = None

    def fresh_for(self, d: str) -> Panel:
        if d != self.day:
            raise LiveError(f"RECEIPT_DAY: {d} != {self.day}")
        if self._panel is None:
            (entry,) = self.maps["panel"].values()
            p = sn.panel_from_bytes(zlib.decompress(self.store.get_bytes(entry["sha256"])))
            if p.fingerprint() != entry["fingerprint"] or p.calendar[-1] != entry["last_session"]:
                raise LiveError("RECEIPT_PANEL_MISMATCH")
            self._panel = p
        p = self._panel
        return p.truncated(p.index[d]) if d in p.index else p

    def regime_for(self, d: str) -> dict:
        (entry,) = self.maps["regime"].values()
        rows = json.loads(self.store.get_bytes(entry["sha256"]))
        return {k: v for k, v in rows.items() if k <= d}

    def nodes_for(self) -> tuple[list[dict], dict]:
        ((name, entry),) = self.maps["nodes"].items()
        raw = self.store.get_bytes(entry["sha256"])
        nodes = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
        return nodes, {"mode": "detected_at_only", "file": name, "bytes_read": len(raw), "sha256": entry["sha256"],
                       "read_at": self.rec["finished_at"], "receipt": self.receipt_sha}

    def archives_for(self) -> dict[str, list[dict]]:
        out = {}
        for kind in ARCHIVE_KINDS:
            files = {k.split("/", 1)[1].rsplit(".", 1)[0]: self.store.get_bytes(v["sha256"])
                     for k, v in self.maps["archives"].items() if k.startswith(kind + "/")}
            out[kind] = sn.archive_records_from(kind, files)
        return out

    @property
    def sec_report(self) -> dict:
        return json.loads(self.store.get_bytes(self.maps["reports"]["sec.json"]["sha256"]))

    def research_readiness(self, *, pool: Sequence[str], expected_count: int, required_etfs: Sequence[str],
                           structural: Mapping[str, Any]) -> dict[str, Any]:
        """The night's research readiness, recomputed from the receipt's own objects (implementation audit r1 B4):
        the SEC verdict from the bound failure report (never its stored boolean), the ticker map and every mapped
        pool name's submissions, at least one file of each archive, a non-empty node file, the macro row and the
        required ETFs' bars of the day."""
        from product.arena_v2 import regime
        from product.arena_v3.sec import collect as col
        sec = col.map_readiness(self.store, self.maps["sec"], self.sec_report, tickers=pool,
                                expected_count=expected_count, structural=structural)
        problems: list[str] = list(sec["problems"])
        verdict = sec["verdict"]
        records = self.archives_for()
        for kind in ARCHIVE_KINDS:
            if not records.get(kind):                       # files present but holding no parseable record count
                problems.append(f"ARCHIVE_EMPTY: {kind}")
        if not any(e.get("bytes") for e in self.maps["nodes"].values()):
            problems.append("NODES_EMPTY")
        if not regime.complete(self.regime_for(self.day).get(self.day)):
            problems.append(f"REGIME_ROW_MISSING: {self.day}")
        p = self.fresh_for(self.day)
        k = p.index[self.day]

        def bar(tk: str) -> bool:
            a = p.data.get(tk)
            return a is not None and all(float(a[x][k]) > 0 for x in ("o", "c"))  # NaN compares False
        late = [e for e in required_etfs if not bar(e)]
        if late:
            problems.append(f"DAY_BARS_MISSING: {late[:5]}")
        return {"ready": not problems, "problems": problems, "sec": verdict}

    @property
    def sec_urls(self) -> str:
        return self.rec["categories"]["sec"]

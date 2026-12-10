"""Research observation appendix (design harness-v2-daily.md 2.6).

Its own files and hash; every line starts with the label below; it never runs an engine and is not part of the official
code digest. Sources: arena v2 research books and the shadow track of promoted books. Tier labels come from the trusted
snapshot of the same run; with an untrusted snapshot every book is labelled UNTRUSTED_REGISTRY (never `promoted`).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping

LABEL = "研究观察，非正式指令"


def _read(path: Path) -> list[dict]:
    out = []
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                break
    return out


def tiers_from(entries: list[dict] | None, gate_version: str = "harness-gate-v2") -> dict[str, dict] | None:
    """trial -> {"tier": latest dev tier, "current": "promotion" | "demotion" | None} from the trusted snapshot."""
    if entries is None:
        return None
    from product.harness_v2 import gate as gate2
    out: dict[str, dict] = {}
    for e in entries:
        if e["kind"] == "dev_eval" and e.get("gate_version") == gate_version:
            out[e["trial_id"]] = {"tier": e.get("tier") or "dev", "current": None}
    for tid in list(out):
        cur = gate2.current_status(entries, tid, gate_version)
        if cur is not None:
            out[tid]["current"] = cur["kind"]
    return out


def research_label(t: Mapping[str, Any] | None, tid: str | None) -> str:
    """A research book is always labelled research with its dev tier (never `promoted`, hardening D8)."""
    if t is None:
        return "research (unknown)"
    note = {"promotion": f"; trial now promoted, its official book is official-{tid}",
            "demotion": "; trial promoted then demoted"}.get(t.get("current"), "")
    return f"research ({t['tier']}{note})"


def shadow_label(t: Mapping[str, Any] | None) -> str:
    cur = (t or {}).get("current")
    return {"promotion": "promoted (shadow track)", "demotion": "demoted (shadow track stopped)"}.get(
        cur, "not promoted (shadow track)")


def _section(name: str, ledger: Path, day: str, tier: str) -> dict[str, Any] | None:
    days = [r for r in _read(ledger / "days.jsonl") if r.get("day", "") <= day]
    book = json.loads((ledger / "book.json").read_text()) if (ledger / "book.json").exists() else {}
    if not days:
        return {"label": LABEL, "book": name, "trial_id": book.get("trial_id"), "sleeve": book.get("sleeve"),
                "status": tier, "note": "影子轨本日无记录"}
    last = days[-1]
    acts = [a for a in _read(ledger / "actions.jsonl") if a.get("decision_day") == last["day"]]
    vets = [v for v in _read(ledger / "vetoes.jsonl") if v.get("decision_day") == last["day"]]
    diffs = []
    for a in acts:
        if a.get("status") == "DECIDED" and a.get("action") != a.get("default"):
            diffs.append({"label": LABEL, "position_id": a["position_id"], "ticker": a.get("ticker"),
                          "rule_track": a.get("default"), "shadow_track": a["action"], "triggers": a.get("triggers"),
                          "input_sha256": a.get("input_sha256")})
    pend = {o["signal_id"]: o for o in last["official"].get("pending", [])}
    for v in vets:
        if v.get("status") == "DECIDED" and v.get("decision") == "VETO":
            o = pend.get(v["signal_id"], {})
            diffs.append({"label": LABEL, "position_id": v["signal_id"], "ticker": o.get("ticker"),
                          "rule_track": "BUY" if o.get("side", 1) > 0 else "SHORT", "shadow_track": "VETO",
                          "triggers": ["ENTRY_VETO"], "input_sha256": v.get("input_sha256")})
    o, s = last["official"]["equity"], last["shadow"]["equity"]
    return {"label": LABEL, "book": name, "trial_id": book.get("trial_id"), "sleeve": book.get("sleeve"),
            "status": tier, "last_day": last["day"], "rule_equity": o, "shadow_equity": s,
            "shadow_minus_rule": round(s - o, 2),
            "missed": sum(a.get("status") == "MISSED" for a in _read(ledger / "actions.jsonl")) +
            sum(v.get("status") == "MISSED" for v in _read(ledger / "vetoes.jsonl")),
            "void_or_late": sum(bool(a.get("late")) for a in _read(ledger / "actions.jsonl")) +
            sum(bool(v.get("late")) for v in _read(ledger / "vetoes.jsonl")) +
            int((last["shadow"].get("notes") or {}).get("ACTION_INCOMPLETE", 0)),
            "rule_track_pending": [f"{'BUY' if x['side'] > 0 else 'SHORT'} {x['ticker']}" for x in
                                   last["official"].get("pending", [])],
            "differences": diffs}


def build(day: str, arena_dir: Path, tiers: Mapping[str, str] | None) -> dict[str, Any]:
    books = []
    for d in sorted(arena_dir.glob("research-*")):
        if (d / "book.json").exists():
            tid = json.loads((d / "book.json").read_text()).get("trial_id")
            tier = "UNTRUSTED_REGISTRY" if tiers is None else research_label(tiers.get(tid), tid)
            books.append(_section(d.name, d, day, tier))
    for d in sorted(arena_dir.glob("official-*")):
        sh = d / "shadow"
        if (sh / "days.jsonl").exists() or (sh / "book.json").exists():
            tid = d.name.removeprefix("official-")
            tier = "UNTRUSTED_REGISTRY" if tiers is None else shadow_label(tiers.get(tid))
            sec = _section(d.name + "/shadow", sh, day, tier)
            if sec is not None:
                sec["trial_id"] = sec.get("trial_id") or tid
                books.append(sec)
    doc = {"label": LABEL, "decision_day": day, "books": books}
    doc["appendix_sha256"] = sha(doc)
    return doc


def sha(doc: Mapping[str, Any]) -> str:
    body = {k: v for k, v in doc.items() if k != "appendix_sha256"}
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def render_md(doc: Mapping[str, Any]) -> str:
    lines = [f"# {LABEL}：研究观察附录 — {doc['decision_day']}", "", f"{LABEL}：本附录不是清单的一部分，不构成任何操作指令。", ""]
    if not doc["books"]:
        lines.append(f"{LABEL}：没有研究账。")
    for b in doc["books"]:
        lines.append(f"{LABEL}：{b['book']}（{b.get('trial_id')}，Sleeve {b.get('sleeve')}，状态 {b['status']}）"
                     + (f"：{b['note']}" if b.get("note") else
                        f"：截至 {b['last_day']} 规则轨净值 {b['rule_equity']}、影子轨 {b['shadow_equity']}、"
                        f"差 {b['shadow_minus_rule']}、漏跑 {b['missed']}、作废或迟到 {b['void_or_late']}；规则轨待执行 {b['rule_track_pending']}"))
        for x in b.get("differences", []):
            lines.append(f"{LABEL}：差异 {x['ticker']}（{x['position_id']}）规则轨 {x['rule_track']} → 影子轨 "
                         f"{x['shadow_track']}，触发 {x['triggers']}，输入 {str(x['input_sha256'])[:12]}")
    lines += ["", f"appendix_sha256: {doc['appendix_sha256']}"]
    return "\n".join(lines) + "\n"


def summary_line(doc: Mapping[str, Any]) -> str:
    n = sum(len(b.get("differences", [])) for b in doc["books"])
    return f"{LABEL}：另见 research-appendix.md（{len(doc['books'])} 个研究账，{n} 条差异；不含在上面的清单与哈希内）。"

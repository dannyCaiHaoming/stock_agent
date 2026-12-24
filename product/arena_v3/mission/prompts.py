"""Rendered system prompts (design harness-v3-mission.md §6): one common template with exactly one replaceable method
section. The registration records every component's digest and the concatenation order, so an offline byte diff can
show that C and D differ only in the method section."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1] / "prompts"
PLACEHOLDER = "{{METHOD}}"
ROUTES = ("B", "C", "D")


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def render(route: str) -> dict[str, Any]:
    if route not in ROUTES:
        raise ValueError(f"ROUTE_INVALID: {route}")
    common = (ROOT / "common.md").read_bytes()
    if common.count(PLACEHOLDER.encode()) != 1:
        raise ValueError("TEMPLATE_PLACEHOLDER: exactly one method section")
    head, tail = common.split(PLACEHOLDER.encode())
    method = (ROOT / f"method_{route}.md").read_bytes().rstrip(b"\n")
    text = head + method + tail
    reg = {"route": route, "sha256": _sha(text), "template_sha256": _sha(common), "method_sha256": _sha(method),
           "order": ["common.md[:METHOD]", f"method_{route}.md", "common.md[METHOD:]"],
           "head_sha256": _sha(head), "tail_sha256": _sha(tail), "bytes": len(text)}
    if route == "C":
        src = (ROOT / "sources_C.json").read_bytes()
        reg["sources_sha256"] = _sha(src)
        reg["sources"] = [{k: s[k] for k in ("skill", "path", "sha256")} for s in json.loads(src)["sources"]]
    return {"text": text.decode("utf-8"), "registration": reg}


def diff_only_in_method(a: str, b: str) -> bool:
    """True when two rendered prompts share the template's head and tail byte for byte."""
    ra, rb = render(a), render(b)
    ta, tb = ra["text"].encode(), rb["text"].encode()
    head = ra["registration"]["head_sha256"] == rb["registration"]["head_sha256"]
    tail = ra["registration"]["tail_sha256"] == rb["registration"]["tail_sha256"]
    common = (ROOT / "common.md").read_bytes()
    h, t = common.split(PLACEHOLDER.encode())
    return head and tail and ta.startswith(h) and tb.startswith(h) and ta.endswith(t) and tb.endswith(t)

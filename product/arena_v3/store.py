"""Immutable content-addressed object store (sha256 ids, write-once, verified on read)."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any

_ID = re.compile(r"[0-9a-f]{64}")


class StoreError(RuntimeError):
    """Store failure; message starts with a STORE_* code."""


def canonical(obj: Any) -> bytes:
    """Canonical JSON bytes (sorted keys, compact, UTF-8, no NaN)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def sha256_hex(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class Store:
    """Objects live at root/objects/<sha[:2]>/<sha>; never overwritten."""

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    def path(self, sha: str) -> Path:
        if not isinstance(sha, str) or not _ID.fullmatch(sha):
            raise StoreError(f"STORE_BAD_ID: {sha!r}")
        return self.root / "objects" / sha[:2] / sha

    def has(self, sha: str) -> bool:
        return self.path(sha).is_file()

    def put_bytes(self, raw: bytes) -> str:
        sha = sha256_hex(raw)
        p = self.path(sha)
        if p.exists():
            self.get_bytes(sha)  # verifies; raises STORE_CORRUPT, never overwrites
            return sha
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(f".{sha}.{os.getpid()}.tmp")
        try:
            with open(tmp, "wb") as f:
                f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, p)
        finally:
            if tmp.exists():
                tmp.unlink()
        os.chmod(p, 0o444)
        return sha

    def put_json(self, obj: Any) -> str:
        return self.put_bytes(canonical(obj))

    def get_bytes(self, sha: str) -> bytes:
        p = self.path(sha)
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raise StoreError(f"STORE_MISSING: {sha}") from None
        if sha256_hex(raw) != sha:
            raise StoreError(f"STORE_CORRUPT: {sha}")
        return raw

    def get_json(self, sha: str) -> Any:
        return json.loads(self.get_bytes(sha).decode("utf-8"))

"""Holdout pool, secret, encryption and trusted anchor (frozen, Gatekeeper side). Design: harness-core.md 4.3, 3.9.

Everything private lives in .local/harness/holdout/ (secret.key 0600; AES-GCM blobs; anchor.json). Commands that
build or read it print counts only. The commit file in the repository holds only hashes and totals.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO = Path(__file__).resolve().parents[2]
HOLDOUT_DIR = REPO / ".local" / "harness" / "holdout"
COMMIT_PATH = REPO / "evals" / "harness" / "universes" / "holdout-v1.commit.json"
VERSION = "holdout-v1"
PURPOSES = ("sample", "slice", "alias", "member", "anchor", "aes", "alloc")
SECRET_NAME = "secret" + ".key"


def secret_present(directory: Path | None = None) -> bool:
    return ((directory or HOLDOUT_DIR) / SECRET_NAME).exists()


class HoldoutError(RuntimeError):
    pass


class Secret:
    def __init__(self, raw: bytes):
        if len(raw) != 32:
            raise HoldoutError("SECRET_INVALID")
        self.raw = raw

    @classmethod
    def load(cls, directory: Path | None = None) -> "Secret":
        path = (directory or HOLDOUT_DIR) / SECRET_NAME
        if not path.exists():
            raise HoldoutError("SECRET_MISSING")
        return cls(path.read_bytes())

    @classmethod
    def create(cls, directory: Path | None = None) -> "Secret":
        directory = directory or HOLDOUT_DIR
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        path = directory / SECRET_NAME
        if path.exists():
            raise HoldoutError("SECRET_EXISTS")
        raw = os.urandom(32)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        return cls(raw)

    def mac(self, purpose: str, text: str) -> str:
        if purpose not in PURPOSES:
            raise HoldoutError(f"PURPOSE: {purpose}")
        return hmac.new(self.raw, f"{VERSION}:{purpose}:{text}".encode(), hashlib.sha256).hexdigest()

    def key(self, purpose: str) -> bytes:
        return hmac.new(self.raw, f"{VERSION}:{purpose}:key".encode(), hashlib.sha256).digest()

    def commitment(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()


def encrypt(secret: Secret, plaintext: bytes, label: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = os.urandom(12)
    return nonce + AESGCM(secret.key("aes")).encrypt(nonce, plaintext, f"{VERSION}:{label}".encode())


def decrypt(secret: Secret, blob: bytes, label: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    try:
        return AESGCM(secret.key("aes")).decrypt(blob[:12], blob[12:], f"{VERSION}:{label}".encode())
    except Exception as exc:  # noqa: BLE001 - InvalidTag
        raise HoldoutError("DECRYPT_FAILED") from exc


def write_private(directory: Path, name: str, secret: Secret, payload: bytes) -> None:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / name
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(encrypt(secret, payload, name))
    tmp.replace(path)


def read_private(directory: Path, name: str, secret: Secret) -> bytes:
    path = directory / name
    if not path.exists():
        raise HoldoutError(f"MISSING: {name}")
    return decrypt(secret, path.read_bytes(), name)


# ---------------------------------------------------------------- trusted anchor

class FileAnchor:
    """(seq, line hash) of the registry head, HMAC-signed. check() refuses a registry that no longer contains the
    anchored line (tail deleted or rewritten); a registry longer than the anchor with an intact chain is fine (an
    append interrupted before the anchor write) and the next update moves the anchor forward only."""

    def __init__(self, secret: Secret, directory: Path | None = None):
        self.secret, self.path = secret, (directory or HOLDOUT_DIR) / "anchor.json"

    def _sign(self, seq: int, sha: str) -> str:
        return self.secret.mac("anchor", f"{seq}|{sha}")

    def read(self) -> tuple[int, str] | None:
        if not self.path.exists():
            return None
        d = json.loads(self.path.read_text())
        if not hmac.compare_digest(d.get("mac", ""), self._sign(int(d["seq"]), str(d["sha256"]))):
            raise HoldoutError("ANCHOR_MISMATCH: signature")
        return int(d["seq"]), str(d["sha256"])

    def check(self, lines: list[bytes]) -> None:
        cur = self.read()
        if cur is None:
            raise HoldoutError("ANCHOR_MISSING")
        seq, sha = cur
        if seq == 0:
            return
        if len(lines) < seq or hashlib.sha256(lines[seq - 1]).hexdigest() != sha:
            raise HoldoutError("ANCHOR_MISMATCH: registry lost or rewrote anchored line")

    def update(self, seq: int, line_sha256: str) -> None:
        cur = self.read()
        if cur is not None and seq < cur[0]:
            raise HoldoutError("ANCHOR_BACKWARD")
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"seq": seq, "sha256": line_sha256, "mac": self._sign(seq, line_sha256)}))
        tmp.replace(self.path)

    def initialise(self, lines: list[bytes]) -> None:
        if self.path.exists():
            raise HoldoutError("ANCHOR_EXISTS")
        seq = len(lines)
        self.update(seq, hashlib.sha256(lines[-1]).hexdigest() if lines else "0" * 64)


def registry_anchor(directory: Path | None = None) -> FileAnchor | None:
    """The anchor when the holdout secret exists on this machine, else None (clean checkout, tests)."""
    directory = directory or HOLDOUT_DIR
    if not secret_present(directory):
        return None
    return FileAnchor(Secret.load(directory), directory)


# ---------------------------------------------------------------- sampling

def quota(n: int, fraction: float) -> int:
    q = int(fraction * n + 0.5)
    return max(1, q) if n >= 2 else 0


def sample(frame: list[Mapping[str, Any]], secret: Secret, fraction: float) -> dict[str, list[dict[str, Any]]]:
    """Stratified HMAC sample of issuers; holdout split into halves A and B; the rest is the reservoir."""
    by = defaultdict(list)
    for f in frame:
        by[f["stratum"]].append(dict(f))
    holdout, reservoir = [], []
    for stratum, members in sorted(by.items()):
        members.sort(key=lambda f: secret.mac("sample", str(f["cik"])))
        q = quota(len(members), fraction)
        chosen, rest = members[:q], members[q:]
        chosen.sort(key=lambda f: secret.mac("slice", str(f["cik"])))
        half = int(len(chosen) / 2 + 0.5)
        for k, f in enumerate(chosen):
            f["slice"] = "A" if k < half else "B"
            f["alias"] = "H" + secret.mac("alias", str(f["cik"]))[:10].upper()
        holdout += chosen
        reservoir += rest
    return {"holdout": sorted(holdout, key=lambda f: f["cik"]), "reservoir": sorted(reservoir, key=lambda f: f["cik"])}


def list_sha(rows: Iterable[Mapping[str, Any]]) -> str:
    return hashlib.sha256("\n".join(str(r["cik"]) for r in sorted(rows, key=lambda r: r["cik"])).encode()).hexdigest()


def member_set(rows: Iterable[Mapping[str, Any]], secret: Secret) -> list[str]:
    return sorted(secret.mac("member", str(r["cik"])) for r in rows)


def commit_record(secret: Secret, parts: Mapping[str, list], frame_sha: str, data_end: str,
                  quality: Mapping[str, Any]) -> dict[str, Any]:
    h = parts["holdout"]
    return {"version": VERSION, "secret_sha256": secret.commitment(), "holdout_sha256": list_sha(h),
            "total": len(h), "slice_A": sum(1 for r in h if r["slice"] == "A"),
            "slice_B": sum(1 for r in h if r["slice"] == "B"), "member_hmacs": member_set(h, secret),
            "frame_sha256": frame_sha, "built_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "data_end": data_end, "quality": dict(quality)}


def zero_overlap(dev_ciks: Iterable[int], commit: Mapping[str, Any], secret: Secret) -> list[str]:
    """Member HMACs of dev issuers that are in the holdout commitment (must be empty)."""
    members = set(commit["member_hmacs"])
    return sorted(m for m in (secret.mac("member", str(c)) for c in dev_ciks) if m in members)


def clean_tmp_cache(directory: Path | None = None) -> None:
    tmp = (directory or HOLDOUT_DIR) / "tmp-cache"
    if tmp.exists():
        shutil.rmtree(tmp)

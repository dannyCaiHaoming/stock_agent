"""Registered names without prices (design harness-v3-mission.md §9.1).

A name of the registered pool that the frozen inputs of the registered strategies never held (TECH: the dev panel of
the registered fingerprint lacks it) is left out of every V3 forward panel before anything is fetched for it, so the
forward universe equals the frozen one whatever the provider answers. Eligibility is decided by machine conditions
only (design audit r1 B3, A6): both registered strategies share one panel fingerprint, it is the frozen inputs' own,
the name is in the pool, and the frozen panel holds no prices for it. The reasons in the registry are for audit.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping

from product.arena_v3.store import sha256_hex

REGISTRY = Path(__file__).with_name("unavailable.json")
SCHEMA = "v3_unavailable/v1"


class UnavailableError(RuntimeError):
    pass


def load(path: Path | None = None) -> dict[str, Any]:
    """The registry and the digest of its bytes."""
    raw = Path(path or REGISTRY).read_bytes()
    body = json.loads(raw)
    if body.get("schema") != SCHEMA or not isinstance(body.get("names"), dict):
        raise UnavailableError("UNAVAILABLE_SCHEMA")
    names = {str(t).upper(): dict(v) for t, v in body["names"].items()}
    if any(not v.get("reason") for v in names.values()):
        raise UnavailableError("UNAVAILABLE_REASON_MISSING")
    return {"names": names, "sha256": sha256_hex(raw)}


def verify(registry: Mapping[str, Any], *, pool: Iterable[str], frozen_names: Iterable[str], frozen_fingerprint: str,
           registered_fingerprints: Mapping[str, str]) -> dict[str, Any]:
    """`U` with its reasons and the registry digest, or a refusal: the registered strategies' fingerprints must be one
    and equal the frozen inputs' combined fingerprint; every name must be in the pool and absent from the frozen
    panel's priced names."""
    fps = set(registered_fingerprints.values())
    if not registered_fingerprints or len(fps) != 1 or frozen_fingerprint not in fps:
        raise UnavailableError(f"UNAVAILABLE_FINGERPRINT: registered {sorted(map(str, fps))} vs frozen "
                               f"{frozen_fingerprint}")
    names = set(registry["names"])
    outside = sorted(names - {str(t).upper() for t in pool})
    if outside:
        raise UnavailableError(f"UNAVAILABLE_NOT_IN_POOL: {outside}")
    present = sorted(names & {str(t).upper() for t in frozen_names})
    if present:
        raise UnavailableError(f"UNAVAILABLE_NOT_ABSENT_IN_FROZEN_PANEL: {present}")
    return {"names": sorted(names), "reasons": {t: registry["names"][t]["reason"] for t in sorted(names)},
            "registry_sha256": registry["sha256"]}


def effective_pool(pool: Mapping[str, str], names: Iterable[str]) -> dict[str, str]:
    """`P - U`: the names V3 fetches prices and filings for, checks for completeness and offers to the Mission."""
    drop = {str(t).upper() for t in names}
    return {t: s for t, s in pool.items() if str(t).upper() not in drop}


def without(names: Iterable[str], drop: Iterable[str]) -> list[str]:
    """A readiness list without `U` (the live baseline taken from another experiment; design audit r1 B3)."""
    d = {str(t).upper() for t in drop}
    return [t for t in names if str(t).upper() not in d]

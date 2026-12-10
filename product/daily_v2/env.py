"""Production wiring of the v2 daily list (ledger code, design harness-v2-hardening.md D2): which engine factory,
configuration, pool and data sources feed the official accounts. Kept out of the entry script so a change to this
wiring changes the ledger code digest and stops a book instead of silently changing its inputs."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
CONFIG = REPO / ".local" / "daily-config.json"            # nominal account size; never committed


def production_env(now=None):
    from product.arena_v2 import regime
    from product.daily_v2 import binding as bd2, official as off2, run as run2
    from product.harness import gatekeeper as g1
    from product.harness_v2 import gatekeeper as g2
    from product.harness_v2.runner import decider_factory
    cfg = g2.load_config()

    def load(strategy_dir: str):
        return g2.read_strategy(g2.strategy_dir(strategy_dir))

    def cache(tid: str) -> Path:
        return REPO / ".local" / "runs" / f"harness-daily-v2-official-{tid}"
    nominal = json.loads(CONFIG.read_text()) if CONFIG.exists() else {}
    return run2.Env(cfg=cfg, now=now or (lambda: datetime.now(UTC)), snapshot=bd2.trusted_snapshot,
                    frozen_inputs=bd2.frozen_inputs, impl_sha=g2.impl_sha, load_strategy=load, pool=g1.dev_pool(),
                    panel_for=lambda tid, d: off2.forward_panel(d, cfg, cache(tid) / "panels"),
                    regime_for=lambda tid, d: regime.rows_through(d, cache(tid) / "regime"),
                    decider_factory=decider_factory(True), nominal=nominal)

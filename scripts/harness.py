"""Harness command line (design: fucxxx-codex-spec/designs/harness-core.md section 3.11).

Researcher:   register <strategy dir> --reason TEXT [--parent T0001] [--attribution T0001]
              dev-eval <strategy dir>
              trials
              show <T0001>
Gatekeeper:   build-holdout | record-review <T0001> --report .local/runs/<id>/astra-audit.md
              seal <evals/harness/strategies/batches/<name>.json> | gate <batch no>
              allocate-dev --stratum S --n K | verify | freeze-rules --report R [--user-ruling U] | freeze-impl --report R [--also-report R2]
Run as: .venv/bin/python -I scripts/harness.py <command> ...   (outputs: stdout; artifacts: .local/runs/harness-*)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from product.harness import gatekeeper as gk  # noqa: E402
from product.harness.harness_eval import load_config  # noqa: E402
from product.harness.holdout import HoldoutError  # noqa: E402
from product.harness.registry import RegistryError  # noqa: E402
from product.harness.runner import RunnerError  # noqa: E402
from product.harness.spec import SpecError  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="harness")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("register")
    p.add_argument("strategy")
    p.add_argument("--reason", required=True)
    p.add_argument("--parent")
    p.add_argument("--attribution")
    p = sub.add_parser("dev-eval")
    p.add_argument("strategy")
    sub.add_parser("trials")
    p = sub.add_parser("show")
    p.add_argument("trial")
    sub.add_parser("build-holdout")
    p = sub.add_parser("record-review")
    p.add_argument("trial")
    p.add_argument("--report", required=True)
    p = sub.add_parser("seal")
    p.add_argument("batch_file")
    p = sub.add_parser("gate")
    p.add_argument("batch_no", type=int)
    p = sub.add_parser("allocate-dev")
    p.add_argument("--stratum", required=True)
    p.add_argument("--n", type=int, required=True)
    sub.add_parser("verify")
    p = sub.add_parser("freeze-rules")
    p.add_argument("--report", required=True)
    p.add_argument("--user-ruling", default=None)
    p = sub.add_parser("freeze-impl")
    p.add_argument("--report", required=True)
    p.add_argument("--also-report", action="append", default=[])
    a = ap.parse_args(argv)
    cfg = load_config()
    try:
        if a.cmd == "register":
            print(json.dumps(gk.register(a.strategy, a.reason, a.parent, a.attribution, cfg), ensure_ascii=False))
        elif a.cmd == "dev-eval":
            gk.dev_eval(a.strategy, cfg)
        elif a.cmd == "trials":
            print(json.dumps(gk.trials(cfg)))
        elif a.cmd == "show":
            print(gk.show(a.trial))
        elif a.cmd == "build-holdout":
            print(json.dumps(gk.build_holdout(cfg)))
        elif a.cmd == "record-review":
            print(json.dumps(gk.record_review(a.trial, a.report, cfg)))
        elif a.cmd == "seal":
            print(json.dumps(gk.seal(a.batch_file, cfg)))
        elif a.cmd == "gate":
            gk.gate(a.batch_no, cfg)
        elif a.cmd == "allocate-dev":
            print(json.dumps(gk.allocate_dev(a.stratum, a.n, cfg)))
        elif a.cmd == "freeze-rules":
            print(json.dumps(gk.freeze_rules(a.report, a.user_ruling)))
        elif a.cmd == "freeze-impl":
            print(json.dumps(gk.freeze_impl(a.report, cfg, a.also_report)))
        elif a.cmd == "verify":
            rep = gk.verify(cfg)
            print(json.dumps(rep, indent=1, ensure_ascii=False))
            return 0 if rep["ok"] else 1
    except (gk.GateError, SpecError, RegistryError, HoldoutError, RunnerError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Harness v2 command line (design: fucxxx-codex-spec/designs/harness-v2-core.md section 3.10).

Researcher:   register <evals/harness/strategies-v2/<dir>> --reason TEXT [--parent T0001] [--attribution T0001]
              dev-eval <dir> | trials | show <T0001>
Gatekeeper:   transfer-holdout | record-review <T> --report .local/runs/<id>/astra-audit.md
              seal <evals/harness/strategies-v2/batches/<name>.json> | gate <batch no> | demote <T> --reason TEXT
              verify | freeze-rules --report R [--user-ruling U] | freeze-impl --report R --audited-version V | baseline <T0013|T0020>
Run as: .venv/bin/python -I scripts/harness-v2.py <command> ...   (outputs: stdout; artifacts: .local/runs/harness-v2-*)
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from product.harness.holdout import HoldoutError  # noqa: E402
from product.harness.registry import RegistryError  # noqa: E402
from product.harness.runner import RunnerError  # noqa: E402
from product.harness.spec import SpecError  # noqa: E402
from product.harness_v2 import gatekeeper as gk  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="harness-v2")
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
    sub.add_parser("transfer-holdout")
    p = sub.add_parser("record-review")
    p.add_argument("trial")
    p.add_argument("--report", required=True)
    p.add_argument("--reviewer", default="gpt-6.2-astra")
    p = sub.add_parser("seal")
    p.add_argument("batch_file")
    p = sub.add_parser("gate")
    p.add_argument("batch_no", type=int)
    p = sub.add_parser("demote")
    p.add_argument("trial")
    p.add_argument("--reason", required=True)
    sub.add_parser("verify")
    p = sub.add_parser("freeze-rules")
    p.add_argument("--report", required=True)
    p.add_argument("--user-ruling", default=None)
    p = sub.add_parser("freeze-impl")
    p.add_argument("--report", required=True)
    p.add_argument("--audited-version", required=True)
    p = sub.add_parser("baseline")
    p.add_argument("trial")
    a = ap.parse_args(argv)
    cfg = gk.load_config()
    try:
        if a.cmd == "register":
            print(json.dumps(gk.register(a.strategy, a.reason, a.parent, a.attribution, cfg), ensure_ascii=False))
        elif a.cmd == "dev-eval":
            gk.dev_eval(a.strategy, cfg)
        elif a.cmd == "trials":
            print(json.dumps(gk.trials(cfg)))
        elif a.cmd == "show":
            print(gk.show(a.trial))
        elif a.cmd == "transfer-holdout":
            print(json.dumps(gk.transfer_holdout(cfg)))
        elif a.cmd == "record-review":
            print(json.dumps(gk.record_review(a.trial, a.report, cfg, a.reviewer)))
        elif a.cmd == "seal":
            print(json.dumps(gk.seal(a.batch_file, cfg)))
        elif a.cmd == "gate":
            gk.gate(a.batch_no, cfg)
        elif a.cmd == "demote":
            print(json.dumps(gk.demote(a.trial, a.reason, cfg)))
        elif a.cmd == "verify":
            rep = gk.verify(cfg)
            print(json.dumps(rep, indent=1, ensure_ascii=False, default=str))
            return 0 if rep["ok"] else 1
        elif a.cmd == "freeze-rules":
            print(json.dumps(gk.freeze_rules(a.report, a.user_ruling)))
        elif a.cmd == "freeze-impl":
            print(json.dumps(gk.freeze_impl(a.report, cfg, a.audited_version)))
        elif a.cmd == "baseline":
            out = gk.baseline(a.trial, cfg)
            print(json.dumps({k: v for k, v in out.items() if k != "result"}, indent=1))
    except (gk.GateError, SpecError, RegistryError, HoldoutError, RunnerError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

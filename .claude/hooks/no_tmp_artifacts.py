"""PreToolUse hook: run artifacts go to .local/runs/<run-id>/, never /tmp.

Blocks Bash commands and Write/Edit paths that name a literal /tmp location (exit 2 = block and tell the model why).
The harness's own task-output directory (/tmp/claude-*, /private/tmp/claude-*) is allowed. Reading a /tmp file
with the Read tool is not affected. Evidence for the rule: fucxxx-codex-spec/evidence/context-audit.md.
"""

import json
import re
import sys

TMP = re.compile(r"(?<![\w.~$-])/(?:private/)?tmp(?=/|\s|$|[\"'`;)|&>])(?!/claude-)")


def offending(event: dict) -> str | None:
    tool_input = event.get("tool_input") or {}
    for key in ("command", "file_path", "notebook_path"):
        value = tool_input.get(key)
        if isinstance(value, str) and TMP.search(value):
            return value
    return None


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    if offending(event):
        print("运行产物与临时文件只写 .local/runs/<run-id>/（需要临时目录时用 "
              "mktemp -d .local/runs/<run-id>.XXXX），不写 /tmp。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

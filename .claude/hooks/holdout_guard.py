"""PreToolUse hook: no tool call may touch the holdout pool's private directory (design harness-core.md 3.10).

Blocks (exit 2) any Bash command, file path, glob pattern or search path that names the private directory
(.local/harness/holdout, any letter case, with ./ or repeated slashes), secret.key, or .local/harness itself (other
than its panels/, frame-source/ and locks/ subdirectories, so wildcards cannot reach the private one), except an exact
Gatekeeper command on a single line: `.venv/bin/python -I scripts/harness.py <build-holdout|seal|gate|verify|
allocate-dev|record-review> ...` with no shell operators. Second line of defence behind the Researcher session
permissions (whose Bash whitelist is the first); applies to every Claude Code session in this project.
"""

import json
import os
import re
import sys

SEP = r"[/\\]+(?:\.[/\\]+)*"          # one or more slashes, optionally with ./ segments
PRIVATE = re.compile(r"harness" + SEP + r"holdout(?![\w.-])|secret\.key", re.I)   # not product/harness/holdout.py
HARNESS_DIR = re.compile(r"\.local" + SEP + r"harness(?!" + SEP + r"(?:panels|frame-source|locks)(?:[/\\]|\b))",
                         re.I)
GATEKEEPER = re.compile(r"^[ \t]*\.venv/bin/python -I scripts/harness\.py "
                        r"(build-holdout|seal|gate|verify|allocate-dev|record-review)([ \t][^;|&<>`$\r\n]*)?$")
SHELL_OPS = re.compile(r"[;|&<>`\r\n]|\$\(")
FILE_GLOB_WORDS = re.compile(r"holdout|secret", re.I)


def _norm(path: str) -> str:
    return os.path.normpath(path.replace("\\", "/")) if path else path


def _touches(value: str) -> bool:
    if PRIVATE.search(value) or HARNESS_DIR.search(value):
        return True
    # each word normalised too, so .local/harness/panels/../holdout cannot pass as a panels path
    return any(PRIVATE.search(_norm(w)) or HARNESS_DIR.search(_norm(w))
               for w in re.split(r"[\s'\"=:,;|&<>()`]+", value) if ".." in w)


def offending(event: dict) -> bool:
    tool = event.get("tool_name") or ""
    tool_input = event.get("tool_input") or {}
    for key in ("command", "file_path", "notebook_path", "path", "pattern", "glob"):
        value = tool_input.get(key)
        if not isinstance(value, str):
            continue
        if key == "command":
            if GATEKEEPER.match(value) and not SHELL_OPS.search(value):
                continue
            if _touches(value):
                return True
        elif key in ("file_path", "notebook_path", "path"):
            norm = _norm(value)
            if _touches(value) or _touches(norm) or re.search(r"(^|/)\.local$", norm, re.I):
                return True
        elif key == "glob" or (key == "pattern" and tool == "Glob"):
            # file-name globs: no wildcard route to the private files (Grep's `pattern` is a content regex)
            if _touches(value) or FILE_GLOB_WORDS.search(value):
                return True
    return False


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except json.JSONDecodeError:
        return 0
    if offending(event):
        print("盲测池私有目录只能由 Gatekeeper 命令访问（.venv/bin/python -I scripts/harness.py "
              "build-holdout|seal|gate|verify|allocate-dev|record-review），其他工具调用一律拒绝。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())

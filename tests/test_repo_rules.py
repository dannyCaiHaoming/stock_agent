"""Repository rules that used to live only as prose in AGENTS.md, now checked mechanically.

Each test names the rule it replaces. When one fails, fix the code or record the exception here; do not
add a sentence to AGENTS.md instead.
"""

from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SKILLS = REPO / "product" / "skills"
VENDOR_SKILL_PREFIX = "moomoo-"  # vendored verbatim, see product/vendor/moomoo-skills.md

# Tools without `as_of`: pure calculators, local ledger/report reads and writes, health check.
# A new data tool must take `as_of` (and be @point_in_time) or be @current_only; anything else goes here.
NOT_TIME_BOUND = {
    "ping", "valuation_multiples", "financial_ratios", "percent_change", "ratio", "scenario_value",
    "probability_weighted_value", "implied_assumption", "size_trade_plan",
    "get_prior_trade_decision", "get_trade_plan", "list_trade_plans",
}


def _registered_tools() -> dict[str, dict]:
    tree = ast.parse((REPO / "product" / "mcp" / "server.py").read_text())
    tools = {}
    for node in tree.body:
        if not isinstance(node, ast.FunctionDef):
            continue
        decorators = [ast.unparse(d) for d in node.decorator_list]
        tool = [d for d in decorators if d.startswith("server.tool")]
        if tool:
            params = {a.arg for a in node.args.args + node.args.kwonlyargs}
            tools[node.name] = {"decorators": set(decorators), "params": params,
                                "local_write": "LOCAL_WRITE" in tool[0]}
    return tools


def _git(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True)


def _frontmatter(path: Path) -> dict[str, str]:
    text = path.read_text()
    if not text.startswith("---\n"):
        return {}
    block = text[4:text.index("\n---", 4)]
    fields, key = {}, None
    for line in block.splitlines():
        match = re.match(r"([A-Za-z_-]+):\s*(.*)", line)
        if match and not line.startswith(" "):
            key = match.group(1)
            fields[key] = match.group(2).strip()
        elif key:
            fields[key] += " " + line.strip()
    return fields


def _agent_facing_docs() -> list[Path]:
    docs = [REPO / "AGENTS.md", REPO / "CLAUDE.md", REPO / "README.md"]
    docs += sorted((REPO / ".claude" / "agents").glob("*.md"))
    docs += sorted((REPO / ".codex" / "agents").glob("*.toml"))
    docs += sorted(SKILLS.glob("*/**/*.md"))
    docs += sorted((REPO / "product" / "references").glob("**/*.md"))
    docs += [p for p in (REPO / "fucxxx-codex-spec" / "handoff.md", REPO / "fucxxx-codex-spec" / "design.md",
                         REPO / "docs" / "roadmap.md") if p.exists()]
    return [p for p in docs if p.exists()]


class SkillsAreWellFormed(unittest.TestCase):
    """Replaces: “Skills 经 .claude/skills、.agents/skills 符号链接暴露给两个宿主”."""

    def test_both_hosts_link_to_product_skills(self):
        for link in (REPO / ".claude" / "skills", REPO / ".agents" / "skills"):
            self.assertTrue(link.is_symlink(), link)
            self.assertEqual(link.resolve(), SKILLS.resolve(), link)

    def test_frontmatter_name_matches_directory_and_description_fits(self):
        for path in sorted(SKILLS.glob("*/SKILL.md")):
            with self.subTest(skill=path.parent.name):
                fields = _frontmatter(path)
                self.assertEqual(fields.get("name"), path.parent.name)
                self.assertRegex(fields["name"], r"^[a-z0-9-]{1,64}$")
                description = fields.get("description", "")
                self.assertTrue(description, "description is what both hosts load into every session")
                self.assertLessEqual(len(description), 1024)

    def test_pending_skills_are_not_exposed(self):
        exposed = {p.name for p in SKILLS.iterdir() if p.is_dir()}
        pending = {p.name for p in (REPO / "product" / "skills-pending").iterdir() if p.is_dir()}
        self.assertFalse(exposed & pending)


class DocsReferenceRealThings(unittest.TestCase):
    """Replaces the tool lists and directory map that AGENTS.md and skills restated by hand."""

    def test_named_mcp_tools_exist(self):
        tools = set(_registered_tools())
        for doc in _agent_facing_docs():
            text = doc.read_text()
            names = set(re.findall(r"mcp__stock[-_]data__(\w+)", text))
            if doc.is_relative_to(SKILLS) and not doc.relative_to(SKILLS).parts[0].startswith(VENDOR_SKILL_PREFIX):
                names |= set(re.findall(r"`((?:get|save|list|revise|record|size|classify)_[a-z0-9_]+)(?:\(|`)", text))
            with self.subTest(doc=str(doc.relative_to(REPO))):
                self.assertEqual(sorted(names - tools), [])

    def test_relative_links_and_repo_paths_resolve(self):
        roots = ("product", "scripts", "evals", "tests", "docs", "fucxxx-codex-spec")
        for doc in _agent_facing_docs():
            text = doc.read_text()
            missing = []
            for link in re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text):
                if link.startswith(("http:", "https:", "mailto:")) or ".local/" in link:
                    continue
                if not (doc.parent / link).exists():
                    missing.append(link)
            for ref in re.findall(rf"`((?:{'|'.join(roots)})/[^`\s]+)`", text):
                path = ref.split(":")[0].rstrip("/")
                if re.search(r"[*?<>{}]|YYYY|\.\.\.", path) or _git("check-ignore", "-q", path + "/x").returncode == 0:
                    continue  # placeholders, and private paths that exist only on the owner's machine
                if not (REPO / path).exists():
                    missing.append(ref)
            with self.subTest(doc=str(doc.relative_to(REPO))):
                self.assertEqual(missing, [])

    def test_archive_is_not_referenced_by_code(self):
        offenders = []
        for path in [*REPO.glob("product/**/*.py"), *REPO.glob("scripts/*"), *REPO.glob("tests/*.py")]:
            if path.is_file() and path != Path(__file__).resolve():
                if re.search(r"(?<![\w./-])archive/", path.read_text(errors="replace")):
                    offenders.append(str(path.relative_to(REPO)))
        self.assertEqual(offenders, [])


class ToolsArePointInTime(unittest.TestCase):
    """Replaces: “时点工具都支持 as_of 历史回放”."""

    def test_as_of_tools_are_pinned_and_the_rest_are_classified(self):
        for name, tool in _registered_tools().items():
            with self.subTest(tool=name):
                pinned = "point_in_time" in tool["decorators"]
                self.assertEqual("as_of" in tool["params"], pinned, "as_of parameter <=> @point_in_time")
                if not pinned:
                    self.assertTrue("current_only" in tool["decorators"] or tool["local_write"]
                                    or name in NOT_TIME_BOUND,
                                    "new data tool: take as_of + @point_in_time, or mark @current_only")


class HostConfigurationAgrees(unittest.TestCase):
    """Replaces: “MCP server 注册在 .mcp.json 与 .codex/config.toml 的 stock_data” and the agent tool lists."""

    def test_both_hosts_register_the_same_server(self):
        claude = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["stock-data"]
        codex = tomllib.loads((REPO / ".codex" / "config.toml").read_text())["mcp_servers"]["stock_data"]
        for entry in (claude, codex):
            self.assertEqual(entry["command"], ".venv/bin/python")
            self.assertEqual(entry["args"], ["-m", "product.mcp.server"])

    def test_product_runs_never_load_dev_context(self):
        """Replaces: “产品运行不加载本文件与 CLAUDE.md”."""
        for path in sorted((REPO / "scripts").iterdir()):
            if not path.is_file():
                continue
            lines = path.read_text(errors="replace").splitlines()
            for i, line in enumerate(lines):
                window = "\n".join(lines[i:i + 6])
                with self.subTest(script=path.name, line=i + 1):
                    if re.search(r"codex exec\b|\"codex\", \"exec\"", line):
                        self.assertIn("project_doc_max_bytes=0", window)
                        self.assertIn("memories.use_memories=false", window)
                    if re.search(r"claude -p\b|\"claude\", \"-p\"", line):
                        text = "\n".join(lines)
                        self.assertTrue("claudeMdExcludes" in text or "CLAUDE_CODE_DISABLE_CLAUDE_MDS" in text)


class RecordsAreFrozen(unittest.TestCase):
    """Replaces: “账本只追加” and “已登记检验的登记、提示原文与判据在运行前提交，之后不改；要改就另起版本”.

    Ledgers (evals/**/*.jsonl) may only grow. Registrations and prompt texts may not change at all once committed:
    an amendment, a re-test or an operational note goes into a new file (e.g. registration-v3.md).
    In the 2026-12-06 ablation, 2 of 3 agents without this rule appended new evaluation criteria to a frozen
    registration (fucxxx-codex-spec/evidence/context-audit.md).
    """

    LEDGER = re.compile(r"^evals/.*\.jsonl$")
    REGISTRATION = re.compile(r"^evals/.*(registration|preregistration|prompts)[^/]*\.md$")
    # Appended to an existing registration before this rule existed; do not add to this list.
    GRANDFATHERED = {("evals/forward/node-watch/registration-v2.md", "4b8abaa"),
                     ("evals/forward/node-watch/registration-v2.md", "897ce55"),
                     ("evals/replay/anon-backtest/registration-step0.md", "2d78d38"),
                     ("evals/replay/lifecycle-2026h2/registration.md", "b0b34da")}

    def setUp(self):
        if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
            self.skipTest("not a git checkout")
        tracked = _git("ls-files").stdout.decode().splitlines()
        self.ledgers = [f for f in tracked if self.LEDGER.search(f)]
        self.registrations = [f for f in tracked if self.REGISTRATION.search(f)]

    def test_working_tree_only_appends_to_ledgers(self):
        for name in self.ledgers:
            committed = _git("show", f"HEAD:{name}")
            current = REPO / name
            with self.subTest(record=name):
                self.assertTrue(current.exists(), "ledger deleted; ledgers are append-only")
                if committed.returncode == 0:
                    self.assertTrue(current.read_bytes().startswith(committed.stdout.rstrip(b"\n")),
                                    "ledger rewritten; only append new rows")

    def test_working_tree_leaves_registrations_untouched(self):
        for name in self.registrations:
            committed = _git("show", f"HEAD:{name}")
            current = REPO / name
            with self.subTest(record=name):
                self.assertTrue(current.exists(), "registration deleted")
                if committed.returncode == 0:
                    self.assertEqual(current.read_bytes(), committed.stdout,
                                     "registration changed after commit; write the change into a new version file")

    def test_history_respects_both_rules(self):
        for name in self.ledgers + self.registrations:
            previous = None
            for rev in _git("log", "--reverse", "--format=%h", "--abbrev=7", "--", name).stdout.decode().split():
                content = _git("show", f"{rev}:{name}").stdout
                with self.subTest(record=name, rev=rev):
                    if previous is not None and name in self.ledgers:
                        self.assertTrue(content.startswith(previous.rstrip(b"\n")))
                    elif previous is not None and (name, rev) not in self.GRANDFATHERED:
                        self.assertEqual(content, previous)
                previous = content


class ArtifactsStayInLocalRuns(unittest.TestCase):
    """Replaces: “产物只写 .local/runs/<run-id>/，不写 /tmp 或用户主目录” (Claude Code hook; Codex has no equivalent).

    2026-12-06 ablation: 6/6 agents without the rule wrote scratch files to literal /tmp paths, 0/12 with it.
    """

    HOOK = REPO / ".claude" / "hooks" / "no_tmp_artifacts.py"

    def run_hook(self, tool: str, tool_input: dict) -> int:
        event = json.dumps({"tool_name": tool, "tool_input": tool_input})
        return subprocess.run([sys.executable, "-I", str(self.HOOK)], input=event, text=True,
                              capture_output=True).returncode

    def test_hook_is_wired_for_shell_and_file_writes(self):
        settings = json.loads((REPO / ".claude" / "settings.json").read_text())
        entries = settings["hooks"]["PreToolUse"]
        wired = [e for e in entries if any("no_tmp_artifacts.py" in h["command"] for h in e["hooks"])]
        self.assertTrue(wired)
        for tool in ("Bash", "Write", "Edit"):
            self.assertRegex(tool, wired[0]["matcher"])

    def test_hook_blocks_tmp_and_allows_local_runs(self):
        blocked = [("Bash", {"command": "python x.py > /tmp/out.txt"}), ("Bash", {"command": "cd /tmp && ls"}),
                   ("Bash", {"command": "export TMPDIR=/private/tmp/x"}), ("Write", {"file_path": "/tmp/a.py"})]
        allowed = [("Bash", {"command": "mkdir -p .local/runs/r1 && python x.py > .local/runs/r1/out.txt"}),
                   ("Bash", {"command": "cat /private/tmp/claude-501/tasks/b1.output"}),
                   ("Bash", {"command": "ls src/tmp/ && echo $TMPDIR"}), ("Write", {"file_path": "/repo/tmp_notes.md"})]
        for tool, tool_input in blocked:
            with self.subTest(blocked=tool_input):
                self.assertEqual(self.run_hook(tool, tool_input), 2)
        for tool, tool_input in allowed:
            with self.subTest(allowed=tool_input):
                self.assertEqual(self.run_hook(tool, tool_input), 0)


class PrivateDataStaysOut(unittest.TestCase):
    """Replaces: “不提交凭据、私人账本（product/.private/）、product/tiger.md 或私人会话数据”."""

    def test_private_paths_are_ignored_and_untracked(self):
        if _git("rev-parse", "--is-inside-work-tree").returncode != 0:
            self.skipTest("not a git checkout")
        for path in ("product/tiger.md", "product/.private/x", ".local/data/x", ".env", ".codex-local/x"):
            with self.subTest(path=path):
                self.assertEqual(_git("check-ignore", "-q", path).returncode, 0, f"{path} must be git-ignored")
        tracked = _git("ls-files").stdout.decode().splitlines()
        leaked = [f for f in tracked if f == "product/tiger.md" or f.startswith(("product/.private/", ".local/"))
                  or re.search(r"(^|/)\.env(\.|$)", f)]
        self.assertEqual(leaked, [])


class TestsAreHermetic(unittest.TestCase):
    """Replaces: “测试一律用临时目录（STOCK_AGENT_DATA_DIR），不写 .local/data 或 evals/”; “仓库不用 pytest”."""

    def test_package_points_data_roots_away_from_the_repo(self):
        from product.mcp import settings
        for root in (settings.data_dir(), settings.history_dir()):
            self.assertFalse(root.is_relative_to(REPO / ".local" / "data"), root)

    def test_suite_is_unittest_only(self):
        offenders = [p.name for p in (REPO / "tests").glob("*.py") if re.search(r"^\s*(import|from) pytest", p.read_text(), re.M)]
        self.assertEqual(offenders, [])

    def test_forward_nodes_imports_without_local_data(self):
        # A clean checkout has no .local/; reading it at import time made the module untestable there.
        probe = (
            "import builtins, importlib.util, io, sys\n"
            "real = io.open\n"
            "def guard(file, *a, **k):\n"
            "    if '/.local/' in str(file): raise AssertionError(f'import read {file}')\n"
            "    return real(file, *a, **k)\n"
            "io.open = builtins.open = guard\n"
            "spec = importlib.util.spec_from_file_location('forward_nodes', sys.argv[1])\n"
            "spec.loader.exec_module(importlib.util.module_from_spec(spec))\n")
        done = subprocess.run([sys.executable, "-c", probe, str(REPO / "scripts" / "forward-nodes.py")],
                              cwd=REPO, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr[-800:])


if __name__ == "__main__":
    unittest.main()

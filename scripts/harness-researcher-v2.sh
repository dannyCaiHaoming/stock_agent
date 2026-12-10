#!/usr/bin/env bash
# Researcher v2 会话启动器（设计 fucxxx-codex-spec/designs/harness-v2-core.md §3.10；v1 启动器的副本）。
# 用法：scripts/harness-researcher-v2.sh claude "<任务>" [--model MODEL] [--run-id ID]
# 只支持 Claude Code 无头会话：不加载 CLAUDE.md/AGENTS.md 与自动记忆，不挂任何 MCP，dontAsk 模式下只放行
# evals/harness/v2/researcher-permissions.json 的允许列表；Codex 沙箱不能限制读取，拒绝作 Researcher 宿主。
set -euo pipefail
cd "$(dirname "$0")/.."
host="${1:-}"; shift || true
if [ "$host" != "claude" ]; then
  echo "CODEX_NOT_ALLOWED: only 'claude' can host the Researcher (got '${host}')" >&2
  exit 3
fi
prompt="${1:-}"; shift || true
[ -n "$prompt" ] || { echo "usage: scripts/harness-researcher-v2.sh claude \"<task>\" [--model M] [--run-id ID]" >&2; exit 2; }
model="${STOCK_AGENT_RESEARCHER_MODEL:-claude-sonnet-5-5}"
run_id="harness-v2-research-$(date -u +%Y%m%dT%H%M%SZ)"
while [ $# -gt 0 ]; do
  case "$1" in
    --model) model="$2"; shift 2 ;;
    --run-id) run_id="$2"; shift 2 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac
done
run_dir=".local/runs/$run_id"
mkdir -p "$run_dir"
perm="evals/harness/v2/researcher-permissions.json"
settings=$(.venv/bin/python -I -c 'import json,sys; print(json.dumps(json.load(open(sys.argv[1]))["settings"]))' "$perm")
allow=(); while IFS= read -r line; do allow+=("$line"); done < <(.venv/bin/python -I -c 'import json,sys; [print(x) for x in json.load(open(sys.argv[1]))["allow"]]' "$perm")
deny=(); while IFS= read -r line; do deny+=("$line"); done < <(.venv/bin/python -I -c 'import json,sys; [print(x) for x in json.load(open(sys.argv[1]))["deny"]]' "$perm")
echo '{"mcpServers": {}}' > "$run_dir/mcp.json"
# claudeMdExcludes in $settings keeps CLAUDE.md / AGENTS.md (development context) out of the Researcher session.
status=0
# --setting-sources project: only this repo's .claude/settings.json (its hooks), never the developer's local or user
# settings, whose allow rules (python -c, cd ...; ...) would otherwise widen the Researcher's Bash whitelist.
claude -p "$prompt" --model "$model" --permission-mode dontAsk --setting-sources project --settings "$settings" \
  --tools "Bash,Read,Edit,Write,Skill" \
  --mcp-config "$run_dir/mcp.json" --strict-mcp-config \
  --allowedTools "${allow[@]}" --disallowedTools "${deny[@]}" \
  --output-format stream-json --verbose \
  < /dev/null > "$run_dir/transcript.jsonl" 2> "$run_dir/stderr.log" || status=$?
printf '{"run_id": "%s", "model": "%s", "status": %s}\n' "$run_id" "$model" "$status" > "$run_dir/run.json"
echo "$run_dir"
exit "$status"

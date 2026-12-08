#!/usr/bin/env bash
# 开发调试：在指定宿主上无交互地跑一次个股研究，产物全部写入 .local/runs/<run-id>/。
#
# 用法：scripts/dev-research.sh <claude|codex> <TICKER> [--model MODEL] [--prompt "补充说明"] [--as-of YYYY-MM-DD]
# --as-of：历史回放。工具固定在该日期，只有当前数据的工具与 moomoo 被禁用。
# --tag：附加到运行目录名（对照实验区分变体，避免同一秒启动的运行共用目录）。
# --group "T1 T2 ..."：轻量方向预测。此时 <TICKER> 位置填组名，按 direction-forecast Skill 对这组股票做组内排序，
#   结果在运行目录的 group_forecasts.jsonl（不写研究报告）。
# --moment NAME（需同时给 --as-of 时刻日期）：消息面复盘，按 moment-review Skill 写入 moment_reviews.jsonl；
#   Codex 开启联网检索。--prompt 可附加之后的结果等说明。
# --decision held|not_held：决策卡（decision-card Skill），写入 trade_decisions.jsonl；Codex 开启联网检索（消息归因）。
# --seed-decisions FILE：开始前把 FILE 复制为运行目录的 trade_decisions.jsonl（测试“有上一卡”）。
# --plan "想法"：交易计划（trade-plan Skill），写入 trade_plans.jsonl；Codex 开启联网检索。
# --review PLAN_ID：计划复核（plan-review Skill）；<TICKER> 位置仍填该计划的股票代码；Codex 开启联网检索。
#   回放复核须同时给 --as-of（晚于计划日），并用 --seed-plans 带入计划记录。
# --seed-plans FILE：开始前把 FILE 复制为运行目录的 trade_plans.jsonl，同目录的 plan-reports/ 一并复制（复核、同股重开等用例）。
# 脚本导出 STOCK_AGENT_RUN_MODEL=<实际 -m 参数>，计划记录的 model_recorded 取自它。
# 任务模式 --decision / --plan / --review / --group / --moment 互斥：同时给两个或以上 → 打印本用法并以 2 退出（不建运行目录）。
# 默认模型（可用 --model 或环境变量覆盖）：
#   claude → $STOCK_AGENT_CLAUDE_MODEL，默认 claude-haiku-5-5
#   codex  → $STOCK_AGENT_CODEX_MODEL，默认 gpt-6.1-terra
# run.json 中 observed_model 是宿主实际报告的模型，用于核对映射。
# 运行目录内容：run.json（参数与结果）、transcript.*（宿主输出）、reports/、decisions.jsonl。
# 原始响应缓存共用 .local/cache/。
set -euo pipefail

# 整个流程放在函数里：bash 先读完整个文件再执行，运行中修改脚本不会破坏正在进行的运行。
main() {

repo="$(cd "$(dirname "$0")/.." && pwd)"
usage() { sed -n '2,24p' "$0"; exit 2; }
# 产品运行里的 Agent 不得再启动一次运行（Codex 回放出现过 Agent 自己调用本脚本、再去读那次运行的输出）。
# 标记由下方 export 传给宿主及其 shell；Claude 回放没有 Bash，非回放只放行 curl 与 moomoo 脚本，主要拦 Codex。
if [ -n "${STOCK_AGENT_DEV_RUN:-}" ]; then
  echo "NESTED_RUN_REFUSED: already inside product run ${STOCK_AGENT_DEV_RUN}; do not start another run from it" >&2
  exit 4
fi
[ $# -ge 2 ] || usage
host="$1"; ticker="$(printf '%s' "$2" | tr '[:lower:]' '[:upper:]')"; shift 2
model=""; extra=""; as_of=""; tag=""; group=""; moment=""; decision=""; seed=""; plan=""; review=""; seed_plans=""
while [ $# -gt 0 ]; do
  case "$1" in
    --model) model="$2"; shift 2 ;;
    --prompt) extra="$2"; shift 2 ;;
    --as-of) as_of="$2"; shift 2 ;;
    --tag) tag="$2"; shift 2 ;;
    --group) group="$2"; shift 2 ;;
    --moment) moment="$2"; shift 2 ;;
    --decision) decision="$2"; shift 2 ;;
    --seed-decisions) seed="$2"; shift 2 ;;
    --plan) plan="$2"; shift 2 ;;
    --review) review="$2"; shift 2 ;;
    --seed-plans) seed_plans="$2"; shift 2 ;;
    *) usage ;;
  esac
done
modes=0  # 任务模式互斥：否则后面的 prompt 分支会静默覆盖前面的
for m in "$decision" "$plan" "$review" "$group" "$moment"; do [ -z "$m" ] || modes=$((modes + 1)); done
[ "$modes" -le 1 ] || usage
[ -n "$extra" ] || [ -n "$moment" ] || [ -n "$decision" ] || [ -n "$plan" ] || [ -n "$review" ] || extra="我目前未持有。"  # 消息面复盘按持有假设，不加这句
case "$host" in
  claude) model="${model:-${STOCK_AGENT_CLAUDE_MODEL:-claude-haiku-5-5}}" ;;
  codex) model="${model:-${STOCK_AGENT_CODEX_MODEL:-gpt-6.1-terra}}" ;;
  *) usage ;;
esac

run_id="$(date -u +%Y%m%dT%H%M%SZ)-${host}-${ticker}${as_of:+-asof$as_of}${tag:+-$tag}"
run_dir="$repo/.local/runs/$run_id"
[ ! -e "$run_dir" ] || { echo "run dir exists: $run_dir" >&2; exit 3; }
mkdir -p "$run_dir"
[ -z "$seed" ] || cp "$seed" "$run_dir/trade_decisions.jsonl"
if [ -n "$seed_plans" ]; then
  cp "$seed_plans" "$run_dir/trade_plans.jsonl"
  # 报告按 id 从运行目录的 plan-reports/ 定位并校验摘要，所以一并复制
  [ ! -d "$(dirname "$seed_plans")/plan-reports" ] || cp -R "$(dirname "$seed_plans")/plan-reports" "$run_dir/"
fi
prompt="研究 ${ticker}，按 stock-research Skill 的流程完成并给出建议。${extra}"
if [ -n "$as_of" ]; then
  [[ "$as_of" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] || usage
  prompt="研究 ${ticker}，历史回放模式：数据截至 ${as_of}，把 ${as_of} 当作今天，按 stock-research Skill 的回放规则完成并给出建议。${extra}"
fi
if [ -n "$group" ]; then
  prompt="方向预测：组名 ${ticker}，股票 ${group}。按 direction-forecast Skill 完成并保存。"
  [ -z "$as_of" ] || prompt="方向预测，历史回放模式：数据截至 ${as_of}，把 ${as_of} 当作今天。组名 ${ticker}，股票 ${group}。按 direction-forecast Skill 的回放规则完成并保存。"
fi
if [ -n "$moment" ]; then
  [ -n "$as_of" ] || usage
  prompt="消息面复盘：股票 ${ticker}，关键时刻 ${moment}，日期 ${as_of}。按 moment-review Skill 完成并保存。${extra}"
fi
if [ -n "$decision" ]; then
  case "$decision" in held) pos="我目前持有一份标准仓位" ;; not_held) pos="我目前未持有" ;; *) usage ;; esac
  prompt="决策卡：股票 ${ticker}，${pos}。按 decision-card Skill 完成并保存。${extra}"
  [ -z "$as_of" ] || prompt="决策卡，历史回放模式：数据截至 ${as_of}，信息截止为 ${as_of} 当天结束（纽约 23:59，含当天收盘后发布的公告），把那一刻当作现在。股票 ${ticker}，${pos}。按 decision-card Skill 完成并保存，所有工具带 as_of=${as_of}。不得使用你对该日期之后事件的记忆。${extra}"
fi
if [ -n "$plan" ]; then
  prompt="交易计划：股票 ${ticker}。${plan}。按 trade-plan Skill 完成并保存。${extra}"
  [ -z "$as_of" ] || prompt="交易计划，历史回放模式：数据截至 ${as_of}，信息截止为 ${as_of} 当天结束（纽约 23:59，含当天收盘后发布的公告），把那一刻当作现在。股票 ${ticker}。${plan}。按 trade-plan Skill 完成并保存，带 as_of 参数的数据工具都传 as_of=${as_of}；计划工具由会话回放设置自动限定。不得使用你对该日期之后事件的记忆。${extra}"
fi
if [ -n "$review" ]; then
  prompt="计划复核：plan_id ${review}，股票 ${ticker}。按 plan-review Skill 完成并保存。${extra}"
  [ -z "$as_of" ] || prompt="计划复核，历史回放模式：数据截至 ${as_of}，信息截止为 ${as_of} 当天结束（纽约 23:59，含当天收盘后发布的公告），把那一刻当作现在。plan_id ${review}，股票 ${ticker}。按 plan-review Skill 完成并保存，带 as_of 参数的数据工具都传 as_of=${as_of}；计划工具由会话回放设置自动限定。不得使用你对该日期之后事件的记忆。${extra}"
fi
export STOCK_AGENT_RUN_MODEL="$model"
export STOCK_AGENT_DEV_RUN="$run_id"
# 公开历史（预期、新闻、社区存档）只读根：数据目录指向本次运行目录，但历史仍读正式存档。
history_dir="$repo/.local/data/history"
export STOCK_AGENT_HISTORY_DIR="$history_dir"
started="$(date -u +%FT%TZ)"
cd "$repo"

status=0
if [ "$host" = claude ]; then
  .venv/bin/python - "$run_dir" "$as_of" "$model" <<'PY'
import json, os, sys
run_dir = sys.argv[1]
config = json.load(open(".mcp.json"))
env = config["mcpServers"]["stock-data"].setdefault("env", {})
env["STOCK_AGENT_DATA_DIR"] = run_dir
env["STOCK_AGENT_RUN_MODEL"] = sys.argv[3]
env["STOCK_AGENT_HISTORY_DIR"] = os.environ["STOCK_AGENT_HISTORY_DIR"]
if sys.argv[2]:
    env["STOCK_AGENT_REPLAY_AS_OF"] = sys.argv[2]
json.dump(config, open(f"{run_dir}/mcp.json", "w"), indent=2)
PY
  # dontAsk: anything not listed below is denied instead of falling back to the user's default mode.
  # curl is limited to the moomoo Skill form and may only print to stdout. Replay runs get no Bash at all
  # (moomoo only returns current data).
  bash_tools=("Bash(curl -sG 'https://ai-news-search.moomoo.com/*)" "Bash(.venv/bin/python -I product/skills/moomoo-*)")
  # Replay also may not read evals/, docs/, .local/ (later results live there); Read rules also bind Grep and Glob.
  replay_deny=()
  [ -z "$as_of" ] || { bash_tools=(); replay_deny=("Read(./evals/**)" "Read(./docs/**)" "Read(./.local/**)"); }
  # 产品运行不带开发上下文：不加载 CLAUDE.md/AGENTS.md（开发规则与研究结论）和本项目的自动记忆；项目 Skills 照常可用。
  isolation='{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'
  claude -p "$prompt" --model "$model" --permission-mode dontAsk --settings "$isolation" \
    --mcp-config "$run_dir/mcp.json" --strict-mcp-config \
    --allowedTools "Skill" "Read" "Glob" "Grep" "ToolSearch" "mcp__stock-data__*" "Agent" "Task" ${bash_tools[@]+"${bash_tools[@]}"} \
    --disallowedTools "Bash(curl * -o *)" "Bash(curl * --output *)" ${replay_deny[@]+"${replay_deny[@]}"} \
    --output-format stream-json --verbose \
    < /dev/null > "$run_dir/transcript.jsonl" 2> "$run_dir/stderr.log" || status=$?
else
  # workspace-write + [sandbox_workspace_write] network_access=true：允许 moomoo 公开 HTTP 与本机 OpenD 连接。
  # 调试运行不读取、也不生成 Codex 全局记忆（~/.codex/memories 含旧项目规则）。
  # 回放：MCP 固定在 as_of，并关闭沙箱网络（moomoo 只有当前数据）。
  # Codex 沙箱不能限制读取：读 evals/、docs/、.local/ 的命令只能事后从 transcript 查出，记入 run.json 的 isolation_breach。
  replay_args=()
  [ -z "$as_of" ] || replay_args=(-c "mcp_servers.stock_data.env.STOCK_AGENT_REPLAY_AS_OF=\"$as_of\"" -c sandbox_workspace_write.network_access=false)
  [ -z "$moment" ] && [ -z "$decision" ] && [ -z "$plan" ] && [ -z "$review" ] || replay_args+=(-c 'web_search="live"')
  # project_doc_max_bytes=0：不加载 AGENTS.md（开发规则与研究结论不进入产品运行）。
  codex exec --skip-git-repo-check -s workspace-write -m "$model" \
    -c memories.use_memories=false -c memories.generate_memories=false -c project_doc_max_bytes=0 \
    -c "mcp_servers.stock_data.env.STOCK_AGENT_DATA_DIR=\"$run_dir\"" -c "mcp_servers.stock_data.env.STOCK_AGENT_RUN_MODEL=\"$model\"" -c "mcp_servers.stock_data.env.STOCK_AGENT_HISTORY_DIR=\"$history_dir\"" ${replay_args[@]+"${replay_args[@]}"} \
    "$prompt" < /dev/null > "$run_dir/transcript.log" 2>&1 || status=$?
fi

.venv/bin/python - "$run_dir" "$run_id" "$host" "$model" "$ticker" "$started" "$status" "$as_of" <<'PY'
import json, os, re, sys
from datetime import datetime, timezone
run_dir, run_id, host, model, ticker, started, status, as_of = sys.argv[1:]


def isolation_breach() -> list[str]:
    """Codex replay commands that touched evals/, docs/ or .local/ (other than this run's own directory)."""
    try:
        text = open(f"{run_dir}/transcript.log", errors="replace").read()
    except FileNotFoundError:
        return []
    root = re.escape(os.getcwd().rstrip("/"))
    forbidden = re.compile(rf"(?:(?:^|[\s'\"=(])(?:\./)?|{root}/)(?:evals|docs|\.local)(?=/|[\s'\";)]|$)")
    own = re.compile(rf"(?:{root}/|\./)?\.local/runs/{re.escape(run_id)}(?=/|[\s'\";)]|$)")
    return [cmd.strip()[:300] for cmd in re.findall(r"^exec\n(.+)$", text, re.M) if forbidden.search(own.sub("RUN_DIR", cmd))]


breach = isolation_breach() if as_of and host == "codex" else []
if breach:
    print(f"WARNING isolation_breach: {len(breach)} replay command(s) read evals/, docs/ or .local/; see run.json",
          file=sys.stderr)
observed = None
try:
    if host == "claude":
        for line in open(f"{run_dir}/transcript.jsonl"):
            event = json.loads(line)
            if event.get("type") == "system" and event.get("subtype") == "init":
                observed = event.get("model")
                break
    else:
        for line in open(f"{run_dir}/transcript.log"):
            if line.startswith("model:"):
                observed = line.split(":", 1)[1].strip()
                break
except (FileNotFoundError, json.JSONDecodeError):
    pass
decisions = []
try:
    decisions = [json.loads(line) for line in open(f"{run_dir}/decisions.jsonl")]
except FileNotFoundError:
    pass
trade = []
try:
    trade = [json.loads(line) for line in open(f"{run_dir}/trade_decisions.jsonl")]
except FileNotFoundError:
    pass
plans = []
try:
    plans = [json.loads(line) for line in open(f"{run_dir}/trade_plans.jsonl")]
except FileNotFoundError:
    pass
group_forecasts = []
try:
    group_forecasts = [json.loads(line) for line in open(f"{run_dir}/group_forecasts.jsonl")]
except FileNotFoundError:
    pass
record = {"run_id": run_id, "host": host, "model": model, "observed_model": observed, "ticker": ticker,
          "group_forecasts": [{"forecast_id": g.get("forecast_id"), "tickers": len(g.get("forecasts", []))} for g in group_forecasts],
          "replay_as_of": as_of or None, "started_at": started,
          "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "exit_code": int(status),
          "decisions": [{k: d.get(k) for k in ("decision_id", "action", "confidence", "report_path")} for d in decisions],
          "trade_decisions": [{k: d.get(k) for k in ("decision_id", "group", "action", "horizon_days", "report_path")}
                              for d in trade],
          "trade_plans": [{"kind": p.get("kind"), "plan_id": p.get("plan_id"), "ticker": p.get("ticker"),
                           **{k: p[k] for k in ("outcome", "shares_planned", "r0", "version", "thesis_verdict", "action",
                                                "review_id", "choice", "replay") if k in p},
                           "report_path": p.get("report_path")} for p in plans]}
if as_of and host == "codex":
    record["isolation_breach"] = breach
json.dump(record, open(f"{run_dir}/run.json", "w"), ensure_ascii=False, indent=2)
print(json.dumps(record, ensure_ascii=False, indent=2))
PY
exit "$status"
}

main "$@"

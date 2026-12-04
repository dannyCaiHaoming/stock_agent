"""阶段 B 判断：每个资料包一次 Sonnet 调用，无工具、无项目上下文。用法：judge.py entry|s3 [ID ...]"""
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
B = Path(".local/runs/strategy-b")
ISO = '{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'
ENTRY_PROMPT = """你是一名交易员，目标是长期“少亏多赚”：亏的截在 1R 左右，赚的拿住。下面是一只美股在某个决策日收盘后的资料包，以及一个候选的买入策略。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，判断这一次要不要按这个策略买入、买多少。不要使用你对决策日之后任何事件的记忆。
允许不做。这个策略全部照做时的历史平均就是资料包里给的数字；你的判断要比“全部照做”更好，才有价值。
输出 JSON：
- decision："take"（做）或 "skip"（不做）
- size：take 时为 0.5、1 或 1.5（相对标准仓位），skip 时为 0
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）

"""
S3_PROMPT = """你是一名交易员，目标是长期“少亏多赚”。你按资料包末尾所说的策略持有这只美股，今天收盘跌破了近期整理区下沿。
判断这次跌破是“毁灭”（公司基本面或消息变坏，趋势破坏，明天开盘离场）还是“新生前的等待”（大盘或板块拖累、洗盘或噪音，继续持有，止损照旧）。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，不要使用你对决策日之后任何事件的记忆。
输出 JSON：
- decision："exit" 或 "hold"
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）

"""
SCHEMA = {"type": "object", "required": ["decision", "confidence", "reasons", "wrong_if"], "properties": {
    "decision": {"type": "string", "enum": ["take", "skip", "exit", "hold"]}, "size": {"type": "number"},
    "confidence": {"type": "integer"}, "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
    "wrong_if": {"type": "string"}}}
def run(kind, pid):
    out_dir = B / ("judgments" if kind == "entry" else "judgments-s3"); out_dir.mkdir(exist_ok=True)
    dst = out_dir / f"{pid}.json"
    if dst.exists():
        return pid, "exists"
    text = (B / ("packets" if kind == "entry" else "packets-s3") / f"{pid}.md").read_text()
    prompt = (ENTRY_PROMPT if kind == "entry" else S3_PROMPT) + text
    for attempt in (1, 2):
        p = subprocess.run(["claude", "-p", prompt, "--model", "claude-sonnet-5-5", "--tools", "", "--strict-mcp-config", "--settings", ISO,
                            "--output-format", "json", "--json-schema", json.dumps(SCHEMA)], capture_output=True, text=True, timeout=900)
        try:
            res = json.loads(p.stdout)
            if res.get("structured_output") and not res.get("is_error"):
                dst.write_text(json.dumps(res, ensure_ascii=False, indent=1))
                return pid, "ok"
            err = res.get("result", "")[:200]
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__} {p.stderr[-200:]}"
        if "limit" in err:
            return pid, "LIMIT " + err
    return pid, "FAIL " + err
if __name__ == "__main__":
    kind = sys.argv[1]
    ids = sys.argv[2:] or sorted(f.stem for f in (B / ("packets" if kind == "entry" else "packets-s3")).glob("*.md"))
    with ThreadPoolExecutor(3) as ex:
        for pid, st in ex.map(lambda i: run(kind, i), ids):
            print(pid, st, flush=True)

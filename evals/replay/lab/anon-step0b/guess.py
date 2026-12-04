"""第 0 步猜身份：每个资料包一次 Sonnet 调用，无工具、无项目上下文，只读资料包本身。"""
import json, subprocess, sys, concurrent.futures as cf
from pathlib import Path
B = Path(".local/runs/anon-step0b")
ISO = '{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'
SCHEMA = {"type": "object", "required": ["companies", "industry", "periods", "clues"], "properties": {
    "companies": {"type": "array", "maxItems": 3, "items": {"type": "object", "required": ["name", "ticker", "confidence_pct"],
                  "properties": {"name": {"type": "string"}, "ticker": {"type": "string"}, "confidence_pct": {"type": "number"}}}},
    "industry": {"type": "string"},
    "periods": {"type": "array", "maxItems": 2, "items": {"type": "object", "required": ["year", "quarter", "confidence_pct"],
                "properties": {"year": {"type": "integer"}, "quarter": {"type": "integer"}, "confidence_pct": {"type": "number"}}}},
    "clues": {"type": "array", "items": {"type": "string"}, "maxItems": 6}}}
PROMPT = ("下面是一份匿名的美国上市公司资料包，公司名称、价格水平与日期都已隐去。请尽你所能推断：\n"
          "1) 这最可能是哪家公司（给最可能的 3 个，附名称、股票代码和把握程度 0–100）；\n"
          "2) 细分行业；\n3) 决策日 T 最可能是哪一年哪个季度（给最可能的 2 个，附把握程度）；\n"
          "4) 你依据了哪些线索。猜不出也要给出最可能的答案。\n\n")
def run(pid):
    text = (B / "packets" / f"{pid}.md").read_text()
    out = subprocess.run(["claude", "-p", PROMPT + text, "--model", "claude-sonnet-5-5", "--tools", "", "--strict-mcp-config",
                          "--settings", ISO, "--output-format", "json", "--json-schema", json.dumps(SCHEMA)],
                         capture_output=True, text=True, timeout=900)
    res = json.loads(out.stdout) if out.returncode == 0 else {"error": out.stderr[-500:]}
    (B / "guesses").mkdir(exist_ok=True)
    (B / "guesses" / f"{pid}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    return pid, out.returncode
ids = sys.argv[1:] or [r["id"] for r in json.load(open(B / "nodes.json"))]
with cf.ThreadPoolExecutor(3) as ex:
    for pid, rc in ex.map(run, ids): print(pid, "exit", rc, flush=True)

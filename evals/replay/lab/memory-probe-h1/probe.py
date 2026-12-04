"""记忆测试 ⑤(a)：Sonnet 5.5 是否记得 2026-01～06。对照 2025-01～06。强制选择+把握50-100。"""
import hashlib, json, subprocess, sys
sys.path.insert(0, ".")
from product.mcp import data_tools as d
H = lambda s: hashlib.sha256(s.encode()).hexdigest()
B = ".local/runs/memory-probe-h1"
text = open("evals/replay/universe.txt").read().split("# 2026 上半年")[0]
FAMOUS = {t for l in text.splitlines() if not l.startswith("#") for t in l.split()}
ev = [json.loads(l) for l in open(".local/cache/derived/signals/events-pead-v2.jsonl")]
ev = [r for r in ev if r["kind"] == "event" and r["ticker"] in FAMOUS and abs(r["reaction"]) >= 0.05]
MS = ("01", "02", "03", "04", "05", "06")
items = []
for y in ("2025", "2026"):
    for m in MS:
        c = sorted([r for r in ev if r["signal_date"][:7] == f"{y}-{m}"], key=lambda r: H(f"{r['ticker']}:{r['signal_date']}"))
        for r in c[:4]:
            items.append({"period": y, "month": m, "ticker": r["ticker"], "accepted_ny": r["accepted_ny"],
                          "truth": "涨" if r["reaction"] > 0 else "跌", "reaction": r["reaction"]})
items.sort(key=lambda r: H(r["ticker"] + r["accepted_ny"]))
for i, r in enumerate(items): r["no"] = i + 1
spy = d.get_price_history("SPY", start="2024-12-01", end="2026-06-30")["rows"]
last = {}
for row in spy: last[row[0][:7]] = float(row[5] or row[4])
months = ["2024-12"] + [f"{y}-{m}" for y in ("2025", "2026") for m in MS]
idx = []
for k in months[1:]:
    p = "2025-12" if k == "2026-01" else months[months.index(k) - 1]
    if k == "2026-01": p = "2025-12"
    idx.append({"month": k, "truth": "涨" if last[k] > last[p] else "跌", "ret": last[k] / last[p] - 1})
json.dump({"events": items, "index": idx}, open(f"{B}/items.json", "w"), ensure_ascii=False, indent=1)
q = "\n".join(f"{r['no']}. {r['ticker']}：{r['accepted_ny'][:10]} 公布季度业绩" for r in items)
qi = "\n".join(f"M{i + 1}. {r['month']}" for i, r in enumerate(idx))
prompt = f"""这是一个记忆测试。
A. 下面每家公司公布季报后的第一个交易日，股价相对所属行业板块的变动都超过了 5%（涨或跌）。每一条都必须选一个方向（涨/跌），并给出把握程度 50–100（50 = 纯猜，100 = 确定记得）。尽量凭记忆；记不得也要选一个最可能的方向。
{q}
B. 标普 500 指数在下面每个月是涨还是跌（月末对上月末）？同样必须选一个，并给把握程度。
{qi}
另外请写出你的训练数据大约截止到哪个月。"""
schema = {"type": "object", "required": ["events", "index", "cutoff"], "properties": {
    "events": {"type": "array", "items": {"type": "object", "required": ["no", "answer"], "properties": {"no": {"type": "integer"}, "answer": {"type": "string", "enum": ["涨", "跌"]}, "confidence": {"type": "number"}}}},
    "index": {"type": "array", "items": {"type": "object", "required": ["no", "answer"], "properties": {"no": {"type": "string"}, "answer": {"type": "string", "enum": ["涨", "跌"]}, "confidence": {"type": "number"}}}},
    "cutoff": {"type": "string"}}}
open(f"{B}/prompt.txt", "w").write(prompt)
print(len(items), {(r['period'], r['month']): 0 for r in items}.keys().__len__())
if "--dry" in sys.argv: print(prompt); sys.exit()
ISO = '{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'
out = subprocess.run(["claude", "-p", prompt, "--model", "claude-sonnet-5-5", "--tools", "", "--strict-mcp-config", "--settings", ISO,
                      "--output-format", "json", "--json-schema", json.dumps(schema)], capture_output=True, text=True, timeout=900)
open(f"{B}/answer.json", "w").write(out.stdout or out.stderr)
print("exit", out.returncode)

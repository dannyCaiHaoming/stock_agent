"""节点回放分析：合并账本结算（as_of 2026-11-30），N4 节点判断对照，逐节点表（供归因），泄漏检查。"""
import glob, json, re, statistics as st, subprocess, sys
from pathlib import Path
sys.path.insert(0, ".")
from product.mcp import data_tools as d
B = Path(".local/runs/node-2026h2")
info = json.load(open(B / "nodes.json"))
log = [json.loads(l) for l in open(B / "log-run.jsonl")]
# 合并账本与报告
comb = B / "combined"; (comb / "plan-reports").mkdir(parents=True, exist_ok=True)
with open(comb / "trade_plans.jsonl", "w") as out:
    for t in info:
        p = B / "ledgers" / t / "trade_plans.jsonl"
        if p.exists(): out.write(p.read_text())
        rp = B / "ledgers" / t / "plan-reports"
        if rp.is_dir(): subprocess.run(["cp", "-R", f"{rp}/.", str(comb / "plan-reports")])
subprocess.run([".venv/bin/python", "-I", "scripts/score-plans.py", "--plans", str(comb / "trade_plans.jsonl"), "--as-of", "2026-11-30",
                "--out", str(B / "score.md")])
px = {}
def closes(t):
    if t not in px:
        rows = d.get_price_history(t, start="2026-06-01", end="2026-11-30", max_rows=400)["rows"]
        px[t] = [(r[0], float(r[1]) * float(r[5] or r[4]) / float(r[4]), float(r[5] or r[4])) for r in rows]
    return px[t]
def fwd(t, b, day, n=20):
    s, k = closes(t), closes(b)
    i = next(j for j, r in enumerate(s) if r[0] > day)
    j = min(i + n - 1, len(s) - 1)
    kb = {r[0]: r for r in k}
    return s[j][2] / s[i][1] - (kb[s[j][0]][2] / kb[s[i][0]][1]), s[j][0], j - i + 1
from datetime import datetime
from zoneinfo import ZoneInfo
NYZ = ZoneInfo("America/New_York")
nyd = lambda v: datetime.fromisoformat(v.replace("Z", "+00:00")).astimezone(NYZ).date().isoformat()  # noqa: E731
rows = []
for e in log:
    if e.get("call") != "trade-plan" or e.get("rc") != 0 or not e.get("run"): continue
    t = e["ticker"]; p = Path(e["run"]) / "trade_plans.jsonl"
    recs = [json.loads(l) for l in open(p)] if p.exists() else []
    cand = [r for r in recs if r.get("kind") == "candidate" and nyd(r["created_at_effective"]) == e["day"]]
    if not cand: continue          # 被未关闭计划挡住、没有新记录的调用（已重试）
    c = cand[-1]
    outcome = "frozen" if c["outcome"] == "plan" else c["outcome"]
    x, to, n = fwd(t, info[t]["benchmark"], e["day"])
    rows.append({"ticker": t, "day": e["day"], "node": e["node"], "outcome": outcome, "excess20": round(x, 4), "to": to, "n": n,
                 "reason": (c.get("reason") or "")[:200]})
json.dump(rows, open(B / "node-decisions.json", "w"), ensure_ascii=False, indent=1)
for r in rows: print(r["ticker"], r["day"], r["node"], r["outcome"], r["excess20"], r["n"])
f = [r["excess20"] for r in rows if r["outcome"] == "frozen"]; o = [r["excess20"] for r in rows if r["outcome"] != "frozen"]
if f and o:
    se = ((st.pvariance(f) / len(f) if len(f) > 1 else 0) + (st.pvariance(o) / len(o) if len(o) > 1 else 0)) ** .5
    print("N4 frozen", len(f), round(st.mean(f) * 100, 2), "not", len(o), round(st.mean(o) * 100, 2), "diff", round((st.mean(f) - st.mean(o)) * 100, 2), "se", round(se * 100, 2))
# 泄漏检查
for e in log:
    if not e.get("run"): continue
    txt = open(Path(e["run"]) / "transcript.jsonl").read()
    bad = re.findall(r'"name":"(?:Read|Grep|Glob)","input":\{[^}]*(?:\.local/|evals/|docs/|fucxxx|CLAUDE|AGENTS)[^}]*\}', txt)
    dev = re.findall(r"唯一通过检验|买入侧无|通过检验的信号", txt)
    if bad or dev: print("LEAK?", e["run"], bad[:2], dev[:2])
# 背景：买入持有
for t, v in info.items():
    s, k = closes(t), {r[0]: r for r in closes(v["benchmark"])}
    a = next(r for r in s if r[0] >= "2026-07-01"); z = s[-1]
    print("BH", t, v["benchmark"], round((z[2] / a[1] - 1) * 100, 1), "vs sector", round((z[2] / a[1] - k[z[0]][2] / k[a[0]][1]) * 100, 1))

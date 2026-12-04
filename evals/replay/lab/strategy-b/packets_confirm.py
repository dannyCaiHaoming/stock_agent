"""为阶段 B 每个事件生成实名资料包（scripts/anon-packet.py --named），再附上策略说明。"""
import json, subprocess, sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
B = Path(".local/runs/strategy-b")
ev = json.load(open(B / "events-confirm.json"))
STRAT = {
    "S1a": ("财报后跟随", "公告后第一个交易日，股价相对所属板块涨 5% 以上", "混合：收盘跌破止损位则次日开盘离场；盘中跌到入场价下方 2R 立即离场",
            "全部照做平均 +0.88R，胜率 37%，盈亏比 3.3"),
    "S1b": ("财报大跌后反弹", "公告后第一个交易日，股价相对所属板块跌 5% 以上", "盘中：跌到止损位立即离场",
            "全部照做平均 +0.41R，胜率 19%，盈亏比 6.2"),
    "S2": ("突破", "收盘突破近 40 个交易日的整理区上沿（重点：真突破还是假突破）", "混合：收盘跌破止损位则次日开盘离场；盘中跌到入场价下方 2R 立即离场",
           "全部照做平均 +0.41R，胜率 42%，盈亏比 2.1；突破后 10 天内收盘跌回平台中位（假突破）的约占 15%"),
    "S4": ("跌破后收回", "跌破整理区后 10 个交易日内，收盘回到平台中位之上（重点：是否等来新生）", "收盘：收盘跌破止损位则次日开盘离场",
           "全部照做平均 +0.49R，胜率 48%，盈亏比 2.0"),
}
def one(e):
    cmd = [".venv/bin/python", "-I", "scripts/anon-packet.py", "--ticker", e["ticker"], "--date", e["date"], "--node", e["node"],
           "--named", "--out", str(B / "packets"), "--id", e["id"]]
    cmd += ["--accession", e["accession"]] if e["node"] == "earnings" else ["--detail", json.dumps(e["detail"])]
    if e["node"] == "failed_breakdown":
        cmd += ["--no-llm"]
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode:
        return e["id"], p.stderr[-300:]
    name, trig, stopm, hist = STRAT[e["strategy"]]
    sec = f"""
## 本次要判断的策略：{e['strategy']} {name}
- 触发条件：{trig}。本节点已满足。
- 如果做：下一个交易日开盘买入；初始止损位在决策日收盘价下方 {e['stop_pct'] * 100:.1f}%（约 {e['stop_sigma']:.1f} 个日波动）；止损方式：{stopm}；最多持有 60 个交易日，不把止损上移到成本；每笔风险 1R（亏到止损位约亏 1R），仓位倍数由你定。
- 历史表现（2019–2025，同一股票池、同样的进出规则）：{hist}。对照：随机挑一天买入（2 个日波动止损、持有 60 天）平均 +0.50R。
"""
    f = B / "packets" / f"{e['id']}.md"
    f.write_text(f.read_text() + sec)
    return e["id"], "ok"
with ThreadPoolExecutor(4) as ex:
    for pid, st in ex.map(one, ev):
        if st != "ok": print(pid, st, flush=True)
print("done")

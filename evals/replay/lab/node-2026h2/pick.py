"""节点回放第一批：选 10 只股票（原回放池 8 个大盘组各 1 只 + 热门组按顺序取 2 组各 1 只，剔除 NVDA、PL、GS），
列出 2026-07-01～2026-11-20 的节点：财报（8-K 2.02，公告后第一个交易日）、突破/跌破平台（关键时刻定义）。
同一只股票 5 个交易日内的后续节点并入前一个（财报优先）。"""
import hashlib, json, os, sys
from bisect import bisect_right
sys.path.insert(0, ".")
os.environ.setdefault("SEC_USER_AGENT", json.load(open(".mcp.json"))["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"])
from product.mcp import data_tools as d
from product.deterministic import key_moments as km
from product.mcp.live.identity import parse_timestamp
H = lambda s: hashlib.sha256(s.encode()).hexdigest()
START, END = "2026-07-01", "2026-11-20"
EXCL = {"NVDA", "PL", "GS"}
groups, cur, hot = {}, None, False
for line in open("evals/replay/universe.txt"):
    line = line.strip()
    if line.startswith("# 2026 上半年"): hot = True; continue
    if line.startswith("#"): cur = ("hot:" if hot else "") + line[1:].strip(); continue
    if line: groups.setdefault(cur, []).extend(t for t in line.split() if t not in EXCL)
big = [g for g in groups if not g.startswith("hot:")]
hotg = sorted([g for g in groups if g.startswith("hot:")], key=lambda g: H("node2026h2:" + g))[:2]
bench = json.load(open(".local/cache/derived/signals/meta.json"))["benchmarks"]
picked = []
for g in big + hotg:
    for t in sorted(groups[g], key=lambda t: H("node2026h2:" + t)):
        if t not in picked: picked.append(t); break
nodes = {}
for t in picked:
    px = d.get_price_history(t, start="2025-01-01", end="2026-11-30", max_rows=2000)["rows"]
    dates = [r[0] for r in px]; closes = [float(r[5] or r[4]) for r in px]
    out = []
    for m in km.detect(dates, closes):
        if m["moment"] in ("platform_breakout", "platform_breakout_new_high", "platform_breakdown", "platform_breakdown_new_low") and START <= m["date"] <= END:
            out.append({"date": m["date"], "node": m["moment"], "detail": m["detail"]})
    for acc, form, _, pub, _, items in d.list_filings(t, forms=["8-K"], limit=60, as_of="2026-11-30")["rows"]:
        if "2.02" not in (items or ""): continue
        ny = parse_timestamp(pub).astimezone(d.NEW_YORK); day, hhmm = ny.strftime("%Y-%m-%d"), ny.strftime("%H:%M")
        p = bisect_right(dates, day) - 1
        d0 = p if dates[p] == day and hhmm < "09:30" else p + 1
        if 0 <= d0 < len(dates) and START <= dates[d0] <= END:
            out.append({"date": dates[d0], "node": "earnings", "accession": acc, "accepted_ny": f"{day} {hhmm}"})
    out.sort(key=lambda o: (o["date"], o["node"] != "earnings"))
    kept = []
    for o in out:
        if kept and dates.index(o["date"]) - dates.index(kept[-1]["date"]) < 5:
            kept[-1].setdefault("merged", []).append(o["node"]); continue
        kept.append(o)
    nodes[t] = {"group": next(g for g in groups if t in groups[g]), "benchmark": bench.get(t, "SPY"), "nodes": kept}
    print(t, nodes[t]["group"], len(kept), [(o["date"], o["node"]) for o in kept], flush=True)
json.dump(nodes, open(".local/runs/node-2026h2/nodes.json", "w"), ensure_ascii=False, indent=1)
print("total nodes", sum(len(v["nodes"]) for v in nodes.values()))

"""已有 Agent 计划成交：初始失效位 + 持有期上限（不含复核与修订，即“简单退出”口径），收盘止损 vs 盘中止损。R 按成交价到失效位计。"""
import glob, importlib.util, json, sys
sys.path.insert(0, ".")
spec = importlib.util.spec_from_file_location("sp", "scripts/score-plans.py"); sp = importlib.util.module_from_spec(spec); spec.loader.exec_module(sp)
from product.mcp import data_tools as d
ledgers = [".local/runs/lifecycle-replay-2026h2/combined-reviewed.jsonl", ".local/runs/lifecycle-replay-2026h2/combined-b2/trade_plans-reviewed.jsonl",
           ".local/runs/node-2026h2/combined/trade_plans.jsonl"]
rows = [json.loads(l) for f in ledgers for l in open(f) if l.strip()]
cands, bundles = sp.group_rows(rows)
book = sp.PriceBook("2026-06-01", "2026-11-30"); cal = sorted({r[0] for r in book.get("SPY")})
out = []
for pid, b in bundles.items():
    s = sp.score_plan(b, book, cal, "2026-11-30")
    res = s.get("result")
    if not res: continue
    fill = res.get("fill") or {}
    if fill.get("status") != "filled": continue
    plan = b["plan"]; t = plan["ticker"]; stop = float(plan["price_invalidation"]); px = float(fill["price"] or fill["open"])
    rows_t = book.get(t); dates = [r[0] for r in rows_t]
    i = dates.index(fill["date"])
    cap = (sp.frozen_day(plan) + __import__("datetime").timedelta(days=int(plan["horizon_cap_days"]))).isoformat()
    R = px - stop
    def run(mode):
        pending = False
        for k in range(i, len(dates)):
            o, h, l, c = (float(x) for x in rows_t[k][1:5])
            if dates[k] > cap: return (float(rows_t[k - 1][4]) - px) / R, "cap"
            if mode == "close":
                if pending: return (o - px) / R, "stop"
                if c <= stop: pending = True
            else:
                if k > i and o <= stop: return (o - px) / R, "stop"
                if l <= stop: return (stop - px) / R, "stop"
        return (float(rows_t[-1][4]) - px) / R, "open"
    a, b2 = run("close"), run("intraday")
    out.append((t, fill["date"], round(a[0], 2), a[1], round(b2[0], 2), b2[1]))
for o in sorted(out, key=lambda x: x[1]): print(o)
ca = [o[2] for o in out]; ia = [o[4] for o in out]
print("n", len(out), "close avg", round(sum(ca) / len(ca), 3), "beyond-2R", sum(x < -2 for x in ca), "worst", min(ca))
print("        intraday avg", round(sum(ia) / len(ia), 3), "beyond-2R", sum(x < -2 for x in ia), "worst", min(ia))

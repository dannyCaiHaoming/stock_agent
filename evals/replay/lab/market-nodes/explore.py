"""探索性基准（未登记，只描述）：市场与板块层面的节点之后，指数与个股的表现。"""
import json, math, statistics as st, sys
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import common as C
spy, vix = C.prices("SPY"), C.prices("^VIX")
def per(d): return "hist" if "2019-01-01" <= d <= "2025-12-31" else "win" if "2026-07-01" <= d <= "2026-11-20" else None
def fwd(p, i, h):
    j = i + h
    return p["c"][j] / p["o"][i + 1] - 1 if j < len(p["d"]) and i + 1 < len(p["d"]) else None
def episodes(idx, gap=10):
    out, last = [], -999
    for i in idx:
        if i - last > gap: out.append(i)
        last = i
    return out
def show(lab, idxs, p=spy):
    for pr in ("hist", "win"):
        sel = [i for i in idxs if per(p["d"][i]) == pr]
        for h in (20, 60):
            xs = [fwd(p, i, h) for i in sel]; xs = [x for x in xs if x is not None]
            if xs: print(f"  {lab:28s} {pr} {h}日 n={len(xs):3d} 均值 {st.mean(xs)*100:+5.1f}% 上涨比例 {sum(x>0 for x in xs)/len(xs)*100:3.0f}%")
base = list(range(200, len(spy["d"]) - 1))
print("== SPY 无条件"); show("每个交易日", base[::5])
r1 = [i for i in base if spy["c"][i] / spy["c"][i-1] - 1 <= -0.02]
print(f"== E1 指数单日跌 ≥2%：{len([i for i in r1 if per(spy['d'][i])=='hist'])} 天，{len(episodes([i for i in r1 if per(spy['d'][i])=='hist']))} 段（历史）"); show("急跌日次日买 SPY", r1); show("只取每段第一天", episodes(r1))
hi = lambda i: max(spy["c"][max(0, i-251):i+1])
dd = [i for i in base if spy["c"][i] / hi(i) - 1 <= -0.10 and spy["c"][i-1] / hi(i-1) - 1 > -0.10]
print("== E2 指数从一年高点回撤首次达 10%"); show("首次触及", dd)
vx = {d: c for d, c in zip(vix["d"], vix["c"])}
v30 = [i for i in base if vx.get(spy["d"][i], 0) >= 30 and vx.get(spy["d"][i-1], 0) < 30]
print("== E3 VIX 首次收在 30 以上"); show("首次", episodes(v30, 20))
ma = lambda i, n: sum(spy["c"][i-n+1:i+1]) / n
b200 = [i for i in base if spy["c"][i] < ma(i, 200) and all(spy["c"][k] >= ma(k, 200) for k in range(i-20, i))]
print("== E4 指数跌破 200 日均线（前 20 天都在上方）"); show("跌破当天", b200)
b50 = [i for i in base if spy["c"][i] < ma(i, 50) and all(spy["c"][k] >= ma(k, 50) for k in range(i-20, i))]
print("== E4b 指数跌破 50 日均线（前 20 天都在上方）"); show("跌破当天", b50)
# E5 板块急跌日：板块 ETF 单日跌 ≥2.5% 且 SPY 跌幅不到一半（板块自身的事件）
print("== E5 板块自身急跌（板块单日 ≤ −2.5%，SPY 跌不到一半）→ 买板块 ETF，看相对 SPY")
for etf in ["XLK","XLC","XLY","XLP","XLV","XLF","XLI","XLE","XLB","XLU","XLRE"]:
    pass
rows = {"hist": [], "win": []}
for etf in ["XLK","XLC","XLY","XLP","XLV","XLF","XLI","XLE","XLB","XLU","XLRE"]:
    p = C.prices(etf); sx = spy["ix"]
    for i in range(200, len(p["d"]) - 61):
        d = p["d"][i]; r = p["c"][i] / p["c"][i-1] - 1; j = sx.get(d)
        if j is None or per(d) is None: continue
        rs = spy["c"][j] / spy["c"][j-1] - 1
        if r <= -0.025 and rs > r / 2:
            a = fwd(p, i, 20); b = fwd(spy, j, 20)
            if a is not None and b is not None: rows[per(d)].append(a - b)
for pr, xs in rows.items():
    if xs: print(f"  板块急跌后 20 日相对 SPY {pr} n={len(xs)} 均值 {st.mean(xs)*100:+.1f}% 跑赢比例 {sum(x>0 for x in xs)/len(xs)*100:.0f}%")
# E6 指数急跌日的抗跌股：当天收涨的个股 vs 当天跌得最多的 1/3
print("== E6 指数急跌日（≤−2%）个股：当天抗跌（收涨）vs 跌得最多的三分之一，之后 20 日相对板块")
res = {("hist","up"): [], ("hist","worst"): [], ("win","up"): [], ("win","worst"): []}
for t in C.universe:
    p = C.prices(t); k = C.prices(C.bench.get(t, "SPY"))
    for i in r1:
        d = spy["d"][i]; pr = per(d); a = p["ix"].get(d); b = k["ix"].get(d)
        if pr is None or a is None or b is None or a < 1: continue
        day = p["c"][a] / p["c"][a-1] - 1
        x = fwd(p, a, 20); y = fwd(k, b, 20)
        if x is None or y is None: continue
        if day > 0: res[(pr, "up")].append(x - y)
        elif day < -0.04: res[(pr, "worst")].append(x - y)
for key, xs in res.items():
    if xs: print(f"  {key} n={len(xs)} 20 日相对板块 均值 {st.mean(xs)*100:+.1f}% 跑赢比例 {sum(x>0 for x in xs)/len(xs)*100:.0f}%")

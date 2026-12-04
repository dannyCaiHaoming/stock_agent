"""市场与宏观节点检验 M1–M3。登记见 evals/replay/market-nodes/registration.md（提交 bda7db2）。不用模型。"""
import hashlib, json, math, statistics as st, sys
from collections import defaultdict
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import common as C

S = C.S
EXIT = {"CTRL": "close", "S1a": "hybrid", "S1b": "intraday", "S2": "hybrid", "S4": "close"}
STRATS = ["S1a", "S1b", "S2", "S4"]

# ---------- 策略事件（同 strategy-skeleton/market_filter.py）
events = defaultdict(list)
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in C.universe or not C.period(r["signal_date"]):
        continue
    if abs(r["reaction"]) < 0.05:
        continue
    p = C.prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None:
        continue
    events["S1a" if r["reaction"] > 0 else "S1b"].append((r["ticker"], r["signal_date"], i1, C.bound_stop(p, i0, i1, p["l"][i0])))
seen = set()
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line)
    m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in C.universe or not C.period(day):
        continue
    if m == "baseline_days" or m in ("platform_breakout", "platform_breakout_new_high", "failed_breakdown"):
        p = C.prices(t); i0 = p["ix"].get(day)
        if i0 is None or i0 + 1 >= len(p["d"]):
            continue
        i1 = i0 + 1
        if m == "baseline_days":
            if int(hashlib.sha256(f'{t}:{day}'.encode()).hexdigest(), 16) % 3 and C.period(day) == "hist":
                continue
            events["CTRL"].append((t, day, i1, C.bound_stop(p, i0, i1, None)))
        elif m.startswith("platform_breakout"):
            if (t, day) in seen:
                continue
            seen.add((t, day))
            det = r["detail"]
            events["S2"].append((t, day, i1, C.bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)))
        else:
            b = p["ix"].get(r["detail"].get("break_date"))
            low = min(p["l"][b:i0 + 1]) if b is not None else None
            events["S4"].append((t, day, i1, C.bound_stop(p, i0, i1, low)))

def run(t, i, stop, mode):
    """返回 (含成本 R, 不含成本 R)。"""
    if stop is None:
        return None
    p = C.prices(t)
    r = C.simulate(p, i, stop, 60, mode, 0)
    if not r:
        return None
    c0, C.COST = C.COST, 0.0
    g = C.simulate(p, i, stop, 60, mode, 0)
    C.COST = c0
    return r[0], g[0]

def widen(t, i, stop, k):
    e = C.prices(t)["o"][i]
    return e - k * (e - stop)

def cl(rows):
    """rows: [(R, gross, cluster)] → 平均、聚类标准误、尾部、段数。"""
    if not rows:
        return None
    xs = [r[0] for r in rows]; m = st.mean(xs); n = len(xs)
    g = defaultdict(float)
    for x, _, c in rows:
        g[c] += x - m
    G = len(g)
    se = math.sqrt(sum(v * v for v in g.values()) * (G / (G - 1) if G > 1 else float("nan"))) / n
    tail = sum(r[1] < -2.0001 for r in rows) / n
    return {"n": n, "m": m, "se": se, "tail": tail, "G": G, "worst": min(xs)}

def fmt(s):
    if not s:
        return "n=0"
    return f"n={s['n']:4d} 段={s['G']:3d} 平均 {s['m']:+.3f}R (±{s['se']:.3f}) 超-2R {s['tail']*100:4.1f}% 最差 {s['worst']:+.2f}"

spy, vix, v3m = C.prices("SPY"), C.prices("^VIX"), C.prices("^VIX3M")
vx = dict(zip(vix["d"], vix["c"])); v3 = dict(zip(v3m["d"], v3m["c"]))
sd = spy["d"]

def episodes_of(idx, gap):
    """把触发日（SPY 下标）分段，返回 {下标: 段号}。"""
    out, last, k = {}, -999, -1
    for i in sorted(idx):
        if i - last > gap:
            k += 1
        out[i] = k; last = i
    return out

def month(d):
    return d[:7]

# ================= M1
print("################ M1 VIX 期限倒挂（信号日 VIX/VIX3M > 1）")
inv_idx = [i for i, d in enumerate(sd) if vx.get(d) and v3.get(d) and vx[d] / v3[d] > 1]
inv_ep = episodes_of(inv_idx, 10)
inv_day = {sd[i]: inv_ep[i] for i in inv_idx}
for per in ("hist", "win"):
    print(f"\n==== {per}（倒挂日 {sum(1 for i in inv_idx if C.period(sd[i]) == per)} 天，段 {len({inv_ep[i] for i in inv_idx if C.period(sd[i]) == per})}）")
    pooled = {"base": [], "wide": [], "non": []}
    for strat in ["CTRL"] + STRATS:
        rows = {"base": [], "wide": [], "non": []}
        for t, day, i, stop in events[strat]:
            if C.period(day) != per or stop is None:
                continue
            if day in inv_day:
                a = run(t, i, stop, EXIT[strat]); b = run(t, i, widen(t, i, stop, 1.5), EXIT[strat])
                if a and b:
                    rows["base"].append((*a, inv_day[day])); rows["wide"].append((*b, inv_day[day]))
            else:
                a = run(t, i, stop, EXIT[strat])
                if a:
                    rows["non"].append((*a, month(day)))
        print(f"  {strat:4s} 非倒挂 基准 {fmt(cl(rows['non']))}")
        print(f"  {strat:4s} 倒挂   基准 {fmt(cl(rows['base']))}")
        print(f"  {strat:4s} 倒挂   ×1.5 {fmt(cl(rows['wide']))}")
        if strat != "CTRL":
            for k in pooled:
                pooled[k] += rows[k]
    print(f"  四策略合并 非倒挂 基准 {fmt(cl(pooled['non']))}")
    print(f"  四策略合并 倒挂   基准 {fmt(cl(pooled['base']))}")
    print(f"  四策略合并 倒挂   ×1.5 {fmt(cl(pooled['wide']))}")
    if per == "hist":
        sb, sw = cl(pooled["base"]), cl(pooled["wide"])
        ok = [(k, s) for k, s in (("基准", sb), ("×1.5", sw)) if s and s["tail"] <= 0.03]
        pick = max(ok, key=lambda x: x[1]["m"])[0] if ok else min((("基准", sb), ("×1.5", sw)), key=lambda x: x[1]["tail"])[0]
        skip = all(s["m"] < 0 and s["m"] / s["se"] <= -2 for s in (sb, sw))
        print(f"  ⇒ 按登记：选 {pick}；倒挂期间不开新仓：{'是' if skip else '否'}")

# ================= M2
print("\n################ M2 指数首次回撤 10% 后 20 个交易日暂停")
hi = lambda i: max(spy["c"][max(0, i - 251):i + 1])
dd = [i for i in range(252, len(sd)) if spy["c"][i] / hi(i) - 1 <= -0.10 and spy["c"][i - 1] / hi(i - 1) - 1 > -0.10]
print("  触发日：", ", ".join(sd[i] for i in dd))
dd_ep = episodes_of(dd, 20)
pause = {}
for i in dd:
    for k in range(i, min(i + 20, len(sd))):
        pause.setdefault(sd[k], dd_ep[i])
for per in ("hist", "win"):
    print(f"\n==== {per}")
    pooled = {"p": [], "k": []}; dirs = 0
    for strat in ["CTRL"] + STRATS:
        rows = {"p": [], "k": []}
        for t, day, i, stop in events[strat]:
            if C.period(day) != per or stop is None:
                continue
            a = run(t, i, stop, EXIT[strat])
            if not a:
                continue
            if day in pause:
                rows["p"].append((*a, pause[day]))
            else:
                rows["k"].append((*a, month(day)))
        sp, sk = cl(rows["p"]), cl(rows["k"])
        print(f"  {strat:4s} 暂停期 {fmt(sp)}")
        print(f"  {strat:4s} 其他   {fmt(sk)}")
        if strat != "CTRL":
            pooled["p"] += rows["p"]; pooled["k"] += rows["k"]
            if sp and sk and sp["m"] < sk["m"]:
                dirs += 1
    sp, sk = cl(pooled["p"]), cl(pooled["k"])
    print(f"  四策略合并 暂停期 {fmt(sp)}")
    print(f"  四策略合并 其他   {fmt(sk)}")
    if sp and sk:
        diff = sp["m"] - sk["m"]; t = diff / math.sqrt(sp["se"] ** 2 + sk["se"] ** 2)
        print(f"  差 {diff:+.3f}R，聚类 t {t:+.2f}；暂停期更差的策略数 {dirs}/4")
        if per == "hist":
            ok = sp["m"] < 0 and diff <= -0.3 and t <= -2 and dirs >= 3
            print(f"  ⇒ 按登记：{'采用暂停' if ok else '不采用'}")

# ================= M3
print("\n################ M3 恐慌之后买入")
base = range(252, len(sd) - 1)
p1 = [i for i in base if spy["c"][i] / spy["c"][i - 1] - 1 <= -0.02]
p2 = [i for i in base if vx.get(sd[i], 0) >= 30 and vx.get(sd[i - 1], 0) < 30]
TRIG = {"P1 单日跌≥2%": (p1, episodes_of(p1, 10)), "P2 VIX首次≥30": (p2, episodes_of(p2, 20))}

def spy_rows(idx, epmap, per):
    rows = []
    for i in idx:
        if C.period(sd[i]) != per or i + 1 >= len(sd):
            continue
        a = run("SPY", i + 1, C.bound_stop(spy, i, i + 1, None), "close")
        if a:
            rows.append((*a, epmap[i] if epmap else month(sd[i])))
    return rows

def stock_rows(idx, epmap, per):
    rows = []
    for t in C.universe:
        p = C.prices(t)
        for i in idx:
            d = sd[i]
            if C.period(d) != per:
                continue
            a = p["ix"].get(d)
            if a is None or a < 1 or a + 1 >= len(p["d"]):
                continue
            if p["c"][a] / p["c"][a - 1] - 1 > -0.04:
                continue
            res = run(t, a + 1, C.bound_stop(p, a, a + 1, None), "close")
            if res:
                rows.append((*res, epmap[i]))
    return rows

for per in ("hist", "win"):
    print(f"\n==== {per}")
    ctrlA = cl(spy_rows([i for i in base], None, per))
    rb = []
    for t, day, i, stop in events["CTRL"]:
        if C.period(day) == per and stop is not None:
            a = run(t, i, stop, "close")
            if a:
                rb.append((*a, month(day)))
    ctrlB = cl(rb)
    print(f"  对照 A 任意日买 SPY   {fmt(ctrlA)}")
    print(f"  对照 B 随机入场个股   {fmt(ctrlB)}")
    for name, (idx, ep) in TRIG.items():
        first, got = [], set()
        for i in sorted(idx):
            if ep[i] not in got:
                got.add(ep[i]); first.append(i)
        for lab, fn, ctrl in (("A SPY", spy_rows, ctrlA), ("B 当天跌≥4%的个股", stock_rows, ctrlB)):
            s = cl(fn(idx, ep, per)); s1 = cl(fn(first, ep, per))
            line = f"  {name} {lab:14s} 全部 {fmt(s)}"
            print(line)
            print(f"  {name} {lab:14s} 每段第一天 {fmt(s1)}")
            if s and ctrl and per == "hist":
                diff = s["m"] - ctrl["m"]; t = diff / math.sqrt(s["se"] ** 2 + ctrl["se"] ** 2)
                ok = diff >= 0.3 and t >= 2 and s1 and s1["m"] > ctrl["m"]
                print(f"    比对照 {diff:+.3f}R，聚类 t {t:+.2f}；第一天 {s1['m'] - ctrl['m']:+.3f}R ⇒ {'采用' if ok else '不采用'}")

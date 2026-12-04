"""登记 ⑦：加仓(A)与移动止损(T)。契约见 evals/replay/winner-management/registration.md。"""
import hashlib, json, math, statistics as st, sys
from collections import defaultdict
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import common as C

COST = C.COST
HOT6 = {"IRDM", "VSAT", "PL", "RDW", "BKSY", "RKLB"}
EXIT = {"CTRL": "close", "S1a": "hybrid", "S2": "hybrid"}
S = C.S

# ---------- 事件（照抄 market_filter.py 的事件段，只留 S1a / S2 / CTRL）
events = defaultdict(list); skipped = defaultdict(int)
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in C.universe or not C.period(r["signal_date"]):
        continue
    if abs(r["reaction"]) < 0.05 or r["reaction"] <= 0:
        continue
    p = C.prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None:
        continue
    events["S1a"].append((r["ticker"], r["signal_date"], i1, C.bound_stop(p, i0, i1, p["l"][i0])))
seen = set(); BRK = set()
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line)
    m, t, day = r["moment"], r["ticker"], r["date"]
    if m.startswith("platform_breakout"):
        BRK.add((t, day))
    if t not in C.universe or not C.period(day):
        continue
    if m == "baseline_days" or m.startswith("platform_breakout"):
        p = C.prices(t); i0 = p["ix"].get(day)
        if i0 is None or i0 + 1 >= len(p["d"]):
            continue
        i1 = i0 + 1
        if m == "baseline_days":
            if int(hashlib.sha256(f'{t}:{day}'.encode()).hexdigest(), 16) % 3 and C.period(day) == "hist":
                continue
            events["CTRL"].append((t, day, i1, C.bound_stop(p, i0, i1, None)))
        else:
            if (t, day) in seen:
                continue
            seen.add((t, day))
            det = r["detail"]
            events["S2"].append((t, day, i1, C.bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)))

# ---------- 带细节的模拟（复制 C.simulate，逻辑逐行一致；trail=True 为 T 变体）
def sim(p, i, stop, horizon, mode, trail=False, sig=None):
    entry = p["o"][i]; R = entry - stop
    if R <= 0:
        return None
    cur, pending = stop, False
    end = min(i + horizon - 1, len(p["d"]) - 1)
    peak = entry - 1e18; armed = False

    def fin(price, idx, status, via):
        return dict(R=(price - entry) / R - COST * (entry + (price if status != "open" else 0)) / R,
                    gross=(price - entry) / R, idx=idx, price=price, status=status, via=via,
                    peak=peak, giveback=(peak - price) / R, R0=R, entry=entry)
    for k in range(i, end + 1):
        o, h, l, c = p["o"][k], p["h"][k], p["l"][k], p["c"][k]
        if mode == "hybrid":
            hard = entry - 2 * R
            if k > i and o <= hard:
                return fin(o, k, "stop", "gap")
            if l <= hard:
                return fin(hard, k, "stop", "hard")
        if mode in ("close", "hybrid") and pending:
            return fin(o, k, "stop", "pend")
        peak = max(peak, c)
        if trail:
            if (peak - entry) >= 2 * R:
                armed = True
            if armed:
                cur = max(cur, peak - 3 * sig * entry)
        if c <= cur:
            pending = True
            if k == end and k + 1 < len(p["d"]):
                return fin(p["o"][k + 1], k + 1, "stop", "pend")
    c = p["c"][end]
    status = "open" if (p["d"][end] == p["d"][-1] and end < i + horizon - 1) else "time"
    return fin(c, end, status, "time")

def cl(rows):
    """rows: [(R, gross, cluster)]"""
    if not rows:
        return None
    xs = [r[0] for r in rows]; m = st.mean(xs); n = len(xs)
    g = defaultdict(float)
    for x, _, c in rows:
        g[c] += x - m
    G = len(g)
    se = math.sqrt(sum(v * v for v in g.values()) * (G / (G - 1) if G > 1 else float("nan"))) / n
    se0 = st.pstdev(xs) / math.sqrt(n) if n > 1 else float("nan")
    return dict(n=n, m=m, se=se, t=m / se if se and se == se else float("nan"),
                t0=m / se0 if se0 else float("nan"), tail=sum(r[1] < -2.0001 for r in rows) / n, G=G, worst=min(xs))

def fmt(s):
    if not s: return "n=0"
    return f"n={s['n']} 均值{s['m']:+.3f}R t={s['t']:+.2f}(不聚类{s['t0']:+.2f}) 尾部{s['tail']*100:.1f}% 月数{s['G']}"

# ---------- A 加仓
def add_position(p, i, base, k):
    """base: sim 结果；k: 触发日。返回 (R_add, gross_add, added_exit_idx) 或 None。"""
    j = k + 1
    s_ = C.sigma(p, k)
    if s_ is None:
        return None
    return None

def run_add(t, day, i, stop, strat):
    p = C.prices(t)
    b = sim(p, i, stop, 60, EXIT[strat])
    if b is None:
        return None, None
    X = b["idx"]; entry = b["entry"]; R0 = b["R0"]
    add = None
    for k in range(i + 1, X):   # 入场日之后、离场之前
        if (p["c"][k] - entry) / R0 < 1:
            continue
        if (t, p["d"][k]) not in BRK:
            continue
        alive = X > k and not (b["via"] == "pend" and X == k + 1)
        if not alive:
            continue
        j = k + 1
        raw = None
        # 当天的平台中位（key-moments 里取该股 k 日记录）
        raw = MID.get((t, p["d"][k]))
        sa = C.bound_stop(p, k, j, raw)
        if sa is None or p["o"][j] - sa <= 0:
            add = ("nodata", k); break
        ea = p["o"][j]; Ra = ea - sa; hard = ea - 2 * Ra
        pend = False; res = None
        for m in range(j, X + 1):
            o, l, c = p["o"][m], p["l"][m], p["c"][m]
            if m > j and o <= hard:
                res = (o, "gap"); break
            if l <= hard:
                res = (hard, "hard"); break
            if pend:
                res = (o, "pend"); break
            if m == X:
                res = (b["price"], "base"); break
            if c <= sa:
                pend = True
        px_ = res[0]
        R_a = (px_ - ea) / Ra - COST * (ea + px_) / Ra
        add = (R_a, (px_ - ea) / Ra, k, p["d"][k], res[1])
        break
    return b, add

MID = {}
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line)
    if r["moment"].startswith("platform_breakout"):
        d_ = r["detail"]; key = (r["ticker"], r["date"])
        MID.setdefault(key, (d_["platform_low"] + d_["platform_high"]) / 2)

def report_A(strat, per, excl):
    evs = [e for e in events[strat] if C.period(e[1]) == per and not (excl and e[0] in HOT6)]
    base_rows, add_rows, comb, nd, nodata = [], [], [], 0, 0
    allsr = []
    for t, day, i, stop in evs:
        if stop is None:
            nd += 1; continue
        b, add = run_add(t, day, i, stop, strat)
        if b is None:
            nd += 1; continue
        base_rows.append((b["R"], b["gross"], day[:7]))
        if add and add[0] == "nodata":
            nodata += 1; add = None
        if add:
            R_a, g_a, k, kd, via = add
            add_rows.append((R_a, g_a, kd[:7]))
            comb.append((b["R"], (b["R"] + 0.5 * R_a) / 1.5, day[:7], b["R"] - 0))
    sb = cl(base_rows); sa = cl(add_rows)
    print(f"\n[A {strat} {per} {'剔HOT6' if excl else '全部106'}] 持仓 {fmt(sb)}；无法建仓(止损缺失或R<=0) {nd}；加仓止损缺失 {nodata}")
    print(f"   加仓部分 {fmt(sa)}" + (f"；加仓均值−同策略新开仓均值 = {sa['m']-sb['m']:+.3f}R (单笔均值差的 t≈{(sa['m']-sb['m'])/sa['se']:+.2f})" if sa and sa['se']==sa['se'] and sa['se'] else ""))
    if comb:
        n = len(comb)
        mb = st.mean(c[0] for c in comb); mc = st.mean(c[1] for c in comb)
        d_ = cl([(c[1] - c[0], 0, c[2]) for c in comb])
        print(f"   整笔(仅有加仓的 {n} 笔)：原持仓均值 {mb:+.3f}R；含加仓每单位总风险 {mc:+.3f}R；差 {d_['m']:+.3f}R t={d_['t']:+.2f}")
        print(f"   加仓笔数占该策略持仓 {n/len(base_rows)*100:.1f}%")
        # 全部持仓合并：总盈亏/总风险
        tot_p = sum(r[0] for r in base_rows) + 0.5 * sum(r[0] for r in add_rows)
        tot_r = len(base_rows) + 0.5 * n
        print(f"   全部持仓合计：不加仓 {sum(r[0] for r in base_rows)/len(base_rows):+.3f}R/单位风险 → 加仓后 {tot_p/tot_r:+.3f}R/单位总风险")
    return sa, sb

# ---------- T 移动止损
def report_T(strat, per, excl):
    evs = [e for e in events[strat] if C.period(e[1]) == per and not (excl and e[0] in HOT6)]
    A, B, D, nd = [], [], [], 0
    gb_o = gb_t = changed = 0
    for t, day, i, stop in evs:
        if stop is None:
            nd += 1; continue
        p = C.prices(t)
        o_ = sim(p, i, stop, 60, EXIT[strat])
        if o_ is None:
            nd += 1; continue
        sg = C.sigma(p, C.prices(t)["ix"][day])
        n_ = sim(p, i, stop, 60, EXIT[strat], trail=True, sig=sg)
        cl_ = day[:7]
        A.append((o_["R"], o_["gross"], cl_)); B.append((n_["R"], n_["gross"], cl_)); D.append((n_["R"] - o_["R"], 0, cl_))
        gb_o += o_["giveback"] >= 2; gb_t += n_["giveback"] >= 2
        changed += abs(n_["R"] - o_["R"]) > 1e-12
    print(f"\n[T {strat} {per} {'剔HOT6' if excl else '全部106'}] 无法建仓 {nd}")
    print(f"   原规则 {fmt(cl(A))}")
    print(f"   移动止损 {fmt(cl(B))}")
    dd = cl(D)
    print(f"   配对 ΔR(新−旧) 均值{dd['m']:+.4f}R t={dd['t']:+.2f}(不聚类{dd['t0']:+.2f})，结果有变化的笔数 {changed}/{len(A)}")
    print(f"   最高收盘回吐≥2R 的笔数：原 {gb_o}，移动止损 {gb_t}")
    return dd

# 自检：sim 与 C.simulate 一致
bad = tot = 0
for strat in EXIT:
    for t, day, i, stop in events[strat][:3000]:
        if stop is None: continue
        p = C.prices(t); a = C.simulate(p, i, stop, 60, EXIT[strat], 0); b = sim(p, i, stop, 60, EXIT[strat])
        if (a is None) != (b is None): bad += 1; continue
        if a: tot += 1; bad += abs(a[0] - b["R"]) > 1e-9
print(f"自检 sim vs C.simulate: 比较 {tot}，不一致 {bad}")
for strat in EXIT:
    for per in ("hist", "win"):
        print(f"事件数 {strat} {per}: {sum(1 for e in events[strat] if C.period(e[1])==per)}")

print("\n################ A 加仓")
for per in ("hist", "win"):
    for excl in (True, False):
        for strat in ("S1a", "S2", "CTRL"):
            report_A(strat, per, excl)
print("\n################ T 移动止损")
for per in ("hist", "win"):
    for excl in (True, False):
        for strat in ("S1a", "S2", "CTRL"):
            report_T(strat, per, excl)

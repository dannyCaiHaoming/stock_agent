"""登记 ②：持仓中跌破——离场还是持有。登记见 evals/replay/hold-breakdown/registration.md（提交 85fc727）。不用模型。"""
import hashlib, json, math, statistics as st, sys
from collections import defaultdict
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import common as C

S = C.S
HOT6 = {"IRDM", "VSAT", "PL", "RDW", "BKSY", "RKLB"}
EXIT = {"CTRL": "close", "S1a": "hybrid", "S2": "hybrid"}
STRATS = ["CTRL", "S1a", "S2"]

# ---------- 事件（同 market_filter / market-nodes，只留历史段与三个策略）
events = defaultdict(list)
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in C.universe or C.period(r["signal_date"]) != "hist":
        continue
    if abs(r["reaction"]) < 0.05 or r["reaction"] <= 0:
        continue
    p = C.prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None:
        continue
    events["S1a"].append((r["ticker"], r["signal_date"], i1, C.bound_stop(p, i0, i1, p["l"][i0])))
seen = set(); BRK = defaultdict(set)
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line)
    m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in C.universe:
        continue
    if m in ("platform_breakdown", "platform_breakdown_new_low"):
        BRK[t].add(day)
    if C.period(day) != "hist":
        continue
    if m == "baseline_days" or m in ("platform_breakout", "platform_breakout_new_high"):
        p = C.prices(t); i0 = p["ix"].get(day)
        if i0 is None or i0 + 1 >= len(p["d"]):
            continue
        i1 = i0 + 1
        if m == "baseline_days":
            if int(hashlib.sha256(f'{t}:{day}'.encode()).hexdigest(), 16) % 3:
                continue
            events["CTRL"].append((t, day, i1, C.bound_stop(p, i0, i1, None)))
        else:
            if (t, day) in seen:
                continue
            seen.add((t, day))
            det = r["detail"]
            events["S2"].append((t, day, i1, C.bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)))

K8 = defaultdict(list)
for line in open(S / "events-8k.jsonl"):
    r = json.loads(line)
    a = r.get("detail", {}).get("accepted_ny")
    if a:
        K8[r["ticker"]].append(a)
D0 = defaultdict(set)
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] == "event":
        D0[r["ticker"]].add(r["signal_date"])

def alive_through(p, i1, stop, mode, m):
    """持仓在 m 收盘时是否仍在（同 forward-nodes.positions；收盘模式无 -2R 硬止损）。"""
    entry = p["o"][i1]; R = entry - stop; hard = entry - 2 * R
    for k in range(i1, m + 1):
        if mode == "hybrid" and ((k > i1 and p["o"][k] <= hard) or p["l"][k] <= hard):
            return False
        if p["c"][k] <= stop or k - i1 + 1 >= 60:
            return False
    return True

rows = []   # dict
excl = defaultdict(int)
for strat in STRATS:
    for t, day, i1, stop in events[strat]:
        if stop is None:
            excl["无止损"] += 1; continue
        p = C.prices(t)
        res = C.simulate(p, i1, stop, 60, EXIT[strat], 0)
        if not res:
            excl["R<=0"] += 1; continue
        entry = p["o"][i1]; R = entry - stop
        m = None
        for k in range(i1 + 1, min(i1 + 60, len(p["d"]) - 1)):
            if p["d"][k] in BRK[t] and alive_through(p, i1, stop, EXIT[strat], k):
                m = k; break
        if m is None:
            continue
        o2 = p["o"][m + 1]
        r_exit = (o2 - entry) / R - C.COST * (entry + o2) / R
        dm = p["d"][m]
        bp = C.prices(C.bench.get(t, "SPY")); bi = bp["ix"].get(dm)
        if bi is None or bi < 1:
            excl["无板块数据"] += 1; ext = False
        else:
            ext = bp["c"][bi] / bp["c"][bi - 1] - 1 <= -0.01
        lo = p["d"][m - 2]
        k8 = any((a[:10] >= lo and a[:10] < dm) or (a[:10] == dm and a[11:16] < "16:00") for a in K8[t])
        pe = any(p["d"][m - 10] <= x <= dm for x in D0[t])
        rows.append(dict(strat=strat, t=t, hot=t in HOT6, ym=dm[:7], dR=r_exit - res[0], rx=r_exit, rh=res[0],
                         ext=ext, k8=k8, pead=pe, up=p["c"][m] > entry, day=dm))

def cl(xs, cs):
    n = len(xs)
    if n == 0: return None
    m = st.mean(xs); g = defaultdict(float)
    for x, c in zip(xs, cs): g[c] += x - m
    G = len(g)
    se = math.sqrt(sum(v * v for v in g.values()) * (G / (G - 1) if G > 1 else float("nan"))) / n
    return dict(n=n, m=m, med=st.median(xs), se=se, t=m / se if se and se == se else float("nan"), G=G)

def fmt(s):
    if not s: return "n=0"
    return f"n={s['n']:4d} 月={s['G']:3d} ΔR均值 {s['m']:+.3f} 中位 {s['med']:+.3f} se {s['se']:.3f} t {s['t']:+.2f}"

def sel(rs, f): return [r for r in rs if f(r)]
def stat(rs): return cl([r["dR"] for r in rs], [r["ym"] for r in rs])

print(f"总节点（含热门）{len(rows)}；排除 {dict(excl)}")
for label, pool in (("主口径（剔除 HOT6）", sel(rows, lambda r: not r["hot"])), ("敏感性（全部 106 只）", rows)):
    print(f"\n################ {label}")
    for s in STRATS:
        print(f"  {s:5s} {fmt(stat(sel(pool, lambda r: r['strat'] == s)))}")
    a = stat(pool); print(f"  合计  {fmt(a)}")
    if a:
        v = "离场更好" if a["m"] >= 0.15 and a["t"] >= 2 else "持有更好" if a["m"] <= -0.15 and a["t"] <= -2 else "无结论"
        print(f"  H1 ⇒ {v}")
    print("  平均 R：离场 %+.3f 持有 %+.3f" % (st.mean(r["rx"] for r in pool), st.mean(r["rh"] for r in pool)))
    for name, f in (("外部", lambda r: r["ext"]), ("自身", lambda r: not r["ext"]), ("有8-K", lambda r: r["k8"]),
                    ("无8-K", lambda r: not r["k8"]), ("财报后", lambda r: r["pead"]), ("非财报后", lambda r: not r["pead"]),
                    ("浮盈", lambda r: r["up"]), ("浮亏", lambda r: not r["up"])):
        print(f"  {name:6s} {fmt(stat(sel(pool, f)))}")
    e, o = stat(sel(pool, lambda r: r["ext"])), stat(sel(pool, lambda r: not r["ext"]))
    if e and o:
        diff = o["m"] - e["m"]; t = diff / math.sqrt(o["se"] ** 2 + e["se"] ** 2)
        print(f"  H2 自身−外部 = {diff:+.3f}R, t {t:+.2f} ⇒ {'通过' if diff >= 0.3 and t >= 2 else '不通过'}")
    for s in STRATS:
        ps = sel(pool, lambda r: r["strat"] == s)
        e, o = stat(sel(ps, lambda r: r["ext"])), stat(sel(ps, lambda r: not r["ext"]))
        print(f"    {s} 外部 {fmt(e)} | 自身 {fmt(o)}")

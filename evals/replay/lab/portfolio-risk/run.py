"""登记 ⑧ 组合层面的风险。登记见 evals/replay/portfolio-risk/registration.md。"""
import sys
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import hashlib, json, statistics as st
from collections import defaultdict
import common as C

HOT6 = {"IRDM", "VSAT", "PL", "RDW", "BKSY", "RKLB"}
HISTR, WINR = ("2019-01-01", "2025-12-31"), ("2026-07-01", "2026-11-30")
def per(day):
    return "hist" if HISTR[0] <= day <= HISTR[1] else "win" if WINR[0] <= day <= WINR[1] else None

def sim(p, i, stop, horizon=60):
    """hybrid, be=0。返回 (R, 状态, 离场下标, 是否开盘离场)。"""
    entry = p["o"][i]; R = entry - stop
    if R <= 0: return None
    cost = lambda x: C.COST * (entry + x) / R
    pending = False
    end = min(i + horizon - 1, len(p["d"]) - 1)
    for k in range(i, end + 1):
        o, l, c = p["o"][k], p["l"][k], p["c"][k]
        hard = entry - 2 * R
        if k > i and o <= hard: return (o - entry) / R - cost(o), "stop", k, True
        if l <= hard: return (hard - entry) / R - cost(hard), "stop", k, False
        if pending: return (o - entry) / R - cost(o), "stop", k, True
        if c <= stop:
            pending = True
            if k == end and k + 1 < len(p["d"]):
                o2 = p["o"][k + 1]
                return (o2 - entry) / R - cost(o2), "stop", k + 1, True
    c = p["c"][end]
    status = "open" if (p["d"][end] == p["d"][-1] and end < i + horizon - 1) else "time"
    return (c - entry) / R - cost(c if status == "time" else 0), status, end, False

# ---------- 事件（照抄 market_filter 的 S1a 与 S2）
raw = []   # (策略, 代码, 信号日, 入场下标, 止损)
seen = set()
for line in open(C.S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in C.universe or not (per(r["signal_date"]) or r["signal_date"] <= WINR[1] and r["signal_date"] >= HISTR[0]):
        continue
    if r["reaction"] <= 0 or r["reaction"] < 0.05: continue
    p = C.prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None: continue
    raw.append(("S1a", r["ticker"], r["signal_date"], i1, C.bound_stop(p, i0, i1, p["l"][i0])))
for line in open(C.S / "key-moments.jsonl"):
    r = json.loads(line); m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in C.universe or not per(day) or not m.startswith("platform_breakout"): continue
    p = C.prices(t); i0 = p["ix"].get(day)
    if i0 is None or i0 + 1 >= len(p["d"]) or (t, day) in seen: continue
    seen.add((t, day)); det = r["detail"]; i1 = i0 + 1
    raw.append(("S2", t, day, i1, C.bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)))

cal = C.prices("SPY")["d"]; cix = {d: i for i, d in enumerate(cal)}
trades = []
for s, t, sd, i, stop in raw:
    p = C.prices(t)
    if stop is None or i >= len(p["d"]): continue
    r = sim(p, i, stop)
    if not r or p["d"][i] not in cix: continue
    R, status, j, at_open = r
    e, x = cix[p["d"][i]], cix[p["d"][j]]
    ent = p["o"][i]; unit = ent - stop
    daily = {}   # 日历下标 -> 收盘未实现 R（离场日以前）
    for k in range(i, j):
        if p["d"][k] in cix: daily[cix[p["d"][k]]] = (p["c"][k] - ent) / unit
    trades.append(dict(s=s, t=t, sd=sd, e=e, x=x, R=R, status=status, rel=x if at_open else x + 1,
                       daily=daily, key=hashlib.sha256(f"pf:{t}:{sd}".encode()).hexdigest(), per=per(p["d"][i]) or per(sd)))
trades = [x for x in trades if x["per"]]
trades.sort(key=lambda x: (x["e"], x["key"]))

def select(ts, cap, sec):
    acc, skipped = [], []
    for tr in ts:
        if cap is None: acc.append(tr); continue
        held = [a for a in acc if a["rel"] > tr["e"]]
        if len(held) >= cap or (sec and sum(1 for a in held if C.bench.get(a["t"], "SPY") == C.bench.get(tr["t"], "SPY")) >= sec):
            skipped.append(tr); continue
        acc.append(tr)
    return acc, skipped

def metrics(acc, skipped, lo, hi):
    n = hi - lo + 1
    eq = [0.0] * n; real = 0.0
    byx = defaultdict(float)
    for a in acc: byx[a["x"]] += a["R"]
    hold = [0] * n
    for d in range(lo, hi + 1):
        real += byx.get(d, 0.0)
        un = 0.0
        for a in acc:
            if d in a["daily"]: un += a["daily"][d]; hold[d - lo] += 1
        eq[d - lo] = real + un
    peak, mdd = 0.0, 0.0
    for v in eq:
        peak = max(peak, v); mdd = max(mdd, peak - v)
    tot = sum(a["R"] for a in acc)
    # 最差月：按月末权益差
    mo = {}
    for d in range(lo, hi + 1): mo[cal[d][:7]] = eq[d - lo]
    prev, worst = 0.0, (0.0, "")
    for k in sorted(mo):
        ch = mo[k] - prev; prev = mo[k]
        if ch < worst[0]: worst = (ch, k)
    # 最差周：按离场日所在周一，止损且亏损的已实现 R
    wk = defaultdict(float)
    import datetime as dt
    for a in acc:
        if a["status"] == "stop" and a["R"] < 0:
            dd = dt.date.fromisoformat(cal[a["x"]]); wk[(dd - dt.timedelta(days=dd.weekday())).isoformat()] += a["R"]
    ww = min(wk.items(), key=lambda kv: kv[1]) if wk else ("", 0.0)
    active = [h for h in hold if h > 0] or [0]
    yr = defaultdict(float)
    for a in acc: yr[cal[a["e"]][:4]] += a["R"]
    return dict(n=len(acc), tot=tot, mdd=mdd, ratio=tot / mdd if mdd else float("nan"), worst_m=worst, worst_w=ww,
                hmed=st.median(hold), hmed_act=st.median(active), hmax=max(hold), yr=dict(sorted(yr.items())),
                skip=len(skipped), skip_avg=st.mean([s["R"] for s in skipped]) if skipped else float("nan"))

def run(label, ts, per_name):
    sub = [x for x in ts if x["per"] == per_name]
    if not sub: print(label, "无交易"); return {}
    lo = min(x["e"] for x in sub); hi = max(x["x"] for x in sub)
    res = {}
    for name, cap, sec in (("C0", None, None), ("C8", 8, None), ("C8s", 8, 3)):
        acc, sk = select(sub, cap, sec); m = metrics(acc, sk, lo, hi); res[name] = m
        print(f"{label} {per_name} {name:3s} n={m['n']:5d} 总R={m['tot']:+8.1f} 最大回撤={m['mdd']:6.1f} 比值={m['ratio']:5.2f} "
              f"最差月={m['worst_m'][0]:+6.1f}({m['worst_m'][1]}) 最差周止损={m['worst_w'][1]:+6.1f}({m['worst_w'][0]}) "
              f"持仓中位(全日)={m['hmed']:.0f} 中位(持仓日)={m['hmed_act']:.0f} 最大={m['hmax']} 跳过={m['skip']} 跳过均R={m['skip_avg']:+.3f}")
        print("    各年 R:", {k: round(v, 1) for k, v in m["yr"].items()})
    return res

for scope, f in (("主口径剔除HOT6", lambda x: x["t"] not in HOT6), ("敏感性全部106", lambda x: True)):
    for pname, strats in (("P1", {"S1a"}), ("P2", {"S1a", "S2"})):
        ts = [x for x in trades if f(x) and x["s"] in strats]
        print(f"\n=== {scope} {pname} 交易数 hist={sum(1 for x in ts if x['per']=='hist')} win={sum(1 for x in ts if x['per']=='win')}")
        for pn in ("hist", "win"): run(f"{scope} {pname}", ts, pn)
print("\n最近事件日期 S2:", max((x['sd'] for x in trades if x['s']=='S2'), default=None), "S1a:", max((x['sd'] for x in trades if x['s']=='S1a'), default=None))

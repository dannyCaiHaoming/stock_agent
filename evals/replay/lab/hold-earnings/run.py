"""登记 ④：持有中遇到财报。登记见 evals/replay/hold-earnings/registration.md（提交 85fc727）。不用模型。"""
import hashlib, json, math, statistics as st, sys
from collections import defaultdict
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import common as C

S = C.S
EXIT = {"CTRL": "close", "S1a": "hybrid", "S2": "hybrid", "S4": "close"}
STRATS = ["CTRL", "S1a", "S2", "S4"]
HOT6 = {"IRDM", "VSAT", "PL", "RDW", "BKSY", "RKLB"}

events = defaultdict(list)
earn = defaultdict(dict)   # ticker -> {P下标: signal_date下标 D0}
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in C.universe:
        continue
    p = C.prices(r["ticker"]); ip = p["ix"].get(r["p_date"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if ip is not None and i0 is not None:
        earn[r["ticker"]].setdefault(ip, i0)
    if not C.period(r["signal_date"]) or abs(r["reaction"]) < 0.05 or r["reaction"] <= 0:
        continue
    if i0 is None or i1 is None:
        continue
    events["S1a"].append((r["ticker"], r["signal_date"], i1, C.bound_stop(p, i0, i1, p["l"][i0])))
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

def sim(p, i, stop, mode):
    """返回 (含成本 R, 不含成本 R, 持有天数, 状态)。"""
    r = C.simulate(p, i, stop, 60, mode, 0)
    if not r:
        return None
    c0, C.COST = C.COST, 0.0
    g = C.simulate(p, i, stop, 60, mode, 0)
    C.COST = c0
    return r[0], g[0], r[2], r[1]

def in_at_close(p, i, stop, mode, P):
    """P 日收盘时持仓是否仍在（与 simulate 的离场规则一致，be=0）。"""
    entry = p["o"][i]; R = entry - stop
    end = min(i + 59, len(p["d"]) - 1)
    pending = False
    for k in range(i, min(P, end) + 1):
        o, l, c = p["o"][k], p["l"][k], p["c"][k]
        if mode == "hybrid":
            hard = entry - 2 * R
            if (k > i and o <= hard) or l <= hard:
                return False
        if pending:
            return False
        if c <= stop:
            return False        # 收盘触发止损，次日开盘离场：P 收盘已视为离场
        if k == end:
            return False        # 持满 60 天，当日收盘离场
    return P <= end

def month(d):
    return d[:7]

def cl(rows):
    """rows: [(x, gross, cluster)]。"""
    if not rows:
        return None
    xs = [r[0] for r in rows]; m = st.mean(xs); n = len(xs)
    g = defaultdict(float)
    for x, _, c in rows:
        g[c] += x - m
    G = len(g)
    se = math.sqrt(sum(v * v for v in g.values()) * (G / (G - 1) if G > 1 else float("nan"))) / n
    return {"n": n, "m": m, "se": se, "G": G, "t": m / se if se and se == se else float("nan")}

def tail(xs):
    return sum(x < -2.0001 for x in xs) / len(xs) if xs else float("nan")

def analyse(label, hot_excl):
    print(f"\n################ {label}")
    allpos = 0; met = 0; tail_total = 0; tail_d0 = 0
    rows = defaultdict(list)   # 策略 -> 遇到财报的持仓
    for strat in STRATS:
        for t, day, i, stop in events[strat]:
            if C.period(day) != "hist" or stop is None or (hot_excl and t in HOT6):
                continue
            p = C.prices(t); res = sim(p, i, stop, EXIT[strat])
            if not res:
                continue
            v0, g0, days, status = res
            allpos += 1
            exit_i = i + days
            # 尾部归因：超 -2R 且离场日 = 某财报反应日 D0 或 D0 次日
            if g0 < -2.0001:
                tail_total += 1
                if any(d0 in (exit_i, exit_i - 1) for d0 in earn[t].values()):
                    tail_d0 += 1
            Ps = sorted(q for q in earn[t] if q >= i)
            if not Ps:
                continue
            P = Ps[0]                 # 第一次财报
            if not in_at_close(p, i, stop, EXIT[strat], P):
                continue
            met += 1
            entry = p["o"][i]; R = entry - stop; c = p["c"][P]
            g2 = (c - entry) / R; v2 = g2 - C.COST * (entry + c) / R
            v1 = 0.5 * v2 + 0.5 * v0; g1 = 0.5 * g2 + 0.5 * g0
            rows[strat].append({"v0": v0, "v1": v1, "v2": v2, "g0": g0, "g1": g1, "g2": g2, "m": month(day)})
    print(f"全部持仓 {allpos}，遇到财报 {met}（{met/allpos*100:.1f}%）；超 -2R 亏损 {tail_total}，其中离场日 = D0 或 D0 次日 {tail_d0}（{tail_d0/max(1,tail_total)*100:.1f}%）")
    rows["合并"] = [x for s in STRATS for x in rows[s]]
    verdict = None
    for strat in STRATS + ["合并"]:
        R_ = rows[strat]
        if not R_:
            print(f"{strat}: n=0"); continue
        print(f"\n[{strat}] 遇到财报 n={len(R_)}")
        t0 = tail([x["g0"] for x in R_])
        info = {}
        for k in ("0", "1", "2"):
            xs = [x["v" + k] for x in R_]
            print(f"  V{k} 平均 {st.mean(xs):+.3f}R  超-2R {tail([x['g'+k] for x in R_])*100:5.1f}%  最差 {min(xs):+.2f}")
        for k in ("1", "2"):
            c = cl([(x["v" + k] - x["v0"], 0, x["m"]) for x in R_])
            tk = tail([x["g" + k] for x in R_])
            red = (t0 - tk) / t0 if t0 > 0 else float("nan")
            ok = red >= 0.30 and (c["m"] + 0.1 > 0)  # ΔR ≥ -0.1R
            info[k] = (ok, st.mean(x["v" + k] for x in R_), red, c)
            print(f"  V{k}-V0 ΔR {c['m']:+.3f} (±{c['se']:.3f}) 聚类 t {c['t']:+.2f} 月份数 {c['G']}；超-2R 比例相对 V0 降低 {red*100:.1f}%  ⇒ {'满足' if ok else '不满足'}")
        if strat == "合并":
            cand = [(k, v[1]) for k, v in info.items() if v[0]]
            verdict = max(cand, key=lambda x: x[1])[0] if cand else None
            print(f"  ⇒ 按登记（合并）：{'采用 V' + verdict if verdict else '照常持有穿越财报（V0）'}")
    return verdict

analyse("主口径（剔除 HOT6）", True)
analyse("敏感性（全部 106 只）", False)

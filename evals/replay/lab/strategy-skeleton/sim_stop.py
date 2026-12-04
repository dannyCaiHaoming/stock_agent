"""策略骨架（阶段 A）：机械版本的进出场模拟。登记见 evals/replay/strategy-skeleton/registration.md。"""
import hashlib, json, math, statistics as st, sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, ".")
from product.mcp import data_tools as d

S = Path(".local/cache/derived/signals")
OUT = Path(".local/runs/strategy-skeleton")
HIST, WIN = ("2019-01-01", "2025-12-31"), ("2026-07-01", "2026-11-20")
LAST = "2026-11-30"
COST = 0.001

universe = []
for line in open("evals/replay/universe.txt"):
    if not line.startswith("#"):
        universe += [t for t in line.split() if t not in universe]
bench = json.load(open(S / "meta.json"))["benchmarks"]

PX = {}
def prices(t):
    if t not in PX:
        for attempt in range(4):
            try:
                rows = d.get_price_history(t, start="2018-06-01", end=LAST, max_rows=6000)["rows"]
                break
            except Exception:  # noqa: BLE001 - 网络超时重试
                if attempt == 3:
                    raise
                import time; time.sleep(5)
        out = {"d": [], "o": [], "h": [], "l": [], "c": []}
        for r in rows:
            if not r[4] or not r[1]:
                continue
            f = float(r[5] or r[4]) / float(r[4])
            out["d"].append(r[0]); out["o"].append(float(r[1]) * f); out["h"].append(float(r[2]) * f)
            out["l"].append(float(r[3]) * f); out["c"].append(float(r[5] or r[4]))
        out["ix"] = {x: i for i, x in enumerate(out["d"])}
        PX[t] = out
    return PX[t]

def sigma(p, i):
    c = p["c"]
    if i < 21:
        return None
    r = [c[k] / c[k - 1] - 1 for k in range(i - 19, i + 1)]
    return st.pstdev(r) or None

def sector_weak(t, day):
    p = prices(bench.get(t, "SPY")); i = p["ix"].get(day)
    if i is None or i < 50:
        return None
    return p["c"][i] < sum(p["c"][i - 49:i + 1]) / 50

def simulate(p, i, stop, horizon, mode, be):
    """入场 = 第 i 日开盘。返回 (R, 状态, 持有天数)。"""
    entry = p["o"][i]
    R = entry - stop
    if R <= 0:
        return None
    cur, pending = stop, False
    end = min(i + horizon - 1, len(p["d"]) - 1)
    for k in range(i, end + 1):
        o, h, l, c = p["o"][k], p["h"][k], p["l"][k], p["c"][k]
        if mode == "hybrid":
            hard = entry - 2 * R
            if k > i and o <= hard:
                return (o - entry) / R - COST * (entry + o) / R, "stop", k - i
            if l <= hard:
                return (hard - entry) / R - COST * (entry + hard) / R, "stop", k - i
        if mode in ("close", "hybrid") and pending:
            return (o - entry) / R - COST * (entry + o) / R, "stop", k - i
        if mode == "intraday":
            if k > i and o <= cur:
                return (o - entry) / R - COST * (entry + o) / R, "stop", k - i
            if l <= cur:
                return (cur - entry) / R - COST * (entry + cur) / R, "stop", k - i
        if mode in ("close", "hybrid") and c <= cur:
            pending = True
            if k == end and k + 1 < len(p["d"]):
                o2 = p["o"][k + 1]
                return (o2 - entry) / R - COST * (entry + o2) / R, "stop", k + 1 - i
        if be and (c - entry) >= be * R:
            cur = max(cur, entry)
    c = p["c"][end]
    status = "open" if (p["d"][end] == p["d"][-1] and end < i + horizon - 1) else "time"
    return (c - entry) / R - COST * (entry + (c if status == "time" else 0)) / R, status, end - i

def bound_stop(p, i_sig, i_entry, raw):
    s = sigma(p, i_sig)
    if s is None:
        return None
    entry = p["o"][i_entry]
    dist = entry - raw if raw is not None else 2 * s * entry
    dist = min(max(dist, s * entry), 4 * s * entry)
    return entry - dist

def period(day):
    return "hist" if HIST[0] <= day <= HIST[1] else "win" if WIN[0] <= day <= WIN[1] else None

# ---------- 事件
events = defaultdict(list)   # 策略 -> [(ticker, signal_day, entry_index, stop)]
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in universe or not period(r["signal_date"]):
        continue
    if abs(r["reaction"]) < 0.05:
        continue
    p = prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None:
        continue
    stop = bound_stop(p, i0, i1, p["l"][i0])
    events["S1a" if r["reaction"] > 0 else "S1b"].append((r["ticker"], r["signal_date"], i1, stop))
seen = set()
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line)
    m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in universe or not period(day):
        continue
    if m == "baseline_days" or m in ("platform_breakout", "platform_breakout_new_high", "failed_breakdown"):
        p = prices(t); i0 = p["ix"].get(day)
        if i0 is None or i0 + 1 >= len(p["d"]):
            continue
        i1 = i0 + 1
        if m == "baseline_days":
            if int(hashlib.sha256(f'{t}:{day}'.encode()).hexdigest(), 16) % 3 and period(day) == "hist":   # 历史段随机对照抽 1/3，节省时间
                continue
            events["CTRL"].append((t, day, i1, bound_stop(p, i0, i1, None)))
        elif m.startswith("platform_breakout"):
            if (t, day) in seen:
                continue
            seen.add((t, day))
            det = r["detail"]
            events["S2"].append((t, day, i1, bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)))
        else:
            b = p["ix"].get(r["detail"].get("break_date"))
            low = min(p["l"][b:i0 + 1]) if b is not None else None
            events["S4"].append((t, day, i1, bound_stop(p, i0, i1, low)))

# ---------- 模拟
def stats(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    w = [x for x in xs if x > 0]; l = [x for x in xs if x <= 0]
    return {"n": len(xs), "avgR": st.mean(xs), "win": len(w) / len(xs), "avg_win": st.mean(w) if w else 0,
            "avg_loss": st.mean(l) if l else 0, "payoff": abs(st.mean(w) / st.mean(l)) if w and l else None,
            "worst": min(xs), "beyond2R": sum(x < -2.05 for x in xs) / len(xs), "se": (st.pstdev(xs) / math.sqrt(len(xs)))}

variants = [(m, 0, 60) for m in ("close", "intraday", "hybrid")]
results = {}
GROSS = {}
for strat, evs in events.items():
    for v in variants:
        for per in ("hist", "win"):
            for filt in (("all",) if strat == "CTRL" else ("all", "sector_ok")):
                xs = []
                for t, day, i, stop in evs:
                    if period(day) != per or stop is None:
                        continue
                    if filt == "sector_ok" and sector_weak(t, day):
                        continue
                    res = simulate(prices(t), i, stop, v[2], v[0], v[1])
                    if res:
                        xs.append(res[0])
                        c0, COST = COST, 0.0
                        g = simulate(prices(t), i, stop, v[2], v[0], v[1])
                        COST = c0
                        GROSS.setdefault((strat, v, per, filt), []).append(g[0])
                results[(strat, v, per, filt)] = stats(xs)
                gx = GROSS.get((strat, v, per, filt), [])
                if results[(strat, v, per, filt)]:
                    results[(strat, v, per, filt)]["beyond2R"] = sum(x < -2.0001 for x in gx) / len(gx)
json.dump({f"{k[0]}|{k[1][0]}|be{k[1][1]}|h{k[1][2]}|{k[2]}|{k[3]}": v for k, v in results.items()},
          open(OUT / "results-stop-gross.json", "w"), indent=1)

def fmt(s):
    if not s:
        return "n=0"
    return (f"n={s['n']:5d} 平均 {s['avgR']:+.3f}R (±{s['se']:.3f}) 胜率 {s['win']*100:3.0f}% "
            f"赚 {s['avg_win']:+.2f} 亏 {s['avg_loss']:+.2f} 盈亏比 {s['payoff'] or float('nan'):.2f} "
            f"最差 {s['worst']:+.2f} 超-2R {s['beyond2R']*100:.1f}%")

for strat in ["CTRL", "S1a", "S1b", "S2", "S4"]:
    print(f"\n== {strat}")
    for v in variants:
        print(f"  {v[0]:8s} 历史 {fmt(results[(strat, v, 'hist', 'all')])}")
    ok = [v for v in variants if results[(strat, v, "hist", "all")]["beyond2R"] <= 0.03]
    best = max(ok, key=lambda v: results[(strat, v, "hist", "all")]["avgR"]) if ok else None
    print(f"  按标准选：{best}")
    for v in variants:
        print(f"  {v[0]:8s} 窗口 {fmt(results[(strat, v, 'win', 'all')])}")

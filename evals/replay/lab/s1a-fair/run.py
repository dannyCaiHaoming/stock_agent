"""登记 ①：公平口径重算。登记见 evals/replay/s1a-fair/registration.md。"""
import sys
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import hashlib, json, math, statistics as st
from collections import defaultdict
import common as C

HOT6 = {"IRDM", "VSAT", "PL", "RDW", "BKSY", "RKLB"}
EXIT = {"CTRL": "close", "S1a": "hybrid", "S1b": "intraday", "S2": "hybrid", "S4": "close"}
S, period, prices = C.S, C.period, C.prices
universe = C.universe
ev = defaultdict(list)  # (t, day, i0, i1, stopA)
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in universe or not period(r["signal_date"]): continue
    if abs(r["reaction"]) < 0.05: continue
    p = prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None: continue
    ev["S1a" if r["reaction"] > 0 else "S1b"].append((r["ticker"], r["signal_date"], i0, i1, C.bound_stop(p, i0, i1, p["l"][i0])))
seen = set()
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line); m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in universe or not period(day): continue
    if m == "baseline_days" or m in ("platform_breakout", "platform_breakout_new_high", "failed_breakdown"):
        p = prices(t); i0 = p["ix"].get(day)
        if i0 is None or i0 + 1 >= len(p["d"]): continue
        i1 = i0 + 1
        if m == "baseline_days":
            if int(hashlib.sha256(f'{t}:{day}'.encode()).hexdigest(), 16) % 3 and period(day) == "hist": continue
            ev["CTRL"].append((t, day, i0, i1, C.bound_stop(p, i0, i1, None)))
        elif m.startswith("platform_breakout"):
            if (t, day) in seen: continue
            seen.add((t, day)); det = r["detail"]
            ev["S2"].append((t, day, i0, i1, C.bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)))
        else:
            b = p["ix"].get(r["detail"].get("break_date"))
            low = min(p["l"][b:i0 + 1]) if b is not None else None
            ev["S4"].append((t, day, i0, i1, C.bound_stop(p, i0, i1, low)))

def cl(rows):
    xs = [r[0] for r in rows]; n = len(xs)
    if n < 2: return None
    m = st.mean(xs); g = defaultdict(float)
    for x, c in rows: g[c] += x - m
    G = len(g)
    se = math.sqrt(sum(v * v for v in g.values()) * (G / (G - 1) if G > 1 else float("nan"))) / n
    return {"n": n, "m": m, "med": st.median(xs), "se_u": st.pstdev(xs) / math.sqrt(n), "se": se, "G": G}

def ret(kind, strat, e):
    t, day, i0, i1, stopA = e; p = prices(t)
    if kind == "A":
        if stopA is None: return None
        r = C.simulate(p, i1, stopA, 60, EXIT[strat], 0)
    elif kind == "B":
        s = C.bound_stop(p, i0, i1, None)
        if s is None: return None
        r = C.simulate(p, i1, s, 60, "close", 0)
    else:
        if i1 + 59 >= len(p["d"]): return None
        b = prices(C.bench.get(t, "SPY")); j0 = b["ix"].get(p["d"][i1]); j1 = b["ix"].get(p["d"][i1 + 59])
        if j0 is None or j1 is None: return None
        return (p["c"][i1 + 59] / p["o"][i1] - 1) - (b["c"][j1] / b["o"][j0] - 1)
    return r[0] if r else None

def collect(kind, strat, per, excl):
    rows, miss = [], 0
    for e in ev[strat]:
        if period(e[1]) != per or (excl and e[0] in HOT6): continue
        v = ret(kind, strat, e)
        if v is None: miss += 1
        else: rows.append((v, e[1][:7]))
    return rows, miss

def diff(a, b):
    d = a["m"] - b["m"]; return d, d / math.sqrt(a["se"] ** 2 + b["se"] ** 2), d / math.sqrt(a["se_u"] ** 2 + b["se_u"] ** 2)

for excl in (True, False):
    for per in ("hist", "win"):
        for kind in "ABC":
            print(f"\n=== {'主口径(剔除HOT6)' if excl else '敏感性(全部106)'} | {per} | 口径{kind}")
            res = {}
            for s in ["CTRL", "S1a", "S1b", "S2", "S4"]:
                rows, miss = collect(kind, s, per, excl); res[s] = cl(rows)
                x = res[s]
                print(f"{s:5s} n={x['n']:5d} miss={miss:4d} mean={x['m']:+.4f} med={x['med']:+.4f} se_u={x['se_u']:.4f} se_cl={x['se']:.4f} G={x['G']}")
            for s in ["S1a", "S1b", "S2", "S4"]:
                d, t, tu = diff(res[s], res["CTRL"])
                print(f"  {s}-CTRL diff={d:+.4f} t_cl={t:+.2f} t_unclustered={tu:+.2f}")
# 按年份（B 口径，历史）
for excl in (True, False):
    print(f"\n=== 按年份 B 口径 {'主口径' if excl else '敏感性'}")
    for y in range(2019, 2026):
        a = [x for x, c in collect("B", "S1a", "hist", excl)[0] if c[:4] == str(y)]
        c0 = [x for x, c in collect("B", "CTRL", "hist", excl)[0] if c[:4] == str(y)]
        if a and c0: print(f"{y} S1a n={len(a)} mean={st.mean(a):+.3f} | CTRL n={len(c0)} mean={st.mean(c0):+.3f} | diff={st.mean(a)-st.mean(c0):+.3f}")

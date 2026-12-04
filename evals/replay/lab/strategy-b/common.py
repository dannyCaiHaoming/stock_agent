"""策略骨架（阶段 A）：机械版本的进出场模拟。登记见 evals/replay/strategy-skeleton/registration.md。"""
import hashlib, json, math, statistics as st, sys
from collections import defaultdict
from pathlib import Path
sys.path.insert(0, ".")
from product.mcp import data_tools as d

S = Path(".local/cache/derived/signals")
OUT = Path(".local/runs/strategy-b")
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


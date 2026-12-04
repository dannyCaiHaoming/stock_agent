"""阶段 B 事件表：窗口 2026-07-01～11-20 的 S1a、S1b、S4 全部，S2 按 sha256("stageB:代码:日期") 取 30 个。"""
import hashlib, json, sys
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
from common import *  # noqa: F401,F403
EXIT = {"S1a": "hybrid", "S1b": "intraday", "S2": "hybrid", "S4": "close"}
ev = []
for line in open(S / "events-pead-v2.jsonl"):
    r = json.loads(line)
    if r["kind"] != "event" or r["ticker"] not in universe or period(r["signal_date"]) != "win" or abs(r["reaction"]) < 0.05:
        continue
    p = prices(r["ticker"]); i0 = p["ix"].get(r["signal_date"]); i1 = p["ix"].get(r["entry_date"])
    if i0 is None or i1 is None: continue
    ev.append({"strategy": "S1a" if r["reaction"] > 0 else "S1b", "ticker": r["ticker"], "date": r["signal_date"], "node": "earnings",
               "accession": r["accession"], "reaction": r["reaction"], "i0": i0, "i1": i1, "stop": bound_stop(p, i0, i1, p["l"][i0])})
s2, seen = [], set()
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line); m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in universe or period(day) != "win": continue
    if m in ("platform_breakout", "platform_breakout_new_high", "failed_breakdown"):
        p = prices(t); i0 = p["ix"].get(day)
        if i0 is None or i0 + 1 >= len(p["d"]): continue
        i1 = i0 + 1
        if m.startswith("platform_breakout"):
            if (t, day) in seen: continue
            seen.add((t, day)); det = r["detail"]
            s2.append({"strategy": "S2", "ticker": t, "date": day, "node": m, "detail": det, "i0": i0, "i1": i1,
                       "stop": bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)})
        else:
            b = p["ix"].get(r["detail"].get("break_date")); low = min(p["l"][b:i0 + 1]) if b is not None else None
            ev.append({"strategy": "S4", "ticker": t, "date": day, "node": "failed_breakdown", "detail": r["detail"], "i0": i0, "i1": i1,
                       "stop": bound_stop(p, i0, i1, low)})
s2.sort(key=lambda e: hashlib.sha256(f"stageB:{e['ticker']}:{e['date']}".encode()).hexdigest())
ev += s2[:30]
for k, e in enumerate(ev):
    p = prices(e["ticker"]); c0 = p["c"][e["i0"]]; s = sigma(p, e["i0"])
    e.update(id=f"B{k + 1:03d}", exit=EXIT[e["strategy"]], stop_pct=round((c0 - e["stop"]) / c0, 4), stop_sigma=round((c0 - e["stop"]) / c0 / s, 2))
json.dump(ev, open(OUT / "events.json", "w"), ensure_ascii=False, indent=1)
from collections import Counter
print(Counter(e["strategy"] for e in ev), len(ev))

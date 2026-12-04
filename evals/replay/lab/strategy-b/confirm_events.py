import hashlib, json, sys
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
from common import *  # noqa
s2, seen = [], set()
for line in open(S / "key-moments.jsonl"):
    r = json.loads(line); m, t, day = r["moment"], r["ticker"], r["date"]
    if t not in universe or period(day) != "win" or not m.startswith("platform_breakout"): continue
    p = prices(t); i0 = p["ix"].get(day)
    if i0 is None or i0 + 1 >= len(p["d"]) or (t, day) in seen: continue
    seen.add((t, day)); det = r["detail"]; i1 = i0 + 1
    s2.append({"strategy": "S2", "ticker": t, "date": day, "node": m, "detail": det, "i0": i0, "i1": i1,
               "stop": bound_stop(p, i0, i1, (det["platform_low"] + det["platform_high"]) / 2)})
s2.sort(key=lambda e: hashlib.sha256(f"stageB:{e['ticker']}:{e['date']}".encode()).hexdigest())
rest = s2[30:]
done = {(e["ticker"], e["date"]) for e in json.load(open(OUT / "events.json")) if e["strategy"] == "S2"}
assert not done & {(e["ticker"], e["date"]) for e in rest}
for k, e in enumerate(rest):
    p = prices(e["ticker"]); c0 = p["c"][e["i0"]]; s = sigma(p, e["i0"])
    e.update(id=f"C{k + 1:03d}", exit="hybrid", stop_pct=round((c0 - e["stop"]) / c0, 4), stop_sigma=round((c0 - e["stop"]) / c0 / s, 2))
json.dump(rest, open(OUT / "events-confirm.json", "w"), ensure_ascii=False, indent=1)
print(len(rest))

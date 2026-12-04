import json, math, statistics as st, sys
sys.argv = ["x", "none"]; sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import outcomes as O
from pathlib import Path
B = Path(".local/runs/strategy-b")
ev = json.load(open(B / "events-confirm.json"))
rows = []
for e in ev:
    j = O.judgment(e["id"])
    if not j: continue
    R, how, _ = O.sim(e)
    rows.append({"id": e["id"], "ticker": e["ticker"], "date": e["date"], "decision": j["decision"], "size": j.get("size") or 0,
                 "confidence": j.get("confidence"), "R": round(R, 3), "how": how, "reasons": j.get("reasons"), "wrong_if": j.get("wrong_if")})
json.dump(rows, open(B / "decisions-confirm.json", "w"), ensure_ascii=False, indent=1)
def cmp(a, b, lab):
    if len(a) < 2 or len(b) < 2: print(lab, "样本不足", len(a), len(b)); return
    se = math.sqrt(st.pvariance(a) / len(a) + st.pvariance(b) / len(b))
    print(f"{lab}: {st.mean(a):+.3f} (n={len(a)}) vs {st.mean(b):+.3f} (n={len(b)}) 差 {st.mean(a) - st.mean(b):+.3f} 标准误 {se:.3f} t {(st.mean(a) - st.mean(b)) / se:.2f}")
t = [r for r in rows if r["decision"] == "take"]; k = [r for r in rows if r["decision"] != "take"]
print("n", len(rows), "全做", round(st.mean(r["R"] for r in rows), 3), "做", len(t), "不做", len(k))
cmp([r["R"] for r in t], [r["R"] for r in k], "H1 做 vs 不做")
cmp([r["R"] for r in t if r["size"] >= 1], [r["R"] for r in t if 0 < r["size"] < 1], "H2 1倍 vs 0.5倍")
from collections import Counter
print("仓位", Counter(r["size"] for r in t), "把握", Counter(r["confidence"] for r in rows))
tot = sum(r["size"] for r in t)
print("按仓位加权每单位风险", round(sum(r["R"] * r["size"] for r in t) / tot, 3) if tot else None)

import json
from pathlib import Path
B = Path(".local/runs/anon-step0b")
nodes = json.load(open(B / "nodes.json"))
hits = {"famous": 0, "less": 0, "mid": 0}; yhits = 0
for r in nodes:
    g = json.loads((B / "guesses" / f"{r['id']}.json").read_text())
    s = g.get("structured_output") or {}
    tick = [c.get("ticker", "").upper().split(":")[-1] for c in s.get("companies", [])]
    hit = r["ticker"] in tick
    hits[r["group"]] += hit
    y = s.get("periods", [{}])[0].get("year") if s.get("periods") else None
    yhit = y == int(r["date"][:4]); yhits += yhit
    print(r["id"], r["group"], r["ticker"], r["date"][:7], "| guess", [(c.get("ticker"), c.get("confidence_pct")) for c in s.get("companies", [])],
          "hit" if hit else "-", "| year", [(p.get("year"), p.get("quarter"), p.get("confidence_pct")) for p in s.get("periods", [])], "hit" if yhit else "-",
          "| ind", s.get("industry"), "| cost", g.get("total_cost_usd"))
print("company top3 hits", hits, "year top1 hits", yhits, "/10")

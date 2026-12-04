"""第 0 步：从 2019–2025 选 10 个节点（5 个大公司、5 个较少人知道的），按 sha256 顺序，事先定好槽位。"""
import json, hashlib
S=".local/cache/derived/signals"
LESS="IRDM VSAT PL RDW BKSY RKLB TLN AAOI LITE COHR CIEN CRDO MKSI TER NTAP".split()
text=open("evals/replay/universe.txt").read().split("# 2026 上半年")[0]
FAMOUS=[t for l in text.splitlines() if not l.startswith("#") for t in l.split()]
MOM={"platform_breakout","platform_breakout_new_high","platform_breakdown","platform_breakdown_new_low"}
ev=[json.loads(l) for l in open(f"{S}/events-pead-v2.jsonl")]
ev=[r for r in ev if r["kind"]=="event"]
km=[json.loads(l) for l in open(f"{S}/key-moments.jsonl")]
km=[r for r in km if r["moment"] in MOM]
slots=[("famous","2019","earnings"),("famous","2020","moment"),("famous","2022","earnings"),("famous","2023","moment"),("famous","2025","earnings"),
       ("less","2019","moment"),("less","2021","earnings"),("less","2022","moment"),("less","2024","earnings"),("less","2025","moment")]
h=lambda s: hashlib.sha256(s.encode()).hexdigest()
used=set(); out=[]
for g,y,k in slots:
    pool=FAMOUS if g=="famous" else LESS
    if k=="earnings":
        c=[{"ticker":r["ticker"],"date":r["signal_date"],"node":"earnings","accession":r["accession"]} for r in ev if r["ticker"] in pool and r["signal_date"][:4]==y]
    else:
        c=[{"ticker":r["ticker"],"date":r["date"],"node":r["moment"],"detail":r["detail"]} for r in km if r["ticker"] in pool and r["date"][:4]==y]
    c.sort(key=lambda r: h(f"{y}:{r['ticker']}:{r['date']}"))
    pick=next(r for r in c if r["ticker"] not in used); used.add(pick["ticker"])
    out.append({"slot":f"{g}-{y}-{k}","group":g,**pick})
for i,r in enumerate(out): r["id"]=f"P{i+1:02d}"
json.dump(out,open(".local/runs/anon-step0/nodes.json","w"),ensure_ascii=False,indent=1)
for r in out: print(r["id"],r["slot"],r["ticker"],r["date"],r["node"])

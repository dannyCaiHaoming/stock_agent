from lib import *
nodes=[]; short=0
for t in universe():
    if t in HOT6: continue
    try: p=px(t)
    except Exception as e: print("WARN",t,e); continue
    b=px(BENCH.get(t,"SPY")); seen=set()
    for m in km.detect(p["d"],p["c"]):
        if m["moment"] not in ("platform_breakdown","platform_breakdown_new_low"): continue
        d=m["date"]
        if not ("2026-07-01"<=d<="2026-11-20") or d in seen: continue
        seen.add(d); i=p["ix"][d]
        if i+20>=len(p["d"]) or d not in b["ix"]: short+=1; continue
        j=b["ix"][d]
        if j+20>=len(b["d"]) or b["d"][j+20]!=p["d"][i+20]: short+=1; continue
        ys=p["c"][i+20]/p["o"][i+1]-1; yb=b["c"][j+20]/b["o"][j+1]-1
        nodes.append(dict(id=f"{t}:{d}",ticker=t,date=d,moment=m["moment"],detail=m["detail"],bench=BENCH.get(t,"SPY"),y=ys-yb,ys=ys,yb=yb))
print("total",len(nodes),"short",short, "last date", px("SPY")["d"][-1])
nodes.sort(key=lambda n:h("cause:"+n["ticker"]+":"+n["date"]))
excess=max(0,len(nodes)-250); nodes=nodes[:250]
json.dump(dict(nodes=nodes,short=short,excess=excess),open(RUN/"sample.json","w"),ensure_ascii=False)
print(len(nodes),"excess",excess)

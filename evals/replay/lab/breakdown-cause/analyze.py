import json, math, random, datetime as dt
from pathlib import Path
import numpy as np
RUN=Path("/Users/caihaoming/Documents/stock_agent/.local/runs/breakdown-cause")
S=json.load(open(RUN/"sample.json"))["nodes"]; rows=[]
for n in S:
    f=RUN/"judgments"/(n["id"].replace(":","_")+".json")
    if f.exists():
        o=json.load(open(f))["output"]; d=dt.date.fromisoformat(n["date"]); y,w,_=d.isocalendar()
        rows.append(dict(id=n["id"],y=n["y"]*100,wk=f"{y}-{w}",**{k:o[k] for k in("cause","decision","p_under","confidence")}))
print("n",len(rows))
def rank(a):
    a=np.asarray(a,float); o=a.argsort(); r=np.empty(len(a)); i=0; s=a[o]
    while i<len(a):
        j=i
        while j+1<len(a) and s[j+1]==s[i]: j+=1
        r[o[i:j+1]]=(i+j)/2; i=j+1
    return r
def sp(x,y):
    if np.std(x)==0 or np.std(y)==0: return float("nan")
    return float(np.corrcoef(rank(x),rank(y))[0,1])
wk={}
for r in rows: wk.setdefault(r["wk"],[]).append(r)
W=list(wk)
def boot(fn,B=1000):
    rng=random.Random(0); out=[]
    for _ in range(B):
        sel=[r for w in (rng.choice(W) for _ in W) for r in wk[w]]
        out.append(fn(sel))
    out=[v for v in out if v==v]; return float(np.percentile(out,5)),float(np.percentile(out,95))
def clustse(rs):
    # mean and cluster-robust se by week
    ys=np.array([r["y"] for r in rs]); m=ys.mean(); g={}
    for r in rs: g.setdefault(r["wk"],0.0); g[r["wk"]]+=r["y"]-m
    n=len(rs); return m,math.sqrt(sum(v*v for v in g.values()))/n
def diff(a,b):
    if len(a)<2 or len(b)<2: return None
    ma,sa=clustse(a); mb,sb=clustse(b); d=ma-mb; return d,d/math.sqrt(sa**2+sb**2),len(a),len(b),ma,mb
res={}
rho=sp([r["p_under"] for r in rows],[r["y"] for r in rows]); lo,hi=boot(lambda s:sp([r["p_under"] for r in s],[r["y"] for r in s]))
res["Q1"]=dict(rho=rho,lo=lo,hi=hi,pass_=bool(rho<=-0.15 and hi<0))
q2=diff([r for r in rows if r["decision"]=="exit"],[r for r in rows if r["decision"]=="hold"])
q3=diff([r for r in rows if r["cause"]=="own"],[r for r in rows if r["cause"]=="external"])
res["Q2"]=dict(zip(["d","t","n1","n2","m1","m2"],q2)) if q2 else None
res["Q3"]=dict(zip(["d","t","n1","n2","m1","m2"],q3)) if q3 else None
if q2: res["Q2"]["pass_"]=bool(q2[0]<=-2 and q2[1]<=-2)
if q3: res["Q3"]["pass_"]=bool(q3[0]<=-3 and q3[1]<=-2)
from collections import Counter
res["cause"]=Counter(r["cause"] for r in rows); res["decision"]=Counter(r["decision"] for r in rows)
res["cause_decision"]=dict(Counter(r["cause"]+"/"+r["decision"] for r in rows))
p=np.array([r["p_under"] for r in rows]); res["p"]=dict(min=p.min(),q25=np.percentile(p,25),med=np.median(p),q75=np.percentile(p,75),max=p.max(),mean=p.mean(),sd=p.std())
res["p_hist"]=Counter((int(v)//10*10) for v in p)
res["y"]=dict(mean=np.mean([r["y"] for r in rows]),med=np.median([r["y"] for r in rows]),weeks=len(W))
for c in ("own","external","unclear"):
    s=[r["y"] for r in rows if r["cause"]==c]; res["y_"+c]=(len(s),float(np.mean(s)) if s else None)
for d in ("exit","hold"):
    s=[r["y"] for r in rows if r["decision"]==d]; res["y_"+d]=(len(s),float(np.mean(s)) if s else None)
print(json.dumps(res,ensure_ascii=False,indent=1,default=str))
json.dump(res,open(RUN/"analysis.json","w"),ensure_ascii=False,default=str)

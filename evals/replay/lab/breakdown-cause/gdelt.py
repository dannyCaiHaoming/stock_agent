from lib import *
from product.mcp import context_tools as ct
from datetime import datetime, timedelta, UTC
from zoneinfo import ZoneInfo
import signal, re
NY=ZoneInfo("America/New_York")
class TO(Exception): pass
def _h(*a): raise TO()
def news(ticker, day, limit=60):
    """returns (ok, rows[(seen_ny,title)], err). ok = >=1 title with seen<=day 16:00 NY"""
    cutoff=datetime.strptime(day,"%Y-%m-%d").replace(hour=16,tzinfo=NY).astimezone(UTC)
    asof=cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")
    signal.signal(signal.SIGALRM,_h); signal.alarm(limit)
    try:
        r=ct.get_news_history(ticker,days=5,as_of=asof)
    except TO: return False,[],"timeout"
    except Exception as e: return False,[],f"{type(e).__name__}: {str(e)[:100]}"
    finally: signal.alarm(0)
    rows=[]
    for seen,dom,title,url in r["rows"]:
        t=datetime.strptime(seen,"%Y-%m-%dT%H:%M").replace(tzinfo=UTC)
        if t<=cutoff: rows.append((t.astimezone(NY).strftime("%Y-%m-%d %H:%M"),title))
    return bool(rows),rows[:15],None
if __name__=="__main__":
    S=json.load(open(RUN/"sample.json"))["nodes"][:5]; out=[]
    for n in S:
        ok,rows,err=news(n["ticker"],n["date"]); print(n["id"],ok,len(rows),err,flush=True); out.append(dict(id=n["id"],ok=ok,n=len(rows),err=err))
    json.dump(out,open(RUN/"gdelt_probe.json","w"))

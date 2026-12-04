from lib import *
from datetime import datetime
from zoneinfo import ZoneInfo
NY=ZoneInfo("America/New_York")
PK=RUN/"packets"; PK.mkdir(exist_ok=True)
def build(n):
    pid=n["id"].replace(":","_"); f=PK/f"{pid}.md"
    if f.exists(): return f
    det={k:n["detail"][k] for k in ("platform_low","platform_high","width_in_daily_vol") if k in n["detail"]}
    r=subprocess.run([str(REPO/".venv/bin/python"),"-I",str(REPO/"scripts/anon-packet.py"),"--ticker",n["ticker"],"--date",n["date"],
        "--node",n["moment"],"--detail",json.dumps(det),"--named","--no-llm","--out",str(PK),"--id",pid],capture_output=True,text=True,cwd=REPO)
    if r.returncode: raise RuntimeError(r.stderr[-300:])
    p=px(n["ticker"]); i=p["ix"][n["date"]]; days=set(p["d"][max(0,i-5):i+1]); first=p["d"][max(0,i-5)]
    rows=data_tools.list_filings(n["ticker"],forms=["8-K"],limit=30,as_of=n["date"]+"T23:59:59Z")["rows"]
    txt=""; k=0
    for acc,_f,_rep,pub,_url,items in sorted(rows,key=lambda r:r[3]):
        ny=datetime.fromisoformat(pub.replace("Z","+00:00")).astimezone(NY); day=ny.strftime("%Y-%m-%d")
        if not (first<=day<=n["date"]): continue
        if day==n["date"] and ny.strftime("%H:%M")>="16:00": continue
        try: body=data_tools.get_filing_text(n["ticker"],accession=acc,form="8-K",section="full_text",max_chars=3000,as_of=n["date"]+"T23:59:59Z").get("text","")[:3000]
        except Exception as e: body=f"（取不到原文：{type(e).__name__}）"
        k+=1; txt+=f"\n### 8-K 受理 {ny.strftime('%Y-%m-%d %H:%M')}（纽约）；事项：{items or '未标注'}\n```\n{body}\n```\n"
    s=f.read_text()+"\n## 节点日及之前 5 个交易日内受理的 8-K\n"+(txt if k else "无\n")+"\n## 新闻\n本资料包没有新闻\n\n## 你的持仓\n- 你持有这只股票。判断今天之后该不该继续拿。\n"
    f.write_text(s); return f

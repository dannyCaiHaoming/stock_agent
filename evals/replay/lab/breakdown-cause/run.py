import sys; sys.path.insert(0,'.')
from packets import *
from concurrent.futures import ThreadPoolExecutor
MODEL="claude-sonnet-5-5"
ISO='{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'
txt=(REPO/"evals/replay/breakdown-cause/prompts.md").read_text()
PROMPT=txt.split("```text\n")[1].split("\n```")[0]+"\n\n"
SCHEMA=json.loads(txt.split("```json\n")[1].split("\n```")[0])
JD=RUN/"judgments"; JD.mkdir(exist_ok=True); RAW=RUN/"raw"; RAW.mkdir(exist_ok=True)
def one(n):
    pid=n["id"].replace(":","_"); out=JD/f"{pid}.json"
    if out.exists(): return pid,"skip"
    err=""
    for k in range(3):
        try: f=build(n); break
        except Exception as e:
            err=f"packet {type(e).__name__} {str(e)[-150:]}"; import time; time.sleep(5)
    else: return pid,"packetfail "+err
    for att in (1,2):
        p=subprocess.run(["claude","-p",PROMPT+f.read_text(),"--model",MODEL,"--tools","","--strict-mcp-config","--settings",ISO,"--output-format","json","--json-schema",json.dumps(SCHEMA)],capture_output=True,text=True,timeout=900,cwd=REPO)
        (RAW/f"{pid}.{att}.txt").write_text(p.stdout+"\n---\n"+p.stderr)
        try:
            res=json.loads(p.stdout)
            if res.get("structured_output") and not res.get("is_error"):
                out.write_text(json.dumps(dict(id=n["id"],output=res["structured_output"],cost=res.get("total_cost_usd"),attempts=att),ensure_ascii=False)); return pid,"ok"
            err=str(res.get("result",""))[:300]
        except Exception as e: err=f"{type(e).__name__} {p.stderr[-200:]}"
        if "limit" in err.lower(): return pid,"LIMIT "+err
    return pid,"fail "+err
if __name__=="__main__":
    S=json.load(open(RUN/"sample.json"))["nodes"]
    todo=[n for n in S if not (JD/(n["id"].replace(":","_")+".json")).exists()]
    with ThreadPoolExecutor(3) as ex:
        for pid,st in ex.map(one,todo):
            print(pid,st,flush=True)
            if st.startswith("LIMIT"): print("STOP limit"); import os; os._exit(0)

import hashlib, json, os, sys, subprocess
from pathlib import Path
REPO = Path("/Users/caihaoming/Documents/stock_agent")
sys.path.insert(0, str(REPO))
os.environ.setdefault("SEC_USER_AGENT", json.loads((REPO/".mcp.json").read_text())["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"])
from product.deterministic import key_moments as km
from product.mcp import data_tools
RUN = REPO/".local/runs/breakdown-cause"
HOT6 = {"IRDM","VSAT","PL","RDW","BKSY","RKLB"}
BENCH = json.loads((REPO/".local/cache/derived/signals/meta.json").read_text())["benchmarks"]
PX = {}
def px(t):
    if t not in PX:
        rows = data_tools.get_price_history(t, start="2023-01-01", max_rows=6000)["rows"]
        out = {"d":[],"o":[],"c":[]}
        for r in rows:
            if not r[4] or not r[1]: continue
            f = float(r[5] or r[4])/float(r[4])
            out["d"].append(r[0]); out["o"].append(float(r[1])*f); out["c"].append(float(r[5] or r[4]))
        out["ix"] = {x:i for i,x in enumerate(out["d"])}
        PX[t] = out
    return PX[t]
def universe():
    text = (REPO/"evals/replay/universe.txt").read_text()
    return list(dict.fromkeys(t for l in text.splitlines() if not l.startswith("#") for t in l.split()))
def h(s): return hashlib.sha256(s.encode()).hexdigest()

import json, subprocess
for r in json.load(open(".local/runs/anon-step0b/nodes.json")):
    cmd=[".venv/bin/python","-I","scripts/anon-packet.py","--ticker",r["ticker"],"--date",r["date"],"--node",r["node"],"--out",".local/runs/anon-step0b/packets","--id",r["id"],"--coarse","--benchmark",r["benchmark"]]
    if r["node"]=="earnings": cmd+=["--accession",r["accession"]]
    else: cmd+=["--detail",json.dumps(r["detail"])]
    p=subprocess.run(cmd,capture_output=True,text=True)
    print(p.stdout.strip() or p.stderr.strip()[-400:], flush=True)

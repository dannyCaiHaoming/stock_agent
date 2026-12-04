import sys,time; sys.path.insert(0,'.')
from packets import *
S=json.load(open(RUN/"sample.json"))["nodes"]
for rnd in range(30):
    bad=[]
    for n in S:
        try: build(n)
        except Exception as e:
            bad.append(n["id"]); time.sleep(20)
    print("round",rnd,"bad",len(bad),flush=True)
    if not bad: break
    time.sleep(120)
print("done",len(list((RUN/"packets").glob("*.md"))))

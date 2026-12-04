"""v2 股票池快照：SSGA 11 个 Select Sector SPDR 持仓 + 原 106 只。"""
import hashlib, json, re, sys
from datetime import date
from pathlib import Path
import openpyxl
REPO = Path(__file__).resolve().parents[3]
H = REPO / ".local/runs/node-watch/holdings"
old = {}
for line in (REPO / "evals/replay/universe.txt").read_text().splitlines():
    if not line.startswith("#"):
        for t in line.split(): old[t] = None
bench = json.loads((REPO / ".local/cache/derived/signals/meta.json").read_text())["benchmarks"]
rows, counts, asof = [], {}, set()
for etf in "XLK XLC XLY XLP XLV XLF XLI XLE XLB XLU XLRE".split():
    ws = openpyxl.load_workbook(H / f"holdings-daily-us-en-{etf.lower()}.xlsx").active
    allr = list(ws.iter_rows(values_only=True))
    asof.add(allr[2][1])
    tk = []
    for r in allr[5:]:
        t, ident = r[1], r[2]
        if not t or not ident or not re.fullmatch(r"[A-Z]{1,5}([.\-][A-Z])?", str(t)): continue
        tk.append(str(t).replace(".", "-"))
    tk = list(dict.fromkeys(tk))
    pick = sorted(tk, key=lambda t: hashlib.sha256(f"v2:{t}".encode()).hexdigest())[:25]
    counts[etf] = (len(tk), len(pick)); rows += [(t, etf) for t in pick]
out = {}
for t in old: out[t] = bench.get(t, "SPY")
new = 0
for t, e in rows:
    if t not in out: out[t] = e; new += 1
hdr = [f"# 前瞻节点清单 v2 股票池快照（登记 registration-v2.md §1）",
       f"# 来源：SSGA 公开持仓文件 https://www.ssga.com/library-content/products/fund-data/etfs/us/holdings-daily-us-en-<etf>.xlsx（{', '.join(sorted(asof))}），抓取日期 {date.today()}",
       "# 规则：11 个板块 SPDR 各按 sha256(\"v2:代码\") 升序取 25 只（不足全取），并入原 106 只（evals/replay/universe.txt，板块 ETF 沿用 signals/meta.json）",
       "# 各板块成分数/抽取数：" + "；".join(f"{e} {a}/{b}" for e, (a, b) in counts.items()),
       f"# 抽取合计 {len(rows)}，其中新增 {new}（与原 106 只重复的不重复计）；总数 {len(out)}",
       "# 每行：代码 板块ETF（原 106 只中 meta 无映射的记 SPY）"]
(REPO / "evals/forward/node-watch/universe-v2.txt").write_text("\n".join(hdr + [f"{t} {e}" for t, e in out.items()]) + "\n")
print("\n".join(hdr))

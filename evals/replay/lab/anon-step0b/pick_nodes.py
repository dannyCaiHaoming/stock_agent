"""第 0 步重测（方案 C）：股票池外、非热门板块的中盘股（SEC 代码表按市值排序的第 1200–2500 位），10 个新节点。
槽位与第一轮相同；股票按 sha256(代码) 顺序逐只检查资格，节点按 sha256("{年}:{代码}:{日期或 accession}") 取第一个。"""
import hashlib, json, os, sys
from bisect import bisect_right
sys.path.insert(0, ".")
os.environ.setdefault("SEC_USER_AGENT", json.load(open(".mcp.json"))["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"])
from product.mcp import data_tools as d
from product.deterministic import key_moments as km
from product.mcp.live.identity import parse_timestamp

H = lambda s: hashlib.sha256(s.encode()).hexdigest()
POOL = set(json.load(open(".local/cache/derived/signals/meta.json"))["benchmarks"])
# 用户指定的 2026 热门板块与金融（财务口径不同）、空壳、基金不入选
EXCLUDE_SIC = {3674, 3559, 3572, 3661, 3663, 3669, 3760, 3761, 3764, 3769, 4899, 6770, 6726, 6722}
def sector(sic: int) -> str | None:
    if 6000 <= sic <= 6799:
        return "XLRE" if sic in (6798,) or 6500 <= sic <= 6553 else None  # 银行、保险等金融股不入选
    for lo, hi, etf in [(100, 999, "XLP"), (1000, 1099, "XLB"), (1300, 1399, "XLE"), (1400, 1499, "XLB"), (1500, 1799, "XLI"),
                        (2000, 2199, "XLP"), (2200, 2399, "XLY"), (2400, 2499, "XLB"), (2500, 2599, "XLY"), (2600, 2699, "XLB"),
                        (2700, 2799, "XLC"), (2800, 2829, "XLB"), (2830, 2836, "XLV"), (2840, 2844, "XLP"), (2845, 2899, "XLB"),
                        (2900, 2999, "XLE"), (3000, 3099, "XLB"), (3100, 3199, "XLY"), (3200, 3399, "XLB"), (3400, 3569, "XLI"),
                        (3570, 3579, "XLK"), (3580, 3599, "XLI"), (3630, 3639, "XLY"), (3600, 3699, "XLK"), (3711, 3716, "XLY"),
                        (3720, 3749, "XLI"), (3750, 3799, "XLY"), (3841, 3851, "XLV"), (3800, 3899, "XLK"), (3900, 3999, "XLY"),
                        (4610, 4619, "XLE"), (4922, 4925, "XLE"), (4000, 4799, "XLI"), (4800, 4899, "XLC"), (4900, 4999, "XLU"), (5120, 5129, "XLV"), (5000, 5199, "XLI"),
                        (5400, 5499, "XLP"), (5912, 5912, "XLP"), (5200, 5999, "XLY"), (7370, 7379, "XLK"), (7300, 7399, "XLI"),
                        (7000, 7299, "XLY"), (7500, 7999, "XLY"), (8000, 8099, "XLV"), (8200, 8299, "XLY"), (8700, 8799, "XLI")]:
        if lo <= sic <= hi:
            return etf
    return None

sec = d._sec()
rows = sec.read_ticker_map(max_age_seconds=30 * 86400)["mapping"]
cands = [r for r in rows if 1200 <= r["row_index"] < 2500 and r["provider_exchange"] in ("Nasdaq", "NYSE")
         and r["ticker"].isalpha() and r["ticker"] not in POOL]
cands.sort(key=lambda r: H(r["ticker"]))
cache = {}
def eligible(r):
    t = r["ticker"]
    if t in cache: return cache[t]
    out = None
    try:
        sub = json.loads(sec.cache.read(sec.submissions(r["cik"], max_age_seconds=30 * 86400)))
        sic = int(sub.get("sic") or 0)
        etf = None if sic in EXCLUDE_SIC else sector(sic)
        if etf:
            px = d.get_price_history(t, start="2018-01-01", max_rows=6000)["rows"]
            if px and px[0][0] <= "2018-03-01":
                d.get_financial_statements(t, period="quarterly", limit=8, as_of="2019-06-30")
                dates = [x[0] for x in px]; closes = [float(x[5] or x[4]) for x in px]
                out = {"ticker": t, "cik": r["cik"], "sic": sic, "benchmark": etf, "rank": r["row_index"],
                       "dates": dates, "moments": [m for m in km.detect(dates, closes) if m["moment"] in
                       ("platform_breakout", "platform_breakout_new_high", "platform_breakdown", "platform_breakdown_new_low")]}
    except Exception as e:  # noqa: BLE001
        print("skip", t, type(e).__name__, str(e)[:80], file=sys.stderr)
    cache[t] = out
    return out

def earnings(e, year):
    f = d.list_filings(e["ticker"], forms=["8-K"], limit=100, as_of=f"{year}-12-31")["rows"]
    out = []
    for acc, form, _, pub, _, items in f:
        if "2.02" not in (items or "") or pub[:4] != year: continue
        ny = parse_timestamp(pub).astimezone(d.NEW_YORK)
        day, hhmm = ny.strftime("%Y-%m-%d"), ny.strftime("%H:%M")
        ds = e["dates"]; p = bisect_right(ds, day) - 1
        if p < 0: continue
        d0 = p if ds[p] == day and hhmm < "09:30" else p + 1
        if d0 < len(ds) and ds[d0][:4] == year:
            out.append({"node": "earnings", "date": ds[d0], "accession": acc, "accepted_ny": f"{day}T{hhmm}"})
    return out

slots = [("2019", "earnings"), ("2020", "moment"), ("2022", "earnings"), ("2023", "moment"), ("2025", "earnings"),
         ("2019", "moment"), ("2021", "earnings"), ("2022", "moment"), ("2024", "earnings"), ("2025", "moment")]
used, nodes = set(), []
for y, k in slots:
    for r in cands:
        if r["ticker"] in used: continue
        e = eligible(r)
        if not e: continue
        if k == "earnings":
            opts = earnings(e, y)
            key = lambda o: H(f"{y}:{e['ticker']}:{o['accession']}")
        else:
            opts = [{"node": m["moment"], "date": m["date"], "detail": m["detail"]} for m in e["moments"] if m["date"][:4] == y]
            key = lambda o: H(f"{y}:{e['ticker']}:{o['date']}")
        if not opts: continue
        o = sorted(opts, key=key)[0]
        used.add(e["ticker"])
        nodes.append({"id": f"Q{len(nodes) + 1:02d}", "slot": f"mid-{y}-{k}", "group": "mid", "ticker": e["ticker"],
                      "sic": e["sic"], "benchmark": e["benchmark"], "rank_2026": e["rank"], **o})
        print(nodes[-1]["id"], y, k, e["ticker"], e["sic"], e["benchmark"], o["date"], o["node"], flush=True)
        break
json.dump(nodes, open(".local/runs/anon-step0b/nodes.json", "w"), ensure_ascii=False, indent=1)

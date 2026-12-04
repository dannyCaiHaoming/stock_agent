"""阶段 B 结算：每个事件按策略的离场规则模拟（持有到 2026-11-30）；找出持仓期间的跌破节点（S3）。
用法：outcomes.py s3nodes  → 写 s3_nodes.json 并生成 S3 资料包
      outcomes.py report   → 汇总 B1/B2"""
import json, math, statistics as st, subprocess, sys
sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")
import common as C
from pathlib import Path
B = Path(".local/runs/strategy-b")
ev = json.load(open(B / "events.json"))

def sim(e, force_exit=None):
    """返回 (R 含成本, 离场方式, 离场下标)。force_exit = 在该下标开盘离场（S3 判离场的次日）。"""
    p = C.prices(e["ticker"]); i = e["i1"]; entry = p["o"][i]; R = entry - e["stop"]; cur = e["stop"]; mode = e["exit"]
    end = min(i + 59, len(p["d"]) - 1); pending = False; cost = C.COST
    for k in range(i, end + 1):
        o, h, l, c = p["o"][k], p["h"][k], p["l"][k], p["c"][k]
        if force_exit is not None and k == force_exit:
            return (o - entry) / R - cost * (entry + o) / R, "s3_exit", k
        if mode == "hybrid":
            hard = entry - 2 * R
            if k > i and o <= hard: return (o - entry) / R - cost * (entry + o) / R, "stop", k
            if l <= hard: return (hard - entry) / R - cost * (entry + hard) / R, "stop", k
        if mode in ("close", "hybrid") and pending:
            return (o - entry) / R - cost * (entry + o) / R, "stop", k
        if mode == "intraday":
            if k > i and o <= cur: return (o - entry) / R - cost * (entry + o) / R, "stop", k
            if l <= cur: return (cur - entry) / R - cost * (entry + cur) / R, "stop", k
        if mode in ("close", "hybrid") and c <= cur:
            pending = True
            if k == end and k + 1 < len(p["d"]):
                o2 = p["o"][k + 1]; return (o2 - entry) / R - cost * (entry + o2) / R, "stop", k + 1
    c = p["c"][end]; done = end == i + 59
    return (c - entry) / R - cost * (entry + (c if done else 0)) / R, "time" if done else "open", end

def judgment(pid, kind="entry"):
    f = B / ("judgments" if kind == "entry" else "judgments-s3") / f"{pid}.json"
    return json.loads(f.read_text())["structured_output"] if f.exists() else None

if sys.argv[1] == "s3nodes":
    km = [json.loads(l) for l in open(C.S / "key-moments.jsonl")]
    bd = {}
    for r in km:
        if r["moment"] in ("platform_breakdown", "platform_breakdown_new_low") and "2026-07-01" <= r["date"] <= C.LAST:
            bd.setdefault(r["ticker"], []).append(r)
    nodes = []
    for e in ev:
        j = judgment(e["id"])
        if not j or j["decision"] != "take": continue
        R0, how, kx = sim(e); p = C.prices(e["ticker"])
        for r in sorted(bd.get(e["ticker"], []), key=lambda r: r["date"]):
            m = p["ix"].get(r["date"])
            if m is None or not (e["i1"] < m < kx) or m + 1 >= len(p["d"]): continue
            entry = p["o"][e["i1"]]; Rps = entry - e["stop"]
            nodes.append({"id": "S" + e["id"], "event": e["id"], "ticker": e["ticker"], "date": r["date"], "node": r["moment"],
                          "detail": r["detail"], "m": m, "held_days": m - e["i1"], "open_R": round((p["c"][m] - entry) / Rps, 2),
                          "stop_pct": round((p["c"][m] - e["stop"]) / p["c"][m], 4), "strategy": e["strategy"], "entry_date": p["d"][e["i1"]]})
            break
    json.dump(nodes, open(B / "s3_nodes.json", "w"), ensure_ascii=False, indent=1)
    for n in nodes:
        out = B / "packets-s3"; out.mkdir(exist_ok=True)
        subprocess.run([".venv/bin/python", "-I", "scripts/anon-packet.py", "--ticker", n["ticker"], "--date", n["date"], "--node", n["node"],
                        "--named", "--no-llm", "--detail", json.dumps(n["detail"]), "--out", str(out), "--id", n["id"]], capture_output=True)
        f = out / f"{n['id']}.md"
        f.write_text(f.read_text() + f"""
## 你的持仓
- 策略：{n['strategy']}；{n['entry_date']} 开盘买入，已持有 {n['held_days']} 个交易日。
- 按今天收盘，浮动盈亏约 {n['open_R']:+.2f}R；初始止损位在今天收盘价下方 {n['stop_pct'] * 100:.1f}%，尚未触发。
- 规则：最多持有 60 个交易日，不把止损上移到成本。
""")
    print(len(nodes), "S3 nodes")

if sys.argv[1] == "report":
    s3 = {n["event"]: n for n in json.load(open(B / "s3_nodes.json"))} if (B / "s3_nodes.json").exists() else {}
    rows = []
    for e in ev:
        j = judgment(e["id"])
        if not j: continue
        R0, how, kx = sim(e)
        row = {"id": e["id"], "strategy": e["strategy"], "ticker": e["ticker"], "date": e["date"], "decision": j["decision"],
               "size": j.get("size") or 0, "confidence": j.get("confidence"), "R": round(R0, 3), "how": how, "reasons": j.get("reasons"), "wrong_if": j.get("wrong_if")}
        n = s3.get(e["id"])
        if n:
            js = judgment(n["id"], "s3")
            row["s3"] = js["decision"] if js else None
            if js and js["decision"] == "exit":
                r3, h3, _ = sim(e, force_exit=n["m"] + 1)
                row["R_s3"] = round(r3, 3)
            else:
                row["R_s3"] = row["R"]
        else:
            row["R_s3"] = row["R"]
        rows.append(row)
    json.dump(rows, open(B / "decisions.json", "w"), ensure_ascii=False, indent=1)
    def summ(xs):
        if not xs: return "n=0"
        se = st.pstdev(xs) / math.sqrt(len(xs)) if len(xs) > 1 else float("nan")
        w = [x for x in xs if x > 0]; l = [x for x in xs if x <= 0]
        return f"n={len(xs):3d} 平均 {st.mean(xs):+.3f}R (±{se:.3f}) 胜率 {len(w)/len(xs)*100:3.0f}% 合计 {sum(xs):+.2f}R"
    for s in ["S1a", "S1b", "S2", "S4", "ALL"]:
        g = [r for r in rows if s == "ALL" or r["strategy"] == s]
        t = [r for r in g if r["decision"] == "take"]; k = [r for r in g if r["decision"] != "take"]
        print(f"== {s}")
        print("  全做      ", summ([r["R"] for r in g]))
        print("  Agent 做  ", summ([r["R"] for r in t]))
        print("  Agent 不做", summ([r["R"] for r in k]))
        print("  Agent 做（按仓位加权合计）", round(sum(r["R"] * r["size"] for r in t), 2), "R；全做等权合计", round(sum(r["R"] for r in g), 2), "R")
        print("  Agent 做 + S3", summ([r["R_s3"] for r in t]))
    x = [r for r in rows if "s3" in r and r["s3"]]
    print("== S3 节点", len(x), "判离场", sum(r["s3"] == "exit" for r in x))
    for r in x:
        print("  ", r["id"], r["ticker"], r["s3"], "持有到底", r["R"], "按判断", r["R_s3"])

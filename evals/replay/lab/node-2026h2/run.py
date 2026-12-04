"""节点回放第一批运行器：每只股票按时间顺序走过决策点，按当天收盘的持仓状态调用 trade-plan 或 plan-review。
股票之间并行，同一只股票内顺序执行。账本在 ledgers/<T>/trade_plans.jsonl，每次运行用 --seed-plans 带入、结束后取回。
登记：evals/replay/node-2026h2/registration.md §3。"""
import glob, importlib.util, json, shutil, subprocess, sys, threading, time
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

sys.path.insert(0, ".")
from product.mcp import data_tools as d  # noqa: E402

spec = importlib.util.spec_from_file_location("sp", "scripts/score-plans.py")
sp = importlib.util.module_from_spec(spec); spec.loader.exec_module(sp)

B = Path(".local/runs/node-2026h2")
MODEL, LAST_DAY = "claude-sonnet-5-5", "2026-11-27"
CAP_TOTAL, CAP_STOCK, CAP_REVIEWS = 60, 8, 3
lock = threading.Lock()
calls = {"n": 0}
LOG = open(B / "log-run.jsonl", "a")
SPY_DAYS = [r[0] for r in d.get_price_history("SPY", start="2026-06-01", end="2026-11-30")["rows"]]


def roll(day: str) -> str | None:
    return next((x for x in SPY_DAYS if x >= day), None)


def log(**kw):
    with lock:
        LOG.write(json.dumps(kw, ensure_ascii=False) + "\n"); LOG.flush()
        print(json.dumps(kw, ensure_ascii=False), flush=True)


def rows_of(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text().splitlines() if l.strip()] if path.exists() else []


def state(rows: list[dict], day: str) -> dict:
    """day 收盘时：holding（计划线 open）/ pending（挂单中）/ flat；以及计划的复核日与最新等待。"""
    cut, _, _ = sp.cut_rows(rows, day)
    cands, bundles = sp.group_rows(cut)
    out = {"status": "flat", "plan": None}
    if bundles:
        book = sp.PriceBook("2026-06-01", day)
        cal = sorted({r[0] for r in book.get("SPY")})
        for pid, b in bundles.items():
            s = sp.score_plan(b, book, cal, day)
            if s["status"] in ("price_error", "settle_error"):
                raise RuntimeError(f"{pid} {s['status']} {s['error']}")
            res = s["result"]
            fill = (res.get("fill") or {}).get("status")
            if res["lines"]["plan"]["status"] == "open":
                out = {"status": "holding", "plan": b["plan"], "reviews": len(b["reviews"])}
            elif fill == "pending" and out["status"] != "holding":
                out = {"status": "pending", "plan": b["plan"]}
    return out


def ledger_active(rows: list[dict], day: str) -> list[str]:
    """账本口径的进行中计划（与 plan_ledger._status 相同：已冻结、未放弃、无 EXIT 复核、未过持有期上限），不看价格。"""
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    ny = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(ZoneInfo("America/New_York")).date()  # noqa: E731
    out = []
    for p in (r for r in rows if r.get("kind") == "plan"):
        pid, frozen = p["plan_id"], ny(p["frozen_at"])
        if frozen.isoformat() > day or date.fromisoformat(day) > frozen + timedelta(days=int(p["horizon_cap_days"])):
            continue
        if any(r.get("kind") == "review" and r.get("plan_id") == pid and r.get("action") == "EXIT" and ny(r["reviewed_at_effective"]).isoformat() <= day for r in rows):
            continue
        if any(r.get("kind") == "choice" and r.get("plan_id") == pid and r.get("choice") == "abandoned" for r in rows):
            continue
        out.append(pid)
    return out


def run(t: str, day: str, mode: str, text: str, ledger_dir: Path) -> tuple[int, str | None]:
    with lock:
        if calls["n"] >= CAP_TOTAL:
            return -1, None
        calls["n"] += 1
    seed = ledger_dir / "trade_plans.jsonl"
    tag = f"node2026h2-{'plan' if mode == 'plan' else 'review'}"
    cmd = ["scripts/dev-research.sh", "claude", t, "--model", MODEL, "--as-of", day, "--tag", tag, "--seed-plans", str(seed)]
    cmd += ["--plan", text] if mode == "plan" else ["--review", mode.split(":", 1)[1], "--prompt", text]
    rc = None
    for attempt in (1, 2):  # 非判断原因的失败可重试一次
        before = set(glob.glob(f".local/runs/*-claude-{t}-asof{day}-{tag}"))
        rc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode
        new = sorted(set(glob.glob(f".local/runs/*-claude-{t}-asof{day}-{tag}")) - before)
        rd = new[-1] if new else None
        if rc == 0 and rd:
            break
        time.sleep(5)
    if rd and Path(rd, "trade_plans.jsonl").exists():
        shutil.copy(Path(rd, "trade_plans.jsonl"), seed)
        if Path(rd, "plan-reports").is_dir():
            shutil.copytree(Path(rd, "plan-reports"), ledger_dir / "plan-reports", dirs_exist_ok=True)
    return rc, rd


def describe(n: dict) -> str:
    if n["node"] == "earnings":
        return f"{n['accepted_ny']}（纽约时间）公布季度业绩（8-K，accession {n['accession']}）"
    kind = {"platform_breakout": "收盘突破近期整理区上沿", "platform_breakout_new_high": "收盘突破近期整理区上沿并创一年新高",
            "platform_breakdown": "收盘跌破近期整理区下沿", "platform_breakdown_new_low": "收盘跌破近期整理区下沿并创一年新低"}[n["node"]]
    lvl = n["level_raw"]
    return f"股价在 {n['date']} {kind}（整理区约 {lvl[0]:.2f}–{lvl[1]:.2f}）"


def raw_levels(t: str, n: dict) -> None:
    """关键时刻表的平台价是现在的复权口径；换成节点日当时的成交价口径写进想法。"""
    if n["node"] == "earnings":
        return
    start = (date.fromisoformat(n["date"]).toordinal() - 7)
    rows = [r for r in d.get_price_history(t, start=date.fromordinal(start).isoformat(), end=n["date"])["rows"] if r[0] == n["date"]]
    raw, adj = float(rows[-1][4]), float(rows[-1][5] or rows[-1][4])
    k = raw / adj
    n["level_raw"] = (n["detail"]["platform_low"] * k, n["detail"]["platform_high"] * k)


def walk(t: str, info: dict) -> None:
    ledger_dir = B / "ledgers" / t
    ledger_dir.mkdir(parents=True, exist_ok=True)
    (ledger_dir / "trade_plans.jsonl").touch()
    for n in info["nodes"]:
        raw_levels(t, n)
    nodes = {n["date"]: n for n in info["nodes"]}
    done, used, ideas = set(), 0, {}
    prior = [e for e in PRIOR if e.get("ticker") == t]
    bad = sorted(day for (tk, day), v in STATUS.items() if tk == t and v == "bad")
    for e in prior:
        if bad and e["day"] >= bad[0]:
            continue
        done.add(e["day"])
        if e.get("call") and e.get("rc") == 0 and (e["ticker"], e["day"]) not in BLOCKED:
            used += 1
    while True:
        rows = rows_of(ledger_dir / "trade_plans.jsonl")
        last = max(done) if done else "2026-06-30"
        cand = [(day, "node") for day in nodes if day > last]
        for r in rows:
            if r.get("kind") == "plan":
                cand += [(x, "review_date") for x in (roll(v) for v in r.get("review_dates") or []) if x and last < x <= LAST_DAY]
        waits = [r for r in rows if r.get("kind") == "candidate" and r.get("outcome") == "wait" and r.get("recheck_on")]
        if waits:
            w = max(waits, key=lambda r: r["created_at_effective"])
            x = roll(w["recheck_on"])
            if x and last < x <= LAST_DAY:
                cand.append((x, "recheck"))
        if not cand:
            break
        day = min(c[0] for c in cand)
        kinds = {k for c, k in cand if c == day}
        done.add(day)
        st = state(rows, day)
        n = nodes.get(day)
        if used >= CAP_STOCK:
            log(ticker=t, day=day, action="skip_cap_stock"); continue
        if st["status"] == "holding":
            if st["reviews"] >= CAP_REVIEWS:
                log(ticker=t, day=day, kinds=sorted(kinds), action="skip_review_cap"); continue
            why = describe(n) if n else "今天是计划写明的复核日"
            rc, rd = run(t, day, f"review:{st['plan']['plan_id']}", f"复核触发：{why}。", ledger_dir)
            used += 1
            log(ticker=t, day=day, kinds=sorted(kinds), state="holding", call="plan-review", plan_id=st["plan"]["plan_id"], rc=rc, run=rd)
        elif st["status"] == "pending":
            log(ticker=t, day=day, kinds=sorted(kinds), state="pending", action="skip")
        else:
            if n and n["node"] in ("platform_breakdown", "platform_breakdown_new_low") and "recheck" not in kinds:
                log(ticker=t, day=day, kinds=sorted(kinds), state="flat", action="skip_breakdown_flat"); continue
            if n:
                idea = describe(n) + ("之后，评估是否值得做一笔催化事件交易" if n["node"] == "earnings" else "，评估是否值得做一笔交易")
            elif "recheck" in kinds:
                idea = ideas.get("last") or "按此前记录的等待条件重新评估是否值得做一笔交易"
            else:
                log(ticker=t, day=day, kinds=sorted(kinds), state="flat", action="skip_no_position"); continue
            ideas["last"] = idea
            for pid in ledger_active(rows, day):
                # 结算已离场或挂单失效、但账本仍记为进行中：先按 plan-review 关闭记录（Skill 第 5 步），否则 trade-plan 不会新建
                why = describe(n) if n else "按此前记录的等待条件重看"
                rc, rd = run(t, day, f"review:{pid}", f"复核触发：{why}。", ledger_dir)
                used += 1
                log(ticker=t, day=day, kinds=sorted(kinds), state="flat_ledger_active", call="plan-review", plan_id=pid, rc=rc, run=rd)
            rc, rd = run(t, day, "plan", idea, ledger_dir)
            used += 1
            log(ticker=t, day=day, kinds=sorted(kinds), state="flat", call="trade-plan", node=n["node"] if n else "recheck", rc=rc, run=rd)


# 续跑：已记录的决策点不重做；以下 5 次 trade-plan 因上一份计划未关闭而未能新建，属非判断原因的失败，重试一次（不计入上限）
BLOCKED = {("VZ", "2026-10-26"), ("FCX", "2026-08-10"), ("FCX", "2026-08-21"), ("FCX", "2026-10-02"), ("FCX", "2026-10-27")}
PRIOR = [json.loads(l) for l in open(B / "log-run.jsonl")] if (B / "log-run.jsonl").exists() else []
# 每个 (股票, 日) 的状态：调用失败（rc≠0，例如 2026-11-30 17:00 UTC 起的 5 小时额度用尽）或被未关闭计划挡住 = bad；
# 之后同一天 trade-plan 成功 = ok。续跑从每只股票第一个 bad 日开始。失败的调用不计入上限。
STATUS, resumed = {}, False
for e in PRIOR:
    if e.get("event") == "resume":
        resumed = True
    if not e.get("call"):
        continue
    key = (e["ticker"], e["day"])
    if e.get("rc") != 0 or (key in BLOCKED and not resumed):
        STATUS[key] = "bad"
    elif e["call"] == "trade-plan" or STATUS.get(key) != "bad":
        STATUS[key] = "ok"
calls["n"] = sum(1 for e in PRIOR if e.get("call") and e.get("rc") == 0 and not ((e["ticker"], e["day"]) in BLOCKED and e["call"] == "trade-plan" and e["run"] and "T16" in e["run"][:40] and e["run"] < ".local/runs/20261130T1650"))

if __name__ == "__main__":
    info = json.load(open(B / "nodes.json"))
    only = sys.argv[1:]
    with ThreadPoolExecutor(4) as ex:
        def safe(t):
            try:
                walk(t, info[t])
            except Exception as exc:  # noqa: BLE001
                log(ticker=t, error=f"{type(exc).__name__}: {exc}")
        list(ex.map(safe, [t for t in info if not only or t in only]))
    log(event="done", calls=calls["n"])

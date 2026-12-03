"""前瞻节点清单：扫描节点、调用 Agent 判断、维护纸面持仓。登记见 evals/forward/node-watch/registration.md。

用法（仓库根目录）：
  .venv/bin/python -I scripts/forward-nodes.py scan [--start YYYY-MM-DD] [--end YYYY-MM-DD]
  .venv/bin/python -I scripts/forward-nodes.py judge [--max 15] [--dry-run]
  .venv/bin/python -I scripts/forward-nodes.py positions [--as-of YYYY-MM-DD]
  .venv/bin/python -I scripts/forward-nodes.py daily          # 扫描最近 7 个交易日 + 判断
记录只追加：evals/forward/node-watch/nodes.jsonl、judgments.jsonl；资料包在 .local/runs/node-watch/packets/。
纸面记录，不连接券商、不下单。
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import statistics
import subprocess
import sys
from bisect import bisect_right
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
if not os.environ.get("SEC_USER_AGENT"):
    os.environ["SEC_USER_AGENT"] = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"]

from product.deterministic import key_moments as km  # noqa: E402
from product.mcp import data_tools  # noqa: E402

LEDGER = REPO / "evals/forward/node-watch"
NODES, JUDG = LEDGER / "nodes.jsonl", LEDGER / "judgments.jsonl"
PK = REPO / ".local/runs/node-watch/packets"
START_MARKET, START_STOCK = "2026-11-20", "2026-11-23"
MODEL = "claude-sonnet-5-5"
PROMPT_VERSION = "v1"
COST = 0.001
NY = ZoneInfo("America/New_York")
SECTORS = {"XLK": "科技", "XLC": "通信服务", "XLY": "可选消费", "XLP": "必需消费", "XLV": "医疗", "XLF": "金融",
           "XLI": "工业", "XLE": "能源", "XLB": "材料", "XLU": "公用事业", "XLRE": "地产"}
IMPORTANT_8K = {"1.02": "终止重大协议", "1.03": "破产或接管", "1.05": "网络安全事件", "2.05": "重组或退出成本",
                "2.06": "资产减值", "3.01": "退市或不合规通知", "4.01": "更换审计师", "4.02": "以往报表不可依赖",
                "5.02": "董事或高管变动"}
MARKET_TYPES = {"spy_drop_2pct": "SPY 单日跌 2% 以上", "vix_first_30": "VIX 收盘首次站上 30",
                "vix_inversion": "VIX 期限倒挂开始（VIX 高于 3 个月 VIX）", "spy_drawdown_10pct": "SPY 首次比一年内最高收盘低 10%",
                "spy_below_200dma": "SPY 跌破 200 日均线（此前 20 天都在上方）", "spy_below_50dma": "SPY 跌破 50 日均线（此前 20 天都在上方）"}
EXIT_MODE = {"S1a": "hybrid", "S2": "hybrid"}
ISO = '{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'

# ---------- 提示（v1，运行前提交；ENTRY_PROMPT、S3_PROMPT 与阶段 B 原文相同）
ENTRY_PROMPT = """你是一名交易员，目标是长期“少亏多赚”：亏的截在 1R 左右，赚的拿住。下面是一只美股在某个决策日收盘后的资料包，以及一个候选的买入策略。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，判断这一次要不要按这个策略买入、买多少。不要使用你对决策日之后任何事件的记忆。
允许不做。这个策略全部照做时的历史平均就是资料包里给的数字；你的判断要比“全部照做”更好，才有价值。
输出 JSON：
- decision："take"（做）或 "skip"（不做）
- size：take 时为 0.5、1 或 1.5（相对标准仓位），skip 时为 0
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）

"""
S3_PROMPT = """你是一名交易员，目标是长期“少亏多赚”。你按资料包末尾所说的策略持有这只美股，今天收盘跌破了近期整理区下沿。
判断这次跌破是“毁灭”（公司基本面或消息变坏，趋势破坏，明天开盘离场）还是“新生前的等待”（大盘或板块拖累、洗盘或噪音，继续持有，止损照旧）。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，不要使用你对决策日之后任何事件的记忆。
输出 JSON：
- decision："exit" 或 "hold"
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）

"""
HOLD_PROMPT = """你是一名交易员，目标是长期“少亏多赚”。你按资料包末尾所说的策略持有这只美股，今天这家公司发布了重要的 8-K 公告（事项与摘录见资料包末尾）。
判断这件事是“毁灭”（公司基本面或前景实质变坏，持有理由不成立，明天开盘离场），还是不改变持有理由（继续持有，止损照旧）。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，不要使用你对决策日之后任何事件的记忆。
输出 JSON：
- decision："exit" 或 "hold"
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）

"""
MARKET_PROMPT = """你是一名交易员，目标是长期“少亏多赚”：亏的截在 1R 左右，赚的拿住。今天收盘后，大盘或板块出现了资料包里列出的节点。
只根据资料包里的信息，以及你对决策日之前市场与公司的了解，回答资料包末尾的问题；不要使用你对决策日之后任何事件的记忆。
允许不做。资料包给了每个问题“全部照做”的历史平均；你的判断要比照做或一律不做更好，才有价值。
输出 JSON：
- spy：{"decision": "take" | "skip" | "na", "size": 0、0.5、1 或 1.5}；资料包没有问 SPY 时填 "na"
- sectors：资料包问到的每个板块 ETF 一项 {"etf", "decision": "take" | "skip", "size"}；没问到时为空数组
- positions：资料包列出的每个持仓一项 {"position_id", "decision": "hold" | "exit"}；没有持仓时为空数组
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）

"""
SCHEMA_STOCK = {"type": "object", "required": ["decision", "confidence", "reasons", "wrong_if"], "properties": {
    "decision": {"type": "string", "enum": ["take", "skip", "exit", "hold"]}, "size": {"type": "number"},
    "confidence": {"type": "integer"}, "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
    "wrong_if": {"type": "string"}}}
SCHEMA_MARKET = {"type": "object", "required": ["spy", "sectors", "positions", "confidence", "reasons", "wrong_if"], "properties": {
    "spy": {"type": "object", "required": ["decision", "size"], "properties": {
        "decision": {"type": "string", "enum": ["take", "skip", "na"]}, "size": {"type": "number"}}},
    "sectors": {"type": "array", "items": {"type": "object", "required": ["etf", "decision", "size"], "properties": {
        "etf": {"type": "string"}, "decision": {"type": "string", "enum": ["take", "skip"]}, "size": {"type": "number"}}}},
    "positions": {"type": "array", "items": {"type": "object", "required": ["position_id", "decision"], "properties": {
        "position_id": {"type": "string"}, "decision": {"type": "string", "enum": ["hold", "exit"]}}}},
    "confidence": {"type": "integer"}, "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
    "wrong_if": {"type": "string"}}}
STRAT = {  # 与阶段 B packets.py 相同
    "S1a": ("财报后跟随", "公告后第一个交易日，股价相对所属板块涨 5% 以上", "混合：收盘跌破止损位则次日开盘离场；盘中跌到入场价下方 2R 立即离场",
            "全部照做平均 +0.88R，胜率 37%，盈亏比 3.3"),
    "S2": ("突破", "收盘突破近 40 个交易日的整理区上沿（重点：真突破还是假突破）", "混合：收盘跌破止损位则次日开盘离场；盘中跌到入场价下方 2R 立即离场",
           "全部照做平均 +0.41R，胜率 42%，盈亏比 2.1；突破后 10 天内收盘跌回平台中位（假突破）的约占 15%"),
}


# ---------- 数据
def universe() -> list[str]:
    text = (REPO / "evals/replay/universe.txt").read_text()
    return list(dict.fromkeys(t for line in text.splitlines() if not line.startswith("#") for t in line.split()))


BENCH = json.loads((REPO / ".local/cache/derived/signals/meta.json").read_text())["benchmarks"]
PX: dict[str, dict] = {}


def px(t: str) -> dict:
    """复权日线（开高低收都按复权系数换算），2023 年起。"""
    if t not in PX:
        rows = data_tools.get_price_history(t, start="2023-01-01", max_rows=6000)["rows"]
        out: dict = {"d": [], "o": [], "h": [], "l": [], "c": []}
        for r in rows:
            if not r[4] or not r[1]:
                continue
            f = float(r[5] or r[4]) / float(r[4])
            out["d"].append(r[0]); out["o"].append(float(r[1]) * f); out["h"].append(float(r[2]) * f)
            out["l"].append(float(r[3]) * f); out["c"].append(float(r[5] or r[4]))
        out["ix"] = {x: i for i, x in enumerate(out["d"])}
        PX[t] = out
    return PX[t]


def sigma(p: dict, i: int) -> float | None:
    if i < 21:
        return None
    return statistics.pstdev([p["c"][k] / p["c"][k - 1] - 1 for k in range(i - 19, i + 1)]) or None


def bounded(p: dict, i_sig: int, entry: float, raw: float | None) -> float | None:
    """止损位：距入场价 1–4 个日波动；raw 为空时取 2 个。"""
    s = sigma(p, i_sig)
    if s is None:
        return None
    dist = entry - raw if raw is not None else 2 * s * entry
    return entry - min(max(dist, s * entry), 4 * s * entry)


def ma(c: list[float], i: int, n: int) -> float:
    return sum(c[i - n + 1:i + 1]) / n


def read(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.open()] if path.exists() else []


def append(path: Path, row: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def code_version() -> str:
    sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=REPO).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "scripts/forward-nodes.py", "scripts/anon-packet.py"],
                           capture_output=True, text=True, cwd=REPO).stdout.strip()
    return sha + ("-dirty" if dirty else "")


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------- 扫描
def scan(start: str, end: str | None) -> int:
    spy, vix, v3 = px("SPY"), px("^VIX"), px("^VIX3M")
    end = end or spy["d"][-1]
    days = [d for d in spy["d"] if start <= d <= end]
    have = {n["id"] for n in read(NODES)}
    found: list[dict] = []

    def add(day: str, typ: str, ticker: str, scope: str, strategy: str | None, **detail) -> None:
        nid = f"{day}:{typ}:{ticker}"
        if nid not in have and all(n["id"] != nid for n in found):
            found.append({"id": nid, "date": day, "type": typ, "ticker": ticker, "scope": scope, "strategy": strategy,
                          "detail": detail})

    vx, v3m = dict(zip(vix["d"], vix["c"])), dict(zip(v3["d"], v3["c"]))
    c = spy["c"]
    for day in days:
        if day < START_MARKET:
            continue
        i = spy["ix"][day]
        r = c[i] / c[i - 1] - 1
        if r <= -0.02:
            add(day, "spy_drop_2pct", "SPY", "market", "M", ret=round(r, 4))
        if vx.get(day, 0) >= 30 and vx.get(spy["d"][i - 1], 99) < 30:
            add(day, "vix_first_30", "^VIX", "market", "M", vix=round(vx[day], 2))
        q = lambda d: vx[d] / v3m[d] if vx.get(d) and v3m.get(d) else None  # noqa: E731
        if (q(day) or 0) > 1 and (q(spy["d"][i - 1]) or 9) <= 1:
            add(day, "vix_inversion", "^VIX", "market", "M", ratio=round(q(day), 3))
        hi = lambda k: max(c[max(0, k - 251):k + 1])  # noqa: E731
        if c[i] / hi(i) - 1 <= -0.10 and c[i - 1] / hi(i - 1) - 1 > -0.10:
            add(day, "spy_drawdown_10pct", "SPY", "market", "M", drawdown=round(c[i] / hi(i) - 1, 4))
        for n, typ in ((200, "spy_below_200dma"), (50, "spy_below_50dma")):
            if c[i] < ma(c, i, n) and all(c[k] >= ma(c, k, n) for k in range(i - 20, i)):
                add(day, typ, "SPY", "market", "M", ma=round(ma(c, i, n), 2))
        for etf in SECTORS:
            p = px(etf); j = p["ix"].get(day)
            if j is None:
                continue
            re_ = p["c"][j] / p["c"][j - 1] - 1
            if re_ <= -0.025 and r > re_ / 2:
                add(day, "sector_drop", etf, "sector", "M", ret=round(re_, 4), spy_ret=round(r, 4))
    for t in universe():
        try:
            p = px(t)
        except Exception as exc:  # noqa: BLE001
            print(f"WARN price {t}: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue
        for m in km.detect(p["d"], p["c"]):
            day = m["date"]
            if not (max(start, START_STOCK) <= day <= end):
                continue
            if m["moment"] in ("platform_breakout", "platform_breakout_new_high"):
                add(day, "breakout", t, "stock", "S2", moment=m["moment"], **m["detail"])
            elif m["moment"] == "failed_breakdown":
                add(day, "failed_breakdown", t, "stock", "S4", **m["detail"])
            elif m["moment"] in ("platform_breakdown", "platform_breakdown_new_low"):
                add(day, "breakdown", t, "stock", "S3", moment=m["moment"], **m["detail"])
        try:
            rows = data_tools.list_filings(t, forms=["8-K"], limit=12)["rows"]
        except Exception as exc:  # noqa: BLE001
            print(f"WARN filings {t}: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue
        bench = px(BENCH.get(t, "SPY"))
        for acc, _form, _rep, pub, _url, items in sorted(rows, key=lambda r: r[3]):
            ny = datetime.fromisoformat(pub.replace("Z", "+00:00")).astimezone(NY)
            stamp, its = ny.strftime("%Y-%m-%d %H:%M"), [x for x in (items or "").split(",") if x]
            pos = bisect_right(p["d"], stamp[:10]) - 1  # 受理日或之前最后一个交易日
            if pos < 0:
                continue
            on_day = p["d"][pos] == stamp[:10]
            if "2.02" in its:  # pead-v2 时点规则
                if on_day and stamp[11:] < "09:30":
                    pi, d0 = pos - 1, pos
                else:
                    pi, d0 = (pos - 1 if on_day and stamp[11:] < "16:00" else pos), pos + 1
                if d0 < len(p["d"]) and max(start, START_STOCK) <= p["d"][d0] <= end:
                    b0, bp = bench["ix"].get(p["d"][d0]), bench["ix"].get(p["d"][pi])
                    if b0 is not None and bp is not None:
                        rx = (p["c"][d0] / p["c"][pi] - 1) - (bench["c"][b0] / bench["c"][bp] - 1)
                        if abs(rx) >= 0.05:
                            add(p["d"][d0], "earnings", t, "stock", "S1a" if rx > 0 else "S1b", accession=acc,
                                accepted_ny=stamp, reaction=round(rx, 4))
            imp = [x for x in its if x in IMPORTANT_8K]
            if imp:
                k = pos if on_day and stamp[11:] < "16:00" else pos + 1  # 收盘前受理 → 当天收盘已知
                if k < len(p["d"]) and max(start, START_STOCK) <= p["d"][k] <= end:
                    add(p["d"][k], "filing_8k", t, "stock", "8K", accession=acc, accepted_ny=stamp, items=imp)
    stamp, ver = now(), code_version()
    for n in sorted(found, key=lambda n: (n["date"], n["id"])):
        n.update(detected_at=stamp, code_version=ver)
        append(NODES, n)
        print("node", n["id"], n["strategy"] or "")
    return len(found)


# ---------- 纸面持仓
def judgments() -> dict[str, dict]:
    out = {}
    for j in read(JUDG):
        out[j["call_id"]] = j  # 后写的覆盖先写的（失败后重试成功）
    return out


def positions(as_of: str, J: dict[str, dict] | None = None) -> list[dict]:
    """as_of 收盘时仍持有的纸面仓位（已触发止损、到期或已判离场的不算）。"""
    J = J if J is not None else judgments()
    exits: dict[str, str] = {}
    for j in J.values():
        if j.get("status") != "ok":
            continue
        out = j["output"]
        if j["kind"] in ("s3", "hold") and out.get("decision") == "exit":
            exits.setdefault(j["position_id"], j["date"])
        if j["kind"] == "market":
            for x in out.get("positions", []):
                if x.get("decision") == "exit":
                    exits.setdefault(x["position_id"], j["date"])
    held = []
    for n in read(NODES):
        if n["strategy"] not in ("S1a", "S2") or n["date"] >= as_of:
            continue
        if n["strategy"] == "S2":
            j = J.get(f"{n['date']}:entry:{n['ticker']}")
            if not j or j.get("status") != "ok" or j["output"].get("decision") != "take":
                continue
            size = j["output"].get("size") or 1
        else:
            size = 1  # 策略 v1：S1a 机械照做
        pid = f"{n['date']}:{n['strategy']}:{n['ticker']}"
        if pid in exits and exits[pid] < as_of:
            continue
        p = px(n["ticker"]); i0 = p["ix"][n["date"]]; i1 = i0 + 1; iD = p["ix"].get(as_of)
        if iD is None or i1 > iD:
            continue
        entry = p["o"][i1]
        raw = p["l"][i0] if n["strategy"] == "S1a" else (n["detail"]["platform_low"] + n["detail"]["platform_high"]) / 2
        stop = bounded(p, i0, entry, raw)
        if stop is None or stop >= entry:
            continue
        R = entry - stop; hard = entry - 2 * R; alive = True
        for k in range(i1, iD + 1):
            if (k > i1 and p["o"][k] <= hard) or p["l"][k] <= hard or p["c"][k] <= stop or k - i1 + 1 >= 60:
                alive = False  # 盘中硬止损、收盘破位（次日开盘走）或到期
                break
        if alive:
            held.append({"position_id": pid, "ticker": n["ticker"], "strategy": n["strategy"], "size": size,
                         "entry_date": p["d"][i1], "entry": entry, "stop": stop, "held_days": iD - i1 + 1,
                         "open_R": (p["c"][iD] - entry) / R, "stop_pct": (p["c"][iD] - stop) / p["c"][iD],
                         "benchmark": BENCH.get(n["ticker"], "SPY"), "node": n})
    return held


# ---------- 资料包
def anon(ticker: str, day: str, node: str, pid: str, accession: str | None = None, detail: dict | None = None,
         llm: bool = False) -> Path:
    cmd = [str(REPO / ".venv/bin/python"), "-I", str(REPO / "scripts/anon-packet.py"), "--ticker", ticker, "--date", day,
           "--node", node, "--named", "--out", str(PK), "--id", pid]
    cmd += ["--accession", accession] if accession else []
    cmd += ["--detail", json.dumps(detail)] if detail else []
    cmd += [] if llm else ["--no-llm"]
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO)
    if p.returncode:
        raise RuntimeError(f"packet {pid}: {p.stderr[-300:]}")
    return PK / f"{pid}.md"


def holding_md(h: dict) -> str:
    return f"""
## 你的持仓
- 策略：{h['strategy']}；{h['entry_date']} 开盘买入，已持有 {h['held_days']} 个交易日，仓位 {h['size']} 倍。
- 按今天收盘，浮动盈亏约 {h['open_R']:+.2f}R；初始止损位在今天收盘价下方 {h['stop_pct'] * 100:.1f}%，尚未触发。
- 规则：最多持有 60 个交易日，不把止损上移到成本。
"""


def entry_packet(n: dict) -> tuple[Path, dict]:
    t, day = n["ticker"], n["date"]
    pid = f"F-{day}-{n['strategy']}-{t}"
    if n["type"] == "earnings":
        f = anon(t, day, "earnings", pid, accession=n["detail"]["accession"], llm=True)
    else:
        det = {k: v for k, v in n["detail"].items() if k != "moment"}
        f = anon(t, day, n["detail"]["moment"], pid, detail=det)
    p = px(t); i0 = p["ix"][day]; c0 = p["c"][i0]; s = sigma(p, i0)
    raw = p["l"][i0] if n["strategy"] == "S1a" else (n["detail"]["platform_low"] + n["detail"]["platform_high"]) / 2
    stop = bounded(p, i0, c0, raw)  # 决策时还不知道次日开盘，用今天收盘近似入场价
    plan = {"stop_pct": round((c0 - stop) / c0, 4), "stop_sigma": round((c0 - stop) / c0 / s, 2)}
    name, trig, stopm, hist = STRAT[n["strategy"]]
    f.write_text(f.read_text() + f"""
## 本次要判断的策略：{n['strategy']} {name}
- 触发条件：{trig}。本节点已满足。
- 如果做：下一个交易日开盘买入；初始止损位在决策日收盘价下方 {plan['stop_pct'] * 100:.1f}%（约 {plan['stop_sigma']:.1f} 个日波动）；止损方式：{stopm}；最多持有 60 个交易日，不把止损上移到成本；每笔风险 1R（亏到止损位约亏 1R），仓位倍数由你定。
- 历史表现（2019–2025，同一股票池、同样的进出规则）：{hist}。对照：随机挑一天买入（2 个日波动止损、持有 60 天）平均 +0.50R。
""")
    return f, plan


def s3_packet(n: dict, h: dict) -> Path:
    pid = f"F-{n['date']}-S3-{n['ticker']}"
    det = {k: v for k, v in n["detail"].items() if k != "moment"}
    f = anon(n["ticker"], n["date"], n["detail"]["moment"], pid, detail=det)
    f.write_text(f.read_text() + holding_md(h))
    return f


def hold_packet(n: dict, h: dict) -> Path:
    pid = f"F-{n['date']}-8K-{n['ticker']}"
    f = anon(n["ticker"], n["date"], "filing_8k", pid)
    try:
        txt = data_tools.get_filing_text(n["ticker"], accession=n["detail"]["accession"], form="8-K", section="full_text",
                                         max_chars=6000, as_of=n["date"]).get("text", "")
    except Exception as exc:  # noqa: BLE001
        txt = f"（取不到原文：{type(exc).__name__}）"
    items = "、".join(f"{x} {IMPORTANT_8K[x]}" for x in n["detail"]["items"])
    f.write_text(f.read_text() + f"""
## 今天的 8-K
- 受理时间（纽约）：{n['detail']['accepted_ny']}；事项：{items}
- 原文摘录（前 6000 字符）：

```
{txt}
```
""" + holding_md(h))
    return f


def pct(x: float | None) -> str:
    return "—" if x is None else f"{x * 100:+.1f}%"


def market_packet(day: str, nodes: list[dict], held: list[dict]) -> Path:
    pid = f"F-{day}-M"
    spy, vix, v3 = px("SPY"), px("^VIX"), px("^VIX3M")
    i = spy["ix"][day]; c = spy["c"]
    hi = max(c[max(0, i - 251):i + 1])
    r = lambda p, k, n: p["c"][k] / p["c"][k - n] - 1 if k >= n else None  # noqa: E731
    vol20 = statistics.pstdev([c[k] / c[k - 1] - 1 for k in range(i - 19, i + 1)]) * 252 ** 0.5
    lines = [f"# 市场节点资料包 {pid}：决策日 {day}（当天收盘后）", "",
             "日期写成 T−n（决策日 T 之前第 n 个交易日）；价格为复权价。", "", "## 今天的节点", ""]
    for n in nodes:
        if n["scope"] == "market":
            lines.append(f"- {MARKET_TYPES[n['type']]}")
        else:
            lines.append(f"- 板块自身急跌：{SECTORS[n['ticker']]}（{n['ticker']}）当日 {pct(n['detail']['ret'])}，SPY {pct(n['detail']['spy_ret'])}")
    lines += ["", "## SPY 摘要", "",
              f"- 近 5 / 20 / 60 / 250 个交易日：{pct(r(spy, i, 5))} / {pct(r(spy, i, 20))} / {pct(r(spy, i, 60))} / {pct(r(spy, i, 250))}",
              f"- 距一年内最高收盘：{pct(c[i] / hi - 1)}；相对 50 日均线 {pct(c[i] / ma(c, i, 50) - 1)}，相对 200 日均线 {pct(c[i] / ma(c, i, 200) - 1)}",
              f"- 近 20 日年化波动：{vol20 * 100:.0f}%", "",
              "## 最近 40 个交易日", "", "| 日 | SPY 开 | 高 | 低 | 收 | 当日 | VIX | VIX/VIX3M |", "|---|---|---|---|---|---|---|---|"]
    vx, v3m = dict(zip(vix["d"], vix["c"])), dict(zip(v3["d"], v3["c"]))
    for k in range(i - 39, i + 1):
        d = spy["d"][k]
        q = f"{vx[d] / v3m[d]:.2f}" if vx.get(d) and v3m.get(d) else "—"
        lines.append(f"| T−{i - k} | {spy['o'][k]:.2f} | {spy['h'][k]:.2f} | {spy['l'][k]:.2f} | {c[k]:.2f} | "
                     f"{pct(c[k] / c[k - 1] - 1)} | {vx.get(d, float('nan')):.1f} | {q} |")
    lines += ["", "## 板块 ETF", "", "| 板块 | 当日 | 近 5 日 | 近 20 日 | 相对 50 日均线 |", "|---|---|---|---|---|"]
    for etf, name in SECTORS.items():
        p = px(etf); j = p["ix"].get(day)
        if j is None:
            continue
        lines.append(f"| {name} {etf} | {pct(r(p, j, 1))} | {pct(r(p, j, 5))} | {pct(r(p, j, 20))} | {pct(p['c'][j] / ma(p['c'], j, 50) - 1)} |")
    f = PK / f"{pid}.md"
    PK.mkdir(parents=True, exist_ok=True)
    spec = importlib.util.spec_from_file_location("anon_packet", REPO / "scripts/anon-packet.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    lines += ["", mod.market_section(day).strip(), ""]
    lines += ["## 你的纸面持仓", ""]
    if held:
        lines += ["| 持仓 | 策略 | 板块 | 入场日 | 持有天数 | 浮动盈亏 | 距止损 | 本股近 5 日 | 板块近 5 日 |", "|---|---|---|---|---|---|---|---|---|"]
        for h in held:
            p, b = px(h["ticker"]), px(h["benchmark"])
            k, kb = p["ix"][day], b["ix"].get(day)
            lines.append(f"| {h['position_id']} | {h['strategy']} | {SECTORS.get(h['benchmark'], '—')} | {h['entry_date']} | {h['held_days']} | "
                         f"{h['open_R']:+.2f}R | {h['stop_pct'] * 100:.1f}% | {pct(r(p, k, 5))} | {pct(r(b, kb, 5)) if kb else '—'} |")
        lines += ["", "持仓规则：混合止损（收盘跌破止损位次日开盘离场，盘中跌到入场价下方 2R 立即离场），最多 60 个交易日，不保本上移。"]
    else:
        lines.append("- 无")
    q = ["", "## 要回答的问题", ""]
    if any(n["scope"] == "market" for n in nodes):
        q.append("1. SPY：要不要按“恐慌后买入”规则买入（次日开盘买，止损约 2 个日波动，收盘跌破次日开盘离场，最多 60 个交易日，每笔风险 1R）。"
                 "历史（2019–2025）：SPY 单日跌 ≥2% 后照做平均 +1.09R，VIX 首次 ≥30 后 +0.67R，任意一天照做 +0.68R；"
                 "这 7 年的下跌都在几个月内收复，没有持续多年的熊市。")
    else:
        q.append("1. SPY：今天没有大盘节点，填 na。")
    secs = [n["ticker"] for n in nodes if n["scope"] == "sector"]
    if secs:
        q.append(f"2. 板块 ETF（{', '.join(secs)}）：同样的规则，要不要买。历史：板块自身急跌后 20 日相对 SPY 平均 +0.1%，跑赢比例 47%，没有优势。")
    else:
        q.append("2. 板块：没有问到，sectors 填空数组。")
    q.append("3. 上表每个持仓：继续持有（止损照旧），还是明天开盘离场。" if held else "3. 没有持仓，positions 填空数组。")
    f.write_text("\n".join(lines + q) + "\n")
    return f


# ---------- 调用
def call(prompt: str, packet: Path, schema: dict) -> tuple[str, dict]:
    text = prompt + packet.read_text()
    err = ""
    for _ in (1, 2):
        p = subprocess.run(["claude", "-p", text, "--model", MODEL, "--tools", "", "--strict-mcp-config", "--settings", ISO,
                            "--output-format", "json", "--json-schema", json.dumps(schema)], capture_output=True, text=True,
                           timeout=900, cwd=REPO)
        try:
            res = json.loads(p.stdout)
            if res.get("structured_output") and not res.get("is_error"):
                return "ok", {"output": res["structured_output"], "cost_usd": res.get("total_cost_usd"),
                              "duration_ms": res.get("duration_ms")}
            err = str(res.get("result", ""))[:300]
        except Exception as exc:  # noqa: BLE001
            err = f"{type(exc).__name__} {p.stderr[-300:]}"
        if "limit" in err.lower():
            break
    return "fail", {"error": err}


def judge(max_calls: int, dry: bool) -> None:
    J = judgments()
    nodes = read(NODES)
    by_day: dict[str, list[dict]] = {}
    for n in nodes:
        by_day.setdefault(n["date"], []).append(n)
    used, ver = 0, code_version()
    dead = {j["call_id"] for j in read(JUDG) if j.get("status") == "fail" and "limit" not in str(j.get("error", "")).lower()}

    def record(call_id: str, kind: str, day: str, build, prompt: str, schema: dict, **extra) -> bool:
        nonlocal used
        if call_id in J and J[call_id].get("status") == "ok":
            return True
        if call_id in dead:  # 已失败过（两次尝试）且不是额度原因：按登记不再重试
            return True
        if used >= max_calls:
            print(f"STOP 已用 {used} 次，达到单次上限 {max_calls}；其余留到下次。")
            return False
        if dry:
            print("would call", call_id)
            return True
        packet = build()
        if isinstance(packet, tuple):
            packet, plan = packet
            extra["plan"] = plan
        used += 1
        status, res = call(prompt, packet, schema)
        row = {"call_id": call_id, "kind": kind, "date": day, "model": MODEL, "prompt_version": PROMPT_VERSION,
               "packet": str(packet.relative_to(REPO)), "packet_sha256": hashlib.sha256(packet.read_bytes()).hexdigest(),
               "decided_at": now(), "code_version": ver, "status": status, **res, **extra}
        append(JUDG, row)
        J[call_id] = row
        print(status, call_id, json.dumps(res.get("output", res.get("error")), ensure_ascii=False)[:200])
        if status == "fail" and "limit" in res.get("error", "").lower():
            print("STOP 模型额度用完，其余留到下次。")
            return False
        return True

    for day in sorted(by_day):
        todays = by_day[day]
        for n in todays:  # 入场
            if n["strategy"] in ("S1a", "S2") and day >= START_STOCK:
                cid = f"{day}:entry:{n['ticker']}"
                if cid in J and J[cid].get("status") == "ok":
                    continue
                if not record(cid, "entry", day, lambda n=n: entry_packet(n), ENTRY_PROMPT, SCHEMA_STOCK, node_ids=[n["id"]],
                              ticker=n["ticker"], strategy=n["strategy"]):
                    return
        held = positions(day, J) if any(n["strategy"] in ("S3", "8K") for n in todays) else []
        for n, h in [(n, h) for n in todays if n["strategy"] in ("S3", "8K") for h in held if h["ticker"] == n["ticker"]]:  # 持有中的个股节点
            kind = "s3" if n["strategy"] == "S3" else "hold"
            cid = f"{day}:{kind}:{h['position_id']}"
            if cid in J and J[cid].get("status") == "ok":
                continue
            build = (lambda n=n, h=h: s3_packet(n, h)) if kind == "s3" else (lambda n=n, h=h: hold_packet(n, h))
            if not record(cid, kind, day, build, S3_PROMPT if kind == "s3" else HOLD_PROMPT, SCHEMA_STOCK, node_ids=[n["id"]],
                          ticker=n["ticker"], position_id=h["position_id"]):
                return
        mk = [n for n in todays if n["scope"] in ("market", "sector") and day >= START_MARKET]
        if mk:
            cid = f"{day}:market"
            if cid in J and J[cid].get("status") == "ok":
                continue
            gone = {j["position_id"] for j in J.values() if j.get("date") == day and j.get("kind") in ("s3", "hold")
                    and j.get("status") == "ok" and j["output"].get("decision") == "exit"}
            still = [h for h in positions(day, J) if h["position_id"] not in gone]
            if not record(cid, "market", day, lambda: market_packet(day, mk, still), MARKET_PROMPT, SCHEMA_MARKET,
                          node_ids=[n["id"] for n in mk],
                          position_ids=[h["position_id"] for h in still]):
                return
    print(f"done，本次调用 {used} 次")


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan"); s.add_argument("--start", default=START_MARKET); s.add_argument("--end")
    j = sub.add_parser("judge"); j.add_argument("--max", type=int, default=15); j.add_argument("--dry-run", action="store_true")
    p = sub.add_parser("positions"); p.add_argument("--as-of")
    d = sub.add_parser("daily"); d.add_argument("--max", type=int, default=15)
    a = ap.parse_args()
    if a.cmd == "scan":
        print(scan(a.start, a.end), "new nodes")
    elif a.cmd == "judge":
        judge(a.max, a.dry_run)
    elif a.cmd == "positions":
        day = a.as_of or px("SPY")["d"][-1]
        for h in positions(day):
            print(h["position_id"], f"{h['open_R']:+.2f}R", f"held {h['held_days']}d", f"stop {h['stop_pct'] * 100:.1f}% below")
    else:
        spy = px("SPY")["d"]
        print(scan(max(START_MARKET, spy[-7]), None), "new nodes")
        judge(a.max, False)


if __name__ == "__main__":
    main()

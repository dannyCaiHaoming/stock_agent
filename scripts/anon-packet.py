"""匿名资料包：把一只股票在某个决策日（节点）当时已知的数据，改写成不含公司名、价位与日期的资料包。

用于历史回放判断，以及先测“模型能否从资料包认出公司与年份”。
- 价格、财务、市场环境由 Python 确定性计算：价格以 T−250 收盘 = 100 换算，日期写成 T−n（交易日），
  财务只给比率与增速，市值、VIX 分档，利率只给变化。
- 财报节点的公告（8-K EX-99.1）由 Haiku 按固定字段提取，要求不写公司、产品、人名、地名、金额与日期；
  之后 Python 检查残留（股票代码、公司名、拉丁字母词、年份、美元金额），结果写进 .json，不进资料包。

用法：.venv/bin/python -I scripts/anon-packet.py --ticker T --date YYYY-MM-DD --node NODE --out DIR --id ID
        [--accession ACC] [--detail JSON] [--no-llm]
  NODE：earnings（--date 为公告后第一个交易日，--accession 为该 8-K）、platform_breakout、platform_breakout_new_high、
        platform_breakdown、platform_breakdown_new_low（--detail 为关键时刻表的 detail）
输出 DIR/ID.md（给判断模型读）与 DIR/ID.json（真实身份、提取原文、泄漏检查；判断模型不读）。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
if not os.environ.get("SEC_USER_AGENT"):
    try:
        os.environ["SEC_USER_AGENT"] = json.loads((REPO / ".mcp.json").read_text())["mcpServers"]["stock-data"]["env"]["SEC_USER_AGENT"]
    except (OSError, KeyError, ValueError):
        pass

from product.mcp import data_tools  # noqa: E402

META = REPO / ".local/cache/derived/signals/meta.json"
SECTOR = {"XLK": "科技", "XLC": "通信服务", "XLY": "可选消费", "XLP": "必需消费", "XLV": "医疗", "XLF": "金融",
          "XLI": "工业", "XLE": "能源", "XLB": "材料", "XLU": "公用事业", "XLRE": "地产"}
NODE = {"earnings": "财报公布后第一个交易日（收盘后判断）",
        "platform_breakout": "突破平台：收盘站上近期整理区上沿",
        "platform_breakout_new_high": "突破平台并创一年新高",
        "platform_breakdown": "跌破平台：收盘跌破近期整理区下沿",
        "platform_breakdown_new_low": "跌破平台并创一年新低",
        "failed_breakdown": "跌破后收回：跌破平台后 10 个交易日内收盘回到平台中位之上",
        "filing_8k": "出现重要 8-K 公告（事项与摘录见资料包末尾）"}
ITEMS_8K = {"1.01": "重大协议", "1.02": "终止重大协议", "1.05": "网络安全事件", "2.01": "收购或处置资产", "2.02": "业绩",
            "2.03": "新增债务", "2.05": "重组或退出成本", "2.06": "资产减值", "3.01": "退市或不合规通知", "3.02": "未注册增发",
            "4.01": "更换审计师", "4.02": "以往报表不可依赖", "5.02": "董事或高管变动", "5.03": "章程变更", "5.07": "股东投票结果",
            "7.01": "公平披露（如投资者材料）", "8.01": "其他事项", "9.01": "附件"}


def filings_section(ticker: str, day: str) -> str:
    try:
        rows = data_tools.list_filings(ticker, forms=["8-K", "8-K/A"], limit=40, as_of=day)["rows"]
    except Exception as exc:  # noqa: BLE001
        return f"## 近期 8-K\n\n- 取不到（{type(exc).__name__}）\n"
    start = (date.fromisoformat(day) - timedelta(days=30)).isoformat()
    out = ["## 近 30 天的 8-K 公告（事项代码）", ""]
    for acc, form, _, pub, _, items in rows:
        if pub[:10] < start:
            continue
        names = "、".join(f"{i} {ITEMS_8K.get(i, '')}".strip() for i in (items or "").split(",") if i and i != "9.01")
        out.append(f"- {pub[:10]} {form}：{names or '—'}")
    if len(out) == 2:
        out.append("- 无")
    return "\n".join(out) + "\n"
ISOLATION = '{"autoMemoryEnabled":false,"claudeMdExcludes":["**/CLAUDE.md","**/AGENTS.md","**/CLAUDE.local.md"]}'
ALLOWED_LATIN = {"EPS", "GAAP", "non-GAAP", "Non-GAAP", "FCF", "T", "VIX", "Q"}
GENERIC_NAME_WORDS = {"INC", "CORP", "CORPORATION", "CO", "COMPANY", "HOLDINGS", "HOLDING", "GROUP", "LTD", "PLC",
                      "THE", "AND", "OF", "INTERNATIONAL", "TECHNOLOGIES", "TECHNOLOGY", "SYSTEMS", "NEW", "DE",
                      "CLASS", "COM", "SA", "NV", "LP", "TRUST", "AMERICA", "AMERICAN", "GLOBAL", "INDUSTRIES"}


def pct(x: float | None, places: int = 1) -> str:
    return "—" if x is None or (isinstance(x, float) and math.isnan(x)) else f"{x * 100:+.{places}f}%"


NAMED = False   # --named：实名资料包（给代码、公司、日期与复权价），用于 2026-07 以后模型不记得的窗口
COARSE = False  # --coarse：数字改成区间，去掉板块与大盘的逐日走势、分业务分地区结构（第 0 步发现精确数字是主要指纹）


def band(x: float | None, step: int) -> str:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    lo = math.floor(x * 100 / step) * step
    return f"{lo:+d}% 至 {lo + step:+d}%"


def fig(x: float | None, step: int) -> str:
    """精细模式给一位小数的百分比，粗化模式给 step 个百分点一档。"""
    return band(x, step) if COARSE else pct(x)


def rows_through(ticker: str, day: str, calendar_days: int = 560) -> list[dict]:
    start = (date.fromisoformat(day) - timedelta(days=calendar_days)).isoformat()
    res = data_tools.get_price_history(ticker, start=start, end=day, as_of=day, max_rows=800)
    out = []
    for r in res["rows"]:
        if r[0] > day or not r[4]:
            continue
        close, adj = float(r[4]), float(r[5] or r[4])
        f = adj / close if close else 1.0
        out.append({"date": r[0], "o": float(r[1] or r[4]) * f, "h": float(r[2] or r[4]) * f,
                    "l": float(r[3] or r[4]) * f, "c": adj, "raw_c": close, "v": float(r[6] or 0)})
    return out


def ret(rows: list[dict], n: int) -> float | None:
    return rows[-1]["c"] / rows[-1 - n]["c"] - 1 if len(rows) > n else None


def price_section(stock: list[dict], sector: list[dict], market: list[dict]) -> tuple[str, dict]:
    window = stock[-251:]
    base = window[0]["c"]
    by_date = lambda rows: {r["date"]: r["c"] for r in rows}  # noqa: E731
    sec, mkt = by_date(sector), by_date(market)
    sbase, mbase = sec.get(window[0]["date"]), mkt.get(window[0]["date"])
    n = len(window) - 1
    idx = (lambda v: f"{v:.2f}") if NAMED else (lambda v: f"{v / base * 100:.1f}")  # noqa: E731
    closes = [r["c"] for r in stock]
    vol20 = None
    if len(closes) > 21:
        lr = [math.log(closes[i] / closes[i - 1]) for i in range(len(closes) - 20, len(closes))]
        mu = sum(lr) / len(lr)
        vol20 = (sum((x - mu) ** 2 for x in lr) / (len(lr) - 1)) ** 0.5 * math.sqrt(252)
    hi, lo = max(r["c"] for r in window), min(r["c"] for r in window)
    ma = lambda k: sum(closes[-k:]) / k if len(closes) >= k else None  # noqa: E731
    vratio = lambda i: stock[i]["v"] / (sum(r["v"] for r in stock[i - 50:i]) / 50) if i >= 50 and any(r["v"] for r in stock[i - 50:i]) else None  # noqa: E731
    lines = ["## 价格摘要", "", "| 区间 | 本股 | 所属板块 | 大盘 |", "|---|---|---|---|"]
    for k in (5, 20, 60, 250):
        lines.append(f"| 近 {k} 个交易日 | {pct(ret(stock, k))} | {fig(ret(sector, k), 5)} | {fig(ret(market, k), 5)} |")
    m50, m200 = ma(50), ma(200)
    v_t = vratio(len(stock) - 1)
    lines += ["",
              f"- 近 20 日年化波动：{'—' if vol20 is None else f'{vol20 * 100:.0f}%'}",
              f"- 距一年内最高收盘：{pct(closes[-1] / hi - 1)}；距一年内最低收盘：{pct(closes[-1] / lo - 1)}",
              f"- 相对 50 日均线：{pct(closes[-1] / m50 - 1) if m50 else '—'}；相对 200 日均线：{pct(closes[-1] / m200 - 1) if m200 else '—'}",
              f"- T 日成交量 / 前 50 日均量：{'—' if v_t is None else f'{v_t:.1f}'}",
              f"- 可用历史：{n + 1} 个交易日（不足 251 表示上市不满一年）", ""]
    cols = "| 日 | 开 | 高 | 低 | 收 | 量比 |" if COARSE else "| 日 | 开 | 高 | 低 | 收 | 量比 | 板块 | 大盘 |"
    title = "## 最近 60 个交易日（日线；本股为复权价，板块与大盘以 T−{n} = 100 换算）" if NAMED else f"## 最近 60 个交易日（日线；T−{n} 收盘 = 100）"
    lines += [title.replace("{n}", str(n)), "", cols, "|---" * (cols.count("|") - 1) + "|"]
    start = len(stock) - min(60, len(window))
    for i in range(start, len(stock)):
        r, k = stock[i], len(stock) - 1 - i
        vr = vratio(i)
        s = f"{sec[r['date']] / sbase * 100:.1f}" if sbase and r["date"] in sec else "—"
        m = f"{mkt[r['date']] / mbase * 100:.1f}" if mbase and r["date"] in mkt else "—"
        tail = "" if COARSE else f" {s} | {m} |"
        lines.append(f"| T−{k} | {idx(r['o'])} | {idx(r['h'])} | {idx(r['l'])} | {idx(r['c'])} | "
                     f"{'—' if vr is None else f'{vr:.1f}'} |{tail}")
    head = "| 日 | 收 |\n|---|---|" if COARSE else "| 日 | 收 | 板块 | 大盘 |\n|---|---|---|---|"
    lines += ["", "## 更早的走势（每 5 个交易日一行）", "", head]
    for i in range(max(0, len(window) - 121) if COARSE else 0, max(0, len(window) - 60), 5):
        r, k = window[i], n - i
        s = f"{sec[r['date']] / sbase * 100:.1f}" if sbase and r["date"] in sec else "—"
        m = f"{mkt[r['date']] / mbase * 100:.1f}" if mbase and r["date"] in mkt else "—"
        lines.append(f"| T−{k} | {idx(r['c'])} |" if COARSE else f"| T−{k} | {idx(r['c'])} | {s} | {m} |")
    return "\n".join(lines), {"base_date": window[0]["date"], "base_close": base}


def market_section(day: str) -> str:
    vix = rows_through("^VIX", day, 120)
    tnx = rows_through("^TNX", day, 120)
    v = vix[-1]["raw_c"] if vix else None
    band = None if v is None else ("低（<15）" if v < 15 else "中（15–25）" if v < 25 else "高（25–35）" if v < 35 else "极高（>35）")
    chg = None
    if len(tnx) > 60:
        a, b = tnx[-61]["raw_c"], tnx[-1]["raw_c"]
        scale = 10 if b > 20 else 100  # 旧数据 ^TNX 以 10 倍报价
        chg = (b - a) * scale
    lines = ["## 市场环境", "", f"- 波动率指数（VIX）档位：{band or '—'}",
             f"- 10 年期国债收益率近 60 个交易日变化：{'—' if chg is None else f'约 {round(chg / 25) * 25:+.0f} 个基点' if COARSE else f'{chg:+.0f} 个基点'}", ""]
    return "\n".join(lines)


def fundamentals_section(ticker: str, day: str, raw_close: float) -> tuple[str, dict]:
    try:
        f = data_tools.get_financial_statements(ticker, period="quarterly", limit=12, as_of=day)
    except Exception as exc:  # noqa: BLE001
        return f"## 财务\n\n- 取不到季度财务（{type(exc).__name__}）\n", {}
    L = f["lines"]
    num = lambda k, i: float(L[k][i]) if L.get(k) and L[k][i] not in (None, "") else None  # noqa: E731
    periods = f["periods"]
    n = len(periods)
    days_since = (date.fromisoformat(day) - date.fromisoformat(periods[-1]["end"])).days
    lines = ["## 财务（季度；Q0 = 截至 T 已公布的最近一季）", "",
             f"- Q0 在 T 之前约 {days_since} 天结束。财报节点上，刚公布的这一季通常还不在下表（正式季报晚几天到几周），见“本次财报”。", "",
             "| 季度 | 收入同比 | 毛利率 | 营业利润率 | 净利率 | 经营现金流−资本开支 / 收入 | 研发 / 收入 |",
             "|---|---|---|---|---|---|---|"]
    for i in range(max(0, n - 8), n):
        rev = num("revenue", i)
        prev = num("revenue", i - 4) if i >= 4 else None
        gp = num("gross_profit", i)
        if gp is None and rev is not None and num("cost_of_revenue", i) is not None:
            gp = rev - num("cost_of_revenue", i)
        cell = lambda v, step=10: fig(v / rev, step) if v is not None and rev else "—"  # noqa: E731
        ocf, capex = num("operating_cash_flow", i), num("capex", i)
        fcf = ocf - capex if ocf is not None and capex is not None else None
        lines.append(f"| Q{"" if i == n - 1 else "−"}{n - 1 - i if i < n - 1 else 0} | {fig(rev / prev - 1, 5) if rev and prev else '—'} | {cell(gp)} | "
                     f"{cell(num('operating_income', i))} | {cell(num('net_income', i))} | {cell(fcf)} | "
                     f"{cell(num('research_and_development', i), 5)} |")
    ttm = {k: (float(v) if v not in (None, "") else None) for k, v in (f.get("ttm") or {}).get("values", {}).items()}
    shares = next((num("shares_outstanding", i) for i in range(n - 1, -1, -1) if num("shares_outstanding", i)), None)
    shares = shares or next((num("diluted_shares_weighted", i) for i in range(n - 1, -1, -1) if num("diluted_shares_weighted", i)), None)
    cap = raw_close * shares if shares else None
    cash = (num("cash_and_equivalents", n - 1) or 0) + (num("short_term_investments", n - 1) or 0)
    debt = (num("debt_current", n - 1) or 0) + (num("debt_noncurrent", n - 1) or 0)
    band = None if cap is None else ("超大（>2000 亿美元）" if cap > 2e11 else "大（200–2000 亿）" if cap > 2e10
                                     else "中（20–200 亿）" if cap > 2e9 else "小（<20 亿）")
    lines += ["", f"- 市值档：{band or '—'}"]
    if cap:
        rev_t, ni_t = ttm.get("revenue"), ttm.get("net_income")
        fcf_t = (ttm["operating_cash_flow"] - ttm["capex"]) if ttm.get("operating_cash_flow") is not None and ttm.get("capex") is not None else None
        ps = lambda x: (("<1" if x < 1 else "1–2" if x < 2 else "2–4" if x < 4 else "4–8" if x < 8 else ">8") if COARSE else f"{x:.1f}")  # noqa: E731
        pe = lambda x: (("<10" if x < 10 else "10–20" if x < 20 else "20–35" if x < 35 else ">35") if COARSE else f"{x:.0f}")  # noqa: E731
        lines += [f"- 市值 / 近四季收入：{ps(cap / rev_t)} 倍" if rev_t else "- 市值 / 近四季收入：—",
                  f"- 市值 / 近四季净利润：{pe(cap / ni_t)} 倍" if ni_t and ni_t > 0 else "- 市值 / 近四季净利润：亏损或缺",
                  f"- 近四季自由现金流 / 市值：{fig(fcf_t / cap, 2)}" if fcf_t is not None else "- 近四季自由现金流 / 市值：—",
                  f"- （现金 + 短期投资 − 有息负债）/ 市值：{fig((cash - debt) / cap, 10)}"]
    sh_now = num("diluted_shares_weighted", n - 1)
    sh_prev = num("diluted_shares_weighted", n - 5) if n >= 5 else None
    if sh_now and sh_prev:
        lines.append(f"- 稀释股本同比：{fig(sh_now / sh_prev - 1, 2)}")
    return "\n".join(lines) + "\n", {"company": f.get("company"), "market_cap": cap}


EXTRACT_SCHEMA = {
    "type": "object",
    "properties": {
        "revenue_yoy_pct": {"type": ["number", "null"]},
        "eps_yoy_pct": {"type": ["number", "null"]},
        "gross_margin_pct": {"type": ["number", "null"]},
        "operating_margin_pct": {"type": ["number", "null"]},
        "vs_expectations": {"type": "string", "description": "公告里是否提到与预期或指引相比：超出/符合/不及/未提"},
        "guidance": {"type": "string", "description": "上调/维持/下调/首次给出/未给，附幅度（百分比）"},
        "drivers": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
        "headwinds": {"type": "array", "items": {"type": "string"}, "maxItems": 4},
        "one_offs": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
        "capital_return": {"type": "string"},
        "tone": {"type": "string", "description": "积极/中性/谨慎"},
    },
    "required": ["revenue_yoy_pct", "eps_yoy_pct", "gross_margin_pct", "operating_margin_pct", "vs_expectations",
                 "guidance", "drivers", "headwinds", "one_offs", "capital_return", "tone"],
}
EXTRACT_PROMPT = """下面是一家美国上市公司的季度业绩公告。请按给定字段提取要点，用中文。
严格要求（用于匿名回测，违反任何一条都算失败）：
1. 不写公司名、股票代码、品牌、产品名、项目名、业务分部名、客户、竞争对手、合作方、人名、地名、国家名。用通用说法，例如“核心产品”“最大的业务线”“一家大客户”“海外市场”。
2. 不写任何绝对金额、出货量、用户数、门店数等绝对数量；只写百分比、倍数和方向。
3. 不写任何日期、年份、财年或季度编号；用“本季”“上年同期”“下一季”“全年”。
4. 不提及具体的历史事件名称（疫情、战争、法案、某次并购的名称等），用通用说法，例如“外部需求冲击”“一项大型收购”。
5. 业务分部、产品线一律用“业务线甲/乙/丙”代称（按收入从大到小），不描述它们卖什么；不写具体产品类别、技术名称或终端市场名称（如某种芯片、药物、车型、设备），只能用“核心产品”“新产品”“服务收入”这类通用词。
6. 每条要点不超过 40 个字。
7. 数字字段填百分比数值（如 12.5 表示 12.5%），公告没有就填 null。
公告原文：
"""


COARSE_RULES = """
粗化要求（同样必须遵守）：
8. 只写公司整体，不按业务线、产品线或地区拆分，不写各部分的增速或占比。
9. 一次性项目只写有无、对利润的方向（增加/减少）和大小（小/中/大），不写是什么事。
10. 股东回报只写有无回购、有无分红及方向（增加/持平/减少），不写增幅。
11. drivers 与 headwinds 各不超过 3 条，每条不超过 30 个字，不写数字。
12. 不出现任何能看出细分行业的名词（例如票房、影厅、管道、油气、门店、车辆、药品、芯片、租户、保费、客流），只用“核心业务量”“价格”“需求”“客户”“服务收入”等通用词；不提具体的事故、诉讼、监管事件，只写“一项历史负债”“一项法律事项”。
"""


def extract(text: str, model: str) -> dict:
    prompt = EXTRACT_PROMPT.replace("公告原文：\n", (COARSE_RULES if COARSE else "") + "公告原文：\n")
    cmd = ["claude", "-p", prompt + text[:40000], "--model", model, "--tools", "", "--strict-mcp-config",
           "--settings", ISOLATION, "--output-format", "json", "--json-schema", json.dumps(EXTRACT_SCHEMA)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=REPO)
    if out.returncode != 0:
        raise RuntimeError(f"claude exit {out.returncode}: {out.stderr[-500:]}")
    res = json.loads(out.stdout)
    data = res.get("structured_output")
    if data is None:
        m = re.search(r"\{.*\}", res.get("result", ""), re.S)
        data = json.loads(m.group(0)) if m else {}
    return {"fields": data, "model": model, "cost_usd": res.get("total_cost_usd")}


def earnings_section(ticker: str, day: str, accession: str, use_llm: bool, stock: list[dict],
                     sector: list[dict]) -> tuple[str, dict]:
    pead = next((json.loads(l) for l in open(REPO / ".local/cache/derived/signals/events-pead-v2.jsonl")
                 if f'"{accession}"' in l), None)
    if pead is None and len(stock) > 62:
        # 股票池外的股票：按同一口径现算（反应 = 决策日前一交易日收盘到决策日收盘，相对板块）
        sec = {r["date"]: r["c"] for r in sector}
        p, d0, p60 = stock[-2], stock[-1], stock[-62]
        if all(x["date"] in sec for x in (p, d0, p60)):
            avg = sum(r["v"] for r in stock[-52:-2]) / 50 or None
            pead = {"reaction": d0["c"] / p["c"] - sec[d0["date"]] / sec[p["date"]],
                    "volume_ratio": d0["v"] / avg if avg else float("nan"),
                    "pre_run_60": p["c"] / p60["c"] - sec[p["date"]] / sec[p60["date"]], "computed": True}
    lines = ["## 本次财报", ""]
    if pead:
        lines += [f"- 公告后第一个交易日相对所属板块的涨跌：{pct(pead['reaction'], 0 if COARSE else 1)}",
                  f"- 当日成交量 / 平时：{pead['volume_ratio']:.0f} 倍" if COARSE else f"- 当日成交量 / 平时：{pead['volume_ratio']:.1f} 倍",
                  f"- 公告前 60 个交易日相对板块的涨跌：{fig(pead['pre_run_60'], 5)}"]
    info: dict = {"pead": pead}
    if not use_llm:
        return "\n".join(lines) + "\n", info
    docs = data_tools.list_filing_documents(ticker, accession, as_of=day)
    ex = next((r for r in docs["rows"] if (r[0] or "").upper().startswith("EX-99") and r[4]), None)
    if not ex:
        lines.append("- 公告附件取不到，只有价格反应")
        return "\n".join(lines) + "\n", info
    text = data_tools.get_filing_text(ticker, accession=accession, document=ex[2], max_chars=30000, as_of=day)
    body = text.get("text") or text.get("excerpt") or json.dumps(text, ensure_ascii=False)
    got = extract(body, "claude-haiku-5-5")
    info["extract"] = got
    info["source_document"] = ex[2]
    info["source_text"] = body
    f = got["fields"]
    def num(k: str, label: str, step: int, signed: bool = True) -> str:
        v = f.get(k)
        if not isinstance(v, (int, float)):
            return f"- {label}：公告未给"
        if COARSE:
            return f"- {label}：{band(v / 100, step)}"
        return f"- {label}：{v:+.1f}%" if signed else f"- {label}：{v:.1f}%"
    lines += ["", "公告要点（自动提取并去除专有名词）：",
              num("revenue_yoy_pct", "收入同比", 5), num("eps_yoy_pct", "每股收益同比", 10),
              num("gross_margin_pct", "毛利率", 10, False), num("operating_margin_pct", "营业利润率", 10, False),
              f"- 与预期或原指引相比：{f.get('vs_expectations') or '未提'}",
              f"- 指引：{f.get('guidance') or '未给'}",
              f"- 主要驱动：{'；'.join(f.get('drivers') or []) or '—'}",
              f"- 主要拖累：{'；'.join(f.get('headwinds') or []) or '—'}",
              f"- 一次性项目：{'；'.join(f.get('one_offs') or []) or '—'}",
              f"- 股东回报：{f.get('capital_return') or '—'}",
              f"- 管理层语气：{f.get('tone') or '—'}"]
    return "\n".join(lines) + "\n", info


def leak_check(packet: str, ticker: str, company: str | None, source_text: str | None) -> list[str]:
    found = []
    if re.search(rf"(?<![A-Za-z]){re.escape(ticker)}(?![A-Za-z])", packet):
        found.append(f"ticker:{ticker}")
    for w in re.findall(r"[A-Za-z]{3,}", (company or "").upper()):
        if w not in GENERIC_NAME_WORDS and re.search(rf"(?i)\b{w}\b", packet):
            found.append(f"company_word:{w}")
    for w in sorted(set(re.findall(r"[A-Za-z][A-Za-z\-]+", packet)) - ALLOWED_LATIN):
        found.append(f"latin:{w}")
    for y in sorted(set(re.findall(r"(?<!\d)(?:19[89]\d|20[0-3]\d)(?!\d)", packet.replace("2000 亿", "")))):
        found.append(f"year_like:{y}")
    if "$" in packet or "美元" in packet.replace("亿美元）", ""):
        found.append("dollar")
    return found


def build(ticker: str, day: str, node: str, packet_id: str, accession: str | None, detail: dict | None,
          use_llm: bool, benchmark: str | None = None) -> tuple[str, dict]:
    bench = benchmark or json.load(open(META))["benchmarks"].get(ticker, "SPY")
    stock = rows_through(ticker, day)
    if not stock or stock[-1]["date"] != day:
        raise SystemExit(f"NO_PRICE_ON_NODE_DAY: {ticker} {day}")
    sector, market = rows_through(bench, day), rows_through("SPY", day)
    price_md, pinfo = price_section(stock, sector, market)
    fund_md, finfo = fundamentals_section(ticker, day, stock[-1]["raw_c"])
    if NAMED:
        head = [f"# 资料包 {packet_id}：{ticker}（{finfo.get('company') or ''}），决策日 {day}（当天收盘后）", "",
                "日期写成 T−n（决策日 T 之前第 n 个交易日）；本股价格为复权价；财务只给比率与增速。", "",
                "## 节点", "", f"- 类型：{NODE[node]}"]
    else:
        head = [f"# 匿名资料包 {packet_id}", "",
                "公司名称、价格水平与日期都已隐去：日期写成 T−n（决策日 T 之前第 n 个交易日）；价格以 T−250 收盘 = 100 换算"
                "（已按拆股与分红调整）；财务只给比率与增速。", "",
                "## 节点", "", f"- 类型：{NODE[node]}"]
    if detail and "platform_low" in detail:
        # 关键时刻表的平台价是建表时的复权收盘口径：先换成相对节点日收盘的比例，再换到本资料包的指数
        km = data_tools.get_price_history(ticker, start=(date.fromisoformat(day) - timedelta(days=10)).isoformat(), end=day)
        km_close = next(float(r[5] or r[4]) for r in reversed(km["rows"]) if r[0] == day)
        node_idx = stock[-1]["c"] if NAMED else stock[-1]["c"] / pinfo["base_close"] * 100
        lo, hi = (detail["platform_low"] / km_close * node_idx, detail["platform_high"] / km_close * node_idx)
        w = detail.get("width_in_daily_vol")
        head.append(f"- 整理区：{lo:.1f} – {hi:.1f}" + (f"（宽度约 {w:.1f} 个日波动）" if w else ""))
    head += [f"- 行业大类：{SECTOR.get(bench, '—')}", ""]
    parts = ["\n".join(head), price_md, "", fund_md]
    info: dict = {"ticker": ticker, "date": day, "node": node, "benchmark": bench, "coarse": COARSE, **pinfo, **finfo}
    if node == "earnings":
        e_md, einfo = earnings_section(ticker, day, accession, use_llm, stock, sector)
        parts.append(e_md)
        info.update(einfo)
    if NAMED:
        parts.append(filings_section(ticker, day))
    parts.append(market_section(day))
    packet = "\n".join(parts)
    info["leaks"] = [] if NAMED else leak_check(packet, ticker, finfo.get("company"), info.get("source_text"))
    return packet, info


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ticker", required=True)
    ap.add_argument("--date", required=True)
    ap.add_argument("--node", required=True, choices=sorted(NODE))
    ap.add_argument("--accession")
    ap.add_argument("--detail")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--id", required=True)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--coarse", action="store_true")
    ap.add_argument("--named", action="store_true")
    ap.add_argument("--benchmark", help="板块 ETF；默认取 signals/meta.json 的映射")
    a = ap.parse_args()
    global COARSE, NAMED
    COARSE, NAMED = a.coarse, a.named
    if a.node == "earnings" and not a.accession:
        raise SystemExit("--accession required for earnings")
    packet, info = build(a.ticker.upper(), a.date, a.node, a.id, a.accession,
                         json.loads(a.detail) if a.detail else None, not a.no_llm, a.benchmark)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / f"{a.id}.md").write_text(packet)
    (a.out / f"{a.id}.json").write_text(json.dumps(info, ensure_ascii=False, indent=1, default=str))
    print(a.id, a.ticker, a.date, a.node, "leaks", info["leaks"])


if __name__ == "__main__":
    main()

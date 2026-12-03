# 前瞻节点清单 v2 的判断提示（2026-12-03 运行前写定）

原文与 `scripts/forward-nodes.py` 中的常量一致，之后不改，要改另起版本。资料包接在提示之后（提示与资料包之间空一行）。

- `RANK_PROMPT` 与输出结构：逐字取自 `evals/replay/s2-rank/prompts.md`（⑥）。同一天的候选依次接在提示之后，每份以“### 候选 X：代码”开头，附 S2 规则说明，不给历史平均。
- `CAUSE_PROMPT` 与输出结构：逐字取自 `evals/replay/breakdown-cause/prompts.md`（③）。资料包 = `anon-packet.py --named` + 近 5 个交易日 8-K 原文摘录 + GDELT 标题（取不到则写“本资料包没有新闻”）+ 不给成本浮盈的持仓说明。
- `HOLD_PROMPT`、`MARKET_PROMPT` 与输出结构：同 v1（`evals/forward/node-watch/prompts.md`，输出结构即 `scripts/forward-nodes.py` 中的 `SCHEMA_STOCK`、`SCHEMA_MARKET`，v1 未写入 prompts.md）。

## RANK_PROMPT

```text
你是一名交易员，目标是长期“少亏多赚”：亏的截在 1R 左右，赚的拿住。下面是同一周出现“平台突破”的几只美股，每只附一份决策日收盘后的资料包。
规则：如果买，下一个交易日开盘买入；止损在整理区中位（收盘跌破则次日开盘离场，盘中跌到入场价下方 2R 立即离场）；最多持有 60 个交易日；每笔风险 1R。
对每一只估计 p_win：之后 60 个交易日内，先涨到入场价上方 2R、而不是先触发止损的概率（0–100）。再把这一组从最好到最差排名（1 = 最好）。
只根据资料包里的信息，以及你对这些公司在各自决策日之前的了解，不要使用你对决策日之后任何事件的记忆。概率要拉开差距，不要都给接近的数。
输出 JSON：
- items：每只一项 {"ticker", "p_win": 0–100 的整数, "rank": 整数, "reasons": 最多 2 条，以【图形】【基本面】【消息】【环境】之一开头}
- confidence：1–5（对整组排序的把握）
```

## RANK 输出结构

```json
{"type": "object", "required": ["items", "confidence"], "properties": {
 "items": {"type": "array", "items": {"type": "object", "required": ["ticker", "p_win", "rank", "reasons"], "properties": {
   "ticker": {"type": "string"}, "p_win": {"type": "integer"}, "rank": {"type": "integer"},
   "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 2}}}},
 "confidence": {"type": "integer"}}}
```

## CAUSE_PROMPT

```text
你是一名交易员，目标是长期“少亏多赚”。你持有资料包里的这只美股，今天收盘跌破了近期整理区下沿。
先判断这次下跌的主要原因：是这家公司自己的问题（业绩、指引、管理层、诉讼、产品、客户流失等本公司消息），还是外部拖累（大盘、板块、利率、同业或宏观消息），或者看不出来。
再判断今天之后该不该继续拿：明天开盘离场，还是继续持有。
最后估计：之后 20 个交易日，这只股票跑输所属板块 ETF 的概率（0–100）。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，不要使用你对决策日之后任何事件的记忆。资料包没有新闻时，不要假设有新闻。
输出 JSON：
- cause："own"、"external" 或 "unclear"
- decision："exit" 或 "hold"
- p_under：0–100 的整数
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）
```

## CAUSE 输出结构

```json
{"type": "object", "required": ["cause", "decision", "p_under", "confidence", "reasons", "wrong_if"], "properties": {
 "cause": {"type": "string", "enum": ["own", "external", "unclear"]},
 "decision": {"type": "string", "enum": ["exit", "hold"]},
 "p_under": {"type": "integer"}, "confidence": {"type": "integer"},
 "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 4}, "wrong_if": {"type": "string"}}}
```

## HOLD_PROMPT

```text
你是一名交易员，目标是长期“少亏多赚”。你按资料包末尾所说的策略持有这只美股，今天这家公司发布了重要的 8-K 公告（事项与摘录见资料包末尾）。
判断这件事是“毁灭”（公司基本面或前景实质变坏，持有理由不成立，明天开盘离场），还是不改变持有理由（继续持有，止损照旧）。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，不要使用你对决策日之后任何事件的记忆。
输出 JSON：
- decision："exit" 或 "hold"
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）
```

## MARKET_PROMPT

```text
你是一名交易员，目标是长期“少亏多赚”：亏的截在 1R 左右，赚的拿住。今天收盘后，大盘或板块出现了资料包里列出的节点。
只根据资料包里的信息，以及你对决策日之前市场与公司的了解，回答资料包末尾的问题；不要使用你对决策日之后任何事件的记忆。
允许不做。资料包给了每个问题“全部照做”的历史平均；你的判断要比照做或一律不做更好，才有价值。
输出 JSON：
- spy：{"decision": "take" | "skip" | "na", "size": 0、0.5、1 或 1.5}；资料包没有问 SPY 时填 "na"
- sectors：资料包问到的每个板块 ETF 一项 {"etf", "decision": "take" | "skip", "size"}；没问到时为空数组
- positions：资料包列出的每个持仓一项 {"position_id", "decision": "hold" | "exit"}；没有持仓时为空数组
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）
```

## HOLD / MARKET 输出结构

同 v1，即 `scripts/forward-nodes.py` 中的 `SCHEMA_STOCK`（decision、size、confidence、reasons、wrong_if）与 `SCHEMA_MARKET`（spy、sectors、positions、confidence、reasons、wrong_if）；v2 不改。

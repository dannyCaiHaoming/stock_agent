# ③ 的判断提示（运行前写定，2026-12-03）

资料包接在提示之后。输出结构用 JSON schema 约束。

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

## 输出结构

```json
{"type": "object", "required": ["cause", "decision", "p_under", "confidence", "reasons", "wrong_if"], "properties": {
 "cause": {"type": "string", "enum": ["own", "external", "unclear"]},
 "decision": {"type": "string", "enum": ["exit", "hold"]},
 "p_under": {"type": "integer"}, "confidence": {"type": "integer"},
 "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 4}, "wrong_if": {"type": "string"}}}
```

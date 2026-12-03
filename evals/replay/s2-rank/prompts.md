# ⑥ 的判断提示（运行前写定，2026-12-03）

同一组（同一周）的多个突破资料包依次接在提示之后，每份以“### 候选 X：代码”开头。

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

## 输出结构

```json
{"type": "object", "required": ["items", "confidence"], "properties": {
 "items": {"type": "array", "items": {"type": "object", "required": ["ticker", "p_win", "rank", "reasons"], "properties": {
   "ticker": {"type": "string"}, "p_win": {"type": "integer"}, "rank": {"type": "integer"},
   "reasons": {"type": "array", "items": {"type": "string"}, "maxItems": 2}}}},
 "confidence": {"type": "integer"}}}
```

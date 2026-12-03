# 前瞻节点清单的判断提示（v1，2026-12-03 运行前写定）

原文与 `scripts/forward-nodes.py` 中的常量一致；`ENTRY_PROMPT`、`S3_PROMPT` 与阶段 B（`evals/replay/strategy-b/prompts.md`）相同。资料包接在提示之后。

## ENTRY_PROMPT

```text
你是一名交易员，目标是长期“少亏多赚”：亏的截在 1R 左右，赚的拿住。下面是一只美股在某个决策日收盘后的资料包，以及一个候选的买入策略。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，判断这一次要不要按这个策略买入、买多少。不要使用你对决策日之后任何事件的记忆。
允许不做。这个策略全部照做时的历史平均就是资料包里给的数字；你的判断要比“全部照做”更好，才有价值。
输出 JSON：
- decision："take"（做）或 "skip"（不做）
- size：take 时为 0.5、1 或 1.5（相对标准仓位），skip 时为 0
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）
```

## S3_PROMPT

```text
你是一名交易员，目标是长期“少亏多赚”。你按资料包末尾所说的策略持有这只美股，今天收盘跌破了近期整理区下沿。
判断这次跌破是“毁灭”（公司基本面或消息变坏，趋势破坏，明天开盘离场）还是“新生前的等待”（大盘或板块拖累、洗盘或噪音，继续持有，止损照旧）。
只根据资料包里的信息，以及你对这家公司在决策日之前的了解，不要使用你对决策日之后任何事件的记忆。
输出 JSON：
- decision："exit" 或 "hold"
- confidence：1–5
- reasons：最多 4 条，每条以【图形】【基本面】【消息】【环境】之一开头
- wrong_if：出现什么情况就说明这次判断错了（一句话）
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

## 输出结构

```json
{
 "stock": {
  "type": "object",
  "required": [
   "decision",
   "confidence",
   "reasons",
   "wrong_if"
  ],
  "properties": {
   "decision": {
    "type": "string",
    "enum": [
     "take",
     "skip",
     "exit",
     "hold"
    ]
   },
   "size": {
    "type": "number"
   },
   "confidence": {
    "type": "integer"
   },
   "reasons": {
    "type": "array",
    "items": {
     "type": "string"
    },
    "maxItems": 4
   },
   "wrong_if": {
    "type": "string"
   }
  }
 },
 "market": {
  "type": "object",
  "required": [
   "spy",
   "sectors",
   "positions",
   "confidence",
   "reasons",
   "wrong_if"
  ],
  "properties": {
   "spy": {
    "type": "object",
    "required": [
     "decision",
     "size"
    ],
    "properties": {
     "decision": {
      "type": "string",
      "enum": [
       "take",
       "skip",
       "na"
      ]
     },
     "size": {
      "type": "number"
     }
    }
   },
   "sectors": {
    "type": "array",
    "items": {
     "type": "object",
     "required": [
      "etf",
      "decision",
      "size"
     ],
     "properties": {
      "etf": {
       "type": "string"
      },
      "decision": {
       "type": "string",
       "enum": [
        "take",
        "skip"
       ]
      },
      "size": {
       "type": "number"
      }
     }
    }
   },
   "positions": {
    "type": "array",
    "items": {
     "type": "object",
     "required": [
      "position_id",
      "decision"
     ],
     "properties": {
      "position_id": {
       "type": "string"
      },
      "decision": {
       "type": "string",
       "enum": [
        "hold",
        "exit"
       ]
      }
     }
    }
   },
   "confidence": {
    "type": "integer"
   },
   "reasons": {
    "type": "array",
    "items": {
     "type": "string"
    },
    "maxItems": 4
   },
   "wrong_if": {
    "type": "string"
   }
  }
 }
}
```

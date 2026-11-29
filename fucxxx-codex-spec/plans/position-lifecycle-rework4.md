# L1 返工 4（依据 astra 复查 3，2026-11-28）

复查全文：`.local/runs/lifecycle-design-20261128/astra-recheck3.md`（因 Codex 额度保护中断前已写完发现清单）。一位实现者（Sonnet）顺序完成。必须跑：
`.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration tests.test_decision_ledger tests.test_decision_scoring tests.test_decision_events tests.test_stock_data_tools -v` 与 `bash -n scripts/dev-research.sh`。不 commit、不调用模型、不启动子 Agent。结果追加到 `fucxxx-codex-spec/evidence/position-lifecycle-h3.md` 末尾“返工 4”。

可写：`product/mcp/data_tools.py`（只改拆股解析与未完成交易日判断）、`product/deterministic/plan_math.py`、`product/mcp/plan_ledger.py`、`product/mcp/server.py`（只改计划工具）、`scripts/score-plans.py`、`tests/test_plan_math.py`、`tests/test_plan_ledger.py`、`tests/test_plan_integration.py`、`tests/test_stock_data_tools.py`、证据文件。

1. **拆股比例无法解析（#1 高）**：`data_tools` 先按日期筛选适用的拆股事件，再解析比例；适用区间内有无法解析的比例时，不得当 0 跳过：在返回里标出（例如 `unparsed_splits: [[date, raw]]`），价格保持原样并让调用方知道口径未知。`plan_math.settle`：在任何依赖价格的判断（成交、到期、止损）之前先检查拆股；窗口内有不可解析或有效拆股 → 三线 `not_settleable`。完全没有合格交易日的到期仍可直接判定 `expired_unfilled`。补 astra 给出的反例测试。
2. **缓存的盘中末行（#2 高）**：带 `as_of` 时，如果响应的末行日期等于该响应获取时刻的纽约日期、且获取时刻早于当日 16:00 纽约（未收盘），该末行视为未完成：标记 `last_row_incomplete_session=true` 并由调用方丢弃，或在请求区间覆盖该日时重新获取（选一种，写明理由；必须保持“获取时刻晚于收盘”的常见情形结果不变）。补午间缓存反例测试。
3. **成交前 EXIT（#3 中）**：照计划线在复核有效时间之后的第一个开盘即为 `cancelled_before_fill`（若此前未成交），不再依赖之后是否出现可成交价格；持有与简单退出两条对照仍按原挂单扫描。
4. **非交易日冻结并到期（#4 中）**：区分“日历覆盖到哪天”与“最后一个交易日”；日历已覆盖到 cap_date 之后（含周末）且其间无合格开盘 → `expired_unfilled`；缺行情仍为 `pending`/未知。
5. **复核时的纸面持仓状态（#5 中）**：`server.get_trade_plan` 的 `view="full"` 新增 `position_status`（Python 计算，不由模型推算）：截至复核截止点（实时 = 最近已完成交易日；回放 = 回放日）调用行情与 `plan_math.settle` 的照计划线，返回 `fill`（是否成交、成交日、成交价）、`remaining_shares`、`last_close`、`unrealized_pnl`、`unrealized_r`（= 未实现盈亏 / R0）、`stop_in_effect`、`flags`；未成交 → `unrealized_r: null` 且说明原因；行情失败 → `status: "price_unavailable"`，不得填 0。`view="thesis"` 不含此字段。
6. **低（#6）**：计划本身在回放截止后冻结时，统一返回 `HISTORY_WRITE_CONFLICT`（不再区分有无后续记录）。

主会话负责：两个 Skill 的文字（复核第二步改用 `position_status` 计算浮盈 R、空仓写“不适用”；“跌破”改为“收盘低于或等于”），子设计旧段落注明仅适用于缺字段记录。

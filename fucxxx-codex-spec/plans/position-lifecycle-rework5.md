# L1 返工 5：实跑前的三处修补（2026-11-29）

依据：Opus 独立复查 `.local/runs/lifecycle-design-20261128/opus-review4.md` 第一节 #2、#5c/#5d、#6、#7。目的：12-04 之后 NVDA 实跑前，让行情、跳空统计与持仓状态可靠。一位实现者（Opus 5.5）完成，主会话写 Skill 文字，另一个 Opus 只读复查。必须跑：
`.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration tests.test_decision_ledger tests.test_decision_scoring tests.test_decision_events tests.test_stock_data_tools tests.test_key_moments_open -v`。不 commit、不调用模型、不运行 dev-research.sh、不启动子 Agent。结果追加到 `fucxxx-codex-spec/evidence/position-lifecycle-h3.md` 末尾“返工 5”。

可写：`product/mcp/data_tools.py`（只改缓存命中判断）、`product/mcp/calc_tools.py`（只在 `technical_stats` 加字段）、`product/mcp/server.py`（只改 `technical_stats`、`get_trade_plan` 的 docstring）、`product/deterministic/plan_math.py`（只改 position_snapshot 的 reason 文字）、`product/mcp/plan_ledger.py`（只改 position_status 的异常兜底）、`tests/test_stock_data_tools.py`、`tests/test_plan_math.py`、`tests/test_plan_ledger.py`、新测试文件（如需要）、证据文件。

1. **盘前缓存缺末日行（复查 #2）**：缓存命中时，只要该记录的观察时刻（`checked_at or retrieved_at`）早于“窗口末日（请求的 end / as_of 对应的最后一个日期）纽约 16:00”，且现在已过那个时刻，就重新获取一次（盘中、盘前、周线/月线区间都适用）；先解析再写缓存；失败（`DataToolError`、`OSError`、`ValueError`）时用缓存：末行是窗口末日则 `last_row_incomplete_session=true`，否则新增 `last_session_missing=true`。每个 key 最多多下载一次（新记录观察时刻晚于收盘后不再重取）。常见情形（观察时刻晚于窗口末日收盘）结果与改前逐字不变，加回归；补复查给出的盘前反例。顺带：缓存缺失路径改为先解析再写缓存（复查 #9）。
2. **隔夜跳空统计（复查 #5d）**：`technical_stats` 新增 `overnight_gap`：最近 20 个已完成交易日的 |开盘 − 前收盘| / 前收盘 的均值与中位数（百分比，保留两位），以及 `suggested_min_band_half_width_pct = 2 × 均值`；用未复权开盘与收盘、按同一时点口径（带 as_of 时遵守截止）；数据不足 10 个交易日时为 null 并说明。只新增字段，不改已有字段。
3. **position_status 兜底与文字（复查 #6、#7）**：`get_trade_plan(view="full")` 中计算 position_status 的整段，任何意外异常记为 `status="settle_error"`（数字全 null，附简短原因），不能让整个 get_trade_plan 失败。截止点之后已有 EXIT 复核且照计划线尚未成交时，reason 改为“已有 EXIT 复核，挂单将在下一开盘撤销”。

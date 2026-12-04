# MVP L1：交易计划生命周期——可用性

总设计依据：[总设计](../design.md) §3–§5
设计：已定（§8 已由用户回答，2026-11-28；返工 1–5 的规则已并入本文）；实现：完成（返工 5 次，最后一次 a276755，2026-11-29）；验收：三个固定用例通过，真实前瞻用例（NVDA）待做；“L1 收口修复”（2026-12-04 追加）实现完成、离线验收通过
更新时间：2026-12-04（JST）

## 当前核心目标
- 服务总设计的目标：Agent 帮用户在进场前写下可核实的理由、放弃理由的事实和预算亏损；新公开事实出现时回到原文复核；结束后能手算净损益和 R。
- 本 MVP 要交付的一个明确结果：用户能用一张“催化事件”模板，对一笔纸面普通股多头完成“计划 → 下一次公开事件 → 复核 → 结算”，并能复述失效条件。
- 最小验收链路：用户提出机会 → `trade-plan` Skill 写计划并冻结（`save_trade_plan`）→ 下一常规开盘纸面成交 → 新事实出现时 `plan-review` Skill 两步复核（`save_plan_review`）→ `scripts/score-plans.py` 输出三线结算，可手算复现。
- 必须保留的职责、正确性和边界：
  - 计划冻结早于模拟成交；R0 冻结后不变；版本只追加；
  - 所有提交的机会都有记录（含 WAIT、计划不成立、未成交、放弃、仍持有）；
  - 复核论点结论改变时必须有新的公开证据；
  - 同股重开取得新 `plan_id`，读取一律按 `plan_id`；
  - 纸面、只读；不接 Tiger；私人账户数据不进上下文。
- 本次不做：真实账户、加仓与多次建仓、每日事实提示脚本、skeptic 子 Agent、双跑稳定性、复权与分红处理、第二张模板、P2 扫描。

## 用户决定（2026-11-28）
| 问题 | 回答 | 本 MVP 的落地 |
|---|---|---|
| 持有期与持仓数 | 120 天之内，最多 8 只 | `horizon_cap_days` 必填，1–120 个日历日；同时进行中的计划最多 8 个 |
| 纸面优先、暂缓 Tiger | 接受 | 只做纸面 |
| L1 交付与预算 | 同意 | 约 2 个工程日；≤ 12 次模型调用 |
| P2 开跑 | 先做完 P1 | P2 不开跑；P1 第二版盲读收口后、L1 完成后再定。2026-11-30 用户改为：P1 停止验收、P2 停止 |
| 实施方式 | 按 fucxxx-codex-spec：design → plan → 执行 → 回补；计划 Opus 5.5，实现 Sonnet 5.5 | 代码由 Sonnet 子 Agent 实现；两个 Skill 由主会话写（判断规则属于设计契约） |

**Agent 建议的默认值**（用户未指定，可改）：
- 模板：L1 只用“催化事件”模板（财报、指引、重大公告之后的机会）。理由：仓库唯一通过检验的能力是读公司消息，复核也由公开事件触发。
- 纸面资金 100,000 美元，每笔风险预算默认 1,000 美元（1%），8 只同时最多承担 8%。**2026-12-04 改为默认 300 美元（0.3%）**：依据策略 v2 ⑧，见下文“对齐策略 v2”。
- 价格失效以**收盘**判定：某日收盘 ≤ 失效价，下一常规交易日开盘离场（不假设盘中按阈值价成交；跳空会超出预算）。
- 成本：每边按成交额 10 个基点。
- 价格用未复权开盘与收盘；分红不计；窗口内疑似拆股或大额分红时标记为“不可结算”。

## 现状与直接缺口
- 已有：`decision_ledger.py`（只追加记录、工具生成机械字段、回放时间口径）、`decision_scoring.py`（下一开盘成交 `entry_index`）、`data_tools.get_price_history`、`classify_decision_event`、`list_filings`、`get_market_context`、`get_news_history`、`dev-research.sh` 的 `--decision` 与 `--seed-decisions` 模式。
- 缺：计划记录与工具、风险算术、三线结算、计划与复核两个 Skill、宿主调试入口。
- 取舍：新建独立的 `trade_plans.jsonl`，不扩展 `decision/v2`。`decision/v2` 的固定窗口、`w0/w1` 和协议 v1 评分口径与整笔损益不同，合并会改变 P2 的检验对象（总设计 §4）。

## 设计与接口

### 记录：`<data_dir>/trade_plans.jsonl`（只追加）与 `<data_dir>/plan-reports/<YYYY-MM-DD>/`
`data_dir` 由 `settings.data_dir()` 决定（默认 `.local/data`，调试运行为运行目录）。每行有 `kind`：

| kind | 何时写 | 关键字段（工具生成的字段标 *） |
|---|---|---|
| `candidate` | 每个用户提交的机会；`save_trade_plan` 自动写一条 `outcome=plan` | `candidate_id`*、`ticker`、`created_at`*、`outcome`（plan / wait / not_formed）、`reason`、`plan_id`（outcome=plan 时）、`replay`* |
| `plan` | 计划冻结 | 见下 |
| `revision` | 新事实改变之后的条件 | `plan_id`、`version`*（从 2 起）、`effective_at`*、`reason`、`sources`、`changes`（只允许 `price_invalidation`、`hold_basis`、`review_dates`、`abandon_facts`） |
| `review` | 每次复核 | `review_id`*、`plan_id`、`reviewed_at`*、`thesis_verdict`、`evidence`、`action`、`action_reason`、`plan_deviation`、`report_path`*、`report_sha256`* |
| `choice` | 用户对计划或复核的选择 | `plan_id`、`ref_id`（plan_id 或 review_id）、`choice`（followed / declined / abandoned）、`note`、`recorded_at`* |

`plan` 字段：
- 调用方提供：`ticker`、`template`（L1 只接受 `catalyst_event`）、`thesis`（一行）、`market_misread`、`catalyst`、`abandon_facts`（≥ 1 条，每条 `{document, fact}`，两项都非空）、`price_invalidation`（正数）、`entry_ref`、`entry_band`（`[lo, hi]`，`lo ≤ entry_ref ≤ hi`，`price_invalidation < lo`）、`risk_budget`（正数，默认 1000）、`hold_basis`、`review_dates`（≥ 1 个 YYYY-MM-DD，晚于决定日）、`horizon_cap_days`（1–120 的整数）、`report_markdown`、可选 `replay_as_of`、`host`、`model`。
- 工具生成（调用方传入即拒绝）：`schema="plan/v1"`、`plan_id`、`candidate_id`、`decided_at`、`frozen_at`（= 决定的有效时间）、`replay`、`shares_planned`、`r0`、`fill_rule="next_regular_open_after_frozen_at"`、`stop_rule="close_at_or_below_then_next_open"`、`cost_bps_per_side=10`、`code_version`、`model_recorded`（见下）、`report_path`、`report_sha256`。
- `shares_planned = floor(risk_budget / (entry_ref − price_invalidation))`，必须 ≥ 1；`r0 = (entry_ref − price_invalidation) × shares_planned`。
- `model_recorded`：环境变量 `STOCK_AGENT_RUN_MODEL` 有值时记 `{"value": 它, "source": "run_env"}`，否则记 `{"value": 调用方 model, "source": "self_reported"}`。

报告必含 `## ` 标题：`论点`、`催化剂`、`放弃理由的事实`、`价格失效位与预算亏损`、`持有依据与复核日`、`数据缺口`、`来源`。

复核报告必含：`论点复核`、`价格与动作`、`数据缺口`、`来源`。

### 规则（工具强制）
- **进行中**：计划已冻结、没有 `choice=abandoned`、没有 `action=EXIT` 的复核，且决定日 + `horizon_cap_days` 未过（按纽约日期）。这只看记录，不看价格。
- 同时进行中的计划 > 8 → `ACTIVE_PLAN_LIMIT`；同一 ticker 已有进行中的计划 → `ACTIVE_PLAN_EXISTS`（先复核离场或放弃）。
- `revise_trade_plan`：只能改上表四个字段；`r0`、`shares_planned`、`entry_*`、`thesis` 永不改变；新版本的 `price_invalidation` 可高可低，结算同时报告版本链。
- `save_plan_review`：
  - `thesis_verdict` ∈ strengthened / unchanged / weakened / broken / insufficient；`action` ∈ HOLD / REDUCE / EXIT；
  - `evidence` 每项 `{kind: filing|news|price|other, source, published_at (ISO 日期或时间), claim, original_condition}`；`published_at` 不得晚于复核的有效时间；
  - 与上一次复核（没有则与计划时视为 `unchanged`）相比 `thesis_verdict` 改变时，至少一项 evidence 的 `published_at` 晚于上一次复核（或计划冻结）的有效时间，否则拒绝 `NEW_EVIDENCE_REQUIRED`；
  - 复核有效时间必须晚于计划冻结时间，回放与否必须与计划一致；
  - REDUCE = 卖出剩余股数的一半（向下取整，≥ 1 股；只剩 1 股时 REDUCE 视同 EXIT）。
- 回放：与 `decision_ledger` 相同——`replay_as_of`（或 `STOCK_AGENT_REPLAY_AS_OF`）把有效时间钉在该日纽约 23:59:59，须是已结束的日期。
- `get_trade_plan(plan_id)`：返回冻结计划、版本链、当前有效版本、全部复核与选择、报告全文。`list_trade_plans(ticker=None, active_only=True)`：返回摘要，不返回报告全文。

### 三线结算（`product/deterministic/plan_math.py`，纯计算）
- 成交：`frozen_at` 之后第一个常规交易日开盘（复用 `decision_scoring.entry_index`）。开盘价缺失 → `not_fillable`；开盘价不在 `entry_band` → `unfilled`；没有之后的交易日 → `pending`。
- 照计划：从成交日起逐日检查，依次执行：
  1. 当日收盘 ≤ 当时有效版本的 `price_invalidation` → 下一交易日开盘全部离场（原因 `stop`）；
  2. 复核 `action` 为 REDUCE / EXIT → 复核有效时间之后第一个开盘执行（原因 `review`）；
  3. 决定日 + `horizon_cap_days` 之前（含）最后一个交易日收盘仍持有 → 按收盘离场（原因 `cap`）；
  4. 截至评分日仍未到上述任一离场 → `open`，按评分日收盘估值（标“未实现”）。
- 持有对照：同一成交，持有到 `cap` 收盘（或评分日估值）。
- 简单退出对照：同一成交，只按**初始** `price_invalidation` 的收盘规则离场，否则到 `cap`。
- 每条线输出：每笔成交（日期、价格、股数、原因）、毛损益、成本（每边成交额 × 10bp）、净损益、`R = 净损益 / r0`、入场名义金额的收益率、途中最低收盘相对入场的 R。配对差：照计划 − 持有，照计划 − 简单退出（美元与 R）。
- `adj_close / close` 在窗口内变化超过 1.5% → 标 `corporate_action_suspect`，三条线都标“不可结算”。
- 漏斗：按 candidate 的 outcome 与 plan 的结算状态计数（wait、not_formed、abandoned、unfilled、not_fillable、pending、open、closed）。

### 返工 1–5 补充的规则（2026-11-28～29）
来源：返工 1、2、4 为 Codex `gpt-6.2-astra` 代码复核，返工 3 为历史走查，返工 5 为 Opus 独立复查；执行记录见 [evidence/position-lifecycle-h3.md](../evidence/position-lifecycle-h3.md)。下面按主题合并，括号注明出自哪一轮。

**时点与回放**
- 三个时刻：记录的有效时间（计划冻结、修订、复核、选择都有）、行情是否已完成、回放能读到什么。回放会话与评分只看截止点（实时为现在；回放与评分为该日纽约 23:59:59）之前生效的记录；之后的修订、复核、选择完全不可见，也不影响“进行中”的判断。按 id 读写时会话模式必须与计划一致（`PLAN_REPLAY_MISMATCH`）。（1）
- 回放写入：该计划在回放截止点之后已有任何记录时，修订、复核、选择一律返回 `HISTORY_WRITE_CONFLICT`，不透露未来记录的内容。（2）
- `record_plan_choice` 允许有效时间等于所引用记录的有效时间。（2）

**复核证据**
- `published_at` 只接受 `YYYY-MM-DD` 或带时区的完整 ISO 时间（2）。只有日期时按当日全天处理：用上界判断“复核时已公开”（同一天的材料须给精确时间，`EVIDENCE_TIME_AMBIGUOUS`），用下界判断“晚于上次复核”。（1）
- 改判须有非价格新证据：价格变化不改变论点结论，价格在动作里处理。（1）

**成交（纸面限价挂单）**
- 新增 `entry_valid_sessions`（1–10，默认 5）；逐日：开盘在区间内按开盘成交；高开且最低价 ≤ hi 按 hi 成交；开盘 < lo 当日不买；成交前收盘 ≤ 初始失效价 → `cancelled_stop_before_fill`；有效期内未成交 → `unfilled`。`fill_rule = limit_band_within_entry_valid_sessions`。R0 不随成交价改变。（3，依据：TER、GS、MRVL 三份历史计划在“只看第一个开盘”时全部 unfilled）
- 上文“三线结算”里“只看冻结后第一个开盘”的规则**只适用于缺 `entry_valid_sessions` 字段的旧记录**，旧记录结果逐字不变。（3、4）
- 成交前 EXIT：照计划线在复核后的第一个开盘即 `cancelled_before_fill`；两条对照照原挂单。（4）
- 区间宽度：Skill 要求区间上下至少留出近 20 日平均隔夜跳空的两倍；`technical_stats` 的 `overnight_gap` 给出近 20 个交易日 |开盘 − 前收| / 前收 的均值与中位数，以及 `suggested_min_band_half_width_pct = 2 × 均值`，不足 10 天为 null。（3、5）

**拆股与公司行为**
- 评分取价传 `as_of`，冻结到结束之间有拆股 → `not_settleable`（`split_in_window`）。（1）
- 带 `as_of` 时，只还原“截止日之后、且在该行情响应获取时间（缓存 `retrieved_at`）之前或当天”的拆股；先按日期筛适用事件再解析比例；比例无法解析且结算依赖它 → 三线 `not_settleable`（`split_ratio_unparsed`；回放只报次数，不给日期）。结算在任何依赖价格的结论之前先查拆股。（2、4）

**行情缓存**
- 记录的观察时刻早于“窗口末日纽约 16:00”且现在已过该时刻，就重新获取一次；失败时用缓存，并标 `last_row_incomplete_session` 或 `last_session_missing`。每个 key 最多多下载一次。未完成的交易日不用于结算。（1、4、5）

**到期**
- 区分“日历覆盖到哪天”与“最后交易日”；交易所假日不建模，工作日缺价按未知。（4）
- `as_of >= cap_date` 且 cap 日之前没有冻结后的可成交开盘 → `expired_unfilled`。（1、2）
- 失效价修订生效于纽约 13:00–16:00 时标 `revision_same_day_check`（提前收市日人工核对，L1 不实现交易所日历）。（1）

**读取视图、完整性与并发**
- `get_trade_plan(plan_id, view="thesis")` 不含价格字段、动作、报告全文，复核第一步只用它。（1）
- `get_trade_plan(view="full")` 带 Python 计算的 `position_status`（成交、剩余股数、最后收盘、浮盈、浮盈 R、当前失效位）；行情失败为 `price_unavailable`，不填 0；意外异常记 `settle_error`，不让整个调用失败。（4、5）
- 报告按 id 从 `plan-reports/` 定位并校验 SHA-256，返回 `report_integrity`。检查与追加在同一把文件锁内。（1）

### 对齐策略 v2（2026-12-04，MVP H1 第 9 项）
- 依据：[designs/repo-hygiene.md](repo-hygiene.md) 第 9 项；策略规格 `evals/replay/strategy-v2.md`。
- **新模板 `earnings_follow`**（财报后跟随，策略 v2 的 S1a）：
  - 入场条件与失效位由只读工具 `earnings_follow_levels` 计算，算法与阶段 A 的定义一致：D0 相对板块 ≥ +5%；失效位 = D0 最低价，限制在 1–4 个日波动之间；
  - 只有 D0 就是最近收盘日时才能用；持有期上限 87 个日历日；同板块进行中最多 3 个，由 Skill 核对。
- **混合止损**（只对 `earnings_follow`）：`plan`、`simple_exit` 两条线加硬止损，价位 = 成交价 − 2 ×（成交价 − 初始失效价）。开盘在其下方按开盘卖出；盘中最低价触及按该价卖出；缺最低价标 `missing_low`。`hold` 线与 `catalyst_event`、旧记录不变。
- **默认风险预算** 300 美元（0.3%）。
- **`plan-review` 浮盈保护**改为默认不上移失效位；`earnings_follow` 计划的跌破平台、遇到财报都不作离场理由。
- 限制：`earnings_follow_levels` 把 D0 最低价换算到复权口径，只在 D0 为最近收盘日时与实际成交价口径一致（Skill 只在这时使用）。入场参考价用 D0 收盘，阶段 A 用的是次日开盘，所以次日跳空高开时失效位比阶段 A 宽（窗口 20 例中 7 例）。联网核对见 `evidence/repo-hygiene-online-check.md`。

### L1 收口修复（2026-12-04，来自 [复核与设计](../../docs/analysis/review-2026-12-04-chatgpt-astra.md) §2.1、§2.5、§3、§4 MVP 1）
作用：保证真实用例的冻结、复核、结算落在同一本账上；不让手动财报模板在已经错过下一开盘时仍然可用；让用户在冻结前看到按区间上沿成交时的实际风险（LRCX 一笔，参考价 240.85，实际成交 245.01，每股风险从 15.85 扩大到约 20，再遇跳空，结算 −2.43R）。四处改动都不改变冻结字段、R0 或历史结算。

1. **账本传递**（只改文字）：真实用例按下文“验收”的执行步骤显式传账本。不从 `.local/runs/` 的 131 个运行目录里挑结果，也不把实验账本并入正式账本。
2. **`scripts/score-plans.py`**：`--plans` 指向的文件（含默认路径）不存在时，stderr 打印 `PLANS_NOT_FOUND: <路径>`，以退出码 2 结束，不写 `--out`。空文件和只有 `wait`、`not_formed` 的文件都是合法账本，照常输出候选漏斗。
3. **`earnings_follow_levels` 新增入场时点**：
   - 原有 `qualifies`、`d0_is_last_session` 不变；
   - 新增 `entry_window`，取值三种：
     - `before_next_open`：D0 是最近一个完成交易日，且截止时刻早于下一个常规交易日纽约 09:30；
     - `missed_next_open`：截止时刻已过下一个常规开盘，或价格数据里已有 D0 之后的交易日（含未收盘的当日行）；
     - `session_unknown`：交易日历不可用，或数据陈旧无法判断。
   - 另外返回 `next_open_at`（ISO，取不到为 `null`）和 `entry_window_source`。
   - 交易日历用已有依赖 `exchange-calendars`（XNYS），不可用时退回 `session_unknown`，不猜测。“已有 D0 之后的日期”按原始价格响应判断，包含被 `last_row_incomplete_session` 丢掉的当日行。`d0_is_last_session` 为假、截止又早于下一开盘的矛盾组合判 `session_unknown`，仍返回 `next_open_at`。截止时刻：实时取当前时间；回放 `as_of` 的裸日期视为该日纽约 23:59:59。
   - `trade-plan` 只在 `before_next_open` 时用这个模板，其他两种写明原因后放弃或改用催化事件模板。
4. **`size_trade_plan` 新增可选 `entry_high`**：
   - 不给时，返回值逐字不变；
   - 给出且 ≥ `entry_ref` 时，另外返回 `risk_per_share_at_high = entry_high − price_invalidation`、`risk_at_high = risk_per_share_at_high × shares`、`risk_at_high_multiple = risk_at_high / r0`；
   - `entry_high < entry_ref` 返回 `ENTRY_HIGH_BELOW_REF`；
   - 只作展示，不自动拒绝；`save_trade_plan` 的股数与 R0 计算不变。
   - `trade-plan` 在风险一段写出“按区间上沿成交时实际承担约 X 美元（R0 的 Y 倍），跳空或费用还可能更多”。
5. **手动 `earnings_follow` 与前瞻 A 账的差异**写入限制，不强行对齐：入场价（D0 收盘参考、限价 1–2 日 vs 次日开盘）、止损基准、期限（87 个日历日 vs 60 个交易日）、板块映射与候选排序都不同。A 账检验的是登记策略，不为手动入口背书。

### MCP 工具（`product/mcp/server.py`，一名实现者负责注册）
`size_trade_plan(entry_ref, price_invalidation, risk_budget=300)`（只读）、`earnings_follow_levels(ticker, as_of?)`（只读）、`save_plan_candidate(ticker, outcome, reason, replay_as_of?)`（outcome 只能 wait / not_formed）、`save_trade_plan(...)`、`revise_trade_plan(plan_id, reason, sources, changes, replay_as_of?)`、`save_plan_review(...)`、`record_plan_choice(plan_id, ref_id, choice, note)`、`get_trade_plan(plan_id)`、`list_trade_plans(ticker?, active_only?)`。错误沿用 `DecisionLogError` 与 `explain_errors`。

### 调试入口（`scripts/dev-research.sh`）
- `--plan "想法"`：`trade-plan` Skill；`--review PLAN_ID`：`plan-review` Skill；`--seed-plans FILE`：开始前把 FILE 复制为运行目录的 `trade_plans.jsonl`。两种模式 Codex 都开联网检索；脚本导出 `STOCK_AGENT_RUN_MODEL=<实际 -m 参数>`。
- `run.json` 增加 `trade_plans`（plan_id、kind、action 摘要）。

### 结算脚本 `scripts/score-plans.py`
`--plans FILE`（默认 `.local/data/trade_plans.jsonl`）、`--as-of YYYY-MM-DD`、`--out FILE.md`。逐计划输出三条线、配对差、成交明细（足以手算）与标记；末尾输出漏斗。只读，不调用模型。

### Skills（主会话写）
- `product/skills/trade-plan/SKILL.md`：“催化事件”与“财报后跟随”两种模板，必答问题，用 `size_trade_plan` 算股数，计划不成立就 `save_plan_candidate`。
- `product/skills/plan-review/SKILL.md`：两步复核，先论点后价格；结论改变必须引用新证据。

## 重要未知与候选
| 问题及影响 | 候选与代价 | 最小验证 | 去向 |
|---|---|---|---|
| 单个会话里“先论点后价格”能否真的不被价格牵着走 | Skill 规定顺序 + 工具强制“改结论须有新证据”；两次独立调用代价翻倍 | L1 只做规则与抽查；双跑留到 L2 | L2 双跑实测 |
| 10 个交易日内是否有合适的真实事件 | 用户选一只临近财报或有已排期事件的股票 | 计划时检查下次财报日 | 无事件则报告“待验” |

## 验收
- 核心成功场景（真实前瞻）：用户选一个真实机会 → 计划卡 → 用户复述失效条件 → 下一次公开事件后复核 → 结算可手算。
  - 执行步骤（账本显式传递）：
    1. `scripts/dev-research.sh claude <TICKER> --tag L1-live-plan --plan "想法"` 冻结计划，记下 `plan_id` 与该运行目录的 `trade_plans.jsonl`（下称 P0）。
    2. 用户复述失效条件，写进验收记录。
    3. 下一次公开事件后：`scripts/dev-research.sh claude <TICKER> --tag L1-live-review --review <plan_id> --seed-plans P0`。之后每次复核都用上一次复核运行目录里的账本作为种子。
    4. 结算：`scripts/score-plans.py --plans <最后一次运行的 trade_plans.jsonl> --out …`，核对报告中的 `plan_id`、版本、复核与报告完整性都是这一笔。
    5. 结果写进 [evidence/position-lifecycle-acceptance.md](../evidence/position-lifecycle-acceptance.md)。
  - 10 个交易日内没有合适的真实事件就报告“待验”，不为凑闭环制造交易。
- 三个固定用例（历史回放，Codex `gpt-6.1-terra`）：
  - A 跳空超出预算：计划后出现一次收盘跌破失效价且次日开盘更低的跳空，结算 R < −1，走到结算；
  - B 同股重开：同一 ticker 计划 → 复核 EXIT → 新计划；两个 `plan_id` 不串线，第二次计划时第一份不再“进行中”；
  - C 未成交或缺数据：下一开盘价在 `entry_band` 之外，记 `unfilled`，进入漏斗。
- 单元测试（离线、临时目录）：风险算术；冻结字段被拒；修订限制；R0 不变；8 个上限；同股进行中被拒；改结论无新证据被拒；回放时间；`model_recorded` 来源；三线结算的成交、止损跳空、复核离场、REDUCE、cap、未成交、缺开盘、估值、成本、公司行为标记。
- 预算：≤ 12 次模型调用（三个用例约 6 次 + 真实前瞻 2 次 + 返工余量）。
- 本轮不证明：方向能力、收益优势、复核稳定性、用户长期负担。

- 收口修复的验收（离线）：
  - 两个独立运行目录加种子账本，覆盖漏传、传错、只有等待记录、正常复核四种情形，`score-plans` 能区分；
  - 同一 D0 分别在下一开盘前、已开盘未收盘、日历未知三种情形下，`entry_window` 正确；至少一个反例在旧实现里会得到 `d0_is_last_session = true`；
  - 用 LRCX 的数字检查 `entry_high`，旧调用与历史结算逐笔不变；
  - 全量测试 0 失败。
- 真实用例的证据链必须同时具备：
  - 用户复述失效条件；
  - 早于成交的冻结；
  - 下一份公开材料及其时间；
  - 针对原句的复核；
  - 用户能手算的结算。

  讨论里得出的 `wait`、固定用例、单独一张新报告，都补不了这条链。L1 原定的 ≤ 12 次调用已用掉固定用例 4 次与真实尝试 2 次，另有历史走查 10 次，余量需要重新核算后再跑。

## 延后项
| 能力 | 为何现在不需要 | 触发条件 | 限制 |
|---|---|---|---|
| 每日事实提示脚本 | L1 人工发起复核 | L2 开始 | 只输出事实，不调模型 |
| 加仓、多次建仓 | 先把一次建仓做对 | L2 通过 | 原 R0 保留，新增风险另列 |
| 复权、分红 | L1 用例可避开 | 出现疑似公司行为的真实计划 | 结算须可手算 |
| 其他模板 | 用户只需一类先验证 | L1 通过且用户要求 | 一张计划只用一张模板 |

## 验证和实施结论
| 结论 | 基线／条件 | 验证层次与结果 | 证据位置 | 未覆盖或限制 |
| --- | --- | --- | --- | --- |
| 记录、工具、三线结算可用，结算可手算 | main a276755（返工 5） | 返工 5 时离线测试 417 通过（2026-12-04 全量 1,104 通过）；A 手算与脚本、astra 独立手算一致 | evidence/position-lifecycle-acceptance.md | 只是流程与算术，不证明效果 |
| 复核两步法在实跑中成立 | Codex terra 回放 A | 收盘跌破失效位时论点判 unchanged、动作 EXIT（价格不改论点） | `.local/runs/*L1-A-review*` | 单例；双跑稳定性留到 L2 |
| 计划不成立时如实记录 | Codex terra 回放 B | 指引超预期但说不出市场错在哪 → not_formed 入漏斗 | `.local/runs/*L1-B-reopen*` | 重开链路由工具直接调用验证 |
| 区间外不成交 | Codex terra 回放 C | 开盘 34.50 > 上限 33.90 → unfilled | `.local/runs/*L1-C-plan*` | — |
| L1 收口修复：账本缺失报错、入场时点、区间上沿风险 | 本轮未提交改动（S1 实现，主会话复核） | 新增 13 个测试（`tests/test_l1_close.py`）：缺账本返回 2、只有候选照常输出；入场时点四种情形与一个 `d0_is_last_session` 仍为真的反例；LRCX 18 股、R0 285.30、上沿风险 360.18（1.262 倍）；不给 `entry_high` 时结果逐字不变。全量 1,154 个 0 失败 | `tests/test_l1_close.py` | `entry_window` 未在实时行情上实跑；真实用例尚未按新步骤执行 |
| 真实前瞻用例 | NVDA：11-28 两次实时尝试为 not_formed、wait；修订 trade-plan 后待 Q3 10-Q（截止 12-04；如交 NT 10-Q 则 12-09）之后重跑 | 未完成 | `.local/runs/nvda-dialog-20261128/` | L1 最后一项；步骤见上文“验收”，进度在 handoff |

## 总设计与文档入口同步
- 总设计 §0 的 MVP 表、§3.3 模板与 §5 已同步；返工 1–5 的规则已按主题并入上文。
- 实施 plan `plans/position-lifecycle-impl.md` 的任务已全部完成，2026-12-04 移除；任务规格见 git 历史，执行记录在 `evidence/position-lifecycle-h1.md`～`h3.md`。
- 文档入口：roadmap 当前路线 L1 行；handoff 活动工作表。

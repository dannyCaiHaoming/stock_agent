# H3 接入：证据

任务：`fucxxx-codex-spec/plans/position-lifecycle-impl.md` §2 H3。执行者：Sonnet 5.5 子 Agent。日期：2026-11-28。

## 修改的文件
- `product/mcp/server.py`：只改 import 行（加 `plan_ledger`）并在 `get_prior_trade_decision` 与 `main` 之间新增 8 个工具；现有工具未动。
- `scripts/score-plans.py`（新）
- `scripts/dev-research.sh`：只新增 `--plan`、`--review`、`--seed-plans`、`STOCK_AGENT_RUN_MODEL`、`run.json` 的 `trade_plans`，以及相应的 usage 行数（`sed -n '2,18p'` 改为 `'2,23p'`，因为头部注释多了 5 行）。
- `tests/test_plan_integration.py`（新）
- `fucxxx-codex-spec/evidence/position-lifecycle-h3.md`（本文件，新）

未 commit、未 push、未调用模型、未实跑 `dev-research.sh`（只跑了 `bash -n`、`--plan` 与 `--review` 互斥的 usage 退出、以及单独抽出 run.json 那段 Python 的测试）。测试全部在临时目录，未写 `.local/data/` 或 `evals/`。

## 接口
### MCP 工具（`server.py`）
| 工具 | 注解 | 备注 |
|---|---|---|
| `size_trade_plan(entry_ref, price_invalidation, risk_budget=1000)` | READ_ONLY | |
| `save_plan_candidate(ticker, outcome, reason, replay_as_of=None, host=None, model=None)` | LOCAL_WRITE | |
| `save_trade_plan(ticker, template, thesis, market_misread, catalyst, abandon_facts, price_invalidation, entry_ref, entry_band, hold_basis, review_dates, horizon_cap_days, report_markdown, risk_budget=1000, replay_as_of=None, host=None, model=None)` | LOCAL_WRITE | 无 `**extra`：MCP 层传入生成字段会被参数校验拒绝（`unexpected keyword argument`），账本层的 `GENERATED_FIELD_NOT_ACCEPTED` 仍由 H2 测试覆盖 |
| `revise_trade_plan(plan_id, reason, sources: list[str\|dict], changes: dict, replay_as_of=None)` | LOCAL_WRITE | |
| `save_plan_review(plan_id, thesis_verdict, evidence, action, action_reason, report_markdown, plan_deviation=False, deviation_reason=None, replay_as_of=None, host=None, model=None)` | LOCAL_WRITE | |
| `record_plan_choice(plan_id, ref_id, choice, note)` | LOCAL_WRITE | |
| `get_trade_plan(plan_id)` | READ_ONLY | |
| `list_trade_plans(ticker=None, active_only=True)` | READ_ONLY | |

全部加 `@explain_errors`，未加 `@point_in_time`。带 `replay_as_of` 的四个写工具在参数缺省时取 `settings.replay_as_of()`（与 `save_trade_decision` 一致；账本层本来也会取，这里显式写出）。docstring 面向模型：生成字段清单、股数与 R0 公式、成交与止损口径、8 个上限与同股限制、复核的新证据规则、`plan_deviation` 的必填关系、回放时间、报告必含标题。

### `scripts/score-plans.py`
`.venv/bin/python -I scripts/score-plans.py [--plans FILE] [--as-of YYYY-MM-DD] [--out FILE.md]`；`main(argv=None) -> int`（0 正常；1 有取价或结算失败；2 取不到 SPY 日历，拒绝评分）。
- 取价：`data_tools.get_price_history`（不传 `as_of`，未复权开盘/收盘），日历 = SPY 交易日，个股用 `decision_scoring.align_prices` 对齐，缺行留在日历内；`PriceBook` 记录失败原因，个股失败 → 该计划 `price_error`、警告段与漏斗单列，退出码 1；盘中数据（`last_row_incomplete_session`）单独警告。
- 每个计划一节：冻结时间、entry_band、股数、R0、失效价版本链、cap_date 与“已到期（cap 交易日）/未到期，open 估值”、复核与用户选择、成交状态、三线汇总表（毛、成本、净、R、收益率、途中最低收盘 R、结束日、flags）、每条线的成交明细表（日期、方向、价格、股数、成交额、成本、原因、说明，止损说明含触发日、触发收盘与失效价）、配对差。
- 末尾漏斗：candidate outcome（plan/wait/not_formed）、计划结算状态（unfilled/not_fillable/pending/cancelled_before_fill/open/closed/not_settleable/price_error/settle_error）、用户选择（followed/declined/abandoned），均分“实时/回放”两列。

### `scripts/dev-research.sh`
- `--plan "想法"`、`--review PLAN_ID`、`--seed-plans FILE`；二者互斥，同时给则 usage 退出 2（在建运行目录前）。`--plan`/`--review` 不再追加默认的“我目前未持有。”。回放说明与 `--decision` 同款（信息截止为当日纽约 23:59，所有工具带 `as_of`，不得用对之后事件的记忆）。
- 两种模式 Codex 开 `web_search="live"`。
- `export STOCK_AGENT_RUN_MODEL="$model"`；另外显式写入 Claude 的运行目录 `mcp.json` 的 `env` 与 Codex 的 `-c mcp_servers.stock_data.env.STOCK_AGENT_RUN_MODEL=...`，因为 MCP 子进程是否继承 shell 环境取决于宿主，`STOCK_AGENT_DATA_DIR` 也是同样的显式传法。其他模式的行为不受影响（只有 `plan_ledger` 读这个变量）。
- `run.json` 新增 `trade_plans`：每行 `kind`、`plan_id`、`ticker`，加上该行有的 `outcome/shares_planned/r0/version/thesis_verdict/action/review_id/choice/replay` 与 `report_path`。

## 测试
```
.venv/bin/python -m unittest tests.test_plan_integration tests.test_plan_ledger tests.test_plan_math tests.test_decision_integration -v
Ran 112 tests in 3.7s ... OK        （integration 11 + ledger 59 + math 35 + decision_integration 7）
bash -n scripts/dev-research.sh      OK
```
`tests/test_plan_integration.py` 的 11 个用例：
- 8 个工具注册，3 个只读、5 个写入，docstring 含生成字段说明。
- 通过 `server` 函数走“保存计划 → 同股再存被拒（`ACTIVE_PLAN_EXISTS`）→ 复核 EXIT → 同股重开”，两个 `plan_id` 不串线，旧计划 `exit_review`、新计划进行中；回放计划在实时会话中不被列出。
- 回放会话（环境变量）下参数缺省取回放日，`STOCK_AGENT_RUN_MODEL` 记为 `run_env`，`list_trade_plans` 只列回放计划；同日修订被拒。
- 错误码以 `ToolError` 传回模型；MCP 层不接受生成字段；未知计划 `get_trade_plan` 返回 `found: false`。
- `score-plans.py` 主函数（mock `get_price_history`）：三线、成交明细、止损触发说明、配对差、cap 已到期/未到期、漏斗计数；全部数字在测试注释里手算（plan 净 +379.60、R +0.380；简单退出净 −1,618.40、R −1.618，跳空超预算；持有净 +579.40、R +0.579，途中最低 R −1.500；配对差 −199.80 / +1,998.00）；第二个计划开盘 110 在区间外 → `unfilled`。
- 未到期时按 as_of 估值并标“未实现”；个股取价失败 → `price_error`、警告段、退出码 1；SPY 失败 → 拒绝评分、退出码 2；空账本。
- `dev-research.sh`：`bash -n`；`--plan` 与 `--review` 互斥且 usage 含新选项；抽出 run.json 的 Python 段，在临时运行目录里执行，确认 `trade_plans` 摘要且原有键不变。

## 未完成项与限制
- 未实跑 `dev-research.sh --plan/--review/--seed-plans`（任务禁止调用模型）。首次实跑要确认：Codex 的 MCP 工具审批——`.codex/config.toml` 只给 `save_decision` 写了 `approval_mode = "approve"`，`save_trade_decision` 现有模式能用说明 `exec` 下写工具可行，但 8 个新工具尚未在 Codex 实测；若被拒，需主会话在 `.codex/config.toml` 加审批项（不在本任务可写范围）。
- `--seed-plans` 只复制 `trade_plans.jsonl`；计划与复核的报告全文在记录里以绝对 `report_path` 指向原运行目录。若种子来自别的运行目录，`get_trade_plan` 的 `report_markdown` 读取原路径，源目录被删则为 `null`（记录本身不受影响，`plan-review` 的第一步要读报告时会缺）。验收时要用 `--seed-plans` 复制回放计划，建议同时保留原运行目录，或之后让 `--seed-plans` 支持复制 `plan-reports/`（需要改设计）。
- `score-plans.py` 对 `price_error` 和 `settle_error` 的计划不给任何金额；用户的 `abandoned`/`declined` 选择不改变结算，只进漏斗（见下条建议）。
- 价格取数不带 `as_of`，沿用 `score-decisions.py`（Yahoo 的开盘/收盘是拆股后调整的口径，分红不调整）；窗口内大额分红会被公司行为检查标成 `not_settleable`。

## 对设计的回写建议
1. 子设计“结算脚本”补：退出码（0/1/2）、行情失败写警告并记 `price_error`/`settle_error`、选择行不影响结算只进漏斗、漏斗分实时/回放两列。
2. 子设计“调试入口”补：`--plan` 与 `--review` 互斥；`STOCK_AGENT_RUN_MODEL` 同时显式写入两个宿主的 MCP 环境；`run.json` 的 `trade_plans` 字段清单；`--seed-plans` 不复制报告文件的限制。
3. 子设计“MCP 工具”补：`save_trade_plan` 在 MCP 层没有 `**extra`，生成字段由 MCP 参数校验拒绝，账本层的 `GENERATED_FIELD_NOT_ACCEPTED` 只在直接调用 Python 函数时出现；验收用例不要期待 MCP 返回该错误码。
4. H1、H2 证据里的建议仍有效，尤其是：cap 日以 `as_of >= cap_date` 为到达条件（评分时 as_of 取 cap_date 之后，否则只给 `open` 估值——脚本已在每个计划里写明“已到期/未到期”）；回放复核必须传 `replay_as_of` 且不能与计划同日（脚本的回放 prompt 已写“所有工具带 as_of”，Skill 需要同样要求 `replay_as_of`）。
5. Skill（主会话写）里应提示：回放时 `save_trade_plan`、`save_plan_review`、`revise_trade_plan`、`save_plan_candidate` 的 `replay_as_of` 可省略（取会话变量），实时复核不得传。

## 返工 1（R-B：结算脚本与调试脚本，依据 astra 复核 #1 #3 #5 #6 #12）

改动：
1. **拆股（#1，`scripts/score-plans.py`）**：`get_price_history` 调用带 `as_of=min(评分日, 今天)`（工具还原评分日之后的拆股并只返回不晚于评分日的 `splits`）；脚本再按每个 `[ex_date, "N:M"]` 把更早行的 open/high/low/close/adj_close 乘 N/M、volume 除以 N/M，还原到当时每股口径（否则评分日前、持仓结束后的拆股会让 Yahoo 的历史开盘变成 50 而被判 `unfilled`）；`splits` 传给 `plan_math.settle`，窗口内拆股 → `not_settleable`，报告写警告。比例无法解析的拆股进警告，不静默。
2. **按截止点截断（#3）**：新增 `cut_rows(rows, as_of)`（自己实现，不依赖账本模块）：纽约 as_of 23:59:59 之前生效才保留——candidate 用 `created_at_effective`（回退 `created_at`）、plan 用 `frozen_at`、revision 用 `effective_at`、review 用 `reviewed_at_effective`、choice 用 `effective_at`（旧记录回退 `recorded_at`）；无可判定时间的行排除并计数。漏斗与逐计划部分只含截止前记录；报告头写“已排除 N 条在实际截止之后才生效的记录”。`settle` 另有内部截断（见 h1）。
3. **未完成交易日（#5）**：实际截止 = min(as_of, 最后一个已完成交易日)（今天美东 16:00 前取昨天）；取价返回 `last_row_incomplete_session` 时丢弃最后一行，并把该股（及 SPY 日历）的评分截止缩到前一天；报告头写“实际截止”与“尚未收盘，当日行情未用”，警告写被丢弃的日期。注意：带 as_of 时工具自己的 `last_row_incomplete_session` 恒为 False，所以脚本另按时钟判断。`score()` 新增 `now` 参数供测试注入。
4. **到期未成交（#6）**：漏斗新增 `expired_unfilled` 一行；报告头注明规则；逐计划沿用“计划未成交，无 cap 交易日”。
5. **提前收市（#7）**：计划线含 `revision_same_day_check` 时在“警告”段提示人工核对提前收市日。
6. **模式冲突（#12，`scripts/dev-research.sh`）**：`--decision`、`--plan`、`--review`、`--group`、`--moment` 任两个以上同时给 → 打印 usage 并以 2 退出（在建运行目录前）；usage 范围扩到第 24 行并加一行说明。其余逻辑未动。

测试（`tests/test_plan_integration.py`）：
- 命令：`.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration -v` → `Ran 134 tests ... OK`（math 47 + integration 21 + 其余账本/决策测试，其中账本测试为另一位实现者当时的版本）；`bash -n scripts/dev-research.sh` OK；`tests.test_decision_scoring` OK。
- `get_price_history` 的 mock 现在忠实模拟 Yahoo：拆股使更早行变为拆后口径，带 as_of 时撤销之后的拆股且不返回；记录每次调用的 `as_of` 与 `end`；可标记 `last_row_incomplete_session`。
- 新增用例（手算在注释里，计划 P：成交 100、cap 日收盘 103，净 +279.70、R +0.280）：无拆股基线；窗口内拆股 → 持有对照 not_settleable + 警告 + 漏斗；持仓结束后、评分日前拆股 → 还原后与基线一致；评分日后拆股 → 与基线一致且调用都带 as_of；3 月 3 日评分时报告与漏斗不含 3 月 4 日修订、3 月 6 日 EXIT、3 月 12 日新计划、3 月 9 日机会（“已排除：5 条”），4 月 10 日评分则全部出现；`cut_rows` 按种类与 choice 回退；美东 11:00 评分时不用当日行情（持有对照 open +490.00，R +0.490；16:00 后 cap 日收盘 89 → closed −1,118.90，R −1.119）；工具标记不完整行时丢弃并写警告；周五冻结、horizon 1 → `expired_unfilled`；`dev-research.sh` 五种模式两两组合共 10 对全部退出 2。
- 因另一位实现者的账本改动（回放计划在实时会话读取 → `PLAN_REPLAY_MISMATCH`），原 `test_save_review_exit_reopen_chain` 改为在回放会话环境变量（2026-03-12）下读取，并加一条实时读取被拒的断言。

未完成项与限制：
- 未实跑 `dev-research.sh` 的任何任务模式（禁止调用模型）；互斥只验证到 usage 退出码。
- 拆股还原与不完整行情只用 mock 验证，未对真实 Yahoo 实测；对真实数据首跑时应核对一只近期拆股的股票。
- 评分日是周末/休市日时，“已完成交易日”仍按日期判断，行情自然只到最近交易日；as_of 为将来日期时只用到最后一个已完成交易日。
- choice 记录的 `effective_at` 由另一位实现者添加；在此之前旧记录按 `recorded_at` 截断。

## 返工 2（依据 astra 复查：拆股重复还原、历史写入泄露、日期格式、到期判断、同时刻选择、回放提示）

逐条改动：
1. **拆股重复还原（#1，高）**
   - 先读清结构：缓存记录的 `retrieved_at` 是“该字节内容第一次被获取的时间”，同内容再次核验只更新 `checked_at`，行情响应本身不会因 `checked_at` 改变；因此只有 `retrieved_at` 能说明响应里已含哪些拆股调整。窗口已结束的行情会无限期复用缓存（`get_price_history` 原有逻辑，未动）。
   - `product/mcp/data_tools.py`：`_later_split_factor(ticker, after_day, through_day=None)` 新增可选参数，只乘 `after_day < 拆股日 <= through_day` 的拆股；`get_price_history` 带 `as_of` 时传 `through_day = retrieved_at 的纽约日期`（缓存命中用记录里的首次获取时间，新下载用当前时间）。获取当天发生的拆股按“已调整”处理（计划原文“之前或当天”）。`through_day=None` 保持旧行为。
   - 常见情形（响应获取时间晚于全部拆股）过滤不排除任何拆股，结果与改前一致；新下载路径的 `retrieved_at` 就是现在，同样不受影响。没有改缓存模块、拆股事件缓存键或其他调用方。
   - `scripts/score-plans.py` + `product/deterministic/plan_math.py`：拆股比例无法解析时，改前只警告并继续用未还原价格。现在 `settle(..., unparsed_splits=[拆股日期])` 新参数：任一无法解析的拆股日期晚于冻结日，则三线均记 `not_settleable`、flag `split_ratio_unparsed`（早于或等于冻结日的不影响所用行情，不拦；与窗口内拆股同时出现则两个 flag 都有，顺序 `split_in_window`、`split_ratio_unparsed`）。脚本传入 `[d for d, ratio in splits if split_factor(ratio) is None]`，警告段写明原因，漏斗计入 `not_settleable`。
2. **历史写入泄露未来（#2）**：`plan_ledger._effective_for` 在回放写入（修订、复核、选择都经过它）时，若该计划已有任何生效时间晚于本次有效时间的修订、复核或选择，一律返回 `HISTORY_WRITE_CONFLICT: this plan has records after the replay cutoff`，整句固定，不含记录种类或动作；该检查先于 `PLAN_NOT_ACTIVE`、`REF_ID_NOT_FOUND`、`ABANDON_AFTER_EXIT`。`record_plan_choice` 里 `ABANDON_AFTER_EXIT` / `ALREADY_ABANDONED` 另外只统计有效时间不晚于本次的记录。注意：计划本身晚于截点才冻结的情形仍按原样返回 `EFFECTIVE_NOT_AFTER_FROZEN`（不属于“已有记录”，且改它会无谓改动既有错误码）。
3. **日期格式（#4）**：`_evidence_bounds` 只接受 `YYYY-MM-DD`（区间）或带时区（`Z` 或 `±hh:mm`）的完整 ISO 日期时间；`20260303`、无时区日期时间、`2026-03-03T10:00`、`20260303T100000Z` 等返回 `EVIDENCE_PUBLISHED_AT_INVALID: PUBLISHED_AT_INVALID: ...`（错误码保留旧前缀，因此既有断言与以 `PUBLISHED_AT_INVALID` 匹配的断言都成立）。既有用例里的无时区日期时间已改为带时区。
4. **到期判断（#6，`plan_math.settle`）**：没有冻结后的可成交开盘（日历里还没有下一个交易日）时，若 `as_of >= cap_date` 且日历非空并已覆盖冻结日，直接 `expired_unfilled`，不再等待下一个交易日出现；日历缺失或未覆盖冻结日仍保持 `pending`（交易日历缺失的单独处理）；`as_of < cap_date` 仍为 `pending`。
5. **同时刻选择（新问题）**：`_effective_for(..., same_time_ok=True)` 只给 `record_plan_choice` 用：允许选择有效时间等于计划冻结时间（回放当天对新计划记 `followed`）；引用复核仍须该复核的有效时间不晚于选择；修订与复核仍要求严格晚于冻结。引用截止点之后的记录：因为计划已有晚于本次的记录，统一落入第 2 条的 `HISTORY_WRITE_CONFLICT`。
6. **回放提示（#12，`scripts/dev-research.sh`）**：`--plan`、`--review` 的回放提示中“所有工具带 as_of=…”改为“带 as_of 参数的数据工具都传 as_of=…；计划工具由会话回放设置自动限定。”；`--decision` 与其他模式不变。

新增与调整的测试（均在临时目录、行情 mock，无网络、不调模型）：
- `tests/test_stock_data_tools.py`（`SplitRestoreTests`，4 项，只新增）：拆股前缓存的开盘 100、截止后 2:1 拆股（获取后才发生）→ 带 `as_of` 返回 100，新下载与缓存命中两路径都测；拆股发生在获取之前 → 200、成交量 50；获取当天拆股按已调整 → 200；`through_day=None` 与有值时的因子对比（回归：旧行为不变）。
- `tests/test_plan_math.py`（+2）：周五冻结、周六到期、日历只到周五，`as_of` 周六/周日 → `expired_unfilled`；到期前一日、日历缺失、日历未到冻结日仍 `pending`。`unparsed_splits`：冻结日之后 → 三线 `not_settleable` + `split_ratio_unparsed`；冻结日及之前不影响（`unparsed_splits=["2026-02-20"]` 与不传结果完全相同）；与窗口内拆股并存时两个 flag。
- `tests/test_plan_ledger.py`（新增 `ReworkTwoTests` 5 项，另调整 3 处既有断言）：历史写入（修订、复核、三种选择）报同一句固定信息且不含 EXIT/ABANDON 等字样、不写账本；未来 abandoned 选择会挡住更早的写入；尾部写入与 `ABANDON_AFTER_EXIT` 正常；`published_at` 八种坏格式全拒、`Z` 带时区放行；选择可与冻结时间、复核有效时间同刻，复核在冻结同刻仍拒。调整：无时区日期时间改带时区；“引用未生效复核”原期望 `REF_ID_NOT_FOUND`，现为 `HISTORY_WRITE_CONFLICT`，并补一条未知 ref 仍 `REF_ID_NOT_FOUND`；`EFFECTIVE_NOT_AFTER_FROZEN` 的选择用例挪到该计划第一条选择之前。
- `tests/test_plan_integration.py`（+3）：拆股比例 `N/A` 且在冻结日之后 → 三线 `not_settleable`、含 `split_ratio_unparsed`、漏斗计入；比例 `N/A` 但早于冻结日 → 正常结算并保留“拆股比例无法解析”警告；两条回放提示文字断言（plan/review 改了，decision-card 不变）。fake 行情现在对无法解析的比例不报错。
- 命令：`.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration tests.test_decision_ledger tests.test_decision_scoring tests.test_decision_events tests.test_stock_data_tools -v` → `Ran 319 tests ... OK`；`bash -n scripts/dev-research.sh` → OK。（该命令里某个既有测试会往 `.local/runs/tmp*/report.md` 写文件，为既有行为，未处理。）

未完成项与限制：
- 拆股重复还原只用 mock 与内存缓存验证，未对真实 Yahoo 与真实 `.local/cache` 实测；首次对真实数据评分时仍应核对一只近期拆股的股票。获取当天发生的拆股按“已调整”处理是约定，Yahoo 在拆股日当天可能尚未调整，边界日有一天的偏差风险。
- `HISTORY_WRITE_CONFLICT` 对“计划自身晚于截点冻结”的情形不适用（沿用 `EFFECTIVE_NOT_AFTER_FROZEN`，会让调用者知道该 plan_id 存在）；若要彻底不透露，需在 `_effective_for` 里把该情形也并入，会改既有错误码与 5 条用例，留给主会话决定。
- Skill 文字（`plan-review/SKILL.md:23` 的“同日会被拒收”应限定盘中；`published_at` 只接受 `YYYY-MM-DD` 或带时区的完整时间；冻结时把经营持有依据与价格条件分开保存，复查 #10）不在本轮可写范围内，未改。
- 未实跑 `dev-research.sh` 的任何任务模式。

## 返工 3（纸面成交改为限价挂单，依据 `plans/position-lifecycle-rework3.md`）

改了什么：
- `product/deterministic/plan_math.py`：`Bars` 新增可选 `low` 列；新增 `_scan_entry`；`settle` 读 `plan["entry_valid_sessions"]`（整数 1–10，`INVALID_PLAN` 校验）。逐日（仅已完成交易日、不越过 cap_date）：开盘在 `[lo, hi]` → 按开盘价成交（method `open`）；开盘 > hi 且最低价 ≤ hi → 按 hi 成交（`limit`）；开盘 < lo 或开盘 > hi 未触及 → 当日不成交，顺延；缺开盘 → 跳过并记 `missing_open`（有效期内全部缺开盘才 `not_fillable`）；未成交的一天收盘 ≤ 初始失效价 → 三条线 `cancelled_stop_before_fill`（无成交、无成本）；有效期内无成交 → `unfilled`；窗口在日历里还没走完 → `pending`；窗口被 cap_date 截断 → `expired_unfilled`；首个可成交日已晚于 cap_date → `expired_unfilled`（不变）。成交后的止损（从成交日收盘起查）、复核（成交日或之前生效的 EXIT → `cancelled_before_fill`，REDUCE 忽略）、cap、拆股/公司行为规则不变；R0 取计划里冻结的值，不随实际成交价变化；三条线共用同一成交（`_run_line` 新增可选 `fill_price`）。拆股检查覆盖冻结日到最后扫描日。
- `product/mcp/plan_ledger.py`：`save_trade_plan(..., entry_valid_sessions=5)`，整数 1–10（拒 bool、小数、字符串、None；错误码 `ENTRY_VALID_SESSIONS_INVALID`），写入 plan 记录并在返回值里带出；`list_trade_plans` 摘要增加 `entry_valid_sessions`，缺字段的旧记录显示 1。`fill_rule` 字符串未改（仍是 `next_regular_open_after_frozen_at`，见未完成项）。
- `product/mcp/server.py`：只改 `save_trade_plan` 的参数（`entry_valid_sessions: int = 5`）与 docstring。
- `scripts/score-plans.py`：取价行里的最低价对齐到日历后以 `Bars.low` 传入；报告在每个计划写“挂单有效期”，成交行写成交价、成交方式（开盘价 / 限价上限）、已看交易日数；成交腿说明区分两种方式；头部规则说明、漏斗新增 `cancelled_stop_before_fill`。

接口变化：
- `plan_math.Bars(dates, open, close, adj_close, low=None)`；`settle` 的 `fill` 在新记录里多出 `price`、`method`、`valid_sessions`、`sessions_scanned`，`index/date/open` 指成交日（未成交时指第一个交易日）；新状态 `cancelled_stop_before_fill`；新 flag `missing_open`。
- 旧记录（没有 `entry_valid_sessions` 字段）：`settle` 走原逻辑（只看第一个交易日开盘、不用最低价、缺开盘即 `not_fillable`），输出与改前逐字一致，`fill` 里没有新字段，报告写“旧记录无该字段，按 1 个交易日处理”。注意这与显式 `entry_valid_sessions=1` 不同：显式 1 仍用新规则（高开但最低价触及上限时按上限成交）。
- MCP 工具 `save_trade_plan` 新增可选参数 `entry_valid_sessions`（默认 5）。

测试（离线、临时目录、行情 mock、未调用模型）：
- 命令：`.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration tests.test_decision_ledger tests.test_decision_scoring tests.test_decision_events tests.test_stock_data_tools -v` → `Ran 348 tests ... OK`（返工 2 为 319，新增 29）。
- `tests/test_plan_math.py`：`LegacyRecordTests`——六个场景（基准、高开未成交、缺开盘、跳空、pending、MU）的完整 `settle` 输出与改前代码生成的 JSON 逐字相等；给旧记录传入很低的最低价结果也不变；MU 用例照计划 −1,161.81 / −1.236R、持有 −3,291.03 / −3.500R、简单退出与照计划相同；显式 1 与旧记录的区别。`EntryOrderTests`——四种日内情形各一例（含无最低价时规则 2 不适用）、第 3 天成交（手算净 959.00）、窗口外的成交日不算、成交前收盘 ≤ 失效价取消（等于失效价也取消、略高则不取消）、成交日收盘跌破失效价按止损而非取消、缺开盘跳过与 flag、有效期内全部缺开盘 `not_fillable`、窗口未走完 `pending`、cap 截断 `expired_unfilled`、成交前 EXIT 复核、窗口内拆股、参数校验。
- `tests/test_plan_ledger.py`：`EntryValidSessionsTests`——默认 5 与写入记录、1/10/3 取值、七种坏值被拒且不写账本、不属于生成字段、旧记录在摘要里读作 1。
- `tests/test_plan_integration.py`：`ScoreEntryOrderCase`——score-plans 端到端：限价成交（买 100 × 102 = 10,200.00；持有 +379.20 / +0.379R；照计划 = 简单退出 −1,818.60 / −1.819R；R0 仍为 1000），同一数据去掉字段的旧记录 → unfilled 且报告写明旧记录规则，成交前被失效价取消进入漏斗。

未完成项与限制：
- `fill_rule` 仍是 `next_regular_open_after_frozen_at`，与新规则不一致；改它会动记录语义与 `test_plan_ledger` 的断言，留给主会话决定（建议新记录用新字符串，旧记录不动）。
- `product/skills/trade-plan/SKILL.md` 与 `plan-review` 未写 `entry_valid_sessions`（不在可写范围内）；默认 5 已生效，Skill 需要说明如何选取。
- 子设计 `designs/position-lifecycle.md`“三线结算”仍写旧成交规则，需主会话把返工 3 规则并入。
- 行情最低价来自 Yahoo 日线（未复权口径经拆股还原），“最低价触及上限”不等于限价单在该价位真的排到队，是纸面近似；真实数据未实测。
- 未 commit；未调用模型；`dev-research.sh` 未改。

## 返工 4（依据 astra 复查 3，`plans/position-lifecycle-rework4.md`）

执行者：Opus 5.5 实现子 Agent，2026-11-28。基线 main `89d006b`。只改了返工文件列出的文件；未 commit、未调用模型、未运行 `dev-research.sh`、未启动子 Agent；测试全部在临时目录、行情 mock。

**开工时的状态**：工作区里已有一份未完成的返工 4 改动（`data_tools.py`、`plan_math.py`，没有测试和证据）。逐条核对后保留了它的思路，并修正 5 处：① `_split_ratio` 用了未导入的 `InvalidOperation`，任何一个坏比例都会抛 `NameError`；② 无法解析拆股的 `[date, raw]` 原样放进返回，回放中经 MCP `get_price_history` 会泄露截止日之后的拆股日期，改为只报次数；③ 缓存被重新下载时先写缓存再解析，坏响应会盖掉好的缓存，改为先解析再写；④ 重新下载到同样内容时，之后每次读都会再下一次，改为把缓存的 `checked_at` 算作“看到这份内容的时间”；⑤ `_scan_entry` 仍按 `as_of >= cap_date` 判 `expired_unfilled`，与 #4 是同一个缺口，一并改掉。

### 逐条改动
1. **拆股比例无法解析（#1 高）**
   - `data_tools._later_split_info`（新）：先按日期筛出适用的拆股（截止日之后、响应获取日及之前），再解析比例。比例先取 numerator/denominator，缺失或无效时退回 `splitRatio` 文本 `"N:M"`（`_split_ratio`，新）。两者都读不出时，不再当作 1:1 跳过，而是计入“无法解析”。可解析的拆股照常还原；无法解析的那一次不还原，价格保持原样。`_later_split_factor` 签名与行为不变，只包一层。
   - 返回值只在有无法解析的拆股时多一个 `unparsed_splits_after_cutoff`（整数），并在 `provenance.notes` 追加一句 WARNING。**为什么不给日期**：这些拆股在截止日之后，回放会话里模型通过 MCP 工具就能看到，给日期就是泄露未来；调用方只需要知道“全部行情口径未知”。
   - `plan_math.as_traded`（新，纯函数）：把一份 `get_price_history` 响应整理成结算用的当时口径。具体是丢弃 `end` 之后的行；有未完成标记时丢末行；丢弃晚于 `last_complete` 的行；还原 `end` 及之前的拆股。整理后有两个来源的日期进入 `unparsed_splits`：`end` 之前比例读不出的拆股；以及响应报了 `unparsed_splits_after_cutoff` 时，补一个 `end` 的次日（`settle` 只需要一个晚于冻结日的日期）。`split_factor`、`restore_split_prices` 原样从 `score-plans.py` 移到 `plan_math`，脚本里保留同名别名。
   - `plan_math.settle`：拆股检查移到成交扫描之后、**任何**依赖价格的结论（成交、pending、unfilled、expired_unfilled、成交前止损撤单）返回之前。检查规则：扫描窗口内有可解析的拆股 → `split_in_window`；冻结日之后有不可解析的拆股 → `split_ratio_unparsed`；任一命中，三线都是 `not_settleable`。不看价格的两种到期照旧直接判 `expired_unfilled`：日历里根本没有冻结后的交易日，或者首个交易日已晚于 cap。
   - `score-plans.py`：`PriceBook` 改用 `plan_math.as_traded`，把 `unparsed_splits` 传给 `settle`。评分截止日之后有比例读不出的拆股时，警告写“评分截止 X 之后有 N 次拆股比例无法解析……”。
   - astra 反例已成测试：5 日挂单，cap 截到 1 日，首日高开 105、最低 103，第 2 日有不可解析拆股 → 三线 `not_settleable`。不带拆股时是 `expired_unfilled`。把同日的拆股换成可解析的 → `expired_unfilled`，因为首日价格已由调用方还原。可解析拆股落在窗口内 → `split_in_window`。
2. **缓存的盘中末行（#2 高）**：**选重新获取**，并保留标记兜底。
   - 规则：缓存命中时，取“最后一次看到这份内容的时间”（`checked_at`，没有则 `retrieved_at`）。若末行日期等于该时间的纽约日期、且该时间早于 16:00，同时现在已过该日收盘，就重新下载这个窗口。新内容解析成功且有行才写入缓存并使用，`retrieved_at` 记为这次下载的时间，与新下载一致。下载失败、内容无效或没有行时，继续用缓存，并把末行标成 `last_row_incomplete_session=true`。新下载时同一规则只做标记，现在带 `as_of` 也会标。
   - 为什么选重新获取：缓存只在窗口结束于前天或更早时才会命中，此时该日早已收盘，重下一次就能拿到最终日线。只加标记的话，大多数调用方（market context、key moments、decision events、score-decisions……）根本不读这个标记，会继续静默使用午间的最低价和收盘；丢掉这一行则会白白损失一个其实已经完成的交易日。
   - 常见情形不变：获取时刻晚于收盘时不重下，标记与改前相同（见下“回归”）。
   - astra 反例已成测试：开盘 105、上限 101，午间最低 103，最终最低 100。午间缓存在之后读取时会被重下，`settle` 的结果从 `unfilled` 变成按 101 限价成交。重下失败的三种情形（HTTP 错误、`{}`、没有该日的行）都保留午间数据并带标记，而且之后网络恢复仍能替换。
3. **成交前 EXIT（#3 中）**：照计划线只要有 EXIT 复核，并且它之后的第一个开盘不晚于挂单最后扫描到的交易日（`_first_exit_index`），就是 `cancelled_before_fill`，不再取决于之后有没有出现可成交价。持有与简单退出两条对照照原挂单扫描。挂单在 EXIT 生效的开盘之前已经结束（`unfilled`，或收盘触失效价被撤单）时，保持原结论。EXIT 的下一个开盘还不在日历里时，照计划线仍是 `pending`。成交日或成交之前生效的 EXIT 沿用原规则，取消照计划线。旧记录（无 `entry_valid_sessions`）不套用这条，保持返工 3“旧记录逐字不变”的约定。
   - astra 反例：3 日挂单，开盘 105、最低 104，EXIT 3/3 盘后 → 3/4、3/5 两个截止点的照计划线都是 `cancelled_before_fill`（对照线分别为 `pending`、`unfilled`）；最后一日触价时对照线成交，照计划线结论仍不变。
4. **非交易日冻结并到期（#4 中）**：`_calendar_end(dates, as_of)` 给出“日历已知覆盖到哪天”：末个交易日与 `as_of` 之间只有周末时为 `as_of`，否则为末个交易日（工作日没有行情，可能是假日也可能缺数据，按未知处理）。两处使用：没有冻结后交易日时的到期判断；`_scan_entry` 在日历用完时区分 `pending` 和 `expired_unfilled`（原为 `as_of >= cap_date`）。
   - astra 反例：周六冻结、cap 为周日、周日评分、日历到周五 → `expired_unfilled`（新旧记录都如此）；周六评分仍是 `pending`；日历只到周四（缺周五）时为 `pending`。挂单开始后，cap 日前缺一个工作日时为 `pending`（改前是 `expired_unfilled`）；日历到达 cap 日，或已有 cap 之后的交易日，则为 `expired_unfilled`。
5. **复核时的纸面持仓（#5 中）**：`plan_ledger.position_status(bundle, replay_session, today, *, now=None)`（新）由 Python 计算，`get_trade_plan(plan_id, view, position=False)` 新增 `position` 参数；MCP 工具 `server.get_trade_plan` 在 `view="full"` 时传 `position=True`，`view="thesis"` 不含此字段，也不取行情。
   - 截止点（`_price_cutoff`）：实时为纽约 16:00 起取当天，否则取前一天（周末或假日自然用之前最后一根日线）；回放为回放日。
   - 计算链：`data_tools.get_price_history` 取个股与 SPY（`start` = 冻结日与截止日中较早者 −15 天，`end` = `as_of` = 截止日）→ `plan_math.as_traded` → SPY 日历对齐（`decision_scoring.align_prices`）→ `plan_math.settle`（记录已按会话截止点截断）→ `plan_math.position_snapshot`（新，纯函数）取照计划线。规则与价格同 `score-plans.py`。未完成的交易日会被丢弃，截止点退到前一天，并标 `unfinished_session_dropped`。还有修订或复核生效于截止日收盘之后（例如今天盘中的 REDUCE，下一个开盘才执行）时，标 `records_after_price_cutoff`。
   - 字段：`status`（`ok` | `price_unavailable` | `settle_error`）、`as_of`、`last_session`、`line_status`；`fill{filled, date, price, method, shares, valid_sessions?, sessions_scanned?}`，其中 `filled` 指照计划线是否买入；`remaining_shares`（已扣除止损、REDUCE、EXIT）、`last_close`、`last_close_date`；`unrealized_pnl` = (最后收盘 − 成交价) × 剩余股数，不含成本；`unrealized_r` = `unrealized_pnl` / R0；以及 `r0`、`shares_planned`、`stop_in_effect`（当前版本的失效价，作用于下一个收盘）、`flags`、`reason`、`basis`。
   - 空仓（未成交、已平仓、成交前取消）时 `unrealized_*` 为 null，`reason` 写明原因，未成交的 `remaining_shares` 为 0；`not_settleable` 时价格类数字全部为 null。行情失败时 `status="price_unavailable"`，数字与 `fill` 全为 null（从不填 0），`reason` 带错误，视图其余部分照常返回。
   - 用真实 IBM 行情（离线重放缓存）核对：回放日 2025-03-12，`open`，成交 265.71 × 54，收盘 249.63 → −868.32 / −0.871R（手算 (249.63−265.71)×54 = −868.32）；2025-03-14 为 `closed`，`unrealized_r` 为 null，`reason` 写止损卖出。
6. **低（#6）**：`_effective_for` 把计划自身的 `frozen_at` 也算作“截止点之后的记录”：计划在本次写入的有效时间之后才冻结时，修订、复核、选择一律返回同一句 `HISTORY_WRITE_CONFLICT: this plan has records after the replay cutoff`，不再区分有没有后续记录。恰好与冻结同刻的修订和复核仍是 `EFFECTIVE_NOT_AFTER_FROZEN`，选择仍可同刻。

### 对其他调用方的影响（`get_price_history`）
| 调用方 | 常见情形 | 变化 |
|---|---|---|
| `calc_tools.technical_stats`（读标记，丢末行） | 不变 | 带 `as_of`=今天、盘中调用时现在会丢当日未完成行（改前只在不带 `as_of` 时丢）；缓存午间行只有在重下失败时才会被丢 |
| `context_tools._market_context_history`、`decision_tools`（classify_decision_event）、`reference_tools.get_key_moments`、`calc_tools.pe_history` | 不变 | 不读标记；午间缓存的窗口会被重下一次，得到最终日线；`unparsed_splits_after_cutoff` 不读 |
| `score-decisions.py`、`score-forecasts.py`、`score-group-forecasts.py`、`forward-select.py`、`build-*` | 不变 | 只受午间缓存重下影响（不带 `as_of`、`end` 在过去时同样走缓存） |
| 所有带 `as_of` 的调用方 | 不变 | 拆股 numerator/denominator 缺失、但文本可读时，现在会还原（改前静默跳过）；都读不出时价格不变，多一个计数字段 |
| `score-plans.py`、`get_trade_plan` 的 `position_status` | 不变（IBM、GS 逐字相同） | 读出“截止后有不可解析拆股”时，三线 `not_settleable` |

### 接口变化
- `data_tools.get_price_history`：可选键 `unparsed_splits_after_cutoff`（int，只在带 `as_of` 且 > 0 时出现）与 notes 警告；`last_row_incomplete_session` 带 `as_of` 时也会为 true；缓存的午间响应会被重下。新增内部函数 `_split_ratio`、`_later_split_info`、`_session_unfinished`。
- `plan_math`：新增 `split_factor`、`restore_split_prices`、`as_traded`、`position_snapshot`、`_calendar_end`、`_first_exit_index`；`_scan_entry` 末参改为 `covered`；`settle` 签名不变，语义按上面 #1 #3 #4 调整。
- `plan_ledger`：`get_trade_plan(..., position=False)`、`position_status(...)`、`_price_cutoff(...)`；#6 改变一个错误码（冻结之前的写入：`EFFECTIVE_NOT_AFTER_FROZEN` → `HISTORY_WRITE_CONFLICT`）。
- MCP `get_trade_plan`：`view="full"` 多出 `position_status`，docstring 已写明字段，并说明“用它，不要自己推算；price_unavailable 不是 0”；`view="thesis"` 不变。
- `score-plans.py`：输出格式不变；新增一种警告。

### 回归
- **常见情形逐字不变**：`tests/test_stock_data_tools.py::GOLDEN_COMMON` 是改前代码（`git show 89d006b:product/mcp/data_tools.py`）在 7 个场景上的完整输出：带 `as_of` 新下载并还原拆股、同一窗口走缓存、拆股晚于获取日、不带 `as_of`、当天收盘后获取（新下载、缓存、不带 `as_of`）。现代码输出与之完全相同。生成脚本：`.local/runs/rework4-20261128/gen_golden.py`。
- **IBM、GS 真实数据**：`.local/runs/rework4-20261128/verify_ibm_gs.py` 把当时评分用的缓存原始字节（IBM `376de9e4…`、GS `dae8553b…`、SPY `6fb2f4fe…` / `b8c9e652…`）离线重放，经现在的 `data_tools` 和 `score-plans` 跑一遍。临时缓存放在运行目录，其他请求一律失败，不写 `.local/cache`、`.local/data`。两份 per-plan 段落与 `hist2-IBM/GS-noreview.md` 逐字相同：IBM 照计划 −1,267.30 / −1.271R，配对差 −1,290.93 / −1.295R；GS 照计划 −1,215.89 / −1.267R，配对差 +2,363.07 / +2.462R。`test_plan_math.WalkthroughRegressionTests` 另用合成日线固定这两组数字。
- **MU**：`LegacyRecordTests` 的六组旧记录逐字快照（含 MU −1,161.81 / −1.236R）全部通过。
- **新测试在改前代码上确实失败**：`.local/runs/rework4-20261128/against_head.py` 用 HEAD 的 `data_tools`、`plan_math` 跑本轮新增用例，12 个针对缺陷的用例在 HEAD 上失败、现在通过；“收盘后缓存不重下”“订单已结束的 EXIT 不改结论”“无合格交易日直接到期”这 3 个守护性用例新旧都通过。

### 测试
```
.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration tests.test_decision_ledger tests.test_decision_scoring tests.test_decision_events tests.test_stock_data_tools -v
Ran 389 tests ... OK        （返工 3 为 348；新增 41：plan_math +21、plan_ledger +2、plan_integration +9、stock_data_tools +9）
bash -n scripts/dev-research.sh      OK
.venv/bin/python -m unittest tests.test_key_moments_open      Ran 11 tests ... OK（也用 get_price_history，顺带跑）
```
新增与调整的用例：
- `test_plan_math`
  - `ReworkFourTests`（8）：#1 两个反例，以及拆股检查先于 pending / unfilled / 止损撤单；无合格交易日时不看拆股、直接到期；#3 反例，以及订单已结束或 EXIT 尚未执行时不改结论；#4 反例（新旧记录）；cap 前缺工作日；`_calendar_end`。
  - `AsTradedTests`（4）、`PositionSnapshotTests`（7）：持仓、REDUCE 后按剩余股数、平仓、未成交、不可结算、过期收盘、旧记录。
  - `WalkthroughRegressionTests`（2）：IBM、GS。
- `test_plan_ledger`：`ReworkFourLedgerTests`（2）；`test_review_time_rules`、`test_choice_has_an_effective_time` 中冻结之前的写入改为期待 `HISTORY_WRITE_CONFLICT`。
- `test_plan_integration`
  - `PositionStatusCase`（8）：持仓手算；REDUCE 后 50 股 +0.150R（按原 100 股会算成 +0.300R）且失效价修订后 `stop_in_effect`=95；平仓不适用；未成交；两种行情失败都是 `price_unavailable` 且无 0；thesis 视图不取价；未完成交易日与截止后不可解析拆股；实时截止点与 `records_after_price_cutoff`。
  - 评分侧：截止后不可解析拆股 → 三线 `not_settleable`。
  - 原 `test_save_review_exit_reopen_chain` 的 full 视图改为 mock 行情：否则 `position_status` 会访问网络并写入真实 `.local/cache`。
- `test_stock_data_tools`：`ReworkFourPriceTests`（9）：GOLDEN_COMMON；午间缓存重下与限价成交的差别；重下失败的三种情形；收盘后不重下；同内容重下后不再每次下载；新下载盘中标记；截止后不可解析拆股只报次数、不含日期与比例文本；比例文本兜底与 `_split_ratio` 的边界。

### 未完成项与限制
- 主会话负责：`trade-plan` / `plan-review` 两个 Skill 的文字（第二步改用 `position_status.unrealized_r` 算浮盈 R，空仓写“不适用”，`price_unavailable` 写“无法确认”；“跌破”改为“收盘低于或等于”），以及子设计旧段落的注明。
- 假日不建模：工作日缺行情一律按未知处理。因此工作日假日（如感恩节）当晚冻结、当天到期的计划，要等下一个交易日出现才判 `expired_unfilled`（返工 2 的“日历到冻结日即到期”会更早给出结论，但会把缺数据当成休市）。
- 成交后的 cap 交易日仍取日历中不晚于 cap 日的最后一天：日历在 cap 日前缺工作日时可能提前按 cap 离场。本轮没改（不在返工范围，且会动已结算路径），建议以后同样改用 `_calendar_end`。
- 提前收市日（13:00 收盘）13:00–16:00 之间获取的响应仍按“未完成”处理：当次被标记，之后缓存命中时会重下一次（内容相同则因 `checked_at` 不再重复）。
- 回放中若截止日之后有比例无法解析的拆股，`position_status` 的 `split_ratio_unparsed` 和 `get_price_history` 的计数会透露“之后有一次拆股”这一位信息。不报的话会给出口径错误的数字，取舍为报，但不给日期和比例。
- `position_status` 每次 full 视图都要取两只股票的行情，实时窗口含最近两天、不走缓存，可能要几秒；行情失败不影响其余字段。
- Yahoo 在拆股当天、盘前的调整行为，以及收盘后几分钟内日线是否已定稿，都未联网验证。
- 旧记录（无 `entry_valid_sessions`）不套用 #3，见上。
- 开发时曾把一个临时拼接片段写到 `/tmp`，用完已删除（不是产物）；其余验证脚本都在 `.local/runs/rework4-20261128/`。

## 返工 5（依据 Opus 复查 4，`plans/position-lifecycle-rework5.md`）

执行者：Opus 5.5 实现子 Agent，2026-11-29。基线 main `144607b`（代码同 `15c90ac`）。只改了返工文件列出的文件：`data_tools.py`、`calc_tools.py`、`server.py`（两处 docstring）、`plan_math.py`、`plan_ledger.py`、三个测试文件和本证据文件。未 commit、未调用模型、未运行 `dev-research.sh`、未启动子 Agent。测试都在临时目录里跑，行情全部 mock。临时脚本放在 `.local/runs/rework5-20261129/`。

### 逐条改动
1. **开盘前缓存缺末日行（复查 #2，含 #1、#9）**，改在 `data_tools.get_price_history` 的缓存命中分支。
   - 重取规则：缓存命中时，取观察时刻 `observed_at = checked_at or retrieved_at`。若它早于“窗口末日 `last_day`（即 `min(end, 截止日)`）纽约 16:00”，并且现在已经过了这个时刻，就重新下载一次。这条规则取代了返工 4 的“末行为获取当日且早于 16:00”，覆盖盘中、开盘前（末日行还不存在）、获取日早于末日，以及 1wk/1mo 区间。
   - 重取结果的处理：新内容先解析、确认有行，才写入缓存并使用，`retrieved_at` 记为这次下载的时间。重取遇到 `DataToolError`、`OSError`（`curl_cffi` 的 ConnectionError/Timeout 都属于它）或 `ValueError` 时，改用缓存，并分两种情况标记：
     - 1d 且末行就是 `last_day`：`last_row_incomplete_session=true`；
     - 其他情况（1d 末行早于 `last_day`，或者 1wk/1mo）：新增 `last_session_missing=true`，并在 `provenance.notes` 追加一句 WARNING。
   - 每个 key 最多多下载一次：重取成功后，新记录的观察时刻晚于收盘，之后不再重取。内容与缓存相同时，`checked_at` 也算观察时刻（沿用返工 4）。
   - #9 有两处。缓存缺失路径改成先解析、再写缓存：坏响应照旧报 `YAHOO_CHART_INVALID`，但不再进缓存。命中缓存但内容解析失败（旧代码写进去的坏记录）时，重取一次；重取成功就替换，失败仍报 `YAHOO_CHART_INVALID`，与改前相同。
2. **隔夜跳空（复查 #5d）**：`calc_tools.technical_stats` 只新增 `overnight_gap` 一个字段，由新函数 `_overnight_gap` 计算，已有字段与键序都不变。`server.technical_stats` 的 docstring 写明了字段，并注明“直接用，不要重算”。
3. **position_status 兜底与文字（复查 #6、#7）**
   - #7：`plan_ledger.position_status` 改成一层包装，原逻辑移到 `_position_status`。整段计算中出现任何意外异常（`align_prices`、`Bars`、`position_snapshot`、`_price_cutoff` 等），都返回 `status="settle_error"`。此时 `POSITION_FIELDS` 里的数字和日期全为 null（含 `as_of`、`r0`、`shares_planned`、`stop_in_effect`），`flags=[]`，`reason` 写异常类型和信息（≤300 字符）。`get_trade_plan(view="full")` 其余部分照常返回。原有的 `price_unavailable` 与 `PlanMathError→settle_error` 两条路径不变。
   - #6：`plan_math.position_snapshot` 新增关键字参数 `exit_review_saved=False`，`_position_status` 传入“会话截止点内的复核里有没有 EXIT”。照计划线为 `pending` 且该值为真时，reason 改为 `"an EXIT review is already saved: the limit order is cancelled at the next open, before any fill; nothing is held"`，即返工文件中“已有 EXIT 复核，挂单将在下一开盘撤销”的英文写法，与其他 reason 保持同一语言。
   - 为什么 pending 加 EXIT 就能说“下一开盘撤销”：只要 EXIT 生效后的那个开盘已经在日历里，`settle` 给出的就是 `cancelled_before_fill`，不会是 pending。所以 pending 时有 EXIT，只可能是 EXIT 生效于截止收盘之后，或者它的下一开盘还不在日历里。到那个开盘，即使能成交，也会先被撤单。其他状态的 reason 不变。
   - `server.get_trade_plan` 的 docstring 补了这两点。

### 新字段定义
- `overnight_gap`（`technical_stats`）：
  `{sessions, first_date, last_date, mean_pct, median_pct, suggested_min_band_half_width_pct, basis, note?}`
  - 计算范围：去掉未完成的末行（`last_row_incomplete_session`）后，取最近 20 个已完成交易日。每天的跳空为 |开盘 − 前一交易日收盘| / 前收盘 × 100。
  - 价格口径：用返回行里的 `open` 与 `close`，即未做分红复权的成交价。带 `as_of` 时，截止日之后的拆股已还原。跳空是比值，拆股口径不影响结果。
  - 取值：`mean_pct`、`median_pct` 为字符串，ROUND_HALF_UP 保留两位小数；偶数个时中位数取中间两个的平均。`suggested_min_band_half_width_pct = 2 × mean_pct`，用的是取整后的均值，所以与显示的均值严格是两倍。
  - 缺数据时：开盘为空的那天不计。可用的天数不足 10 时，三个数字都为 null，`note` 写明原因。
- `last_session_missing`（`get_price_history`）：只在为真时出现。含义是“缓存响应的获取时刻早于窗口末日收盘，且这次重取失败；末日那一节可能不在 rows 里”，定义见上面第 1 条。读取方应把末日当作缺失，不能当作已经完整。

### 对其他调用方的影响
| 调用方 | 常见情形（获取时刻晚于窗口末日收盘） | 变化 |
|---|---|---|
| 所有 `get_price_history` 调用方（`technical_stats`、`pe_history`、`forward_returns`、`context_tools`、`decision_tools`、`reference_tools.get_key_moments`、`score-*`、`build-*`、`forward-select`、`audit-*`、`plan_ledger.position_status`） | 逐字不变 | 获取时刻早于窗口末日收盘的缓存，会在第一次命中时重下一次，此后数据才包含末日（改前末日行永久缺失）。本地缓存只读统计（`count_stale.py`）：22,829 个 yahoo-chart key 中，最新记录在末日收盘前获取的有 4,137 个（1d 4,118，1mo 15，1wk 4），返工 4 只覆盖其中“盘中”那部分。重取失败时数据与改前相同，多一个标记 |
| 离线运行（断网） | 不变 | 每个需要重取的 key，每次读取都会再试一次。断网通常立即失败，最坏情况每次等 20 秒超时。失败后用缓存，不抛异常 |
| 读 `last_row_incomplete_session` 的调用方（`technical_stats`、`plan_math.as_traded`、`score-plans`） | 不变 | 盘中缓存重取失败时照旧标记。开盘前缓存重取失败时不标这个，改标 `last_session_missing`，这些调用方目前不读它（所读的行本身是完整的，只是少了末日） |
| `technical_stats` | 已有字段不变（`compare_head.py` 用同一份 mock 行情，与 HEAD 逐项相等） | 多一个 `overnight_gap` |
| `get_trade_plan(view="full")` | 不变 | 意外异常不再让整个视图失败；pending 加 EXIT 时 reason 文字改变 |
| 缓存写入 | 不变 | 无效响应不再写入；旧的无效记录在命中时会被重取替换 |

### 测试
```
.venv/bin/python -m unittest tests.test_plan_math tests.test_plan_ledger tests.test_plan_integration tests.test_decision_integration tests.test_decision_ledger tests.test_decision_scoring tests.test_decision_events tests.test_stock_data_tools tests.test_key_moments_open -v
Ran 417 tests ... OK        （返工 4 为 400；新增 17：stock_data_tools +12、plan_math +3、plan_ledger +2）
bash -n scripts/dev-research.sh      OK
.venv/bin/python -I .local/runs/rework5-20261129/compare_head.py
data_tools common cases identical: True 10 scenarios
technical_stats identical apart from overnight_gap: True
```
- **新增用例**：
  - `test_stock_data_tools.ReworkFivePriceTests`（8）：
    - 复查的开盘前反例（`end` 与 `as_of` 两种），只多下载一次；
    - 重取失败的 5 种情形（HTTP 错误、`{}`、OSError、curl ConnectionError、没有末日行的响应）都标 `last_session_missing`，之后网络恢复仍能替换；
    - 盘中重取失败只标未完成，不标缺失；
    - 获取日早于窗口末日；
    - 1wk/1mo 的重取与失败；
    - 常见情形（1d/1wk/1mo，带或不带 `as_of`）不重下、结果不变；
    - 无效响应不写缓存；
    - 旧的无效缓存会被重取。
  - `test_stock_data_tools.OvernightGapTests`（4）：
    - 手算：最近 20 天中 18 天为 1%、2 天为 5%，均值 1.40、中位数 1.00、建议值 2.80；窗口外的 50% 和未完成末行都不计入；
    - 分母是前收盘，均值 1.005 取整为 1.01；
    - 不足 10 天时为 null，满 10 天可以算，开盘为空的那天不计；
    - `technical_stats` 只多出这一个键，并把 `as_of` 传下去。
  - `test_plan_math.ReworkFiveSnapshotTests`（3）：EXIT 生效于截止之后、EXIT 生效于截止之内但下一开盘还不在日历中，两种情形都给出新 reason，次日变为 `cancelled_before_fill`；`open`、`unfilled` 的 reason 不变。
  - `test_plan_ledger.ReworkFivePositionTests`（2）：4 个注入点的意外异常都返回 `settle_error`，数字全为 null，视图照常返回；复查 #6 的反例（3/12 冻结、3/13 保存 EXIT、同日读取）走完整的 ledger 路径。
- **新测试在改前代码上确实失败**：用 `git archive HEAD` 把 HEAD 代码放到 `.local/runs/rework5-20261129/head/`，再用新测试文件去跑，共 7 个 FAIL、18 个 ERROR（按子测试计）。以下 2 个守护用例在新旧代码上都通过：“盘中失败只标未完成”“常见情形不重下、结果不变”。
- **常见情形逐字不变**：`GOLDEN_COMMON`（返工 4 之前代码的快照）仍然相等。`compare_head.py` 另外对比了 HEAD 与现代码在 10 个常见场景上的完整输出（7 个 golden 场景，加上 1d/1wk/1mo 收盘后获取再走缓存），结果相同。

### 未完成项与限制
- 主会话负责：`trade-plan/SKILL.md` 第 64 行改为读 `technical_stats.overnight_gap.suggested_min_band_half_width_pct`，不再让模型手算（复查 #5d 的 Skill 侧）；`plan-review` 补写 `settle_error` 的写法（“无法确认”），以及“pending 但已有 EXIT”的含义（复查 #5c）。
- 窗口末日是周末或假日时，规则仍按“末日 16:00”判断：周六 16:00 前取到、以周六为末日的窗口会多重下一次，这次下载其实不必要。如果这次重下失败，还会误标 `last_session_missing`（notes 写的是“可能缺失”）。没有引入交易日历。
- 重取失败不会写入任何记录，所以断网期间每次读取都会重试。没有加进程内的失败记忆。
- 复查 #8（“收盘”以 16:00 整点为界，收盘竞价定稿可能晚几分钟）没有改。#3（cap 落在周末、周一缺价时状态不单调）和 #4（回放补写过去的计划）不在本轮范围。
- 既有问题，本轮未改：`as_of` 为盘中某个时刻（带时分）时，新下载或重取得到的当天完整日线不会被标为未完成。L1 的调用都只用日期，不受影响。
- 本地缓存规模只做了只读统计，没有实际联网重下验证。

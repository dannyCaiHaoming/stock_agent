# 当前开发交接

更新时间：2026-12-03（JST）
主会话／协调负责人：Claude Code（Opus）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话返回本区结果和状态，不更新此处。

## 当前焦点
- **MVP R1 策略证据复核与改进（2026-12-03）：已完成**。分析 [docs/analysis/strategy-review-2026-12-03.md](../docs/analysis/strategy-review-2026-12-03.md)，设计与结论 [designs/strategy-review.md](designs/strategy-review.md)，策略 v2 [evals/replay/strategy-v2.md](../evals/replay/strategy-v2.md)。八个检验：①S1a 弱证据（t 1.5）；②跌破不作离场信号；③Agent 判跌破原因不通过（方向相反）；④跨财报照常持有；⑤a 2026 上半年模型记得；⑥只进前瞻；⑦不加仓、不移动止损；⑧最多 8 个、同板块 3 个。前瞻 v2（`daily` 默认）已上线，首跑通过。**阻塞**：SEC 自 12-03 下午起断开 Python 客户端（curl 正常），106 只股票的 8-K 列表取不到，财报节点会漏；已加熔断，第二天补扫。
- 当前路线：**交易计划生命周期**（2026-11-28 起），总设计 [docs/design-position-lifecycle-2026-11-28.md](../docs/design-position-lifecycle-2026-11-28.md)，已确认（§8 用户已答）。
- 当前 MVP：L1 可用性，子设计 [designs/position-lifecycle.md](designs/position-lifecycle.md)，plan [plans/position-lifecycle-impl.md](plans/position-lifecycle-impl.md)（返工 [rework1](plans/position-lifecycle-rework1.md)、[rework2](plans/position-lifecycle-rework2.md)、[rework3](plans/position-lifecycle-rework3.md)、[rework4](plans/position-lifecycle-rework4.md)、[rework5](plans/position-lifecycle-rework5.md)）。
- 状态：实现完成（返工 5 次；返工 3 限价挂单，返工 4、5 由 Opus 实现、Opus 独立复查无阻断）；417 个离线测试通过；三个固定用例 A/B/C 通过；历史走查 4 例（IBM/TER/GS/MRVL，照计划 +36.5R、持有 +35.4R，不是效果证据；用户认为不能代替真实前瞻）；plan-review 加入浮盈保护判断；**真实前瞻用例：NVDA，12-04（10-Q 截止）后用修订后的 trade-plan 重跑**（11-28 两次实时尝试 NVDA not_formed、PL wait；与 astra 讨论后修订 Skill）。验收记录 [evidence/position-lifecycle-acceptance.md](evidence/position-lifecycle-acceptance.md)。
- 前一路线 Decision-First：**2026-11-30 用户决定停止**。P0 完成（021199f）；P1 代码完成（0cb36e7、5ea1d8c），不再验收、盲读不做；P2 不开跑。代码与记录保留，`decision-card` 只接“已持有、但没有计划”的提问。
- 代码基线：`main` a276755（返工 5 已提交并推送 2026-11-29）。
- Skill 包根与阶段能力入口：Claude Code `~/.claude/skills/`，Codex `~/.codex/skills/`；design 能力 2026-11-28 实际读取。
- 模型分工（用户 2026-11-28）：Codex 额度已用完，**暂时全部走 Claude**：计划、复核与较难的实现用 Opus 5.5（可提高思考强度），独立只读复查也用一个新的 Opus 5.5；产品实跑改用 `scripts/dev-research.sh claude`。Codex 恢复后回到 AGENTS.md 的分工。

## 本轮改动（已提交 88a0cee）
- 新增：`product/deterministic/plan_math.py`、`product/mcp/plan_ledger.py`、`scripts/score-plans.py`、`product/skills/trade-plan/`、`product/skills/plan-review/`、`tests/test_plan_math.py`、`tests/test_plan_ledger.py`、`tests/test_plan_integration.py`、`docs/design-position-lifecycle-2026-11-28.md`、`fucxxx-codex-spec/designs/position-lifecycle.md`、`plans/position-lifecycle-*.md`、`evidence/position-lifecycle-*.md`。
- 修改：`product/mcp/server.py`（8 个计划工具）、`product/mcp/data_tools.py`（拆股还原只算响应获取日之前的拆股）、`scripts/dev-research.sh`（`--plan`/`--review`/`--seed-plans`、模式互斥、`STOCK_AGENT_RUN_MODEL`）、`tests/test_stock_data_tools.py`、`AGENTS.md`（Skill 列表）、`docs/roadmap.md`、`docs/design-decision-first-2026-11-21.md`（状态行）、本文件。

## 本轮讨论记录（均在 `.local/runs/`，不入库）
- `brainstorm-20261128/`：三模型对 P2 开跑缺口的头脑风暴与汇总。
- `direction-research-20261128/`：三模型联网方向研究（学术证据、市场方案与仓库诊断、优秀交易者）与汇总；用户否决了其中“纯规则因子”式的第一轮求证。
- `lifecycle-design-20261128/`：主会话草案 `proposal.md` 与 astra 审计 `astra-audit.md`、代码复核与复查。
- `nvda-dialog-20261128/`：Opus × astra 两轮 NVDA 事件讨论与汇总（wait；12-03 听证、12-04 10-Q 截止）。

## 活动工作
| 工作 | 执行上下文 | 工作区 | 依据 | 当前状态 | 交付／证据 |
| --- | --- | --- | --- | --- | --- |
| L1 H1–H3 + 返工 1、2 | Sonnet 5.5 子 Agent | 共享 main | plans/position-lifecycle-*.md | 完成，主会话复核测试通过 | evidence/position-lifecycle-h1/h2/h3.md |
| L1 Skills | 主会话 | 共享 main | 子设计 | 完成 | product/skills/trade-plan、plan-review |
| L1 代码复核 | Codex astra（两轮） | 只读 | — | 完成；返工 2 未再独立复查 | .local/runs/lifecycle-design-20261128/astra-code-review.md、astra-recheck.md |
| L1 验收 | 主会话 | `.local/runs/*L1-*`、`l1-acceptance-20261128/` | 子设计“验收” | A/B/C 通过；真实前瞻待用户 | evidence/position-lifecycle-acceptance.md |

## 待处理
- 12-04 之后：对 NVDA 重跑 `scripts/dev-research.sh <codex|claude> NVDA --tag L1-live-plan --plan "…"`（Codex 额度未恢复时用 claude），先查 Q3 10-Q 是否已交（NT 10-Q 则 12-09）；形成计划后请用户复述失效条件。
- 等待用户：在 Codex App 中停用 automation `stock-agent-2`。
- 2026-11-30 生命周期历史回放第一批（12 个，`evals/replay/lifecycle-2026h2/`）：Q2 亏损截在约 1R（来自初始失效价）、Q3 无法判断、Q4 无结论；据此修复产品运行带开发上下文与等待无法跟进两处。第二批（9 个，修复后版本）已跑：等待重看与上下文隔离通过；冻结 8/9，照计划 −0.94R、持有 −14.91R、简单退出 −2.10R，复核首次产生差异（+1.16R）；Q4 两批方向都偏负、仍无结论。三个候选改动（区间上限风险不超过 R0、保护浮盈的失效位不低于成本、逢低买入类论点）留给 L2，见 results-batch2.md。
- 2026-11-30～12-01 匿名回测第 0 步（`evals/replay/anon-backtest/`）：用户提议抹掉公司名、板块等信息，用 2019–2025 年的历史回测。两轮猜身份测试都没藏住：第一轮 10 个节点，认出公司 5 个、猜中年份 4 个；方案 C（池外中盘股 + 数字改区间）认出公司 3 个、猜中年份 5 个。模型认人、认年份靠数字形状与宏观组合，不靠名字。按登记停止这条路；资料包脚本 `scripts/anon-packet.py` 保留。
- 2026-12-01 节点回放第一批（`evals/replay/node-2026h2/`）：记忆测试确认 Sonnet 5.5 不记得 2026-07 以后的行情（强制选择时 2025 对照 80%、2026 为 58% 且把握 50–52）。10 只股票、41 个节点，计入上限 52 次调用。照计划 −12.51R、持有 −22.18R、简单退出 −12.51R；19 次复核全判论点不变；冻结与不做的 20 日相对板块差 −3.3pp（标准误 2.9，第三次为负）；3/10 笔亏损超过 −2R。下一步：逐节点归因；执行层（盘中止损、区间上限风险）用确定性重算；突破模板与复核不改判两件事由用户定。运行器修过一处缺陷：止损后的计划要先复核关闭才能重开。
- 2026-12-01 策略骨架（阶段 A，`evals/replay/strategy-skeleton/`，不用模型）：106 只股票、2019–2025 选离场规则。四个策略的机械版本全部照做：只有 S1a 财报大涨后跟随比随机入场好（+0.95R 对 +0.50R），S2 突破不比随机好。7–11 月窗口全部为负（随机入场 −0.23R）。拿 60 天优于 20 天；保本上移降低收益；盘中止损大幅减少超过 −2R 的亏损，但平均 R 每笔少 0.04–0.23R，是否改默认由用户定。阶段 B 待写卡：Agent 在窗口事件上挑选，与全部照做比。
- 2026-12-01 策略 v0 与阶段 B（`evals/replay/strategy-b/`）：止损按“平均 R 最高且超 −2R ≤3%”逐策略选定（S1a、S2 混合，S1b 盘中，S4 收盘），持有 60 天不保本。用资料包让 Sonnet 判断 110 个窗口事件：合计做 − 不做 +0.16R（t 0.4，无结论）；S2 突破做 −0.05R、不做 −1.08R（t 2.2）；Agent 给 1 倍仓的 22 笔 +0.51R、0.5 倍仓的 38 笔 −0.63R（t 2.1，三个策略方向一致）；S1b 几乎全部拒绝；S3 有效 5 个节点全判持有，与离场持平。下一步：用窗口里没看过的 87 个 S2 事件确认挑选与仓位信号，再定 v1。
- 2026-12-01 确认轮（`evals/replay/strategy-b/results-confirm.md`）：87 个新 S2 事件，挑选差 +0.42R（t 1.24）、仓位差 +0.14R（t 0.41），都未确认，按偶然处理。v1 入场只保留机械 S1a；S2 的 Agent 挑选只作前瞻观察。下一步：大盘趋势过滤（不用模型）与配对加因子。
- 2026-12-01 大盘趋势过滤（`evals/replay/strategy-skeleton/results-market-filter.md`）：SPY 200 日、50 日均线与 20 日涨跌三个过滤器在 2019–2025 都未达标（S1a 恰在大盘弱时最好）；窗口里 F3 看似有用，但与历史相反，不采用。
- 2026-12-03 市场与宏观节点（`evals/replay/market-nodes/results.md`）：M1 VIX 倒挂放宽止损、M2 首次回撤 10% 后暂停、M3 恐慌后买 SPY 或错杀股，都未达标；倒挂与恐慌期入场 60 天反而更好，但 2019–2025 没有持续熊市。更正：窗口里有 11-05（−4.4%）、11-20（−3.6%，VIX 35.9，首次回撤 10%）等事件，此前探索漏报。
- 2026-12-03 前瞻节点清单（`evals/forward/node-watch/`，登记提交 7c3d0fc）：每个交易日收盘后 `scripts/forward-nodes.py daily` 扫描个股（财报、突破、跌破、跌破后收回、重要 8-K）与市场节点（SPY −2%、VIX 首次 ≥30、期限倒挂、首次回撤 10%、跌破 50/200 日均线、板块自身急跌），S1a、S2 入场与持有中节点、市场节点由 Sonnet 判断；纸面持仓 = 全部 S1a + Agent 做的 S2。回补 11-20～12-02：21 个节点、8 次调用；11-20 判买 SPY 0.5 倍，5 个 S2 突破全做。2027-03-31 起每季度评估。
- 已核实的事实（2026-11-28）：
  - SEC“缓存陈旧”是显示问题：UNH submissions 的 `.checked` 为 2026-11-21T16:05Z，内容未变所以 `retrieved_at` 停在 11-13；`list_filings` 未输出 `checked_at`。
  - 唯一真实账本记录 UNH 的 `model` 为模型自报的 `gpt-6`，`code_version.dirty=true`。
  - `score-decisions.py` 读 `tier` 与 `selection`，但 `decision_ledger.py` / `decision-record.py` 都不写。
  - 每日预期快照缺 11-02～11-06 与 11-20 至今。
  - 协议 §6 要求 W ≥ 3L，P2 最早约 48 周后才有判定，roadmap 原“约 32 周”不成立。
- 以上 P2 相关项随 P2 停止不再处理，只作记录。
- 首次联网跑批量脚本（score-*、build-*、key moments）时，约 4,100 个陈旧缓存 key 会各重下一次补末日行（返工 5），可能遇到 Yahoo 限流。

## 下一步
- 每个交易日收盘后跑 `scripts/forward-nodes.py daily`（现为 v2：329 只，扫描约 30 分钟以上；每次最多 20 次调用；定时方式待用户定，用户已拿到 launchd 设置提示）。
- 先复查 SEC：`list_filings('AAPL')` 用 Python 客户端能否取到。仍被断开就请用户决定：是否把 `product/mcp/live/sec_client.py` 的 `http_get` 改用 curl_cffi（Yahoo 已在用）。
- 2027-03-31 起每季度评估前瞻 v2（⑥ 突破概率排序、③ 持有中跌破、A 账成绩）。
- 待用户取舍：④显示财报前减半可把超过 −2R 的比例从 6.6% 降到 0.9%，代价约每笔 0.2R；按登记没采用。
- 12-04 之后 NVDA 重跑：`trade-plan` 出计划→ 用户复述失效条件 → 下一次公开事件后 `plan-review` → `score-plans.py` 结算 → 回填验收记录，L1 收口。
- L1 收口后：用户决定 L2 的范围（2026-11-30 主会话提出的修订建议待用户确认）。
- 当前授权：实现与验收到 L1；之后的 commit 仍需用户同意。

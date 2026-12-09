# Roadmap

最后更新：2026-12-10。开发状态与下一步以 [fucxxx-codex-spec/handoff.md](../fucxxx-codex-spec/handoff.md) 为准；各 MVP 状态见总设计 [§0](../fucxxx-codex-spec/design.md#0-当前位置)。2026-10-12 的原始规划、逐日进度、已停止的 Decision-First 全节、截至 2026-11 的旧阶段表与早期结论都在 [history/roadmap-history.md](history/roadmap-history.md)。

## 当前路线：多策略发现、无污染验证与每日交易清单 Harness（2026-12-09 起）

用户 2026-12-09 决定把产品升级为 Harness：机制化策略在开发池上由 Researcher Agent 演化，只有通过不可变门槛 v1 与未接触股票池一次性盲测的策略进入每日纸面交易清单；Codex `gpt-6.2-astra` 只读审计每个 MVP 的关键决策。总设计 [fucxxx-codex-spec/design.md](../fucxxx-codex-spec/design.md)，MVP 1 子设计 [harness-core.md](../fucxxx-codex-spec/designs/harness-core.md)。

| MVP | 内容 | 状态 |
| --- | --- | --- |
| 1 Harness Core | 评估底座、门槛 v1、盲测池隔离、S1a 基线体检 | 已验收：规则与实现 v1 冻结，盲测池 425 未被读取 |
| 2 多头快循环 | Researcher 演化 ≥ 10 轮，至多 3 个候选送盲测半池 A | 已验收：12 轮，复判后无开发合格者，半池 A 未用 |
| 3 空头与多空 | 多空策略整体评判（对冲模块验证延至实现第 2 版），半池 B | 已验收：最好的 T0020 除 D2 外全过，复判后无开发合格者，半池 B 未用 |
| 4 前瞻竞技场与 LLM 影子 | 研究账前瞻双轨记账，影子模式 | 阶段签署：预演通过，研究账 T0020 冻结（前瞻起点 2026-12-10） |
| 5 每日清单 | 盘后统一入口、Daily Action List、对账与降级 | 已验收：门槛 v1 下无晋级策略，清单如实为空 |

## 前一路线：交易计划生命周期（2026-11-28 起，功能冻结）

前一路线的总设计存档在 [history/design-lifecycle-2026-11-28.md](history/design-lifecycle-2026-11-28.md)（来源：三模型方向研究与 Codex `gpt-6.2-astra` 审计，记录在 `.local/runs/direction-research-20261128/`、`.local/runs/lifecycle-design-20261128/`）。§8 已于 2026-11-28 由用户回答（120 天内、最多 8 只；纸面；L1 按预算；P2 先不开跑）。

为什么换：大盘股单股 60 日方向判断已多轮证明约等于抛硬币；可核实的优秀交易者优势不在胜率，而在“小亏截断、赢家拿住”，这是一笔交易全生命周期的性质，固定窗口的单张决策卡表达不了。用户不要纯量化因子控制买卖，所以由 Agent 负责计划与复核中的判断，Python 只做风险算术、成交模拟与结算。

目标：用户考虑一笔普通股交易时，Agent 帮他在进场前写下可核实的理由、放弃理由的事实和预算亏损；每出现新的公开事实，先对照原文判断论点，再给持有、减仓或离场建议；结束后能按原计划手算出净损益和 R。

| 阶段 | 交付 | 完成条件 | 预算 |
|---|---|---|---|
| L1 可用性（**实现完成** 2026-11-28；三个固定用例通过，真实前瞻用例待用户） | 一种模板、纸面普通股多头、人工发起复核；`plan/v1` 记录、R 与三线结算、计划与复核 Skill | 一次真实前瞻复核 + 三个固定用例（跳空超预算、同股重开、缺数据或未成交）；用户能复述失效条件；R 与净损益可手算复现 | 约 2 个工程日，≤ 12 次模型调用；10 个交易日无合适事件则报告“待验”，不制造交易 |
| L2 执行行为 | 连续 20 个候选或 8 周；按需事实提示脚本；10 个证据包双跑 | ≥ 90% 候选事前留痕；改变仓位的建议都能追到原条件；报告遵守率、阅读耗时、无新信息提醒占比 | ≤ 60 次调用；10 对双跑 ≥ 2 次相反动作即暂停扩展 |
| L3 经济价值 | 事先登记的同入场配对对照（持有到期、只按初始失效价退出） | 先定最小有用差异，再由 L2 的波动估样本量 | 精度不够停在“行为工具”；区间跨零报“证据不足”，不延长 |

与现有工作的关系：
- 停止（用户 2026-11-30）：P1 盲读验收与 P2 前瞻扫描。理由：两者检验的是“固定窗口的单点决策”和“事件后减半对机械规则的增益”，与“多赚少亏”的整笔交易管理不是同一个问题。代码与记录保留：`decision-card` 仍可用于“已持有、但没有计划”的提问（直到有替代），`decision/v2`、协议 v1、`score-decisions.py` 不删；`classify_decision_event` 继续作计划与复核的背景。
- 否决：纯规则的水温开关、行业轮动、机械止损作为主线；用 Tiger 历史成交算“改造前 R 基线”（历史交易没有事前风险预算）。
- 不做：方向预测、因子选股、自动交易、组合优化、期权、新 Agent、通用回测平台。

## 当前路线（续）：L 阶段策略研究与前瞻（2026-11-30 起）

用户要求把 L 阶段当作优化循环：按“数据 → 分析 → 判断 → 执行”逐层找能让“少亏多赚”的因子，先归因再改；Agent 负责判断，Python 只做数据与计算；每个检验运行前登记。各检验与结论见总设计 [§5.1](../fucxxx-codex-spec/design.md#51-l-阶段策略研究2026-11-3012-03)，复盘分析见 [analysis/strategy-review-2026-12-03.md](analysis/strategy-review-2026-12-03.md)。

| 阶段 | 交付 | 状态 |
|---|---|---|
| 历史检验（2019–2025 与 2026-07～11 窗口） | 阶段 A 骨架、阶段 B 与确认轮、大盘过滤、市场节点、R1 八个检验 | **完成**（2026-12-03）；只有组合上限被采用，S1a 弱证据，Agent 判断都未通过 |
| 策略 v2 | 买入、持有、离场、组合四步的规则与证据层次：[evals/replay/strategy-v2.md](../evals/replay/strategy-v2.md) | **完成**；没有被证实的优势 |
| 产品入口对齐 | `trade-plan` 新增“财报后跟随”模板（`earnings_follow`，带混合止损）、默认风险 0.3%；`plan-review` 默认不上移止损 | **完成**（2026-12-04） |
| L1 收口修复与 E1 预期变化证据 | 账本显式传递、入场时点、区间上沿风险；恢复一致预期／社区／新闻采集，`get_estimate_change`；依据 [ChatGPT 与 astra 复核](analysis/review-2026-12-04-chatgpt-astra.md) | **实施中**（2026-12-04）；之后 L2 只评价行为质量 |
| 前瞻 v2 | `scripts/forward-nodes.py daily`：329 只（106 只 + 标普 500 分层抽样），纸面两本账（A 账策略 v2、B 账突破研究），登记 [registration-v2.md](../evals/forward/node-watch/registration-v2.md) | **运行中**（2026-12-01 起；每日定时 12-04 起自动运行）；2027-03-31 起每季度评估 |

不再做：在 2019–2025 历史样本上继续加检验（已约 50 个登记检验，再加只增加偶然通过）；把 Agent 判断写成因子打分规则。

## 已停止：Decision-First（2026-11-21 至 2026-11-30）

P0 完成，P1 代码完成、未验收，P2 未开跑。代码与记录保留，`decision-card` 只接“已持有、但没有计划”的提问。全文见 [history/roadmap-history.md](history/roadmap-history.md)（含 2026-11-21 起挂起的待办）与存档的总设计 [history/design-decision-first-2026-11-21.md](history/design-decision-first-2026-11-21.md)。

## 目标与原则

产品目标、架构与长期方向见总设计 [§2、§3.11、§7](../fucxxx-codex-spec/design.md)；新检验、回放与评估 Agent 判断时遵守的研究纪律（实验卡、时点、记忆泄漏、多重检验、公平对照、先归因再改）见 [AGENTS.md](../AGENTS.md)“金融研究纪律”。旧 `stock-research` 的版本冻结记录见 [history/frozen-versions.md](history/frozen-versions.md)。

## 相关文件

- 总设计与 MVP 子设计：[fucxxx-codex-spec/design.md](../fucxxx-codex-spec/design.md)、[fucxxx-codex-spec/designs/](../fucxxx-codex-spec/designs/)
- 策略研究线：策略 v2 [strategy-v2.md](../evals/replay/strategy-v2.md)；各检验在 `evals/replay/<目录>/`，产生代码快照在 `evals/replay/lab/`；前瞻在 `evals/forward/node-watch/`
- 分析文档：[analysis/](analysis/)（研究定位 2026-11-21、项目审查 2026-11-11、策略复盘 2026-12-03）
- 数据源与缺口：[data/](data/)（来源准入 `us-equity-sources.md`、已知缺口 `known-data-gaps.md`、Tiger 只读边界）
- 共享 references：`product/references/`（方法卡、案例卡、输出格式）
- 早期研究线（2026-10～11）：历史回放与对照 `evals/replay/`（`summary-2024Q1-2025Q4.md`、`ablation/`、`stress-2026q3/`、`regimes-2026/`）、信号统计 `evals/signals/`；结论汇总见 [history/roadmap-history.md](history/roadmap-history.md) 末节

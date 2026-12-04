# Roadmap

最后更新：2026-12-04。开发状态与下一步以 [fucxxx-codex-spec/handoff.md](../fucxxx-codex-spec/handoff.md) 为准；各 MVP 状态见总设计 [§0](../fucxxx-codex-spec/design.md#0-当前位置)。2026-10-12 的原始规划、逐日进度、已停止的 Decision-First 全节、截至 2026-11 的旧阶段表与早期结论都在 [history/roadmap-history.md](history/roadmap-history.md)。

## 当前路线：交易计划生命周期（2026-11-28 起）

设计全文见总设计 [fucxxx-codex-spec/design.md](../fucxxx-codex-spec/design.md)（来源：三模型方向研究与 Codex `gpt-6.2-astra` 审计，记录在 `.local/runs/direction-research-20261128/`、`.local/runs/lifecycle-design-20261128/`）。§8 已于 2026-11-28 由用户回答（120 天内、最多 8 只；纸面；L1 按预算；P2 先不开跑）。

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
| 前瞻 v2 | `scripts/forward-nodes.py daily`：329 只（106 只 + 标普 500 分层抽样），纸面两本账（A 账策略 v2、B 账突破研究），登记 [registration-v2.md](../evals/forward/node-watch/registration-v2.md) | **运行中**（2026-12-01 起；每日定时 12-04 起自动运行）；2027-03-31 起每季度评估 |

不再做：在 2019–2025 历史样本上继续加检验（已约 50 个登记检验，再加只增加偶然通过）；把 Agent 判断写成因子打分规则。

## 已停止：Decision-First（2026-11-21 至 2026-11-30）

P0 完成，P1 代码完成、未验收，P2 未开跑。代码与记录保留，`decision-card` 只接“已持有、但没有计划”的提问。全文见 [history/roadmap-history.md](history/roadmap-history.md)（含 2026-11-21 起挂起的待办）与存档的总设计 [history/design-decision-first-2026-11-21.md](history/design-decision-first-2026-11-21.md)。

## 目标与原则

- 产品：美股与 ETF 的研究与投资决策 Agent Package（仅研究建议，券商永久只读）。两宿主：Claude Code、Codex；免费数据；动作集 BUY/ADD/HOLD/REDUCE/EXIT/NO_TRADE。
- 分工：LLM 负责研究、解释与判断；Python 只负责数据、确定性计算、校验与持久化。
- 能力增强靠 Skill 与共享 references（方法卡、案例卡、统计卡），不是更新模型参数。
- 新资料先检验、再接入：每类资料先建事件表、按“当时已知”统计（同日横截面百分位、整群置信区间），有区分力才写进方法卡；没有证据前只作背景。
- 版本冻结：前瞻评估只用登记时的版本，修改进入下一个版本；历史回放样本只用于说明，不再用于调参。前瞻 v2 的提示原文运行前提交、之后不改，要改另起版本（见 [registration-v2.md](../evals/forward/node-watch/registration-v2.md)）；旧 `stock-research` 的 `research-v3`／`v4` 见 [history/frozen-versions.md](history/frozen-versions.md)。

## 相关文件

- 总设计与 MVP 子设计：[fucxxx-codex-spec/design.md](../fucxxx-codex-spec/design.md)、[fucxxx-codex-spec/designs/](../fucxxx-codex-spec/designs/)
- 策略研究线：策略 v2 [strategy-v2.md](../evals/replay/strategy-v2.md)；各检验在 `evals/replay/<目录>/`，产生代码快照在 `evals/replay/lab/`；前瞻在 `evals/forward/node-watch/`
- 分析文档：[analysis/](analysis/)（研究定位 2026-11-21、项目审查 2026-11-11、策略复盘 2026-12-03）
- 数据源与缺口：[data/](data/)（来源准入 `us-equity-sources.md`、已知缺口 `known-data-gaps.md`、Tiger 只读边界）
- 共享 references：`product/references/`（方法卡、案例卡、输出格式）
- 早期研究线（2026-10～11）：历史回放与对照 `evals/replay/`（`summary-2024Q1-2025Q4.md`、`ablation/`、`stress-2026q3/`、`regimes-2026/`）、信号统计 `evals/signals/`；结论汇总见 [history/roadmap-history.md](history/roadmap-history.md) 末节

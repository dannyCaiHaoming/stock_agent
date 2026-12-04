# 开发入口

本仓库是只提供研究建议的美股研究 Agent Package。Claude Code、Codex 的原生能力（Skills、Subagents、MCP）负责研究、编排与交互；Python 只做数据获取、确定性计算、输入校验与持久化。

- **当前形态**（2026-11-28 起）：交易计划生命周期顾问。进场前冻结论点、放弃事实、失效位与预算亏损，出现公开事件时复核，结束后按 R 结算。纸面、普通股多头。
- **入口**：开发状态与下一步看 [fucxxx-codex-spec/handoff.md](fucxxx-codex-spec/handoff.md)；产品目标、架构与各 MVP 状态看总设计 [fucxxx-codex-spec/design.md](fucxxx-codex-spec/design.md)（§0 当前位置，§2 目标，§3.11 系统组成，§7 长期方向）；路线看 [docs/roadmap.md](docs/roadmap.md)；当前策略与证据看 [evals/replay/strategy-v2.md](evals/replay/strategy-v2.md)。
- 默认用中文沟通和写文档；代码标识符、命令、路径与专业术语保留英文。

## 常用命令

- 环境：Python ≥ 3.11，用仓库内 `.venv/bin/python`。依赖见 `pyproject.toml`：联网数据装 `live`，MCP 装 `server`。
- 全量测试：`.venv/bin/python -m unittest discover -s tests -t .`，约 1 分钟，必须 0 失败、0 错误。仓库不用 pytest。
- 单个模块：`.venv/bin/python -m unittest tests.test_plan_math -v`。
- 产品实跑与回放：`scripts/dev-research.sh <claude|codex> <TICKER> [--model M]`。
  - 模式：`--plan "想法"`、`--review PLAN_ID`、`--decision` 等，用法见脚本头部。
  - 默认模型：Codex `gpt-6.1-terra`（登记对照中它的消息面概率有排序能力，见 `evals/key-moments/news-review-prob-results-2026-11-14.md`；`gpt-6-luna` 只用于省额度的对照）；Claude Code `claude-haiku-5-5`。可用 `--model` 或 `STOCK_AGENT_CLAUDE_MODEL`、`STOCK_AGENT_CODEX_MODEL` 覆盖。
  - 调试与批量回放优先用 Codex，Claude Code 额度留给交互开发。
  - 产品运行不加载本文件与 CLAUDE.md。
- 计划结算：`scripts/score-plans.py [--as-of YYYY-MM-DD]`。前瞻扫描：`scripts/forward-nodes.py daily`（每个交易日由定时任务运行）。
- MCP server：`product/mcp/server.py`，注册在 `.mcp.json` 与 `.codex/config.toml` 的 `stock_data`。

## 目录

- `product/skills/`：启用的 Skills，经 `.claude/skills`、`.agents/skills` 符号链接暴露给两个宿主。
  - 交易计划：`trade-plan`（“催化事件”“财报后跟随”两种模板）、`plan-review`（先论点后价格的两步复核）。
  - 已持有但没有计划的提问：`decision-card`。
  - 完整研究：入口 `stock-research`，以及 `research-standards`、`company-fundamentals`、`valuation`、`peer-comparison`、`macro-market-context`、`technical-structure`、`bull-case`、`skeptic-review`、`investment-decision`、`case-review`。
  - 评估用：`direction-forecast`（组内方向预测）、`moment-review`（关键时刻的消息面复盘）。
  - `trader-playbooks`：交易者心法的引用规则，卡片在 `product/references/methods/trader-*.md`。
  - moomoo 官方搜索类与异动类 Skills 原样引入（来源与约束见 `product/vendor/moomoo-skills.md`，交易类不引入），只作参考展示，不参与研究判断。
- `product/skills-pending/`：待重写的旧 Skills，不暴露给宿主。
- 子 Agent `advocate`（正向论点）与 `skeptic`（先独立反向研究，再核验正向论点一轮），定义在 `.claude/agents/`、`.codex/agents/`；主线程担任 CIO。它们是产品研究角色，不用于开发。
- `product/references/`：方法卡、历史案例卡（按结果已知日期过滤）与输出格式。统计证据经 `get_signal_stats`、`get_key_moments` 按“当时已知”给出，事件表由 `scripts/build-*.py` 生成。
- `product/mcp/`：stock-data MCP。
  - 数据工具：`data_tools.py`、`context_tools.py`、`ownership_tools.py`、`congress_tools.py`、`decision_tools.py`。
  - 计算工具：`calc_tools.py`。
  - 记录：`plan_ledger.py`（交易计划）、`decision_ledger.py`、`decision_log.py`。
  - 只读数据源：`live/`（SEC、NASDAQ、Yahoo、Eastmoney、宏观、moomoo 公开新闻）。
  - 时点工具都支持 `as_of` 历史回放。
- `product/deterministic/`：纯计算，包括估值、技术与市场统计、事件分类、计划结算 `plan_math.py`、决策评分。
- 暂缓阶段的模块：`product/intake/`（持仓录入）、`product/broker/tiger/`（只读账户快照）、`product/trading_journal/`、`product/runtime/`（共享 helper）。
- `evals/`：历史回放与登记检验（`replay/`，产生代码快照在 `replay/lab/`）、信号与市场情境统计、前瞻账本（`forward/`，节点清单在 `forward/node-watch/`）。
- `.local/`（git 忽略）：`data/` 正式记录，`cache/` 原始响应缓存，`runs/<run-id>/` 每次运行的产物。
- `archive/`：只读参考，不参与开发、不被代码引用。2026-10-12 瘦身前的完整版本见 tag `pre-slim-20261012`。

## 硬性约束

- 券商接入永久只读：禁止下单、预览、改单、撤单、换汇、转账、交易解锁及任何账户写入。凭据与完整账户号不得进入仓库、Agent 上下文或网页。
- 不提交凭据、私人账本（`product/.private/`）、`product/tiger.md` 或私人会话数据。
- 产物只写 `.local/runs/<run-id>/`，不写 `/tmp` 或用户主目录。测试一律用临时目录（`STOCK_AGENT_DATA_DIR`），不写 `.local/data/` 或 `evals/`。
- 承载事实的数据保留 `source_id`、`as_of`、`retrieved_at`。
- 账本只追加。新模式另开文件，不改写旧记录。
- 已登记检验的登记、提示原文与判据在运行前提交，之后不改；要改就另起版本。

## 架构原则

- 能交给宿主原生能力的，不再自建 Python 控制层（Agent loop、状态机、调度、Hook 事件、审批流、版本锁、晋升门槛）。
- 不把主观投资判断编码成确定性评分或规则引擎。LLM 负责研究、解释与判断；Python 负责数据、风险算术、成交模拟与结算。
- 只做当前任务需要的最小改动。新增机制前，先说明现有能力为什么不够。

## 金融研究纪律

适用于新检验、新因子、回放、改 Skill 判断规则，以及评估 Agent 判断。来源是本项目踩过的坑（见 `fucxxx-codex-spec/design.md` §5.1、`docs/history/roadmap-history.md`）。外部依据：多重检验门槛 t≈3（Harvey, Liu & Zhu 2016）；按尝试次数折扣的 Deflated Sharpe（Bailey & López de Prado 2014）；对 91 篇 LLM 交易论文的审计（arXiv:2611.18934）指出的短窗口、不计成本、训练截止泄漏三类问题。

1. **先写实验卡，再跑**。开跑前写清：
   - 要回答的问题；
   - 答案会改变哪个决定；
   - 每种结果之后做什么，包括最可能出现的“无结论”；
   - 按样本量估出的得到明确答案的概率；
   - 成本与停止规则。

   最可能的结果不改变任何决定，就缩小范围或不跑。登记提交后才运行。
2. **时点与成交**：输入只用当时已知的（`as_of`、申报受理时间）。成交用决定之后下一个可成交价，通常是下一常规交易日开盘，不用产生信号的那个收盘价。复权与拆股按截止日处理。
3. **模型记忆泄漏**：训练截止前的样本可能被模型认出，抹掉公司名也藏不住（已验证）。评估 Agent 判断只用截止之后的窗口（目前是 2026-07 之后）或前瞻记录；更早的样本只用于不调用模型的统计。
4. **多重检验**：每个结果文件写明至今已做的登记检验累计数（目前约 50 个）。单项过线只算线索，要在没看过的新样本上复验。不在已用过的样本上继续加检验或调阈值；阈值按个股波动归一，不按结果挑。
5. **公平对照与成本**：
   - 和同口径的基准比，包括随机入场、持有、板块 ETF；
   - 扣成本，默认每边 10bp；
   - 按股票或月份聚类计算标准误；
   - 报告 R 的分布、最坏情况与回撤，不只报均值或胜率；
   - 不把不同人群、不同条件下的统计相乘，例如 LLM 概率乘以另一组样本的平均盈亏。
6. **先归因再改**：亏损逐笔归到数据、分析、判断、执行中的一层，再改那一层。每轮工作要落在改进某一层上，不是继续加验收机制。
7. **不做机械化买卖**：规则类结果只作背景或风险算术，买卖判断留给 Agent。目标是“多赚少亏”（截断亏损、拿住赢家），而不是胜率。
8. **信息范围不收窄**：消息面包括传闻、媒体报道、竞争对手与客户、评级、政策、资金。按价格行为抽样，不按消息类型。
9. **结论如实**：通过、不通过、证据不足分开写。接口存在、样本内结果、单个案例都不算能力证明。

## 开发协作（fucxxx-codex-spec）

本项目采用 fucxxx-codex-spec。涉及设计、计划、实施、复核、恢复或收口时，即使用户没点名，也用该 Skill 分流。小修改只核对约束、修改、验证，design 和 plan 按需建立。普通问答直接回答。

- **Skill 入口**：Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`，Codex `~/.codex/skills/fucxxx-codex-spec/SKILL.md`。阶段能力 `fucxxx-codex-spec-init`、`-design`、`-plan` 在同一包根。
- **项目资料根 `fucxxx-codex-spec/`**：
  - `design.md`：总设计；
  - `designs/`：各 MVP 子设计；
  - `plans/`：活动 plan，结束即移除；
  - `evidence/`：证据；
  - `handoff.md`：开发状态。
- **`docs/`** 只放路线 `roadmap.md`、分析 `analysis/`、数据源说明 `data/` 与历史 `history/`（含已停止的 Decision-First 总设计）。
- **开发状态以 `handoff.md` 和实际 git 状态为准**。`.handoff/` 是旧插件的会话快照，只作参考。
- **读取顺序**：开始相关工作时先读 Skill 所需内容，再按任务选读 handoff、相关 design 和活动 plan。阶段、范围、基线变化或上下文压缩后，回读这些资料。
- **授权**：只读任务只报告。入口或资料缺失时，说明缺口，继续不受影响的工作。关键契约不明时，暂停受影响的实施。
- **git**：在 `main` 上工作，不开分支。commit、push 各自需要用户同意。

模型分工（2026-11-22 用户决定）：

| 角色 | 默认（Claude Code） | Claude 额度不足时（Codex CLI） |
|---|---|---|
| 主会话：设计、plan、关键取舍、复核、整合、回写 handoff | Opus | `codex -m gpt-6.2-astra` |
| 实现：按 plan §0 交接执行 | Sonnet 子会话（共用 main checkout，不开分支，只写派给它的文件） | 子 Agent `dev-implementer`（`gpt-6.2-sol`，定义在 `.codex/agents/dev_implementer.toml`），或 `codex exec -m gpt-6.2-sol -s workspace-write` |
| 独立只读复核 | `codex exec -m gpt-6.2-astra -s read-only` | Claude Code 只读复核（有额度时） |
| 产品实跑与前瞻扫描 | `scripts/dev-research.sh codex …`（默认 `gpt-6.1-terra`） | 同左 |

- 换主会话时不重新设计：新主会话读 handoff、总设计、活动 plan 与 `git status`，从“下一步”继续，并在 handoff 头部改写协调负责人。
- 同一时刻只有一个主会话。并行实现者写入的文件互不重叠；`server.py` 等共享文件指定一名实现者。

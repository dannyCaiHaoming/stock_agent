# 开发入口

本仓库是仅供研究建议的股票研究 Agent Package。目标方向：Claude Code 原生能力（Skills、Subagents、MCP）承担研究、编排与交互；Python 只提供数据获取、确定性计算、输入校验与持久化。长期产品方向见 [PRODUCT.md](PRODUCT.md)。

默认用中文沟通和写文档；代码标识符、命令、路径与专业术语保留英文。

## 目录

- `product/skills/`：当前启用的研究 Skills（`stock-research` 入口、`research-standards`、`company-fundamentals`、`valuation`、`peer-comparison`、`macro-market-context`、`technical-structure`、`skeptic-review`、`investment-decision`；交易计划生命周期的 `trade-plan`（进场前冻结论点、放弃事实、失效位与预算亏损）与 `plan-review`（先论点后价格的两步复核），记录在 `trade_plans.jsonl`、结算用 `scripts/score-plans.py`；评估用的轻量组内方向预测 `direction-forecast`；交易者心法的引用规则 `trader-playbooks`，卡片在 `product/references/methods/trader-*.md`），以及原样引入的 moomoo 官方搜索类与异动类 Skills（来源与约束见 `product/vendor/moomoo-skills.md`；OpenAPI 交易类明确不引入），通过 `.claude/skills`、`.agents/skills` 符号链接暴露给两个宿主。moomoo 的方向判断、情绪与异动解读只作参考展示，不参与研究判断。
- `product/references/`：三个角色共用的方法卡（`methods/`）、历史案例卡（`cases/`，按结果已知日期过滤）与输出格式（`templates/`）；统计证据由 `scripts/build-signal-events.py` 生成事件表，经 `get_signal_stats` 按“当时已知”统计；关键图形时刻（跌破/突破平台、趋势失败、急速反转）由 `scripts/build-key-moments.py` 建表，经 `get_key_moments` 给出同类时刻之后的概率与幅度分布；个股偏离板块的时刻由 `moment-review` Skill 做消息面归因并给出 60 日跑赢板块的概率，前瞻记录用 `scripts/forward-moments.sh`。
- `product/skills-pending/`：待后续阶段重写的旧 Skills（期权、所有权、研报、催化剂、持仓录入、交易日志与反思），不暴露给宿主。
- 子 Agent：`advocate`（正向论点：业务驱动、预期差、催化剂）与 `skeptic`（先独立反向研究，再核验正向论点一轮）；定义在 `.claude/agents/` 与 `.codex/agents/`；主线程担任 CIO。
- `product/mcp/server.py`：stock-data MCP server（`.mcp.json`、`.codex/config.toml` 的 `stock_data`），工具在 `data_tools.py`、`calc_tools.py`、`context_tools.py`（宏观、市场、同业、GDELT 历史新闻）、`ownership_tools.py`（Form 4 内部人交易、知名基金 13F）、`congress_tools.py`（众议院议员交易申报，索引由 `scripts/build-house-ptr-index.py` 建立）、`decision_log.py`；所有时点工具支持 `as_of` 历史回放；数据默认写入仓库内已忽略的 `.local/`：`.local/data/`（正式使用的报告与决策记录）、`.local/cache/`（共享原始响应缓存）、`.local/runs/<run-id>/`（每次调试运行）。
- `product/deterministic/`：估值、市场/技术统计、组合指标与硬风险约束。
- `product/mcp/live/`、`product/mcp/provenance.py`：SEC、NASDAQ、Yahoo、Eastmoney、宏观等只读数据源接入代码，供 MCP 工具复用（旧采集管线、OpenD 行情与期权接入已于 2026-11-11 移除，见 tag `pre-slim-20261012`）。
- `product/intake/`：持仓截图/手工输入 → PortfolioDraft/Handoff v3。
- `product/broker/tiger/`：Tiger 只读账户快照与私人券商账本（阶段 3 暂缓）。
- `product/trading_journal/`：个人交易日志、K 线标记与交易反思。
- `product/runtime/`：仅剩被上述模块引用的 helper（hashing、schema_validation、monetary、single_stock_input）。
- `evals/`：历史回放与对照实验（`replay/`）、信号与市场情境统计（`signals/`、`macro/`、`short/`、`news/`、`community/`）、前瞻账本（`forward/`，节点清单 `forward/node-watch/` 由 `scripts/forward-nodes.py` 生成）；策略研究线各检验的产生代码快照在 `replay/lab/`。评分脚本在 `scripts/score-forecasts.py`（完整研究）与 `scripts/score-group-forecasts.py`（组内排序）。
- `tests/`：业务逻辑测试。
- `archive/`：只读参考（历史规格、未完成需求、旧角色正文、旧流程文档），不参与开发、不被代码引用。

## 规则

- 开发路线与进度见 [docs/roadmap.md](docs/roadmap.md)。
- 2026-10-12 瘦身后，旧编排、CLI、Hook、版本锁、Replay/Eval 与任务授权 MCP 已删除，部分旧模块和测试会因引用已删代码而无法运行，属预期结果，不以修复旧测试为目标。完整旧版本见 git tag `pre-slim-20261012`。
- 能交给 Claude Code 原生能力完成的，不再自建 Python 控制层（Agent loop、状态机、调度、Hook 事件、审批流、版本锁、晋升门槛）。
- 不把主观投资判断编码成确定性评分或规则引擎；LLM 负责研究、解释与判断，Python 只负责数据与数学。
- 承载事实的数据保留 `source_id`、`as_of`、`retrieved_at`。
- 券商接入永久只读：禁止下单、预览、改单、撤单、换汇、转账、交易解锁及任何账户写入。凭据与完整账户号不得进入仓库、Agent 上下文或网页。
- 不提交凭据、私人账本（`product/.private/`）、`product/tiger.md` 或私人会话数据。
- 只做当前任务需要的最小改动；新增机制前先说明现有能力为何不够。
- 宿主实跑调试统一用 `scripts/dev-research.sh <claude|codex> <TICKER> [--model M]`：2026-11-10 起调试与批量回放优先用 Codex（2026-11-14 起默认 `gpt-6.1-terra`：登记对照中它的消息面概率有排序能力而 `gpt-6-luna` 没有，见 `evals/key-moments/news-review-prob-results-2026-11-14.md`；`gpt-6-luna` 只用于省额度的对照），Claude Code 会话额度留给交互开发；Claude Code 默认 `claude-haiku-5-5`。可用 `--model` 或 `STOCK_AGENT_CLAUDE_MODEL` / `STOCK_AGENT_CODEX_MODEL` 覆盖。产物只写入 `.local/runs/<run-id>/`；不要写到 `/tmp` 或用户主目录。

## 开发协作（fucxxx-codex-spec）

本项目采用 fucxxx-codex-spec。涉及设计、计划、实施、复核、恢复或收口时，即使用户未点名，也使用该 Skill 分流；小修改只核对约束并修改、验证，design／plan 按需建立。普通问答直接回答。
Skill 入口：宿主已安装的 `fucxxx-codex-spec`（Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`；Codex `~/.codex/skills/fucxxx-codex-spec/SKILL.md`）。
Skill 包根：各宿主的 skills 目录（`~/.claude/skills/`、`~/.codex/skills/`）。
阶段能力入口：同包根（`fucxxx-codex-spec-init`／`-design`／`-plan`）。
项目资料根：`fucxxx-codex-spec/`（`handoff.md`、`designs/`、`plans/`、`evidence/`）；总设计为 `docs/design-position-lifecycle-2026-11-28.md`（前一路线 `docs/design-decision-first-2026-11-21.md` 已停止，保留存档），路线沿用 `docs/roadmap.md`，分析文档在 `docs/analysis/`。

- 开始相关工作时读 Skill 所需内容，按任务选读 `fucxxx-codex-spec/handoff.md`、相关 design 和活动 plan；已有明确派单时直接读指定资料。执行与恢复方法以 Skill 为准。
- 开发状态以 `fucxxx-codex-spec/handoff.md` 为准；`.handoff/`（context-handoff 插件）只是会话上下文快照，两者冲突时以前者和实际 git 状态为准。
- 阶段、范围、基线变化或上下文压缩后，以项目文件和实际状态为准回读相关目标、约束和进度，按需选读。
- 遵守用户当前授权：只读任务只报告；入口或资料缺失时说明缺口，继续不受影响的授权工作；关键契约不明时暂停受影响实施。

模型分工（2026-11-22 用户决定）：

| 角色 | 默认（Claude Code） | Claude 额度不足时（Codex CLI） |
|---|---|---|
| 主会话：设计、plan、关键取舍、复核、整合、回写 handoff | Opus | `codex -m gpt-6.2-astra` |
| 实现：按 plan §0 交接执行 | Sonnet 子 session（共用 main checkout，不开分支，只写派给它的文件） | 子 Agent `dev-implementer`（`gpt-6.2-sol`，定义在 `.codex/agents/dev_implementer.toml`），或 `codex exec -m gpt-6.2-sol -s workspace-write` |
| 独立只读复核 | `codex exec -m gpt-6.2-astra -s read-only` | Claude Code 只读复核（有额度时） |
| 产品实跑与前瞻扫描 | `scripts/dev-research.sh codex …`（默认 `gpt-6.1-terra`） | 同左 |

- 换主会话时不重新设计：新主会话读 handoff、总设计、活动 plan 与 `git status`，从“下一步”继续，并在 handoff 头部改写协调负责人。
- 同一时刻只有一个主会话；并行实现者写入的文件互不重叠，`server.py` 等共享文件指定一名实现者。

<!-- handoff:learnings:begin -->
## Session Learnings (auto-updated by handoff)

### Implicit Rules
- Docs in Chinese; identifiers English
- Codex CLI: codex exec -m gpt-6.2-astra -s read-only, artifacts only under .local/runs/<id>/
- Work on main, commit only on user approval
- Old ledgers append-only; new mode uses separate evals/forward/decision-ledger.jsonl

### Key Decisions
- Decision: split promise — decision tool usable after P1, investment edge claimed only after P2 forward results — Reason: no buy-side signal passed registered tests
- Decision: first tested hypothesis = holder protection (halve on E1/E2 events vs hold B0, mechanical rule B1, guidance-cut rule B2) — Reason: only passing signal (terra news-review Q1 +0.28, Q3 −11.4pp) is company-bad-news continuation
- Decision: horizons frozen by event group (E1 earnings big drop 20d, E2 deviation |z|>=2 60d, E0 routine 60d), not LLM-chosen — Reason: PEAD big-drop vs sector ETF −0.24pp at 20d but +3.08pp at 60d; horizon choice flips conclusion
- Decision: never multiply LLM p by historical avg gain/loss from different conditions; card shows relative / absolute / cash-destination columns separately — Reason: different populations and variables
- Decision: unified fill = next regular session open after decided_at; Δ=(w1−w0)(R_stock−R_alt)−cost diff, HOLD/WAIT=0 — Reason: always-hold scores exactly zero, no gaming
- Decision: lightweight chain default, full advocate/skeptic/CIO on request only — Reason: ablation shows no gain, 5-6 min per run exhausts Codex quota
- Decision (confirmed 2026-11-22, protocol v1): expand scan to S&P 500 stratified, pause forward-run.sh and forward-groups.sh, primary scoring swaps into sector ETF, E2 wins overlap with E1 — Reason: 100 events with ~11 reduces gives only 39-55% power; 165-255 events needed
- Decision: expected return from scenario table no longer gates BUY/NO_TRADE; valuation only sizes position — Reason: base scenario negative in 65/84 replay reports regardless of regime, 1-year value gap vs 60-day window mismatch
- Decision: stop adding replay dates / tuning rules for 60-day direction — Reason: ablation, A/A'/C, plan D all at coin-flip; pre-registered rule in plan D said stop
- Decision: moment definitions normalised by each stock's daily volatility, thresholds not tuned to results — Reason: same rule must fit KO and RKLB; avoid data dredging
- Decision: keep scripts/build-pead-events.py — Reason: insider/congress stats still use its daily control rows
- Decision: sub-session work shares main checkout, no branches — Reason: user preference to work on main

<!-- handoff:learnings:end -->

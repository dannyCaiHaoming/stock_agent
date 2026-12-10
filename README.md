# Stock Agent

仅供研究建议的美股研究 Agent Package。2026-12-09 起正在升级为“美股多策略发现、无污染验证与每日交易清单 Harness”：机制化策略在开发池上演化，只有通过不可变门槛与未接触股票池盲测的策略进入每日纸面交易清单（MVP 1–5 已建成；门槛 v1 下没有策略晋级。2026-12-10 起 Harness v2：实现第 2 版与分层门槛 v2 已冻结，三条机制线 16 个试验没有候选，盲测未动用，清单如实为空；见总设计 §10）。前一形态“交易计划生命周期顾问”（进场前冻结论点、失效位与预算亏损，事件复核，按 R 结算）保留可用。研究、编排与交互由 Claude Code／Codex 原生的 Skills、Subagents 和 MCP 完成；Python 只负责数据、计算、输入校验与持久化。

> 不连接券商的交易能力、不创建订单、不执行真实交易。

产品目标、架构与长期方向见总设计 [fucxxx-codex-spec/design.md](fucxxx-codex-spec/design.md)，开发规则见 [AGENTS.md](AGENTS.md)。

## 使用

在本仓库目录打开 Claude Code 或 Codex 直接对话。首次在 Claude Code 中使用时需批准项目 MCP server `stock-data`。

- 想买一只股票：说“我想买 TICKER”，走 `trade-plan` 写计划；之后用 `plan-review` 复核，`scripts/score-plans.py` 结算。
- 已持有、没有计划：说“我持有 TICKER，该怎么办”，走 `decision-card`。
- 完整研究：说“研究 TICKER”，走 `stock-research`（正反两个子 Agent 加 CIO 综合）。
- 数据与计算：stock-data MCP（免费来源，SEC EDGAR、Yahoo 等）。
- 报告与决策记录保存在仓库内已忽略的 `.local/data/`（可用 `STOCK_AGENT_DATA_DIR` 修改），不进入 git。
- 开发调试：`scripts/dev-research.sh <claude|codex> <TICKER> [--model M]`，产物在 `.local/runs/`。
- Harness v2（当前）：`.venv/bin/python -I scripts/harness-v2.py <register|dev-eval|trials|show|verify|...>`；Researcher 会话只能经 `scripts/harness-researcher-v2.sh` 启动；设计见 [fucxxx-codex-spec/designs/harness-v2-core.md](fucxxx-codex-spec/designs/harness-v2-core.md)。v1（`scripts/harness.py`）只读保留，不再运行 `seal`／`gate`（盲测池已移交 v2）。不要原地重跑 `scripts/build-macro-panel.py`（会改变已冻结的 regime 快照）。
- 前瞻竞技场：v1 研究账 `.venv/bin/python -I scripts/harness-arena.py <daily|report>`；v2 研究账与晋级账影子轨 `.venv/bin/python -I scripts/harness-arena-v2.py <init|daily|report>`（美东收盘两小时后）。每日交易清单（v2，多 Sleeve）：`.venv/bin/python -I scripts/harness-daily.py run`，输出 `.local/runs/harness-daily-v2/<日期>/action-list.{md,json}`（只来自当前有效的 v2 晋级策略、不下单）与独立的 `research-appendix.{md,json}`（研究观察，非正式指令）；v1 清单为 `run-v1`。
- 开发路线与进度：[docs/roadmap.md](docs/roadmap.md)。旧版本完整内容见 git tag `pre-slim-20261012`。

## 目录

| 路径 | 内容 |
|---|---|
| `product/skills/` | 当前启用的研究 Skills（入口 `stock-research`） |
| `product/skills-pending/` | 待重写的旧 Skills |
| `product/mcp/server.py` 等 | stock-data MCP：数据、计算、决策记录工具 |
| `product/deterministic/` | 估值、TTM、市场/技术统计、组合指标、硬风险约束 |
| `product/harness/` | Harness：策略规格校验、时点面板、组合引擎、插件沙箱宿主、评估与对照、门槛、注册表、盲测 Gatekeeper |
| `product/arena/` | 前瞻竞技场：逐日确定性重放（官方账与影子账）、就绪判定、LLM 输入包与隔离调用、否决时序 |
| `product/daily/` | 每日交易清单 v1：可信注册表截面、晋级绑定、官方账运行、发布核对、对账与降级 |
| `product/harness_v2/` | Harness v2：引擎第 2 版（多空名额隔离、对冲检查点、MFE）、`market_state`、门槛 v2 与三层状态、v2 注册表、盲测移交、Sleeve C 影子消融 |
| `product/arena_v2/` | 竞技场 v2：持仓事件影子（`EXIT`／`REDUCE`／`PROTECT_WINNER`）、日周期、研究账、前瞻 `market_state` 三列 |
| `product/daily_v2/` | 每日清单 v2：五步信任链绑定、官方账与降级熔断（子进程写 `demotion`）、多 Sleeve 清单与对冲单核对、研究观察附录 |
| `product/mcp/live/` | MCP 工具复用的只读数据接入：SEC（companyfacts、13F、申报文本）、NASDAQ、Yahoo、Eastmoney、宏观（BLS/Treasury/Fed）、moomoo 公开新闻 |
| `product/intake/` | 持仓截图/手工输入 → PortfolioHandoff v3（`python3 -m product.intake.cli`） |
| `product/broker/tiger/` | Tiger 只读账户快照与私人券商账本（`python3 -m product.broker.tiger.cli`） |
| `product/trading_journal/` | 个人交易日志、K 线标记与交易反思 |
| `product/runtime/` | 共享 helper（hashing、schema 校验、金额、单股输入） |
| `evals/` | 历史回放、信号统计、前瞻账本；`evals/harness/`：门槛参数、注册表、股票池、策略规格与插件、冻结清单、前瞻竞技场账本（`arena/`） |
| `fucxxx-codex-spec/` | 开发资料：总设计、MVP 子设计、活动 plan、证据、handoff |
| `docs/` | 路线 `roadmap.md`、分析 `analysis/`、数据源说明 `data/`（来源准入、已知缺口、Tiger 只读边界）、历史 `history/` |
| `archive/` | 只读参考：历史规格、未完成需求、旧角色与流程文档 |

## 文档地图

| 想知道 | 看哪里 |
|---|---|
| 现在做到哪、下一步 | [fucxxx-codex-spec/handoff.md](fucxxx-codex-spec/handoff.md) |
| 路线与阶段 | [docs/roadmap.md](docs/roadmap.md)；历史路线、已停止的 Decision-First 设计与旧版本冻结记录在 [docs/history/](docs/history/) |
| 总设计与 MVP 状态 | [fucxxx-codex-spec/design.md](fucxxx-codex-spec/design.md)（§0 当前位置与 MVP 表）；子设计在 [fucxxx-codex-spec/designs/](fucxxx-codex-spec/designs/)，证据在 [evidence/](fucxxx-codex-spec/evidence/) |
| 分析与复盘 | [docs/analysis/](docs/analysis/) |
| 当前策略与证据 | [evals/replay/strategy-v2.md](evals/replay/strategy-v2.md)；检验代码快照 [evals/replay/lab/](evals/replay/lab/)；Harness 门槛与注册表 [evals/harness/](evals/harness/) |
| 前瞻记录 | [evals/forward/](evals/forward/)（节点清单 `node-watch/`） |
| 数据源准入与已知缺口 | [docs/data/](docs/data/) |
| 多模型协作开发流程（主控、研究员、审计员分工，审计轮次与暂停条件） | [docs/workflow/multi-model-dev.md](docs/workflow/multi-model-dev.md) |
| Harness v2 加固（实现 2.1：隔离、信任链、受理磁带、降级守卫） | [fucxxx-codex-spec/designs/harness-v2-hardening.md](fucxxx-codex-spec/designs/harness-v2-hardening.md) |

## 安装

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[live,server]'   # 只读 Tiger 快照另加 broker-tiger
.venv/bin/python -m unittest discover -s tests -t .              # 全量测试，应 0 失败、0 错误
```

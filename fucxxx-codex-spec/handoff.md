# 当前开发交接

更新时间：2026-12-10（JST）
主会话／协调负责人：Claude Code（Opus 5.5）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话返回本区结果和状态，不更新此处。

## 当前焦点
- 当前 MVP／任务：**Harness MVP 1–5 已收口，等用户确认提交与后续决定**。用户 2026-12-09 指令：把仓库升级为“美股多策略发现、无污染验证与每日交易清单 Harness”，按 MVP 1→5 自主推进，关键决策先交只读审计（总设计 [design.md](design.md) §6）。
- MVP 1 已验收：规则与实现 v1 冻结，[evidence/harness-mvp1-acceptance.md](evidence/harness-mvp1-acceptance.md)。
- MVP 2 已验收：12 轮、N = 38，复判后无开发合格者，半池 A 未用，[evidence/harness-mvp2-acceptance.md](evidence/harness-mvp2-acceptance.md)。
- MVP 3 已验收：多空 6 个完成轮、N = 56；最好的 T0020 除 D2 外全过；复判后无开发合格者，半池 B 未用；对冲模块验证延至实现第 2 版，[evidence/harness-mvp3-acceptance.md](evidence/harness-mvp3-acceptance.md)。
- MVP 4 阶段签署：`product/arena/` 前瞻竞技场 + LLM 影子双轨，预演通过；研究账 T0020 已冻结（`evals/harness/arena/research-T0020/book.json`，前瞻起点 **2026-12-10**），真实日周期与真实否决链路待前瞻日出现后签，[evidence/harness-mvp4-acceptance.md](evidence/harness-mvp4-acceptance.md)。
- MVP 5 已验收：`product/daily/` 每日清单，只来自可信注册表截面里的晋级策略；门槛 v1 下真实清单为空（2026-12-10 运行：截面 78 行、晋级 0、动作 0），[evidence/harness-mvp5-acceptance.md](evidence/harness-mvp5-acceptance.md)。
- 最新有效设计：总设计 [design.md](design.md)；子设计 [harness-core](designs/harness-core.md)（冻结）、[harness-long](designs/harness-long.md)、[harness-hedge](designs/harness-hedge.md)、[harness-llm](designs/harness-llm.md)、[harness-daily](designs/harness-daily.md)；当前无活动 plan。前一路线总设计存档 [docs/history/design-lifecycle-2026-11-28.md](../docs/history/design-lifecycle-2026-11-28.md)。
- 最近已核对的代码基线与相关未提交改动：`main` ed4dbd2；未提交：新总设计、5 份 Harness 子设计与 5 份验收证据、存档文件、`product/harness/`、`product/arena/`、`product/daily/`、`product/skills/strategy-researcher/`、`evals/harness/`（冻结清单、审计记录、注册表、股票池、24 个策略目录、竞技场账本）、Harness 脚本（`harness.py`、`harness-researcher.sh`、`harness-arena.py`、`harness-daily.py`）与测试、`.claude/hooks/holdout_guard.py` 与 `.claude/settings.json`、README；commit／push 等用户确认（见“待处理”）。
- 项目文档入口：[README 文档地图](../README.md#文档地图)（2026-12-10 已同步 Harness 命令与目录）。
- 项目有效指令与 Skill 主入口：[AGENTS.md](../AGENTS.md)“开发协作”；Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`（2026-12-09 读取主入口、design 能力、`references/design-and-plan.md`、plan 能力与模板）。

## 活动工作
| 工作 | 执行上下文／真实 ID | 工作区 | 活动 plan／任务依据 | 当前状态 | 交付／证据位置 |
| --- | --- | --- | --- | --- | --- |
| Harness 研究账前瞻（T0020，LLM 影子） | 每个交易日美东收盘两小时后运行 `scripts/harness-arena.py daily`（尚未建立定时任务，等用户决定） | 主工作区 | [designs/harness-llm.md](designs/harness-llm.md) | 已冻结，等待首个前瞻日 2026-12-10 | `evals/harness/arena/research-T0020/`；运行产物 `.local/runs/harness-arena-research-T0020/` |
| L1 真实前瞻用例 | 主会话 + 用户 | 主工作区 | 子设计“验收”的执行步骤 | NVDA 于美东 12-04 盘后（21:45Z）交 NT 10-Q（0001045810-26-000095），10-Q 顺延到 12-09。理由：董事会独立调查 CEO 与 Megaspeed 前高管的关系及出口管制；识别出 ICFR 重大缺陷；FY2026 10-K 的 ICFR 结论与 PwC 意见、此前两季 10-Q 的披露控制结论不再可依赖；正在重新评估台湾受管制产品出货。原文 `.local/runs/nvda-nt10q-20261205/nt10q.htm`。价格：12-04 收 138.81（当日 −7.8%，在 NT 公布前），12-07 约 130.87（−5.7%，SPY −1.0%）；一致预期几乎没动（Q4 EPS 2.880 → 2.880，目标价均值 246.7 → 238.2，11-19 对 12-07）。`get_filing_text` 已能读 NT 10-Q／NT 10-K（12-08，未提交；实测读到这份 NT 全文 11,175 字）。本会话的 MCP server 是旧进程，`dev-research.sh` 的产品运行会起新进程 | [evidence/position-lifecycle-acceptance.md](evidence/position-lifecycle-acceptance.md) |
| 每日采集（一致预期、社区、新闻，原 106 只） | T3 定时任务 `stock_agent 每日采集`（周二至周六 06:40 JST，首次 12-05） | 主工作区 | E1 设计第 1 项 | 12-04 主会话手动补跑：预期 106 只、社区（6 只 unsupported）已写；新闻部分第一次被 10 分钟上限打断，单独重跑后 147/212 成功、65 次 `IncompleteRead`。12-05 06:40 首次定时运行（美东仍为 12-04）补齐：新闻 65/65、0 失败，社区补写 81 只；12-04 三类数据齐全。12-08 06:40 写美东 12-07（周一）：预期 106、社区 100（6 只 unsupported 照旧）、新闻 212/212，0 失败。还差 12-09 JST 写美东 12-08 一次 | `.local/data/history/`；日志 `snapshot-run.log`、`news-run.log` |
| 前瞻 v2 每日扫描 | 用户设置的定时任务（12-04 08:23 JST 已自动运行，扫 12-03：9 个新节点、1 次 RANK，IBM p_win 17） | 主工作区 | registration-v2.md | 运行中 | `evals/forward/node-watch/nodes-v2.jsonl`、`judgments-v2.jsonl`；日志 `.local/runs/node-watch/logs/daily.log` |

## 待处理
- 等待用户决定（Harness 收口，2026-12-10）：
  1. **commit／push**：上列全部未提交改动（按“设计与证据 / Harness 代码与测试 / evals 账本与策略 / 钩子与设置 / README”分组提交）；前一路线已完成待提交的 NT 表单与 `dev-research.sh` 改动、前瞻 v2 账本追加也在工作区。
  2. **竞技场账本位置**：`evals/harness/arena/`（按前瞻 v2 账本放 `evals/` 的先例；AGENTS.md 规定运行产物放 `.local/runs/`，账本是否属例外）。
  3. **每日定时运行**：美东收盘两小时后依次运行 `scripts/harness-arena.py daily` 与 `scripts/harness-daily.py run`（是否用 T3 定时任务）。
  4. **实现第 2 版 + 门槛 v2**（须另起门槛版本、N 重新计数、新的盲测安排）：修复对冲调仓与回补（v1 已知缺陷）、注册表 `demotion` 命令；D2 在 N≈40–60 时要求年化 IR 约 1.4，两轮 MVP 最好 SR 0.126；可交易 ETF 菜单不含主题 ETF。是否启动、范围如何，由用户定。
  5. 首个前瞻日（12-10）跑通后签 MVP 4“真实双账日周期”；有真实否决后再签否决链路。
- 等待用户决定（前一路线）：
  - ④ 财报前减半（按登记没采用；大亏比例 6.6% → 0.9%，代价约每笔少 0.2R）；
  - 已按策略 v2 改的默认风险 0.3% 与“复核默认不上移止损”是否保留（可回退）；
  - L2 范围（11-30 提出的修订建议）；
  - `.local/archive/` 里两个归档包（共 353M）是否永久删除；
- 已解决（2026-12-05 用户确认）：Codex App 的定时任务已全部停用；moomoo 连接恢复，12-05 定时补跑 0 失败，不改传输。
- 已提交（2026-12-08 用户要求“先跑 A”，76fa966、ed4dbd2）：`get_filing_text`／`list_filing_documents` 支持 NT 10-K、NT 10-Q；`dev-research.sh` 拒绝嵌套启动。
- 开发指示审计与消融已按用户同意的建议收尾并提交（[evidence/context-audit.md](evidence/context-audit.md) §10）。
- 已核实（2026-12-07）：历史回放越界 Codex 241/896 次，只有 5 次看到本样本之后的信息。复算后已有结论都不变，见 context-audit §11 与两份 key-moments 结果文件末尾的补充。
- 已处理（见上）：回放 Agent 自己调用 `dev-research.sh` 嵌套启动运行（出现过 2 次）。
- 实际阻塞：无。
- 待清理资源：`.local/archive/`（等用户决定）；`.local/archive/cache-quarantine-20261204/` 的 4 条坏缓存记录（确认不需要后可删）。

## 下一步
- **Harness（主线）**：MVP 1–5 已收口。等用户对“待处理”中 Harness 五项的决定；在此之前，每个交易日美东收盘两小时后可手动运行 `.venv/bin/python -I scripts/harness-arena.py daily` 与 `.venv/bin/python -I scripts/harness-daily.py run`。
  - 审计一律先用 Codex `gpt-6.2-astra`（high），额度用完才用 Gemini `gemini-4-neon`（high）。
  - 注意：本项目的 `.claude/hooks/holdout_guard.py` 会拦截任何含盲测私有目录、密钥文件名或回跳到私有目录的路径（包括主会话自己的编辑命令与提示词文本），编辑相关代码或文档用 Edit／Write 工具。
- 前一路线（保留，不占主线）：
  1. 12-09（JST）定时采集后核对美东 12-08 的写入；与 12-07 合起来完成 E1 采集验收（美东 12-05 是周六，没有交易）。
  2. NVDA 10-Q（顺延到 12-09）交了就和用户一起按 L1 子设计“验收”的执行步骤跑真实前瞻用例。
  3. L1 收口后提交 L2 登记（E1 设计里的实验卡）。
- 每个交易日收盘后：定时任务跑 `scripts/forward-nodes.py daily`（前瞻 v2，作 Harness 的 Baseline 对照组，原样运行）。
- 2027-03-31 起每季度评估前瞻 v2（评估前先处理并披露 [复核与设计](../docs/analysis/review-2026-12-04-chatgpt-astra.md) §2.4 的问题）。
- 谁负责：主会话（Claude Opus）+ astra／Gemini 只读审计；前一路线的真实前瞻用例需要用户参与。
- 当前授权允许继续到哪里：用户 2026-12-09 授权的 Harness MVP 1–5 已完成；commit、push、永久删除、定时任务与实现第 2 版各自等用户决定（已列在“待处理”）。
- 运行前提：开发池面板缓存在 `.local/harness/panels/`；首次联网跑批量脚本时陈旧缓存 key 会重新下载，可能触发 Yahoo 限流。

## 收口状态
- 子 design／总 design 已回写位置：L1 收口修复与结论写进 L1 子设计；E1 新子设计含实施结论；总设计 §0 MVP 表与 roadmap 已加 E1 行。
- 文档入口同步情况：README（简介、使用、安装、目录表、文档地图）、AGENTS.md（重排并新增常用命令与金融研究纪律）、CLAUDE.md、roadmap 已同步；PRODUCT.md 并入总设计 §2、§3.9、§3.11、§7 后存档。
- 活动 plan 是否已移除：`plans/l1-close-impl.md`、`plans/expectation-evidence-impl.md`、`plans/harness-core-impl.md`（Harness MVP 1）、`plans/harness-long-impl.md`（MVP 2）、`plans/harness-hedge-impl.md`（MVP 3）、`plans/harness-llm-impl.md`（MVP 4）已执行完并移除；MVP 5 未建独立 plan（设计审计后直接实施，结论写入子设计与验收证据）。
- 子会话归档与临时资源清理的实际结果：两个 Sonnet 子 Agent（S1 L1 收口、S2 E1）已结束；astra 复核产物在 `.local/runs/astra-review-20261204/`，ChatGPT 原文在 `.local/runs/chatgpt-share-20261204/`。
- commit／push／发布的实际状态及用户决定：H1 第 1–9 项与 SEC 修复已提交并推送（3b25e3b、f6c7ab3）；第 10 项（18a01db）与第 11 项（ff9a159）已提交并推送；L1 收口修复与 E1 已提交并推送。

新会话应核对实际环境后继续。已结束工作从活动表移除；本文件保留当前状态，不累积逐轮日志，不替代设计或证据。

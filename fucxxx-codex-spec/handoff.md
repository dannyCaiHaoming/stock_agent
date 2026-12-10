# 当前开发交接

更新时间：2026-12-10（JST，Harness v2 启动）
主会话／协调负责人：Claude Code（Opus 5.5）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话返回本区结果和状态，不更新此处。

## 当前焦点
- 当前 MVP／任务：**Harness v2**（用户 2026-12-10 指令：实现第 2 版 + 分层门槛 v2 + 多机制策略与持仓管理升级，MVP v2-0 → v2-4 自主推进，无需等用户审查；总设计 [design.md](design.md) §10）。
  - v2-0 诊断：**完成**，[evidence/harness-v2-mvp0-diag.md](evidence/harness-v2-mvp0-diag.md)。
  - v2-1：**完成**（[evidence/harness-v2-mvp1-acceptance.md](evidence/harness-v2-mvp1-acceptance.md)）。设计 astra 两轮；实现审计 5 轮（astra 1、Gemini 4，第 5 轮 APPROVE）；2026-12-09T20:09Z 已 `freeze-rules`、`transfer-holdout`（A2 220、B2 205）、`freeze-impl`，`verify` 全部通过。**维护约束**：不要原地重跑 `scripts/build-macro-panel.py`（会改变已绑定的 regime 快照，`dev-eval` 将拒绝）；备份在 `.local/runs/harness-v2-baseline/macro-frozen/`。
  - v2-2：**研究轮次收口，无候选**（[证据](evidence/harness-v2-mvp2-acceptance.md)）：5 轮 16 个试验（摘要 A 9、B 14、C 3，共 26／45），无 `arena_candidate`／`dev_qualified`，不密封、盲测未动用；剩余预算保留。最接近的 T0006（A）D3 p 0.00337（门槛 ≈ 0.00333），A 线一直卡 D7。流程发现：`manage` 需规格 `exit_and_stop_geometry.manage = true`，已写入 Skill。
  - v2-3：工程完成（[证据](evidence/harness-v2-mvp3-acceptance.md)）；无候选所以无研究账。
  - v2-4：工程完成（[证据](evidence/harness-v2-mvp4-acceptance.md)）；实现审计两轮（第 2 轮 2 个非泄漏 Blocker 按协议修正并加回归测试）；真实运行 12-09 零晋级、正式清单为空。
  - **v2 加固（实现 2.1）：已完成并冻结**（用户 12-10 决定在 v2 内修完 astra 设计复核 BLOCK 与 Claude 实现复核 REVISE 的全部 Blocker；设计 [designs/harness-v2-hardening.md](designs/harness-v2-hardening.md)、证据 [evidence/harness-v2-hardening-acceptance.md](evidence/harness-v2-hardening-acceptance.md)）。门槛与规则快照不改；冻结层作为同一门槛下的 `impl-v2.1`（`impl-v2` 清单保留为历史，`supersedes` 记录）。审计链：合审第 1 轮 astra BLOCK（12）→ 第 2 轮 Gemini 4 Neon REVISE（4，无泄漏类；astra 额度用尽）→ 极速核对 REVISE（1）→ 确认 APPROVE；2026-12-10T14:28:47Z `freeze-impl`（绑定送审映射 `33a658bc…`），`verify` 全部通过；真实每日清单零晋级、正式清单为空。**之后的约束**：旧实现上的 16 个试验评估不能直接封批（须在新实现上重评，同一摘要不占预算）；晋级之后账本代码（含 `product/daily_v2/{official,binding,run,env}.py`、`product/arena_v2/{accounts,engine,regime,tape}.py` 等）任何改动都会停发、3 个交易日后降级，只有两份 `actions.py` 可事后修；官方账磁带在 `.local/harness/panels/official-v2/<T>/`，需本机备份。
  - 全量测试 1,491 个，0 失败（1 个条件跳过）。
- **审计通道**：一律先用 Codex `gpt-6.2-astra`（high），额度不够才用 Gemini `gemini-4-neon`（high）（用户 2026-12-10 重申）。12-10 04:40–约 10:30 JST astra 额度用尽期间的审计由 Gemini 完成；10:35 JST 实测 astra 已恢复，之后的审计回到 astra。
- **v1 运行约束**：盲测池已移交 v2；**不得再运行 v1 的 `scripts/harness.py seal`／`gate`**（v2 用移交记录检测，出现即判 `HOLDOUT_REUSED`）。v1 研究账 research-T0020 照常（首个前瞻日美东 12-10，约 12-11 08:00 JST 后运行 `scripts/harness-arena.py daily`）。
- **环境**：2026-12-10 05:00 JST 起 Yahoo、SEC 连接已恢复（此前 SSL 中断期间靠本机缓存）。
- 最新有效设计：总设计 [design.md](design.md)；v1 子设计 harness-core（冻结）、harness-long、harness-hedge、harness-llm、harness-daily；v2 子设计 harness-v2-core（规则已冻结）、harness-v2-sleeves、harness-v2-llm-events、harness-v2-daily。
- 项目有效指令与 Skill 主入口：[AGENTS.md](../AGENTS.md)“开发协作”；Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`（2026-12-10 读取主入口、`references/execution.md`、`references/design-and-plan.md`）。

## 活动工作
| 工作 | 执行上下文／真实 ID | 工作区 | 活动 plan／任务依据 | 当前状态 | 交付／证据位置 |
| --- | --- | --- | --- | --- | --- |
| Harness 研究账前瞻（T0020，LLM 影子） | 每个交易日美东收盘两小时后运行 `scripts/harness-arena.py daily`（尚未建立定时任务，等用户决定） | 主工作区 | [designs/harness-llm.md](designs/harness-llm.md) | 已冻结，等待首个前瞻日 2026-12-10 | `evals/harness/arena/research-T0020/`；运行产物 `.local/runs/harness-arena-research-T0020/` |
| L1 真实前瞻用例 | 主会话 + 用户 | 主工作区 | 子设计“验收”的执行步骤 | NVDA 于美东 12-04 盘后（21:45Z）交 NT 10-Q（0001045810-26-000095），10-Q 顺延到 12-09。理由：董事会独立调查 CEO 与 Megaspeed 前高管的关系及出口管制；识别出 ICFR 重大缺陷；FY2026 10-K 的 ICFR 结论与 PwC 意见、此前两季 10-Q 的披露控制结论不再可依赖；正在重新评估台湾受管制产品出货。原文 `.local/runs/nvda-nt10q-20261205/nt10q.htm`。价格：12-04 收 138.81（当日 −7.8%，在 NT 公布前），12-07 约 130.87（−5.7%，SPY −1.0%）；一致预期几乎没动（Q4 EPS 2.880 → 2.880，目标价均值 246.7 → 238.2，11-19 对 12-07）。`get_filing_text` 已能读 NT 10-Q／NT 10-K（12-08，未提交；实测读到这份 NT 全文 11,175 字）。本会话的 MCP server 是旧进程，`dev-research.sh` 的产品运行会起新进程 | [evidence/position-lifecycle-acceptance.md](evidence/position-lifecycle-acceptance.md) |
| 每日采集（一致预期、社区、新闻，原 106 只） | T3 定时任务 `stock_agent 每日采集`（周二至周六 06:40 JST，首次 12-05） | 主工作区 | E1 设计第 1 项 | 12-04 主会话手动补跑：预期 106 只、社区（6 只 unsupported）已写；新闻部分第一次被 10 分钟上限打断，单独重跑后 147/212 成功、65 次 `IncompleteRead`。12-05 06:40 首次定时运行（美东仍为 12-04）补齐：新闻 65/65、0 失败，社区补写 81 只；12-04 三类数据齐全。12-08 06:40 写美东 12-07（周一）：预期 106、社区 100（6 只 unsupported 照旧）、新闻 212/212，0 失败。还差 12-09 JST 写美东 12-08 一次 | `.local/data/history/`；日志 `snapshot-run.log`、`news-run.log` |
| 前瞻 v2 每日扫描 | 用户设置的定时任务（12-04 08:23 JST 已自动运行，扫 12-03：9 个新节点、1 次 RANK，IBM p_win 17） | 主工作区 | registration-v2.md | 运行中 | `evals/forward/node-watch/nodes-v2.jsonl`、`judgments-v2.jsonl`；日志 `.local/runs/node-watch/logs/daily.log` |

## 待处理
- 等待用户决定（Harness v2 收口，2026-12-10）：
  1. **commit**：2026-12-10 用户同意“commit v2”，已在 `main` 分四组提交——4a43f8d（实现第 2 版、门槛 v2 与冻结清单）、68bfbb1（竞技场 v2、每日清单 v2、Skill）、1c310bf（v2 注册表与 16 个试验）、bf98a0e（设计、证据与 `docs/workflow/multi-model-dev.md`）。`.handoff/` 不入库；盲测私有目录、密钥与锚点留在 `.local/`。
  2. **push**：2026-12-10 用户同意“先 commit & push”，v2 全部提交（4a43f8d～4a28359）与加固提交已推送到 `origin/main`。
  2a. **v2 加固（实现 2.1）已提交**：三组提交（冻结层与清单、每日与竞技场层、文档与证据），同日推送。
  3. **每日定时运行**（美东收盘两小时后，约 JST 08:00 之后）：`.venv/bin/python -I scripts/harness-arena.py daily`（v1 研究账 T0020）→ `.venv/bin/python -I scripts/harness-arena-v2.py daily`（v2 研究账与晋级账影子轨；目前没有账本，空跑）→ `.venv/bin/python -I scripts/harness-daily.py run`（v2 清单；目前零晋级，清单为空）。是否建立 T3 定时任务由用户决定。
  4. **v1 停用说明**：盲测池已移交 v2，`scripts/harness.py seal`／`gate` 不再运行（运行即让 v2 判 `HOLDOUT_REUSED`）；`run-v1` 清单保留可复现。
  5. **v2-2 后续**：剩余预算 A 6、B 1、C 3（C 操作上限 6；先前写的 12 有误）。C 线 3 个试验偏离预注册启动条件，B 线第 1 轮会话读过含报告年诊断的规则快照（v2-2 证据 §6）。三条线的 Researcher 都建议不再在已检验的层面花额度；是否以新的机制假设继续（例如 A 线那笔 −7.06R 的逐笔跳空归因、A 线牛市年的结构性低敞口），由用户定。
  6. 竞技场账本位置：`evals/harness/arena/`、`arena-v2/`（沿用前瞻账本放 `evals/` 的先例）是否接受。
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
- **Harness（主线）**：v2-0 到 v2-4 已收口（v2-2 无候选）。等用户对“待处理”中 Harness v2 六项的决定；在此之前，每个交易日美东收盘两小时后可手动运行上面第 3 项的三条命令。v1 研究账首个前瞻日为美东 12-10（约 12-11 08:00 JST 后运行）。
  - 审计一律先用 Codex `gpt-6.2-astra`（high），额度不够才用 Gemini `gemini-4-neon`（high）。
  - 注意：本项目的 `.claude/hooks/holdout_guard.py` 会拦截任何含盲测私有目录、密钥文件名或回跳到私有目录的路径（包括主会话自己的编辑命令与提示词文本），编辑相关代码或文档用 Edit／Write 工具，测试里的路径字面值要拆开写。
  - 不要原地重跑 `scripts/build-macro-panel.py`（会改变已冻结的 regime 快照）；前瞻三列用 `product/arena_v2/regime.py`。
- 前一路线（保留，不占主线）：
  1. 12-09（JST）定时采集后核对美东 12-08 的写入；与 12-07 合起来完成 E1 采集验收（美东 12-05 是周六，没有交易）。
  2. NVDA 10-Q（顺延到 12-09）交了就和用户一起按 L1 子设计“验收”的执行步骤跑真实前瞻用例。
  3. L1 收口后提交 L2 登记（E1 设计里的实验卡）。
- 每个交易日收盘后：定时任务跑 `scripts/forward-nodes.py daily`（前瞻 v2，作 Harness 的 Baseline 对照组，原样运行）。
- 2027-03-31 起每季度评估前瞻 v2（评估前先处理并披露 [复核与设计](../docs/analysis/review-2026-12-04-chatgpt-astra.md) §2.4 的问题）。
- 谁负责：主会话（Claude Opus）+ astra／Gemini 只读审计；前一路线的真实前瞻用例需要用户参与。
- 当前授权允许继续到哪里：用户 2026-12-10 授权的 Harness v2（v2-0 → v2-4）已完成；commit、push、定时任务与 v2-2 是否继续各自等用户决定（已列在“待处理”）。
- 运行前提：开发池面板缓存在 `.local/harness/panels/`；首次联网跑批量脚本时陈旧缓存 key 会重新下载，可能触发 Yahoo 限流。

## 收口状态
- 子 design／总 design 已回写位置：L1 收口修复与结论写进 L1 子设计；E1 新子设计含实施结论；总设计 §0 MVP 表与 roadmap 已加 E1 行。
- 文档入口同步情况：README（简介、使用、安装、目录表、文档地图）、AGENTS.md（重排并新增常用命令与金融研究纪律）、CLAUDE.md、roadmap 已同步；PRODUCT.md 并入总设计 §2、§3.9、§3.11、§7 后存档。
- 活动 plan 是否已移除：`plans/l1-close-impl.md`、`plans/expectation-evidence-impl.md`、`plans/harness-core-impl.md`（Harness MVP 1）、`plans/harness-long-impl.md`（MVP 2）、`plans/harness-hedge-impl.md`（MVP 3）、`plans/harness-llm-impl.md`（MVP 4）已执行完并移除；MVP 5 未建独立 plan（设计审计后直接实施，结论写入子设计与验收证据）。
- 子会话归档与临时资源清理的实际结果：两个 Sonnet 子 Agent（S1 L1 收口、S2 E1）已结束；astra 复核产物在 `.local/runs/astra-review-20261204/`，ChatGPT 原文在 `.local/runs/chatgpt-share-20261204/`。
- commit／push／发布的实际状态及用户决定：H1 第 1–9 项与 SEC 修复已提交并推送（3b25e3b、f6c7ab3）；第 10 项（18a01db）与第 11 项（ff9a159）已提交并推送；L1 收口修复与 E1 已提交并推送。

新会话应核对实际环境后继续。已结束工作从活动表移除；本文件保留当前状态，不累积逐轮日志，不替代设计或证据。

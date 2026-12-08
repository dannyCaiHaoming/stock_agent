# 当前开发交接

更新时间：2026-12-08（JST）
主会话／协调负责人：Claude Code（Opus 5.5）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话返回本区结果和状态，不更新此处。

## 当前焦点
- 当前 MVP／任务：L1 收口修复（[designs/position-lifecycle.md](designs/position-lifecycle.md)“L1 收口修复”）与 E1 预期变化证据（[designs/expectation-evidence.md](designs/expectation-evidence.md)）已实现、离线验收通过；之后是 L1 真实前瞻用例（同一子设计“验收”的新执行步骤）。依据：[ChatGPT 与 astra 复核](../docs/analysis/review-2026-12-04-chatgpt-astra.md)，用户 2026-12-04 选择了 §5 的全部推荐项。前瞻 v2 每日扫描在运行。
- 核心目标：用户用一笔真实机会走完“计划 → 公开事件 → 复核 → 结算”，结算可手算。
- 当前环节：L1 收口修复与 E1 已提交并推送（用户 2026-12-04 同意）；采集恢复待连续两个交易日确认；L1 等待 NVDA 的 Q3 10-Q（12-04 已交 NT 10-Q，顺延到 12-09）。
- 最新有效设计与活动 plan：总设计 [design.md](design.md)（§0 当前位置与 MVP 表）；无活动 plan。
- 最近已核对的代码基线与相关未提交改动：`main` ff9a159（已推送）；L1 收口修复与 E1 已提交并推送，全量测试 1,154 个 0 失败；无相关未提交改动。
- 项目文档入口：[README 文档地图](../README.md#文档地图)。
- 项目有效指令与 Skill 主入口：[AGENTS.md](../AGENTS.md)“开发协作”（2026-12-07 用户决定保留采用声明，其余根指示按消融结果精简）；Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`。仓库规则在 `tests/test_repo_rules.py`。
- Skill 包根与已核实的阶段能力入口：`~/.claude/skills/`（同包根：`fucxxx-codex-spec-design`、`-plan`、`-init`）。2026-12-04 实际读取主入口、`references/closeout.md`、`references/design-and-plan.md` 与四份模板。Codex 侧 `~/.codex/skills/` 本次未核实。

## 活动工作
| 工作 | 执行上下文／真实 ID | 工作区 | 活动 plan／任务依据 | 当前状态 | 交付／证据位置 |
| --- | --- | --- | --- | --- | --- |
| L1 真实前瞻用例 | 主会话 + 用户 | 主工作区 | 子设计“验收”的执行步骤 | NVDA 于美东 12-04 盘后（21:45Z）交 NT 10-Q（0001045810-26-000095），10-Q 顺延到 12-09。理由：董事会独立调查 CEO 与 Megaspeed 前高管的关系及出口管制；识别出 ICFR 重大缺陷；FY2026 10-K 的 ICFR 结论与 PwC 意见、此前两季 10-Q 的披露控制结论不再可依赖；正在重新评估台湾受管制产品出货。原文 `.local/runs/nvda-nt10q-20261205/nt10q.htm`。价格：12-04 收 138.81（当日 −7.8%，在 NT 公布前），12-07 约 130.87（−5.7%，SPY −1.0%）；一致预期几乎没动（Q4 EPS 2.880 → 2.880，目标价均值 246.7 → 238.2，11-19 对 12-07）。`get_filing_text` 已能读 NT 10-Q／NT 10-K（12-08，未提交；实测读到这份 NT 全文 11,175 字）。本会话的 MCP server 是旧进程，`dev-research.sh` 的产品运行会起新进程 | [evidence/position-lifecycle-acceptance.md](evidence/position-lifecycle-acceptance.md) |
| 每日采集（一致预期、社区、新闻，原 106 只） | T3 定时任务 `stock_agent 每日采集`（周二至周六 06:40 JST，首次 12-05） | 主工作区 | E1 设计第 1 项 | 12-04 主会话手动补跑：预期 106 只、社区（6 只 unsupported）已写；新闻部分第一次被 10 分钟上限打断，单独重跑后 147/212 成功、65 次 `IncompleteRead`。12-05 06:40 首次定时运行（美东仍为 12-04）补齐：新闻 65/65、0 失败，社区补写 81 只；12-04 三类数据齐全。12-08 06:40 写美东 12-07（周一）：预期 106、社区 100（6 只 unsupported 照旧）、新闻 212/212，0 失败。还差 12-09 JST 写美东 12-08 一次 | `.local/data/history/`；日志 `snapshot-run.log`、`news-run.log` |
| 前瞻 v2 每日扫描 | 用户设置的定时任务（12-04 08:23 JST 已自动运行，扫 12-03：9 个新节点、1 次 RANK，IBM p_win 17） | 主工作区 | registration-v2.md | 运行中 | `evals/forward/node-watch/nodes-v2.jsonl`、`judgments-v2.jsonl`；日志 `.local/runs/node-watch/logs/daily.log` |

## 待处理
- 等待用户决定：
  - ④ 财报前减半（按登记没采用；大亏比例 6.6% → 0.9%，代价约每笔少 0.2R）；
  - 已按策略 v2 改的默认风险 0.3% 与“复核默认不上移止损”是否保留（可回退）；
  - L2 范围（11-30 提出的修订建议）；
  - `.local/archive/` 里两个归档包（共 353M）是否永久删除；
- 已解决（2026-12-05 用户确认）：Codex App 的定时任务已全部停用；moomoo 连接恢复，12-05 定时补跑 0 失败，不改传输。
- 已完成、待提交（2026-12-08 用户要求“先跑 A”）：`get_filing_text`／`list_filing_documents` 支持 NT 10-K、NT 10-Q（含 /A），NT 表单固定读全文（`sec_client.DOCUMENT_FORMS`，测试 `tests/test_filing_text_nt.py`）；`dev-research.sh` 导出 `STOCK_AGENT_DEV_RUN`，在产品运行里再启动本脚本会以 `NESTED_RUN_REFUSED` 退出 4、不建运行目录。全量测试 1,177 个 0 失败。前瞻 v2 账本追加已提交（d093c21）。
- 开发指示审计与消融已按用户同意的建议收尾并提交（[evidence/context-audit.md](evidence/context-audit.md) §10）。
- 已核实（2026-12-07）：历史回放越界 Codex 241/896 次，只有 5 次看到本样本之后的信息。复算后已有结论都不变，见 context-audit §11 与两份 key-moments 结果文件末尾的补充。
- 已处理（见上）：回放 Agent 自己调用 `dev-research.sh` 嵌套启动运行（出现过 2 次）。
- 实际阻塞：无。
- 待清理资源：`.local/archive/`（等用户决定）；`.local/archive/cache-quarantine-20261204/` 的 4 条坏缓存记录（确认不需要后可删）。

## 下一步
- 下一项具体动作及前提：
  1. 12-09（JST）定时采集后核对美东 12-08 的写入；与 12-07 合起来完成 E1 采集验收（美东 12-05 是周六，没有交易）。
  2. 美东 12-09 前查 NVDA 的 10-Q（NT 10-Q 本身就是一次公开事件，可先和用户讨论是否据此重看 11-28 的 wait）；交了就和用户一起按子设计“验收”的新执行步骤（账本显式传递）跑真实前瞻用例，计划时用 `earnings_follow_levels` 的 `entry_window`、`size_trade_plan` 的 `entry_high`，涉及预期时用 `get_estimate_change`（这一次也就是 E1 的产品验收）。先重新核算 L1 调用余量。回填验收记录后 L1 收口。
  3. L1 收口后提交 L2 登记（E1 设计里的实验卡）。
- 每个交易日收盘后：定时任务跑 `scripts/forward-nodes.py daily`。留意第一次出现的 S1a 是否进了 A 账，CAUSE、HOLD、MARKET 是否第一次触发。
- 2027-03-31 起每季度评估前瞻 v2：⑥突破概率排序、③持有中跌破、A 账成绩。评估前先处理并披露 astra 指出的问题（[复核与设计](../docs/analysis/review-2026-12-04-chatgpt-astra.md) §2.4）：12-01 两个概率晚于模拟入场；基础资料包的 8-K 截止为当天 23:59（可能含盘后）；B 账成员未与有效预测取交集；调用计数按逻辑调用。改冻结输入或判据就另起版本。
- 谁负责：主会话；真实前瞻用例需要用户参与。
- 当前授权允许继续到哪里：只读查询与前瞻扫描可以直接做；commit、push 与永久删除各自等用户决定。
- 运行前提：首次联网跑批量脚本（score-*、build-*、关键时刻）时，约 4,100 个陈旧缓存 key 会各重新下载一次补末日行，可能触发 Yahoo 限流。检验脚本按 `.local/runs/<实验>/` 的路径写，仓库内快照在 `evals/replay/lab/`，重跑前复制回去。

## 收口状态
- 子 design／总 design 已回写位置：L1 收口修复与结论写进 L1 子设计；E1 新子设计含实施结论；总设计 §0 MVP 表与 roadmap 已加 E1 行。
- 文档入口同步情况：README（简介、使用、安装、目录表、文档地图）、AGENTS.md（重排并新增常用命令与金融研究纪律）、CLAUDE.md、roadmap 已同步；PRODUCT.md 并入总设计 §2、§3.9、§3.11、§7 后存档。
- 活动 plan 是否已移除：`plans/l1-close-impl.md`、`plans/expectation-evidence-impl.md` 已执行完、结论已回写设计，已移除。
- 子会话归档与临时资源清理的实际结果：两个 Sonnet 子 Agent（S1 L1 收口、S2 E1）已结束；astra 复核产物在 `.local/runs/astra-review-20261204/`，ChatGPT 原文在 `.local/runs/chatgpt-share-20261204/`。
- commit／push／发布的实际状态及用户决定：H1 第 1–9 项与 SEC 修复已提交并推送（3b25e3b、f6c7ab3）；第 10 项（18a01db）与第 11 项（ff9a159）已提交并推送；L1 收口修复与 E1 已提交并推送。

新会话应核对实际环境后继续。已结束工作从活动表移除；本文件保留当前状态，不累积逐轮日志，不替代设计或证据。

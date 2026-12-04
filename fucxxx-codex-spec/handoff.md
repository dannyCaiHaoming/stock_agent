# 当前开发交接

更新时间：2026-12-04（JST）
主会话／协调负责人：Claude Code（Opus 5.5）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话返回本区结果和状态，不更新此处。

## 当前焦点
- 当前 MVP／任务：L1 真实前瞻用例（[designs/position-lifecycle.md](designs/position-lifecycle.md)“验收”）；前瞻 v2 每日扫描在运行（[registration-v2.md](../evals/forward/node-watch/registration-v2.md)）。
- 核心目标：用户用一笔真实机会走完“计划 → 公开事件 → 复核 → 结算”，结算可手算。
- 当前环节：L1 等待时点（NVDA 的 Q3 10-Q）；H1 第 10、11 项已提交并推送（用户 2026-12-04 同意）。
- 最新有效设计与活动 plan：总设计 [design.md](design.md)（§0 当前位置与 MVP 表）；无活动 plan。
- 最近已核对的代码基线与相关未提交改动：`main` 含 H1 第 11 项的提交，已推送到 origin；无相关未提交改动。
- 项目文档入口：[README 文档地图](../README.md#文档地图)。
- 项目有效指令与 Skill 主入口：[AGENTS.md](../AGENTS.md)“开发协作”；Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`。
- Skill 包根与已核实的阶段能力入口：`~/.claude/skills/`（同包根：`fucxxx-codex-spec-design`、`-plan`、`-init`）。2026-12-04 实际读取主入口、`references/closeout.md`、`references/design-and-plan.md` 与四份模板。Codex 侧 `~/.codex/skills/` 本次未核实。

## 活动工作
| 工作 | 执行上下文／真实 ID | 工作区 | 活动 plan／任务依据 | 当前状态 | 交付／证据位置 |
| --- | --- | --- | --- | --- | --- |
| L1 真实前瞻用例 | 主会话 + 用户 | 主工作区 | 子设计“验收”的执行步骤 | 截至美东 12-03，NVDA 的 Q3 10-Q 未交；截止日美东 12-04（出现 NT 10-Q 则顺延到 12-09） | [evidence/position-lifecycle-acceptance.md](evidence/position-lifecycle-acceptance.md) |
| 前瞻 v2 每日扫描 | 用户设置的定时任务（12-04 08:23 JST 已自动运行，扫 12-03：9 个新节点、1 次 RANK，IBM p_win 17） | 主工作区 | registration-v2.md | 运行中 | `evals/forward/node-watch/nodes-v2.jsonl`、`judgments-v2.jsonl`；日志 `.local/runs/node-watch/logs/daily.log` |

## 待处理
- 等待用户决定：
  - ④ 财报前减半（按登记没采用；大亏比例 6.6% → 0.9%，代价约每笔少 0.2R）；
  - 已按策略 v2 改的默认风险 0.3% 与“复核默认不上移止损”是否保留（可回退）；
  - L2 范围（11-30 提出的修订建议）；
  - `.local/archive/` 里两个归档包（共 353M）是否永久删除；
  - 在 Codex App 中停用 automation `stock-agent-2`。
- 实际阻塞：无。
- 待清理资源：`.local/archive/`（等用户决定）；`.local/archive/cache-quarantine-20261204/` 的 4 条坏缓存记录（确认不需要后可删）。

## 下一步
- 下一项具体动作及前提：美东 12-04 之后查 NVDA 的 10-Q；交了就和用户一起按子设计“验收”的步骤跑真实前瞻用例，回填验收记录后 L1 收口。
- 每个交易日收盘后：定时任务跑 `scripts/forward-nodes.py daily`。留意第一次出现的 S1a 是否进了 A 账，CAUSE、HOLD、MARKET 是否第一次触发。
- 2027-03-31 起每季度评估前瞻 v2：⑥突破概率排序、③持有中跌破、A 账成绩。
- 谁负责：主会话；真实前瞻用例需要用户参与。
- 当前授权允许继续到哪里：只读查询与前瞻扫描可以直接做；commit、push 与永久删除各自等用户决定。
- 运行前提：首次联网跑批量脚本（score-*、build-*、关键时刻）时，约 4,100 个陈旧缓存 key 会各重新下载一次补末日行，可能触发 Yahoo 限流。检验脚本按 `.local/runs/<实验>/` 的路径写，仓库内快照在 `evals/replay/lab/`，重跑前复制回去。

## 收口状态
- 子 design／总 design 已回写位置：H1 第 10、11 项写在 [designs/repo-hygiene.md](designs/repo-hygiene.md)；总设计 §0、L1 子设计“返工 1–5 补充的规则”与“验收”已更新。
- 文档入口同步情况：README（简介、使用、安装、目录表、文档地图）、AGENTS.md（重排并新增常用命令与金融研究纪律）、CLAUDE.md、roadmap 已同步；PRODUCT.md 并入总设计 §2、§3.9、§3.11、§7 后存档。
- 活动 plan 是否已移除：是，`plans/` 为空。
- 子会话归档与临时资源清理的实际结果：本轮没有子会话；链接改写脚本在 `.local/runs/doc-tidy-20261204/`。
- commit／push／发布的实际状态及用户决定：H1 第 1–9 项与 SEC 修复已提交并推送（3b25e3b、f6c7ab3）；第 10 项（18a01db）与第 11 项已提交并推送。

新会话应核对实际环境后继续。已结束工作从活动表移除；本文件保留当前状态，不累积逐轮日志，不替代设计或证据。

# 当前开发交接

更新时间：2026-12-04（JST）
主会话／协调负责人：Claude Code（Opus）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话只返回结果和状态，不改本文件。
Skill 包根与阶段能力入口：Claude Code `~/.claude/skills/`，Codex `~/.codex/skills/`（2026-12-04 实际读取主入口与收口参考）。
模型分工：按 AGENTS.md（Opus 主控、Sonnet 实现、独立复查另起会话）。

## 当前焦点
- **路线**：交易计划生命周期（总设计 [docs/design-position-lifecycle-2026-11-28.md](../docs/design-position-lifecycle-2026-11-28.md)，路线 [docs/roadmap.md](../docs/roadmap.md)）。
  - L1 可用性：实现完成，三个固定用例通过；**真实前瞻用例（NVDA）未完成**。子设计 [designs/position-lifecycle.md](designs/position-lifecycle.md)，plan [plans/position-lifecycle-impl.md](plans/position-lifecycle-impl.md)。
  - L 阶段策略研究：历史检验与 MVP R1 完成（[designs/strategy-review.md](designs/strategy-review.md)），策略 v2 [evals/replay/strategy-v2.md](../evals/replay/strategy-v2.md) 没有被证实的优势；前瞻 v2 运行中（[registration-v2.md](../evals/forward/node-watch/registration-v2.md)）。各检验一览见总设计 §5.1。
- **MVP H1 工程整理与资料回补（2026-12-04）**：[designs/repo-hygiene.md](designs/repo-hygiene.md)，结论与功能核对写在该设计里。
- 已停止：Decision-First（2026-11-30，用户决定）。结论与停止时的已知问题见 [designs/decision-card.md](designs/decision-card.md)。

## 代码基线
- `main` 上 H1 的提交（2026-12-04，用户同意提交并推送，连同之前未推送的 9 个 commit 一起推送）。

## 活动工作
| 工作 | 执行上下文 | 依据 | 当前状态 | 交付／证据 |
| --- | --- | --- | --- | --- |
| H1 工程整理与产品对齐策略 v2 | 主会话 + Sonnet 子 Agent（S1–S3） | designs/repo-hygiene.md | 完成（含联网核对），plan 已移除；已提交并推送 | 设计“验证和实施结论”、evidence/repo-hygiene-online-check.md |
| L1 真实前瞻用例 | 主会话 + 用户 | plans/position-lifecycle-impl.md V | 截至美东 12-03 NVDA 的 Q3 10-Q 未交；截止美东 12-04（出现 NT 10-Q 则顺延到 12-09） | evidence/position-lifecycle-acceptance.md |
| 前瞻 v2 每日扫描 | 定时任务：12-04 08:23 JST 已自动跑过（日志 `.local/runs/node-watch/logs/daily.log`，扫 12-03，9 个新节点、1 次 RANK：IBM 给出 p_win 17）；同日 10:15 主会话手动补跑一次（0 次调用） | registration-v2.md | 运行中 | nodes-v2.jsonl、judgments-v2.jsonl |

## 阻塞
- 无。2026-12-04 凌晨本机曾短暂断网，所有 HTTPS 握手都失败，现已恢复。

## 待用户决定
- ④ 财报前减半：大亏比例从 6.6% 降到 0.9%，代价约每笔少 0.2R；按登记没采用。
- 已按最新分析对齐（H1 第 9 项，可回退）：新增“财报后跟随”模板（`earnings_follow`，带混合止损）、默认风险预算 0.3%、复核默认不上移止损。用户如要保留 11-28 的 1% 或原浮盈保护写法，改回即可。
- L2 范围（11-30 提出的修订建议）。
- `.local/archive/` 里两个归档包（共 353M）确认不再需要后，可以永久删除。
- 在 Codex App 中停用 automation `stock-agent-2`。

## 下一步
1. 美东 12-04 之后查 NVDA 的 10-Q；交了就和用户一起跑 `scripts/dev-research.sh claude NVDA --tag L1-live-plan --plan "…"`，然后：
   - 请用户复述失效条件；
   - 下一次公开事件后跑 `plan-review`；
   - 用 `score-plans.py` 结算；
   - 回填验收记录，L1 收口。
2. 每个交易日收盘后跑 `scripts/forward-nodes.py daily`。第一次运行时留意：补出的 S1a 是否进了 A 账，CAUSE、HOLD、MARKET 是否第一次触发。
3. 2027-03-31 起每季度评估前瞻 v2：⑥突破概率排序、③持有中跌破、A 账成绩。

## 注意事项
- 首次联网跑批量脚本（score-*、build-*、关键时刻）时，约 4,100 个陈旧缓存 key 会各重新下载一次补末日行（返工 5 的规则），可能触发 Yahoo 限流。
- 检验脚本按 `.local/runs/<实验>/` 的路径写；仓库内的快照在 `evals/replay/lab/`，重跑前复制回去。

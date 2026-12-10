# Harness v2 MVP v2-4 多 Sleeve 每日清单验收证据

依据：[designs/harness-v2-daily.md](../designs/harness-v2-daily.md) 第 2.1 版（§3 验收）；总设计 [design.md](../design.md) §10.3 第 3 条。
状态：**工程完成**——设计两轮审计、实现审计两轮（第 2 轮的 2 个非泄漏 Blocker 按协议修正并加回归测试）、真实运行与 v1 回归均已完成。
更新时间：2026-12-10（JST）

## 1. 审计链

| 轮次 | 审计员 | 报告 | 结论 | 处理 |
| --- | --- | --- | --- | --- |
| 设计第 1 轮 | Gemini 4 Neon（Codex 额度用尽） | `.local/runs/gemini-harness-v2-daily-r1/audit.md` | REVISE，3 个 Blocker（信任链字段、对冲语义写反、降级须走子进程） | 第 2 版全部采纳 |
| 设计第 2 轮 | Gemini 4 Neon | `.local/runs/gemini-harness-v2-daily-r2/audit.md` | REVISE，3 个非泄漏 Blocker（自动建账守卫、账本归属、规则 D 输入），写明无需第 3 轮 | 第 2.1 版并入，随实现加回归测试 |
| 实现第 1 轮 | Gemini 4 Neon | `.local/runs/gemini-harness-v2-daily-impl-r1/audit.md` | REVISE，4 个 Blocker（新开对冲腿无价、敞口漏算对冲腿、全平对账漏查离场、抓取失败阻断同夜重试） | 全部修正；`SleeveCEndToEnd` 等回归测试（撤销 B1、B2 修正时测试分别失败） |
| 实现第 2 轮（确认） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-daily-impl-r2/audit.md` | REVISE：原 4 个确认修复；2 个新的非泄漏 Blocker（单分账户异常让渲染崩溃、对冲加仓上限未分方向） | 按协议不开第 3 轮：修正并加回归测试（`AuditR2`），Advisory 全部采纳 |

## 2. 测试（§3）

`tests/test_daily_v2.py`（34，合成 v2 注册表 + 合成 XNYS 面板 + 真实 `Engine2` + 假降级进程 + 模拟时钟）：
- **端到端**：晋级 → 首次 `run` 自动建账 → 第 1 日 BUY → 第 2 日 HOLD 且对账无差异；同日重跑结果相同（含重放比对）；`content_sha256` 可复算；MD 中附录行在 `content_sha256` 之后。
- **三种输入 → 正式动作为空**：只有研究候选（附录照常列出 EXIT 差异、逐行标注、状态取自截面的 `arena_candidate`）；只有开发合格；晋级后降级。
- **隔离**：附录或晋级账 `shadow/` 变化 → 附录哈希变、正式 `content_sha256` 不变；正式 JSON 递归不含研究、附录、影子键名与标注；`action-list.md` 的附录行不含代码；研究账改名 `official-*` 不被载入；附录损坏 → `APPENDIX_FAILED`、正式清单照常写出；注册表不可信 → 不发布、附录标 `UNTRUSTED_REGISTRY`；每日模块源码不含私有目录名。
- **信任链**：有效绑定（最新年度参数、盲测公开回撤）；作废的揭晓、输入摘要不一致、`dev_eval` 实现摘要不符、未通过、承诺文件摘要不符（复算封批输入）、机制线不符、选参表哈希不符、策略文件改动——各自被排除；可信截面四例（缺失、`verify` 不通过、未锚定、核验期间被改）。
- **降级熔断**：回撤超阈值 → 写一次 `demotion`、重跑不重复写；并发已降级（`NOT_PROMOTED`）→ 幂等、不报写入失败；写入失败 → 照样排除并警示；停滞 2 日只停发、3 日降级；重放不一致或坏行 → 不触发规则 D。
- **账本守卫**：`days.jsonl` 在而删掉 `book.json` → `OFFICIAL_BOOK_MISSING`、不重建；基线日未就绪 → 不写 `book.json`；官方代码摘要或实现摘要改动 → 停发或排除；有效前缀读取（倒序、`regime` 残缺）。
- **对冲**：盘前单按 `(ETF, 腿方向)` 合并、`COVER`／`HEDGE_CLOSE` 渲染；翻向、超比例、双向基础仓、菜单外 → 停发；对账三个分支（部分减仓看开盘条目、全平后无开盘条目看离场、减仓未落实被抓到）；当日 `HEDGE_INVARIANT` → 停发。
- **Sleeve C**：C 与基础同时晋级标 `SAME_SIGNALS_AS`；基础降级后不标。

v1：`tests/test_daily.py` 全部通过（`run-v1` 保留原行为）。

## 3. 真实运行（§3 第 8 项）

2026-12-10 10:00 JST，`.venv/bin/python -I scripts/harness-daily.py run`：决策日 2026-12-09、执行日 12-10；v2 注册表可信截面 6 行（3 个假设 + 3 次开发评估）、**零晋级**，正式清单为空（属预期）；`content_sha256` `2c6daa193f15d1a207686a583b31943631528f30e923f339249d982bc6ee539c`；附录 `appendix_sha256` `edb4f5b0c32760906941983ffd13ce2747813cd32ab32a5f3d5789b51d5917f8`（0 个研究账）。产物 `.local/runs/harness-daily-v2/2026-12-09/`。

`run-v1` 回归：v1 注册表 78 行、零晋级，`content_sha256` `c109e23b…`。

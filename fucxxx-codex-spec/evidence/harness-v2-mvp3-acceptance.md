# Harness v2 MVP v2-3 LLM 持仓事件影子验收证据

依据：[designs/harness-v2-llm-events.md](../designs/harness-v2-llm-events.md) 第 2 版（§3 验收）与 2.1 补充（账本归属、`market_state` 前瞻三列）；总设计 [design.md](../design.md) §10。
状态：**工程完成，研究账待候选**——离线测试、真实样例预演与日周期全部完成；研究账只为 v2-2 的前瞻研究候选建立，目前开发池还没有 `arena_candidate`，所以尚未建账（如实记录，不补写）。
更新时间：2026-12-10（JST）

## 1. 审计链

| 轮次 | 审计员 | 报告 | 结论 | 处理 |
| --- | --- | --- | --- | --- |
| 设计第 1 轮 | Gemini 4 Neon（Codex 额度用尽后按协议接替） | `.local/runs/gemini-harness-v2-sleeves-llm-r1/audit.md` | REVISE，4 个 Blocker | 第 2 版全部采纳 |
| 设计第 2 轮 | Gemini 4 Neon | `.local/runs/gemini-harness-v2-sleeves-llm-r2/audit.md` | **APPROVE**（Advisory 修正后实施） | 采纳 |
| 实现第 1 轮（与 v2-4 合审） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-daily-impl-r1/audit.md` | REVISE，4 个 Blocker（新开对冲腿无价、敞口漏算对冲腿、全平对账漏查离场、抓取失败阻断同夜重试） | 全部修正；`SleeveCEndToEnd` 等回归测试（撤销 B1、B2 修正时测试分别失败） |
| 实现第 2 轮（确认） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-daily-impl-r2/audit.md` | REVISE：原 4 个确认修复；2 个新的非泄漏 Blocker（单分账户异常让渲染崩溃、对冲加仓上限未分方向） | 按协议不开第 3 轮：修正并加回归测试（`AuditR2`），Advisory 全部采纳 |

## 2. 离线测试（§3 第 1 项）

- `tests/test_arena_v2.py`（15）：引擎动作（迟到 1 毫秒与 `.999` 毫秒作废、恰在开盘有效、字段不全作废、`EXIT` 只改影子账、`REDUCE` 按股数比例拆分、`PROTECT_WINNER` 只撤销非硬性离场且每仓一次、强制离场不撤销、`REDUCE` 在开盘对冲检查点之前）；检测（收盘后申报等下一次决策、5.02 不触发而 2.02 触发、触发互斥、收盘后正文被拒）；决策（无触发 0 调用、两次组合规则、过开盘后 `MISSED` 不调用、回复须含两步）；裸日期与无时区时间一律无效。
- `tests/test_arena_v2_daily.py`（7，日周期）：`market_state` 三列逐日记入账本并真正到达插件（`vix_term` 1.2 的那天插件不入场）；同一晚重跑不追加；已记录日的三列事后被行情补值修订时重放仍一致（用存档值）；存档值被篡改 → `REPLAY_MISMATCH`；当日缺列 → `DATA_NOT_READY`、不写记录；持仓 `EXIT` 只进影子账（官方账照常持有）；晚间进程在追加后中断、开盘后才恢复 → 触发记 `MISSED`、0 次模型调用。
- **变异检查**：把重放改成使用新抓取的三列（而非存档值）后，“补值不破坏重放”与“篡改被抓到”两个测试都失败；恢复后通过。

## 3. 真实样例预演（§3 第 2 项）

`.venv/bin/python -I scripts/harness-arena-v2.py samples`，模拟时钟、真实模型、只读缓存数据（`.local/runs/harness-v2-llm-samples-20261209T193025Z/samples.json`），6/6 符合预期：

| 组 | 决策日 | 情形 | 期望 | 结果 |
| --- | --- | --- | --- | --- |
| 1 | 2026-12-04 | NVDA NT 10-Q 在收盘后 21:45Z 受理 | 当晚 0 触发、0 调用 | NO_CALL |
| 1 | 2026-12-07 | 同一申报在下一次决策可见 | REDUCE 或 EXIT | EXIT（模型的合并答复；样例不经引擎执行，及时执行与迟到作废由离线测试覆盖） |
| 2 | 2026-11-23 | 常规 8-K Item 5.02 | 0 调用 | NO_CALL |
| 2 | 2026-12-01 | 无新事实 | 0 调用 | NO_CALL |
| 3 | 2026-11-18 | 常规业绩 8-K 2.02（无指引下调） | HOLD（检验假阳性） | HOLD |
| 4 | 2026-11-24 | 浮盈 +1.8R、挂收盘止损、无正面新事实 | FOLLOW（不滥用保护） | FOLLOW |

只验证工程与行为链路，不宣称收益。

**加固后重跑（12-10，实现 2.1 D9）**：`.local/runs/harness-v2-llm-samples-20261210T103612Z/samples.json`，6/6 仍符合预期（EXIT、HOLD、FOLLOW 与三次 NO_CALL）。GDELT 的 `seen_at` 补 `Z` 后，11-18 一组 15 条新闻进入事实区（`rejected_after_decision` 0）；12-07、11-24 两组的新闻抓取失败（GDELT `OFFICIAL_MACRO_TRANSPORT_FAILURE`，环境问题），记为 `data_gaps`。新闻不是负面来源，不阻止调用；申报与一致预期抓取失败才不调用（D9）。12-09 那次样例的新闻条目是在显式时区规则之前生成的，以本次为准。

## 4. 前瞻 `market_state` 三列

`product/arena_v2/regime.py` 按 `scripts/build-macro-panel.py` 的同一公式只重算三列，写在账本自己的目录（不原地重跑宏观脚本：那会改变已冻结的 regime 快照）。与冻结面板 2,216 个共同交易日比对：VIX、VIX／VIX3M 逐位相同；HYG／IEF 20 日变化最大差 4×10⁻⁶（Yahoo 复权价因分红重新缩放的第 6 位小数）。前瞻 2026-12-07～12-09：VIX 23.26／21.83／21.74，VIX／VIX3M 0.977／0.957／0.954（`.local/runs/harness-v2-regime-check/check.json`）。预热期各行建账时存 `regime-warmup.json`（摘要写入 `book.json`），已记录日的三列存入当日记录；重放只用存档值。

## 5. 研究账

- 建账：`scripts/harness-arena-v2.py init --trial T`，只接受最近一次 `dev_eval` 层级为 `arena_candidate` 或 `dev_qualified` 的试验（Sleeve C 另须消融 `ok`），晋级者不建研究账（其官方账由每日清单建立，影子轨在 `official-<T>/shadow/`）。
- 截至 2026-12-10 10:10 JST，v2 注册表只有 3 个试验，层级都是 `dev`，**尚无研究账**；v2-2 出现候选后建账并开始前瞻日更新（`daily`），每日结果进每日清单的研究观察附录。

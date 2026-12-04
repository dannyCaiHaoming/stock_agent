# 冻结版本

前瞻验证只使用冻结版本；冻结后的修改进入下一个版本，不回头按历史回放样本调整。每条决策记录的 `code_version` 写明产生它的 git commit 与是否有未提交改动。

## main 上尚未冻结的修改（截至 2026-11-11）

以下修改在 research-v4 之后进入 main，没有冻结，也没有经过对照验证；决策记录的 `code_version.commit` 可以区分。

- 2026-11-08～11-10：CIO 规则三次修改（转 BUY 条件按当时价格重估、方向预测必须给出倾向、NO_TRADE 三种原因写明依据）；这些是看了 31 只回放结果后改的。
- 2026-11-11：`implied-expectations@2`、CIO 动作与方向预测一致且不再以期望回报为门槛、决策记录新增 `relative_return_60d`、moomoo 情绪与异动改为按需、新增轻量模式 `direction-forecast` 与 `save_group_forecasts`。详见 [review-2026-11-11.md](../analysis/review-2026-11-11.md) 第六节。
- 前瞻账本目前按运行时的 main 记录；下一次冻结（research-v5）之后应固定用冻结版本运行。

## research-v4（2026-10-26）

相对 research-v3 的变化：
- **统计口径**：`get_signal_stats` 改为同日横截面百分位（信号定义 v2，`mean_percentile_minus_50` 与两个整群置信区间），并新增财报后漂移（`pead_*`）、内部人（`insider_*`）、议员（`congress_*`）信号族。
- **方法卡**：新增 `earnings-reaction`（财报反应与短期漂移，20 日主窗口），共 7 张；其余 6 张不变。
- 流程、角色 Skill、决策记录格式不变（仅统计字段措辞同步）。

## research-v3（2026-10-19）

- **流程**：`stock-research`（advocate 与 skeptic 并行独立初稿 → skeptic 核验正向论点一轮 → CIO 判断，无事后审查）、`bull-case`、`skeptic-review`、`investment-decision`，以及 `research-standards` 与各分析 Skill。
- **共享 references**：`product/references/` 方法卡 6 张（v1：guidance-revision、growth-acceleration、quality、implied-expectations、trend-stage、relative-strength-ma）、案例卡 12 张（按结果已知日期过滤）、角色输出格式。
- **统计证据**：信号定义 v1（tag `signals-v1`）；事件表由 `scripts/build-signal-events.py` 生成，`get_signal_stats` 用同日对照与整群置信区间。
- **决策记录**：`forecasts`（营收增速、营业利润率、126 日相对板块、可选指引）、`expected_return_pct`、`methods`、`code_version`。
- **开发集表现**（2025-01/04/07 共 27 个回放样本，Codex gpt-6-luna）：方向预测与朴素基准无可靠差异；BUY 4 个、126 日净超额中位 +33%（样本太少，不作结论）。详见 `evals/replay/ablation/27-codex-summary.md`。
- **已知限制**：股票池 82 只大盘股有幸存者偏差；回放中模型可能记得结局；单信号优势尚未证实；无历史一致预期。

历史回放样本（`evals/replay/`）此后只用于说明，不再用于调参。

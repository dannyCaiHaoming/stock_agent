# MVP R1：策略证据复核与改进 plan

类型：实现（含登记检验的运行）
依据：[designs/strategy-review.md](../designs/strategy-review.md) 全部已定部分；各登记文件 `evals/replay/{s1a-fair,hold-breakdown,breakdown-cause,hold-earnings,memory-probe-h1,s2-rank,winner-management,portfolio-risk}/registration.md`（③⑥另有 `prompts.md`）
依据版本：main，登记提交见 handoff；执行时以 `git log -1` 为准
执行者／工作区：主会话 Opus 编排与复核；Sonnet 子 Agent 实现（共享 main checkout，只写派给它的目录）
状态：执行中

## 0. 当前交接
- 当前 MVP 核心目标：八个方向各自按登记跑完并判定，汇总成策略 v2，前瞻节点清单按 v2 运行。
- 本 plan 只完成：设计“八个方向”与“整合”两节列出的交付。
- 为何直接影响目标：每个检验对应交易过程的一步（买入／持有／离场／组合），判定结果直接决定策略 v2 的规则。
- 必须保留：登记的样本、口径、门槛不得在运行后改动；共同口径（设计“共同口径”表）。
- 本次不做：设计“本次不做”所列；不改 `.local/runs/strategy-b/common.py`、不改前瞻 v1 记录。
- 授权与成本：用户 2026-12-03 要求全部实现。Sonnet 调用上限：⑤(a) 2、③ 250、⑥ 80；子 Agent 不提交、不推送（提交由主会话做）。达到上限或额度用完：保存进度，报告主会话。
- 必读输入：`AGENTS.md`；本 plan；设计；对应登记；共用函数 `.local/runs/strategy-b/common.py`（`prices`、`sigma`、`simulate`、`bound_stop`、`period`、`universe`、`bench`、`COST`）；事件构造参考 `.local/runs/strategy-skeleton/market_filter.py`；聚类标准误参考 `.local/runs/market-nodes/test.py` 的 `cl()`。
- 交付位置：脚本与原始输出 `.local/runs/<名>/`；结果文件 `evals/replay/<名>/results.md`（按登记判定写，主会话复核后定稿）。
- 运行方式：仓库根目录，`.venv/bin/python -I <脚本>`；脚本开头 `sys.path.insert(0, ".local/runs/strategy-b"); sys.path.insert(0, ".")`。

## 1. 工作安排
| 任务 | 依赖 | 位置 | 行为判据 |
| --- | --- | --- | --- |
| T1 ① 公平口径 | — | `.local/runs/s1a-fair/`、`evals/replay/s1a-fair/results.md` | A/B/C 三口径 × 五组（CTRL、S1a、S1b、S2、S4）的平均、按月聚类标准误、中位数；S1a 对 CTRL 的差与 t；按年份；主口径与敏感性；按登记表给出判定 |
| T2 ② 跌破基准 | — | `.local/runs/hold-breakdown/`、`evals/replay/hold-breakdown/results.md` | 节点数、ΔR 均值与 t（全体、分组）；H1、H2 判定 |
| T4 ④ 跨财报 | — | `.local/runs/hold-earnings/`、`evals/replay/hold-earnings/results.md` | 遇财报占比；V0/V1/V2 的平均 R、尾部、配对 ΔR 与 t；判定 |
| T5a ⑤(a) 记忆测试 | — | `.local/runs/memory-probe-h1/`、`evals/replay/memory-probe-h1/results.md` | 48 道财报题 + 12 个月指数题；按季度判定 |
| T7 ⑦ 加仓与移动止损 | — | `.local/runs/winner-management/`、`evals/replay/winner-management/results.md` | 加仓笔数与其 R、t；移动止损配对 ΔR、t、尾部；判定 |
| T8 ⑧ 组合风险 | — | `.local/runs/portfolio-risk/`、`evals/replay/portfolio-risk/results.md` | P1/P2 × C0/C8/C8s 的报告指标；判定；仓位建议 |
| T3 ③ 跌破原因 | T2（分组口径）、T5a（样本范围）；先试 GDELT | `.local/runs/breakdown-cause/`、`evals/replay/breakdown-cause/results.md` | 样本与排除计数、新闻覆盖率、Q1–Q3 与判定；调用数 ≤ 250 |
| T6 ⑥ 突破排序 | T5a | `.local/runs/s2-rank/`、`evals/replay/s2-rank/results.md` | 回放分支：Q1 判定、Q2 描述；前瞻分支：只登记，无运行 |
| T9 整合 | 全部 | `evals/replay/strategy-v2.md`；`scripts/forward-nodes.py` v2；`evals/forward/node-watch/registration-v2.md`、`prompts-v2.md`、`universe-v2.txt` | v2 每步链接证据；前瞻 v2 实跑一次写入 v2 记录；v1 记录不变 |

各任务只写自己的目录；T9 由主会话做（含 `forward-nodes.py`），或指定一名实现者。

## 2. 验证方式
- 每个检验：原始输出包含登记要求的每个数字；结果文件里的主表数字与原始输出一致（主会话抽查复算）。
- 统计实现自查：随机入场 CTRL 在 A 口径下的历史平均应与阶段 A（约 +0.47～+0.50R）一致，作为事件构造正确的对照。
- T3、T5a、T6：真实 Sonnet 调用；记录调用次数、失败与重试。
- T9：`forward-nodes.py daily` 实跑一次（v2），检查 v2 记录写入、v1 记录未变（`git diff` 无改动）。
- 判定与去向：按各登记的结果表。

## 3. 临时执行结果
- 第一波（2026-12-03，Sonnet 子 Agent 并行，主会话抽查原始输出一致）：
  - T1 ①：**弱证据**。B 口径 S1a−CTRL +0.39R（聚类 t 1.50），C 口径 +2.2pp（t 1.73）；不聚类 t 2.7/2.3。CTRL 自查 +0.499R 与阶段 A 一致。
  - T2 ②：H1 无结论（ΔR −0.15，t −1.51，持有略好）；H2 不通过（自身−外部 +0.23R，t 1.37）。外部拖累时离场更差（−0.26R，t −2.13，只描述）。
  - T4 ④：照常持有（V1 尾部降 86% 但 ΔR −0.20，t −2.87，超过 −0.1R 门槛）。
  - T5a ⑤(a)：测试灵敏（2025 91%）；Q1 91% 有记忆，Q2 67% 不干净 → ③只用窗口，⑥只进前瞻。调用 1 次。
  - T7 ⑦：加仓、移动止损都不采用（移动止损配对 ΔR 为负）。
  - T8 ⑧：P1 不设上限；P2 采用 C8s（比值 4.68 对 4.66，过线很薄）。每 1R ≈ 账户 0.41%。
- T6 ⑥ 按登记走前瞻分支：不回放，写进前瞻 v2（`evals/forward/node-watch/registration-v2.md`）。
- T3 ③（第二波）：Q1–Q3 都不通过且方向相反（ρ +0.23；own−external +6.9pp）；96 个节点、96 次调用、0 失败；GDELT 试查 2/5，全部不带新闻。CAUSE 的 exit 在前瞻 v2 里不生效。
- 主会话已写 `evals/replay/strategy-v2.md`。
- T9 前瞻 v2：首跑完成（329 只股票池、2 次 RANK 调用、v1 文件未变）；但首扫有 133 只价格、146 只 8-K 取不到（SEC/Yahoo 断连）。已要求实现者在 forward-nodes.py 加有限重试、修资料包两处显示缺陷（宽度 0.0、公司名为空），然后重跑 daily。

## 4. 主会话复核与收口
- （收口时填写）

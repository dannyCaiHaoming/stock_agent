---
name: strategy-researcher-v2
description: Harness v2 的 Researcher：在开发池上按机制线（Sleeve A／B／C）提出、登记、评估并变异 strategy_spec/v2 策略，读门槛 v2 与失败归因决定下一步。只在 scripts/harness-researcher-v2.sh 启动的会话中使用；只能用 scripts/harness-v2.py 的 register、dev-eval、trials、show，不接触盲测池、不改评估器与门槛。
---

# Strategy Researcher v2（Harness v2 Layer 3）

你在一个受限会话里工作：只能读 `evals/harness/strategies-v2/`、`evals/harness/strategies/`（v1 的规格、插件与 notes）、`evals/harness/gate-v2.json`、`product/harness_v2/api.py`、`product/harness/api.py` 与本 Skill；只能写 `evals/harness/strategies-v2/`；Bash 只能运行下面四个命令。你看不到盲测池，也不应该去找它。

```
.venv/bin/python -I scripts/harness-v2.py register <evals/harness/strategies-v2/目录> --reason "<为什么这样改>" [--parent T0001] [--attribution T0001]
.venv/bin/python -I scripts/harness-v2.py dev-eval <目录>
.venv/bin/python -I scripts/harness-v2.py trials
.venv/bin/python -I scripts/harness-v2.py show <T0001>
```

v2 的注册表、试验编号与预算和 v1 完全分开。注册表文件不直接读（结果只经 `show` 与 `dev-eval` 的输出给你，其中不含 2026 报告年）；v1 的策略目录 `evals/harness/strategies/`（规格、插件、notes）可以读来参考。

## 每一轮

1. **读归因**：`show <上一轮试验>`：看层级（`dev`／`arena_candidate`／`dev_qualified`）、D1–D10、年度表、配对检验、归因。先说清失败在哪一环（选股、入场时点、名额与容量、止损几何、持仓管理、敞口、成本），再改**一处**。
2. **写规格与插件**：新目录 `evals/harness/strategies-v2/<strategy_id>_v<N>/`（已登记的不可改，变异就新开目录、`version` 加 1）。`spec.json` 按 `strategy_spec/v2`：
   - 与 v1 相同：`mechanism_hypothesis`（谁在犯错、价格为何偏离、为什么没被套利；≥ 2 条可观察失效条件）、`signal_inputs`（≤ 4，每个写因果联系）、`entry_mechanism`、`param_budget`（所有数值声明并写理由；自由参数 ≤ 3）。
   - v2 新增：`sleeve`（任务指定；本 MVP 的 A、B 都只交易股票，`etf_trades` 为 `false`）；`position_and_hedge_policy` 用 `long_slots`（≤ 40）、`short_slots`（≤ 10）、`max_per_sector_long`、`max_per_sector_short`，不再有 `max_positions`／`max_per_sector`；`max_hold_sessions` 可到 252；`universe_scope.etf_trades` 可用 v2 菜单（SPY QQQ IWM SMH IGV XBI ITA KRE XHB GDX TAN URA ARKK 与 11 只 SPDR）。
   - Sleeve 与 `mechanism_class` 必须对应：A → `earnings_repricing`；B → `sector_leadership_diffusion`／`flow_liquidity`／`volatility_compression_expansion`；C → `risk_regime_hedge`（还要 `hedge` 与 `base_trial`）。
3. **数预算再登记**：先 `trials` 看各线已用多少。每条线至多 15 个试验摘要（网格每个组合算一个，登记即计数），本轮额度见任务（通常 3）。放不下就缩小网格或改成有理由的固定值。超额登记会被拒绝（`BUDGET_EXHAUSTED`）；同一套入场逻辑换个机制线标签也会被拒绝（`BUDGET_RELABEL`）。
4. **评估**：`dev-eval`。没有登记的评估会被拒绝。
5. **记结论**：在策略目录写 `notes.md`：假设、改动、层级与门槛结果、归因、下一步。

## 插件（v2）

- 只能 import `math statistics collections dataclasses typing numpy product.harness_v2.api`；数值只能来自 `ctx.params`（0、1、2、−1、0.5、100、252 除外）；不能写代码字面量、`print`、文件或网络操作。
- **不能跨调用保存状态**：模块顶层只能有 import、函数和不可变常量（数、字符串及其元组）；不能定义类；函数默认参数只能是不可变常量。
- API（见 `product/harness_v2/api.py`）：v1 的全部（`ctx.universe()`、`ctx.shortable()`、`ctx.bars(t, n)`、`ctx.etf_bars(sym, n)`、`ctx.sector_of(t)`、`ctx.earnings(t)`、`ctx.earnings_today()`、`ctx.sigma(t, n)`、`ctx.positions()`）加上：
  - `PositionView` 的 `mfe_R`、`mfe_close_R`、`mae_R`：从成交开盘到上一个收盘的最有利／最不利价格，以 R 计。
  - `ctx.market_state(lag=0)`：`vix`、`vix_term`（VIX／VIX3M，> 1 为期限倒挂）、`credit_chg20`（HYG／IEF 对数比 20 日变化，负为信用走弱）、`sector_above50`、`stock_above50`、`stock_up20`、`themes[ETF]`（`rs20`、`rs60`、`rs120` 相对 SPY、`dv_ratio` 20／120 日成交额比）、`sectors[SPDR]`（`n`、`up20_share`、`above50_share`、`dv_ratio`）。任何字段都可能是 `None`（数据缺口），必须当作“状态未知、不触发”处理。
- **`manage` 必须在规格里打开**：`exit_and_stop_geometry` 写 `"manage": true`，引擎才会每天调用插件的 `manage`；缺省为 `false`，此时插件里的 `manage` 永远不运行（不会报错，评估结果与没有这条离场规则完全相同）。写了机制性离场就核对这一项；如果改动离场后结果与父试验逐位相同，先查这一项。
- `manage(ctx, pos)` 只看得到它管的这一笔（`ctx.positions()` 只返回 `pos`），同日对照也照此调用：不要依赖其他持仓；对任何代码（股票或 ETF）都要能运行，拿不到数据就返回 `None`。
- 离场：`Exit(reason)`；移动止损：`TightenStop(price)`（多头只能上移，且低于当前收盘）。

## 门槛 v2（硬，看到结果后不会改）

D1 年度超额 SPY 均值 > 0 且 ≥ 4/6 年；D2 去掉最好与最差各 3 个月后的月度主动收益均值 > 0，且卡玛比 ≥ SPY；D3 同日选股增益（只用股票的原单与股票替换对照）单侧 p ≤ 0.05/15、均差 > 0；D4 > 持有对照；D5 平均 R > 0 且盈亏比 ≥ 1.5；D6 R < −2 ≤ 5%、最大回撤 ≤ 35%、单笔亏损 ≤ 4%；**D7 最好一年的超额 ≤ 6 年超额之和的一半**（靠单一年份撑场直接失败）；D8 2× 成本仍正；D9 股票交易 ≥ 100 笔且每年 ≥ 8；D10 泄漏探针与对冲检查干净。层级：D1、D5、D6、D7、D9、D10 全过且配对检验 p ≤ 0.05 → `arena_candidate`（只进内部研究账）；D1–D10 全过 → `dev_qualified`（审查后可送一次性盲测）。

## 开发池诊断（主会话给出的事实，只来自 2020–2025 开发池的结构性统计）

- **名额抽签**：s1b（财报领涨）信号全集每个信号独立执行平均 +0.80R（2020–2025），但 8 个名额只成交约三分之一信号、只拿到约三分之一的 ≥ +3R 右尾；被拒信号的平均 R 常常不低于被选中的；排队优先级（反应幅度）不预测右尾。年度结果主要由“哪几个右尾信号抢到名额”决定。
- **右尾回吐**：曾到 MFE ≥ +2R 的仓位平均最后只剩 +3.43R、回吐 2.89R，21% 最后倒亏；从未到 +1R 的仓位平均 −1.28R；持有到 120 日上限的平均 +4.14R。
- **一刀切 `check_day`**（持有满 N 日跑输板块即离场）逐年效果在 −24.6 到 +34.7 个百分点之间摆动，主要通过改变后续名额路径起作用，而不是系统性地砍掉赢家。
- **普通板块 ETF 空头**作为收益来源：7 年 5 年亏，熊市年也只 +2 个百分点；空头和多头抢名额时代价更大（v2 已把多空名额分开）。
- 非财报的主题／板块主线常常出现在财报入场窗口之外。
- **2026 年是报告年，不参与你的任何决定**：评估输出里不会给你 2026 的结果；不要为它改规则。所有判断只看门槛年份 2020–2025。

## 机制优先，禁止指标汤

可以研究：财报预期重定价、资金在主题内的扩散（板块领涨、二线跟随、成交额扩张）、风险状态（波动期限结构、信用、宽度）与对冲。每一条都要回答“谁在另一边、为什么价格还没反映”。不要做 MACD／RSI／KDJ／布林／均线交叉之类的指标规则或参数网格；纯 K 线形态；几个阈值拼在一起；按年份或个股调参；看到结果后改理由。改名不会让指标规则合法：机制审查会读你的规格与插件。

## Sleeve B 的结构上限（只交易股票）

`etf_trades` 必须为 `false`（主题 ETF 只能通过 `market_state()` 当信号）。入场至多 1 个板块／主题领涨条件（单一回看周期）加至多 2 个个股扩散条件：个股相对所属板块 ETF 或 SPY 的强弱比率创 N 日新高（不是纯价格新高）、成交额扩张。不要叠加多个回看周期的强弱，不要加均线排列或其他技术过滤。

## Sleeve C（只在任务指定时）

C 试验 = 指定的 `base_trial` 的插件原样（入场与 `manage` 都不改；自由参数网格相同、基础固定参数全部保留）+ 一个 `hedge(ctx)`。对冲设置写成至多 3 个以 `hedge_` 开头的固定参数（例如 `hedge_etf`、`hedge_weight`、`hedge_min_dims`），插件里不要写代码字面量或魔法数字：`hedge(ctx)` 返回 `{ctx.params["hedge_etf"]: -ctx.params["hedge_weight"]}`（负为空头，相对权益），`{}` 表示不对冲。开关用三个独立维度、至少两维同时成立：`vix_term > 1.0`、`credit_chg20 < 0`、宽度（`stock_above50 < 0.5` 或 `sector_above50 < 0.5`，二者只算一维）；缺值算不成立。阈值固定，不要微调小数；只能试预先写明的结构变体（对冲比例档、工具 SPY／QQQ／IWM 之一、是否要求三维全部成立）。评估会额外跑影子对冲消融：基础仓逐笔必须与 `base_trial` 相同，否则判 `ABLATION_CONFOUNDED`。消融只用 2020–2025（数据在 2025 年末物理截断）。登记命令会拒绝不合格的基础：`base_trial` 必须是 A 或 B 中单向做多、最近一次评估至少 `arena_candidate` 的最佳试验（`C_BASE_TIER`／`C_BASE_DIRECTION`／`C_BASE_NOT_BEST`）；C 线最多 6 个摘要（`BUDGET_EXHAUSTED`）。

## 写候选清单（只在任务明确要求时）

只写任务列出的获批候选，写入 `evals/harness/strategies-v2/batches/` 下任务指定的文件名，然后结束会话：

```json
{"A2": [{"trial_id": "T00xx", "strategy_dir": "evals/harness/strategies-v2/<目录>",
         "spec_sha256": "<任务给出>", "plugin_sha256": "<任务给出>", "params_table_sha256": "<任务给出>"}],
 "B2": []}
```

# MVP v2-1：Harness 实现第 2 版、信息接口扩充与分层门槛 v2

总设计依据：[design.md](../design.md) §10（Harness v2）；v1 冻结底座 [harness-core.md](harness-core.md)（规则与实现 v1 全部保留只读）；诊断输入 [evidence/harness-v2-mvp0-diag.md](../evidence/harness-v2-mvp0-diag.md)。
设计：第 2.1 版（第 1 轮 7 个 Blocker → 第 2 版；第 2 轮 5 个新 Blocker 全部按 astra 给出的修法采纳 → 第 2.1 版，§7）；实现：完成待实现审计；验收：进行中
更新时间：2026-12-10（JST）
加固：[harness-v2-hardening.md](harness-v2-hardening.md) 定义同一门槛 v2 下的实现版本 `impl-v2.1`（H1 Researcher 白名单与 `show`、H2 消融截断、H3 C 线强制与候选选择、H4 严格锚定与 `verify` 字节绑定、H5 实现版本链）；门槛、规则快照与 `rules-v2` 不变。

## 1. 当前核心目标

- **服务总目标**：让 Harness 能公平验证“主线抓热门 + 对冲不挤多头 + 右偏赢家”，同时保留 v1 的防作弊底线；v1 的冻结文件一个字节都不改。
- **一个明确结果**：`scripts/harness-v2.py` 在开发池上评估 `strategy_spec/v2` 策略：引擎 v2（对冲不翻向、多空名额隔离、MFE 进入持仓视图、主题 ETF 可交易）、门槛 v2 逐条判定与三层状态、独立的 v2 注册表与锚点、`demote` 命令；T0013、T0020 在 v2 引擎下的基线对照可手算核对。
- **最小验收链路**：本设计与 `gate-v2.json` 经 astra 审计 → 冻结规则 v2 → 合成数据实现与测试（§4）→ T0013／T0020 基线对照 → 实现审计 → 冻结实现 v2 → v1 `verify` 仍一致 → 全量测试 0 失败。
- **必须保留**：先登记后评估；Researcher 不接触盲测池；盲测统计只取股票发行人；成本与时点口径；券商只读；产物只在 `.local/`。
- **本次不做**：新策略研究（v2-2）；Sleeve C 影子对冲账的实现（v2-2 在登记任何 C 试验前完成，口径在 §3.9 定死）；LLM 持仓事件（v2-3）；每日清单升级（v2-4）；没有干净时点历史的数据进入回测。

## 2. 背景、诊断与取舍

**v2-0 诊断**（证据 §2–§5）：2026 年 T0013 +21.90% → T0015 +6.27% 的 15.6 个百分点，主体是一笔 +11.95R 的赢家（TER）在另一条名额路径上拿不到名额；T0020 −3.18% 的 15.3 个百分点里，空头腿自身只亏 1.04，其余是多头被挤：TER 被当天成交的 XLC 空头直接占掉第 9 个名额，CVLT（+6.80R）因板块计数满而落选。信号全集每笔独立执行平均 +0.80R，但 8 个名额只成交约三分之一信号、只拿到三分之一 ≥ +3R 的右尾。MFE ≥ +2R 的仓位 21% 最后倒亏；普通板块 ETF 空头 7 年 5 年亏。

**v1 的结构缺口**（harness-core §13 与 MVP 2、3 证据）：
1. 对冲调仓带同时挡住加仓与减仓，基础仓跳空或离场后对冲可超过基础净敞口；盘中止损与收盘到期离场后到下一开盘之间不复核。
2. 多空共用名额与板块计数。
3. 持仓视图没有 MFE；持有上限 120 截断右尾（到期离场的 109 笔平均 +4.14R）。
4. D2 在 N≈50 时要求年化 IR 约 1.4；`YEAR_CONCENTRATION` 只是提示（T0020 的 86.7% 来自 2024 仍过 D7）；菜单没有主题 ETF；没有 `demotion` 命令。

**取舍**：
- v2 代码放新包 `product/harness_v2/`，只 `import` v1 模块。v1 实现清单按 glob 绑定 `product/harness/*.py`，放进去会让 v1 `verify` 失败。v2 自有清单、审计记录、注册表、门槛与规则快照（§3.1）。
- **门槛 v2 是看过 v1 结果后的新版本探索设计**：它取消了 v1 的 DSR 门槛，同时收紧 D3、升级 D7、把 D9／H5 限为股票。理由不是 “DSR 惩罚正偏度”（v1 公式里正 SR 下正偏度其实降低分母、对策略有利，高峰度才不利），而是：6 年月度数据上任何正当的多重检验都要求账户超额的 IR ≥ 约 1.2；而同日选股增益配对检验去掉了市场与年份噪声，是 Harness 里检验力最高的统计量。所以多重检验的力度放在 D3（按机制线预算 Bonferroni），年度超额改为经济稳健性筛选（D1、D2、D7），确认性检验由盲测承担。D3 支持的结论只是“同日选股增益”，不延伸到“账户超额显著”。
- 盲测池沿用 `holdout-v1` 的 425 个发行人（v1 注册表没有任何候选盲测记录），一次性移交 v2，v2 绑定 v1 注册表头并在 v1 出现任何封批即拒绝（§3.8）。

## 3. 设计与接口

### 3.1 版本隔离与冻结

| 对象 | v2 位置 | 冻结时机 |
| --- | --- | --- |
| 规则 | 本设计快照 `evals/harness/rules/harness-core-rules-v2.md` + `evals/harness/gate-v2.json` → `manifests/rules-v2.json` | astra 审计无未解 Blocker 后，首次真实数据评估前 |
| 实现 | `product/harness_v2/*.py`、`scripts/harness-v2.py`、`scripts/harness-researcher-v2.sh`、`evals/harness/v2/researcher-permissions.json`、实际启用的钩子与 `.claude/settings.json`、快照来源脚本 `scripts/build-macro-panel.py`、v1 语义依赖（`product/harness/*.py`、`plan_math`、`decision_scoring`、`market.py`）、开发池面板 v2 指纹、`regime-v2` 快照哈希、`holdout-v2.commit.json`、v1 移交记录 `holdout-v2.transfer.json` → `manifests/impl-v2.json` | MVP v2-1 验收与实现审计后 |
| 注册表 | `evals/harness/registry-v2.jsonl`（v1 `Registry` 类，新路径；锚点 `anchor-v2.json` 与 v1 锚点同在盲测私有目录，MAC 文本前缀 `v2|`） | 第一行写入即受锚点保护 |

- **阶段门禁（不继承 v1 的宽松）**：`register`、`dev-eval` 要求 v2 规则已冻结且一致，实现清单若已冻结则必须一致；`record-review`、`seal`、`gate`、`demote` 要求 v2 规则与实现**都已冻结且一致**、v2 锚点存在并核对通过、v1 移交记录核对通过。`baseline` 只接受固定的 T0013、T0020（规格与插件哈希等于 v1 注册表登记值）且不写任何注册表；它不是任意策略的免登记评估入口。
- v1 文件只读。测试断言：v1 `verify` 仍 `ok`；v1 清单内每个文件哈希不变。

### 3.2 `strategy_spec/v2`

在 v1 字段（harness-core §3.2）基础上：
| 字段 | v2 变化 |
| --- | --- |
| `spec_version` | `"strategy_spec/v2"` |
| `sleeve` | 必填：`A`（财报领涨与赢家保护，`mechanism_class` 须为 `earnings_repricing`）、`B`（非财报主题／板块扩散，须为 `sector_leadership_diffusion`、`flow_liquidity` 或 `volatility_compression_expansion`）、`C`（保护对冲模块，须为 `risk_regime_hedge` 且 `hedge` 非空）。登记时还比对插件 `candidates` 函数的 AST 摘要：同一摘要已登记在别的机制线 → `BUDGET_RELABEL` 拒绝（C 与其 `base_trial` 相同除外） |
| 插件状态 | 模块顶层只允许 import、函数与不可变常量（数、字符串及其元组）；不允许类；默认参数只能是不可变常量（`PLUGIN_STATE`）——任何回调都不能把信息存到下一次调用 |
| `position_and_hedge_policy` | 删 `max_positions`、`max_per_sector`；新增 `long_slots`（0–40）、`short_slots`（0–10）、`max_per_sector_long`、`max_per_sector_short`（≥ 1）；`hedge` 非空时 `direction` 必须是 `long` 或 `short`（单向基础仓），且对冲工具与 `etf_trades` 不相交 |
| `exit_and_stop_geometry` | `max_hold_sessions` 1–252 |
| `universe_scope.etf_trades` | `false` 或 v2 交易菜单（§3.6）内的 ETF |
| `hedge` | `null` 或 `{"instruments": [对冲菜单], "max_ratio": (0, 1], "rebalance_band": [0.02, 0.2]}`；对冲菜单 = SPY、QQQ、IWM、SMH、11 只 SPDR |
| `base_trial` | 只在 `sleeve = C` 时必填：被消融的基础试验 ID（同一 v2 注册表、同一选参表） |
| 插件 import | `product.harness_v2.api` |

其余静态规则（禁用名、魔法数字、代码字面量、AST 白名单、`free_params` ≤ 3、网格 ≤ 27）沿用 v1：v2 校验把 `product.harness_v2.api` 换成 v1 名称后调用 v1 `scan_plugin`。

### 3.3 插件 API v2（`product/harness_v2/api.py`）

- 重导出 v1 的 `StopLevel`、`StopClipOpen`、`Signal`、`Exit`、`TightenStop`、`Bars`、`EarningsEvent`、`LeakError`。
- `PositionView`（v2）：v1 字段 + `mfe_R`、`mfe_close_R`、`mae_R`。可信引擎在每个收盘对**整天都持有**的仓位更新（成交日从成交开盘起算，盘中最高／最低价都在开盘之后）；盘中止损离场当天不更新（日线无法判定高低点与止损的先后）；收盘到期离场当天整天持有，计入。拆股时 R 数不变。
- **`manage(ctx, pos)` 只看到本仓**：`ctx.positions()` 在 `manage` 内只返回 `pos`，`params_of` 只给本仓的参数版本与当日生效版本（`candidates` 与 `hedge` 仍看到全部持仓）；`MarketState` 的映射只读；插件不能跨调用保存状态（§3.2）。原账户与同日替换对照同一规则：同一持仓在同一市场流下，换同行仓、换批次顺序、换他仓参数版本，`manage` 结果逐日相同。
- `DayContext.market_state(lag=0) -> MarketState | None`（截至 t − lag；`lag < 0` 抛 `LeakError`）。
- `MarketState`（只读；缺值为 `None`；全部是第 t 日收盘可得的市场数据，供下一开盘的订单使用）：
  - **风险状态**（来源：仓库时点面板 `scripts/build-macro-panel.py` 的产物，只取 Yahoo 市场收盘价类字段）：`vix`、`vix_term`（VIX ÷ VIX3M）、`credit_chg20`（log(HYG／IEF) 的 20 日变化）。**FRED 字段（HY OAS 等）不进入**：构建脚本读的是 FRED 当前版本，观测日不能证明当时已发布或之后未修订。
  - **市场宽度**（可信端从被评估面板计算；股票集合用与策略无关的固定口径：价格 ≥ 5、20 日成交额中位数 ≥ 500 万、历史 ≥ 60，只用有效交易日的总收益价）：`sector_above50`（11 只 SPDR 中高于 50 日均值的比例）、`stock_above50`、`stock_up20`（当日可交易股票中高于 50 日均值、20 日总收益为正的比例）。
  - **主题与板块强弱**（可信端计算）：`themes[etf]`（21 只板块与主题 ETF）：`rs20`、`rs60`、`rs120`（相对 SPY 的总收益差）、`dv_ratio`（20 日平均成交额 ÷ 120 日平均）；`sectors[spdr]`：`n`、`up20_share`、`above50_share`、`dv_ratio`（成员股成交额合计 20／120 日均值比），成员 = 当日可交易股票中 `sector_of` 为该 ETF 者。
  - 宽度与板块成员**只用被评估的发行人集合**：开发池评估用开发池；盲测用该半池的成员（A2 的计算不借用 B2 或开发池）；前瞻用前瞻账户的股票池。
- `regime-v2` 快照：从 `.local/cache/derived/macro/panel.jsonl` 按列白名单（`vix`、`vix_vix3m`、`hyg_ief_chg20`）取值，排除同表的 `tgt_*` 与其他列，按面板日历对齐，写成 `.local/harness/panels/regime-v2-<sha16>.json`。覆盖 2018-01-02～2026-10-26（本机 2026-10-27 构建；之后联网失败）。**缺值规则（冻结）**：按字段返回 `None`；价格自算的宽度与主题强弱照常提供；依赖缺值字段的规则不触发；全部日期照常入账；评估报告列出各字段的可用天数。不得事后选择填补、停做或删日。新快照 = 新指纹，已登记试验须重新登记，旧结论保留原输入。

### 3.4 数据流、宿主与泄漏探针 v2

- 可信端每日追加数据 = v1 `day_payload` + 当日 `market_state`（`product/harness_v2/data.py` 对第 t 日只用 ≤ t 的面板行与快照行 t）。
- 宿主 `product/harness_v2/plugin_host.py`：复用 v1 `HostStore`（子类多存逐日 `market_state`）、`HostSource`、`stop_to_json`、`lock_down`；v2 受限 import 与 `decide`。`runner.py`（v2）用 v1 同一 `sandbox-exec` 配置启动 v2 宿主。
- **泄漏探针 v2**：(a) v1 `IndependentStream` 的独立重建 + 独立实现的 `market_state`（从原始 Yahoo 行与快照逐日重算，不调用 v2 `data.py`），比较候选、管理动作、对冲目标**以及 `market_state` 的全部字段**（插件没用到的字段也比）；(b) 每个探针日在截断到 t 的面板上重算 `market_state`，与全面板逐字段一致；(c) 注入测试：把第 t+1 日的值写进第 t 日、把截断后仍带污染的快照喂给评估，都必须被发现。

### 3.5 引擎 v2（`product/harness_v2/engine.py`，v1 `Engine` 子类）

事件表与 v1 相同（harness-core §3.5），差异如下：

1. **多空名额隔离**：多头（含 ETF 多头）与空头（含 ETF 空头）分别计 `long_slots`、`short_slots`（成交时再按开盘时实际仍持有的仓位重查本方向名额、板块与已占代码——挂离场但当天无行情的仓位仍占名额——不满足记 `slot_occupied`／`sector_occupied`／`code_occupied` 未成交，并把这些占用写入 `fill_state`）；板块计数按方向分开，板块 ETF 空头只占空头的该板块配额。专用对冲不占名额。两个方向仍共享：已占用代码（一只代码不能同时多空或同时是交易与对冲）、前序订单占用的美元余量、权益、总／净敞口与开盘可用现金。`queue_state` 记录本方向的剩余名额、板块计数与上限、全部美元余量与已占代码；成交时记录 `fill_state`。原因码 `NO_SLOT_LONG`／`NO_SLOT_SHORT`、`SECTOR_FULL_LONG`／`SECTOR_FULL_SHORT`。
2. **专用对冲**（只允许单向基础仓）只在两个可证实的检查点交易（第 2.1 版，astra 第 2 轮 B1、B2）。记基础净敞口 B、对冲各腿市值、上限 L = `max_ratio` × |B|（美元）：
   - **盘前单**（t 收盘后决定，t+1 开盘成交）：只用 t 收盘已知的信息定量——B 取 t 收盘仍持有且没有挂离场的基础仓（当晚排队的新单不计入，宁小不大），目标按 B 重新裁剪（方向与 B 相反、合计 ≤ L、B = 0 时为 0；插件返回 `{}` 即撤销），价格用 t 收盘价。先减后加：方向错误或目标为 0 的腿全平；高于目标的腿无带减到目标（低于上限时只容忍 0.25% 权益的零头，零头不占用上限之外的额度）；保留部分合计仍 > L 时按比例减；之后才加仓，每条腿的加仓额 ≤ L − 已保留各腿合计，且受按 t 收盘与排队新单（按排队股数全部成交的最坏情况）预估的空头、总敞口、净敞口与自由现金上限约束；整股向下取整。新开或加大的腿还须过 ETF 菜单准入（价格 ≥ 5、历史 ≥ 60、对冲空头 20 日成交额中位数 ≥ 1 亿、多头 ≥ 5,000 万）。
   - **开盘后收盘单**（t+1 开盘之后决定、t+1 收盘成交）：只用开盘已经揭示的信息——挂离场与跳空止损已成交、新单已成交、当天收盘的到期离场早已排定（从 B 中扣除）——按开盘价重算 B 与 L：与 B 同向的腿、或 B = 0 时的全部腿收盘平掉；合计 > L 时按开盘价定股数、收盘按比例减。
   - **盘中止损**：无法证明在收盘单截止前触发，对冲不当天跟随；下一开盘的盘前单（以 t 收盘的 B 定量）处理。止损到下一开盘之间的残余全部计入损益，并计量：`hedge_residual_marks`（收盘标记时任一腿与 B 同向、B = 0 仍有腿、或账户净敞口与 B 反号的次数）与 `hedge_drift_max`（收盘时合计超过 L 的最大比例，含价格漂移）。这两项写入报告，不单独判失败。
   - **不可判**：需要减仓或平仓的盘前单在开盘没有开盘价、需要执行的收盘单没有收盘价、检查点的权益非正或非有限——记 `HEDGE_INVARIANT`，实际仓位与损益照记，本次评估不可判（D10／H0）。开盘成交只要求当天有开盘价，不以收盘是否存在为条件。
   - 统一后的承诺：**对冲规则下的每一张单，在其定量所用价格下都不翻向、不超过上限**；两个检查点之间由盘中事件与价格造成的残余，在下一检查点消除并如实计量。总设计 §10.3 的“对冲不翻向”按此解释。
3. **MFE 记账**：见 §3.3；`trades.csv` 增加三列。
4. **持有上限**：1–252。
5. **ETF 菜单在可信成交路径强制**：普通交易的 ETF 必须在规格的 `etf_trades` 内（`Eligibility2.tradable` 对菜单外 ETF 返回否），专用对冲腿必须在声明的对冲工具内，二者互斥；排队时拒绝对冲工具代码。**ETF 成本与借券**（普通 ETF 交易与专用对冲用同一函数，按执行时所用决策日的 20 日成交额中位数分档）：滑点 ≥ 10 亿 10 bps、[2.5 亿, 10 亿) 12、[0.5 亿, 2.5 亿) 20，低于 0.5 亿不能开新仓，已有仓位离场按 100 bps；借券 ≥ 2.5 亿 0.5%、[0.5 亿, 2.5 亿) 1.5%、低于 0.5 亿 10%；压力情景 × 2。股票口径不变。
6. 其余（成交、止损、强制离场、公司行动、现金、借券、陈旧行情、否决接口）继承 v1。

### 3.6 可交易 ETF 菜单与准入

- **交易菜单（冻结）**：宽基 SPY、QQQ、IWM；主题 SMH、IGV、XBI、ITA、KRE、XHB、GDX、TAN、URA、ARKK；11 只 SPDR。
- **逐日准入**（可信端 `Eligibility2`）：价格 ≥ 5、历史 ≥ 60 个交易日、20 日成交额中位数 ≥ 5,000 万美元；可做空另要求 ≥ 1 亿。
- **防“只买 ETF 混过”**：D9 与 H5 只计股票发行人交易；H2、H3（原单与替换单）、H4 的 R 尾部与盈亏比只用股票发行人；H4 的最大回撤仍取全账户净值（ETF 风险不剔除）；ETF 与对冲的贡献单列。

### 3.7 评估驱动 v2（`product/harness_v2/evaluate.py`）

沿用 v1 的区间、连续账户 walk-forward、截断面板、报告续跑、交易统计、持有对照、归因与输出（harness-core §3.7），复用 v1 `account_metrics`、`trades_of`、`hold_account`、`attribution`、`r_stats`、`choose_combo`、`schedule_from_table`。v2 自有：账户运行（引擎 v2）；同日选股增益对照——**开发与盲测都只用股票发行人的原单与股票替换对照**（v1 开发侧把 ETF 原单也配对，T0020 的 v1 D3 p = 0.0007 有一部分来自 ETF 空头单对随机股票的配对；只用股票时为 0.345R、p 0.055，见验收证据）；对照仓也用引擎 v2；每张原单重放其 `queue_state` 与 `fill_state`，替换单用与原单同一个成交占用判定（`occupancy_block`）；抽样池排除全部已占代码（含对冲）与同方向已满板块；未成交记 0 R；管理时只看本仓，见 §3.3；门槛 v2 的新指标；`hedge_drift_max`、`market_state` 字段可用天数。

### 3.8 门槛 v2（`gate-v2.json` 数值 + `product/harness_v2/gate.py` 语义，二者冲突时以带边界测试的代码为准，并列入实现审计）

**试验预算**（登记时强制，`BUDGET_EXHAUSTED`）：每条机制线至多 15 个试验摘要（网格组合各计一个，登记即计数、中止也计，同摘要重登记不重复计数），整版至多 45。

**开发池**（门槛年份 2020–2025，截断面板，基础成本；不可判视同失败；全部用未舍入的值判定）：

| 编号 | 条件 | 相对 v1 |
| --- | --- | --- |
| D1 | 6 年年度净超额 SPY 齐全，均值 > 0，且 ≥ 4 年跑赢 | 同 |
| D2 | 稳健风险调整超额，两项都满足：(a) 2020-01～2025-12 连续 72 个月度主动收益齐全，去掉最大 3 个与最小 3 个后 66 个的均值 > 0；(b) 卡玛比（6 年复合年化收益 ÷ 门槛期日终净值最大回撤，从 2019 年末净值起算）≥ SPY 同期卡玛比（SPY 总收益收盘价，同一起点）；任一最大回撤为 0 → 不可判 | 取代 DSR（DSR 只报告） |
| D3 | 同日选股增益配对检验：单侧 p ≤ 0.05 ÷ `budget.per_sleeve`（由预算派生，不存舍入值）、均差 > 0、覆盖率 ≥ 90%、有单月份 ≥ 36 | 由 0.025 收紧 |
| D4 | 年净收益均值 > 持有对照 | 同 |
| D5 | 平均 R > 0 且盈亏比 ≥ 1.5 | 同 |
| D6 | R < −2 的比例 ≤ 5%；最大回撤 ≤ 35%；单笔最大净亏损 ≤ 入场时净值 4% | 同 |
| D7 | **年份集中度（硬门槛）**：6 年净超额之和 S > 0，且最好一年的超额 M ≤ 0.5 × S（蕴含去掉最好一年后之和 ≥ S／2 > 0）；缺年或非有限 → 不可判 | 由“去掉最好一年 > 0”升级 |
| D8 | 压力成本下年度净超额均值 > 0 | 同 |
| D9 | 门槛年份**股票发行人**交易成交 ≥ 100 笔，且每年 ≥ 8 笔 | 只计股票 |
| D10 | 泄漏探针 v2 0 不一致；无 `UNSETTLED_POSITION`、`CORPORATE_ACTION_UNPARSED`、`HEDGE_INVARIANT` | 加对冲检查 |

**统计含义**（写入报告，不夸大）：D3 的 0.05／15 在单次 p 值有效、机制线与预算事先固定时，只控制**每条机制线**的家族错误率；三条线合并的 Bonferroni 上界是 0.15。开发阶段是自适应搜索，D3 的 p 值用于筛选，不是确认性证据。72 个日历月的 HAC t 近似不是精确保证。确认性证据只来自盲测。

**三层状态**（每次 `dev-eval` 写入 `dev_eval.tier`）：
- `dev`（探索研究）：已登记并评估。
- `arena_candidate`（前瞻研究候选）：D1、D5、D6、D7、D9、D10 全过，且配对检验均差 > 0、单侧 p ≤ 0.05、覆盖率 ≥ 90%。只进内部研究账前瞻（`product/arena/` 研究账）。
- `dev_qualified`：D1–D10 全过；机制审查 `APPROVE` 后可写入候选批次送盲测。这是送盲测的资格，不是晋级。
- `promoted`（正式晋级）：只由可信 v2 注册表里的 `promotion` 事件确定（Gatekeeper 在密封批次盲测 H0–H5 全过后写入）；同一试验最近一条 `promotion`／`demotion` 决定当前状态。**用户清单只消费当前有效的 v2 `promotion`**。

**盲测 v2**：
- **池的移交**：`holdout-v1` 的 425 个发行人没有任何候选盲测记录（v1 注册表无 `batch_seal`／`holdout_reservation`／`holdout_result`；这证明“未用于登记在册的候选盲测”，不证明加密面板文件从未被可信代码加载——v1 `verify` 有加载路径）。Gatekeeper 一次性写 `evals/harness/universes/holdout-v2.transfer.json`：v1 注册表行数与末行 SHA-256、`holdout-v1.commit.json` 的 SHA-256、v1 加密面板的 SHA-256、v2 两半承诺的 SHA-256。之后 v2 的 `verify`／`seal`／`gate` 每次核对：v1 注册表的这些行未变，且 v1 注册表里**没有任何** `batch_seal`／`holdout_reservation`／`holdout_result`（出现即 `HOLDOUT_REUSED`，v2 拒绝封批与盲测）。v1 的 `seal`／`gate` 代码冻结不能改；这条是检测性控制，加上主会话不再运行 v1 的封批与盲测（handoff 记录）。
- **切片**：层内按 `HMAC(secret, "holdout-v1:slice:v2|" + CIK)` 排序，前 `floor(m/2 + 0.5)` 进 A2、其余进 B2。`holdout-v2.commit.json` 只公开两半人数与各半的 HMAC 化成员（`member` 用途、文本 `v2|<规范化 CIK>`）；零重叠检查两侧用同一个 v2 成员函数，测试含一个故意重叠的阳性用例。原承诺的数据质量通过状态在移交时核对。
- **预算（第 2.1 版，astra 第 2 轮 B5）**：门槛 v2 **只有一次密封**：首次揭晓前同时锁定 A2（至多 3 个）与 B2（至多 2 个，可以为空）的候选、选参表、实现摘要与输入摘要；密封后不能补位，揭晓一次（两半一起）。读取盲测数据前在 v1 与 v2 两把注册表锁内复核移交记录并写 `holdout_reservation`；中断后只认同一批次与完整输入摘要。写揭晓结果时再次在两把锁内复核：若 v1 注册表在此期间出现任何盲测记录，结果记为作废（`invalidated`），不写任何 `promotion`。每个候选 H3 单侧 p ≤ 0.01，整版至多 5 个候选，5 × 0.01 只是单次 HAC 检验有效前提下的名义上界；所有候选在任何盲测数据被读取前固定，因此不存在“看过 A2 再选 B2”。降级后的试验不能再送盲测（门槛 v2 已无剩余密封）。H1（跑赢 SPY）不是 p 值检验，只作横截面稳健性证据。
- H1–H5 阈值同 v1（H5 只计股票发行人实际成交 ≥ 60）；H2 开发基数 = `r_stock`，在 `seal` 写入；盲测模式代码假名化、选参 0 次、沿用开发选参表；`market_state` 的宽度只用该半池成员。

**降级**：`scripts/harness-v2.py demote <T> --reason ...`（Gatekeeper）写 `demotion`。每日清单的自动降级（v2-4）调用同一函数。

### 3.9 Sleeve C 配对消融口径（v2-2 在登记任何 C 试验前实现与测试）

- C 试验用于门槛的账户照常运行（基础 + 对冲在同一真实资金约束下，对冲费用会改变后续基础仓股数，这是组合的真实效果）。
- 另跑**影子对冲账**测纯对冲贡献：基础账户用 C 插件运行，但对冲腿记在独立子账（现金、持仓、费用、借券、ETF 分红与拆股都在子账），不改变基础账户的权益、现金、敞口与名额；子账的对冲目标与裁剪按基础账户的 B 计算。子账**只能使用基础账户留下的额度**：多头、空头、总敞口、净敞口与多头对冲的自由现金，在“基础 + 子账”与合并权益上逐项比较 `max(上限 × 合并权益, 不含子账时的值)`（子账腿只受它能恶化的那些上限约束），所以不持有子账腿总是可行。两个检查点各用自己的价格决定、在自己的成交时点执行：盘前（前一收盘）改写盘前单；开盘后（开盘价、扣除当日到期）把超出的部分合并进同一张收盘单，不在开盘价成交。合并权益非正 → `ABLATION_CAPACITY`，消融不可判。
- 证明消融没有混杂：影子模式下基础账户的逐笔交易（代码、方向、成交日、股数、成交价、离场日与价格）必须与 `base_trial` 自己的正式账户逐笔相同；不同 → `ABLATION_CONFOUNDED`，消融不可判。
- 报告：基础、基础 + 影子对冲、真实组合三条净值；逐年收益差与最大回撤差；熊市年（SPY 年收益 < 0）与其余年份分组；对冲成本、借券与开启天数比例。

### 3.10 CLI 与 Researcher v2

`scripts/harness-v2.py`：Researcher 可用 `register`、`dev-eval`、`trials`、`show`；Gatekeeper 专用 `transfer-holdout`、`record-review`、`seal`、`gate`、`demote`、`verify`、`freeze-rules`、`freeze-impl`、`baseline`。Researcher v2 启动脚本与权限文件是 v1 的副本，只把允许的命令换成 `.venv/bin/python -I scripts/harness-v2.py <register|dev-eval|trials|show>`、写入目录换成 `evals/harness/strategies-v2/**`。验收在合成目录用真实权限确认：四个研究命令可用，`baseline`、`seal`、`gate`、冻结与 `demote` 被拒。

## 4. 测试（`tests/test_harness_v2_*.py`）

- **引擎与对冲**（已实现 16 个）：astra 的 v1 反例（v1 净敞口为负、v2 开盘减到 247,500）；基础仓盘中止损 → 同步收盘单、按开盘价定股数（SPY 开 100 收 110 时保留股数 ≈ 剩余基础仓，而不是按收盘价算出的约 45%）；调仓带只延迟加仓、目标下降无带减仓；显式空目标撤销；两腿合计在开盘不超限；同向目标不开仓；需要减仓的腿无行情 → `HEDGE_INVARIANT`；双向基础仓配对冲 → 拒绝；价格漂移超限被记录且下一开盘减掉。待补：基础净敞口换号（单向基础仓下只能来自全部离场）、权益非正。
- **名额隔离**：ETF 空头不占多头名额与板块；方向专属原因码。
- **MFE**：3 日手算路径；`manage` 看到 MFE；拆股后 R 数不变；盘中止损当天不更新、到期离场当天更新。
- **对照**：读取其他持仓的 `manage` 在原单与对照中都只看到本仓；`queue_state`／`fill_state` 原样重放；现金接近上限时对照与原单面对同一余量。
- **门槛 v2**：D2(a) 缺月 → 不可判、66 个月均值边界；D2(b) 回撤为 0 → 不可判；D3 阈值由预算派生、恰等于与略高于边界；D7（M = 0.5S 过、略大不过、S ≤ 0 不过、缺年不可判）；D9 只计股票；三层状态。
- **预算与注册表**：第 16 个摘要被拒；同摘要不重复计数；`BUDGET_RELABEL`；v2 注册表链与锚点（删尾、改写被发现）；`promotion` → `demotion` → 当前状态为降级；降级后旧批次不能再晋级。
- **盲测流程（合成池）**：登记 → 开发合格 → 审查 → 移交 → 封批 → 读前预留 → 中断与并发恢复 → 一次揭晓 → 晋级 → 降级；v1 注册表出现封批 → `HOLDOUT_REUSED`；故意重叠的 CIK 被零重叠检查发现；实现未冻结、锚点缺失、快照被替换 → 拒绝。
- **泄漏**：`market_state(lag=-1)` → `LeakError`；未来值注入、截断后仍污染的快照 → 探针不一致；快照只含白名单列。
- **ETF 菜单与成本**：菜单外 → `SPEC_SCHEMA`；成交额不足 → 不可交易；成本分档边界与压力倍数。
- **v1 不受影响**：v1 `verify` `ok`；v1 实现清单文件哈希不变。
- **混合账户贯通**：股票 + ETF + 期末未平仓的合成账户走 `register` → `dev-eval` → `seal`（固化 `r_stock`）→ `gate`（H2–H5 只计股票）→ 清单资格。

## 5. 验收（`evidence/harness-v2-mvp1-acceptance.md`）

1. astra 审计无未解 Blocker（至多两轮，§7）。
2. §4 全部测试通过；全量测试 0 失败、0 错误。
3. **基线对照**：T0013、T0020 在 v2 引擎下（T0013：`long_slots` 8、`short_slots` 0、同板块 3；T0020：`long_slots` 9、`short_slots` 3、同方向板块 3，其余参数照 v1）重跑 2020–2026。T0013 应与 v1 逐年一致（只做多、无对冲、无 ETF）；T0020 的差异逐项归因（名额隔离、ETF 成本分档）；随机抽 3 笔手算进出场、费用、R 与 MFE。这两条基线只证明兼容与名额隔离，不证明对冲可成交、盲测预算互斥或 Sleeve C 的纯对冲贡献——后三者由 §4 的合成测试证明。
4. v1 全部冻结文件哈希未变、v1 `verify` 通过；v2 规则与实现清单写入且一致；v2 `verify` 通过（锚点、移交记录、v2 承诺、零重叠）。

## 6. 重要未知与延后

| 问题 | 去向 |
| --- | --- |
| 本机 Yahoo／SEC 连接失败（2026-12-10 实测），`regime-v2` 只到 2026-10-26 | 按 §3.3 冻结的缺值规则；2026 只是有覆盖限制的报告年。前瞻与每日运行在联网前无法取当日数据，届时如实标记 |
| D2 卡玛比在熊市年份少时偏宽松 | D1、D7 与盲测 H1 同时约束；不另加 |
| 主题 ETF 成分股的时点归属 | 不做；主题只以 ETF 自身价量出现，个股按 SPDR 板块归属 |
| 研究账自动纳入 `arena_candidate` 的运行成本 | v2-2 决定（每条机制线至多 1 个，取最近一次评估 D3 p 最小者） |
| v1 `seal`／`gate` 仍可被运行 | 冻结代码不能改；v2 用移交记录做检测性控制（§3.8），handoff 写明不再运行 |

## 7. 审计记录

**实现审计第 5 轮（极速核对，Gemini 4 Neon）**（`.local/runs/gemini-harness-v2-impl-r5/audit.md`，**APPROVE**）：复跑第 4 轮 4 个反例全部恢复精确；现金恒等式、净敞口不利情形、容差改写在基础恰达或超上限时严格 0 股；送审版本摘要 `3d1f150b…`（只改 `engine.py`、`evaluate.py`、`gatekeeper.py`）；v1 清单未变；无 Blocker。规则 v2 与实现 v2 可冻结。

**实现审计第 4 轮（快速确认，Gemini 4 Neon）**（`.local/runs/gemini-harness-v2-impl-r4/audit.md`，REVISE）：第 3 轮 B1 的四项原缺陷与 Advisory 全部落实；主会话提请评估的“子账只能使用基础留下的额度”口径判为可接受、不列 Blocker；规则 v2 可直接冻结。唯一新 Blocker：两个检查点从基础敞口剔除离场仓（挂离场、当日到期）或计入排队空单时，没有把对应现金计入，合并权益被错算（健康账户误报 `ABLATION_CAPACITY` 或静默削减有效对冲腿）。处理：盘前检查点现金 = 现金 + 子账现金 + 挂离场仓按收盘平仓现金 − 排队多单 + 排队空单，开盘后检查点现金加上当日到期仓按开盘平仓现金；净敞口上下限各用不利情形（排队空单不成交／排队多单不成交）；`ShadowExitCash` 4 个测试（满仓多头全部到期、部分到期、全部挂收盘止损、空头基础排队新空单配多头腿），四个测试在旧公式下全部失败。Advisory 采纳：容差移进 `max` 内（基础占满上限时严格 0 股）；消融输出加门槛期削减天数 `cut_days_gate`；`show` 同时隐藏 `report_flags`、`report_confounded`。

**实现审计第 3 轮（最终确认，Gemini 4 Neon）**（`.local/runs/gemini-harness-v2-impl-r3/audit.md`，REVISE）：上一轮 B1、B2、B4 与 v2-2 的 N1、N2 干净落实；唯一新 Blocker 是上一轮新增的子账合并容量执行——开盘后按开盘价立即减仓（同日开盘前视）、与收盘单重复减、只有空头腿时仍套多头上限、逐步 10% 减仓截断。处理：开盘后检查点只把削减合并进收盘单；盘前检查点按合并口径改写盘前单；方向上限只绑定对应方向的子账腿；二分一次缩放到位；另外把“上限”定为子账只能使用基础留下的额度（不持有子账腿总是可行，只有合并权益非正才 `ABLATION_CAPACITY`），避免基础仓正好用满上限时因子账费用造成的误判（§3.9；`ShadowCheckpointTiming` 3 个测试）。Advisory 采纳：消融状态与混杂判定只看门槛期（报告年单列 `report_flags`、`report_confounded`）；`hedge_*` 不得同时为自由参数；C 的自由参数比较含键序。

**实现审计第 2 轮（确认，Gemini 4 Neon）**（`.local/runs/gemini-harness-v2-impl-r2/audit.md`，REVISE；Codex 额度用尽，按协议由 Gemini 接替）：第 1 轮 9 个 Blocker 中 7 个完整落实，其余 2 个的残余与 Sleeve C 消融的 2 处缺陷共 4 个 Blocker，均附最小修法、写明修后即可确认冻结。全部采纳：
| 条目 | 修正（代码与测试） |
| --- | --- |
| B1 对照开仓 | `_control_open` 只看次日开盘价，与原单 `_fill` 同一规则（`test_close_missing_does_not_block_the_control`） |
| B2 锚点与密文 | `gate` 在两把锁内、任何盲测读取之前显式核对 v2 锚点；移交时核对 v1 锚点；有秘密种子时密文必须存在且与移交记录一致（`test_truncated_v2_registry_is_caught_before_the_holdout_read`） |
| B3 影子对冲消融 | 两个检查点按“基础 + 子账”与合并权益核对多头、空头、总敞口、净敞口与多头对冲自由现金，超限按比例减子账腿，减不到即 `ABLATION_CAPACITY`；对冲 ETF 拆股在子账内换算；消融状态在混杂、容量、对冲检查失败或未结算时分别为 `ABLATION_CONFOUNDED`／`ABLATION_CAPACITY`／`ABLATION_UNDECIDABLE`；全部汇总只用门槛年份，报告年单列（`ShadowCapacityAndSplits`） |
| B4 C 登记 | 只比较自由网格与基础固定参数键值，允许至多 3 个 `hedge_*` 固定参数（不计入 v1 的 8 个上限）；改标签豁免按基础所在机制线（`CRegistrationRules`） |
| Advisory | 摘要写入 D5／D6 实际所用的 `r_all`；消融均值过滤缺值；`record-review` 的审查者按实际模型记录；Researcher 拒读 `product/.private` 与竞技场目录 |

**实现审计第 1 轮**（`.local/runs/astra-harness-v2-impl-r1/astra-audit.md`，BLOCK；第 2 轮设计修法的主路径已落实，9 个实现 Blocker 均附最小修法，astra 写明“无需重开设计审计”；之后 Codex 额度用完，确认轮按协议由 Gemini 4 Neon 承担）。全部采纳：
| 条目 | 实现修正（代码与测试） |
| --- | --- |
| 1 开盘依赖未来收盘 | v2 的开盘离场、跳空止损、入场成交、占用、开盘估值、到期预排、盘中止损只看当天开盘（盘中看最高／最低）是否存在，不再用要求收盘也存在的 `valid`；同日对照的开仓同一规则（`test_same_open_different_close_same_morning`） |
| 2 盘前容量与开盘权益 | 预估账户从夜间减仓后**保留的腿**构造；各边界取排队单成交／不成交中的不利情形（多头、空头、总敞口、净上限与现金按成交，净下限按多单不成交、空单成交）；开盘检查点用当时现金与开盘价估值检查权益（`test_net_floor_holds_when_queued_longs_do_not_fill`、`test_switching_legs_with_a_full_short_cap`、`test_negative_open_equity_is_flagged`） |
| 3 拆股日对冲单 | 盘前全平单以“执行时实际持股”表示，部分调整随拆股按整股换算（`test_split_converts_the_pending_hedge_close`） |
| 4 回调状态 | 每个回调拿到参数的深拷贝；插件禁止属性赋值与装饰器（`test_nested_params_do_not_carry_between_callbacks`、`test_plugin_state_rules`） |
| 5 混合账户 | 开发 D5、D6 用全部交易（含普通 ETF，与冻结的 v1 口径一致），D3、D9 与 H2 开发基数保留股票口径；盲测切片保留 ETF 的未解析拆股（`test_etf_losses_count`） |
| 6 D10 发送边界 | 引擎记录每天实际送给正式宿主的 `market_state`，独立重算与截断重算都与这份记录比对；11 只 SPDR 不齐即 `sector_above50 = None`（`test_a_poisoned_send_is_caught_even_if_no_plugin_reads_it`、`test_sector_breadth_needs_all_eleven`） |
| 7 字节一致 | 规格与插件只读一次，摘要、校验与执行共用同一份字节（`register`、`dev-eval`、`seal`、`gate`、`baseline`）；`gate` 在锁内读入并固定待执行内容；`dev-eval` 开始时固定实现摘要，结束时漂移即拒绝登记（`IMPL_DRIFT`） |
| 8 移交与冻结输入 | 移交核对实际密文哈希；v1 注册表用其可信锚点核对；未完成有效移交不能冻结实现；规则快照已存在时须与获批设计逐字节一致；封批、揭晓与 `verify` 核对冻结的开发池与快照指纹（`frozen_inputs_ok`） |
| 9 揭晓后中断 | 同一批次、同一输入的已持久化有效结果可幂等补齐晋级，不重读盲测、不重算；预留之后、揭晓之前 v1 出现盲测记录 → 结果作废（`test_interrupted_after_the_result_completes_promotions`、`test_v1_record_after_the_reservation_invalidates`） |
| Advisory | 检查点测试改为按记录的开盘价复算 `after_moc` 剩余腿的方向与总额；Researcher v2 真实权限探针（合成目录）：四个研究命令放行，`baseline`／`seal`／`gate`／`freeze-rules`／`demote`、v1 CLI、任意 Python、`ls`、读私有路径诱饵与 `.claude`、写 v1 策略目录全部被拒（`.local/runs/harness-v2-permprobe/session/`）；“从未读取”改为“无候选盲测记录” |

**第 2 轮**（`.local/runs/astra-harness-v2-core-r2/astra-audit.md`，BLOCK；B5、B6 设计层已解决，B1–B4、B7 部分解决，5 个新 Blocker，均附确切修法；astra 写明“按协议无需第三轮设计审计，只有主会话坚持截止后信息同收盘成交、或坚持揭晓 A2 后再选 B2 仍声明整版 5% 才需用户裁决”）。第 2.1 版全部采纳 astra 的修法，没有坚持原方案，因此没有需要用户裁决的分歧；修法的实现与回归测试交实现审计确认：
| 条目 | astra 第 2 轮指出 | 第 2.1 版处理（代码与测试） |
| --- | --- | --- |
| N1 对冲额度与不可判 | 加仓在检查之后还能冲破上限；缺价、负权益漏报 | 加仓额 ≤ L − 已保留各腿；所有检查点先验权益；需要执行而无价 → `HEDGE_INVARIANT`（§3.5 第 2 条；测试 `test_additions_never_exceed_the_room_left`、`test_required_reduction_without_a_price_is_undecidable`、`test_preopen_reduction_without_an_open_is_undecidable`、`test_non_positive_equity_is_undecidable`） |
| N2 下单时点 | 盘中止损无法证明赶上收盘单；同一开盘看基础单结果再定对冲；`has_bar` 依赖收盘 | 两个可证实检查点（盘前单用前一收盘、开盘后收盘单用开盘）；盘中止损的残余到下一开盘并计量；对冲成交只看当天开盘／收盘价是否存在；“不翻向”统一为“每张单在定量价格下不翻向 + 残余计量”（§3.5 第 2 条；测试 `test_intraday_stop_residual_until_the_next_open`、`test_gap_stop_is_known_at_the_open_and_cut_at_that_close`、`test_moc_after_the_open_is_sized_at_the_open_not_the_close`、`test_drift_is_measured_and_cut_at_the_next_open`） |
| N3 `manage` 与对照 | 参数版本泄露他仓；插件可变状态；`fill_state` 缺占用 | `manage` 只给本仓与当日版本；`MarketState` 只读；插件禁止跨调用状态；成交时重查名额与板块并写入 `fill_state`，替换单用同一判定（§3.2、§3.3、§3.5 第 1 条、§3.7；测试 `test_manage_sees_only_its_position_and_versions`、`test_market_state_lag_and_read_only`、`test_plugin_state_rules`、`test_fill_rechecks_the_slot_still_held`） |
| N4 ETF 菜单 | 菜单外 ETF 可成交；对冲把不可入场的成本替换为离场成本 | `Eligibility2.tradable` 强制 `etf_trades`；对冲新开／加仓须过菜单准入且有入场成本档（§3.5 第 5 条；测试 `test_etf_outside_etf_trades_is_not_tradable`、`test_illiquid_hedge_is_not_opened`） |
| N5 B2 自适应 | 揭晓 A2 后选 B2 不能声明整版 5%；检测性控制有并发窗口 | 一次密封 A2 + B2，揭晓一次；预留与揭晓在 v1、v2 两把锁内复核，冲突即作废（§3.8；测试 `test_seal_once_reveal_once_promote_demote`、`test_v1_holdout_record_invalidates_the_reveal`、`test_transfer_slices_and_overlap`） |
| B7 补充 | 观察区须含 LLM 影子差异 | 总设计 §10.2 与 v2-4 验收写入：只有研究候选且有影子差异时，正式动作为空，附录列出候选、规则轨与影子轨差异并标注“研究观察，非正式指令” |
| Advisory | 恒真断言；`{}` 撤销未记入 `decisions`；§10.3 的 FRED 表述 | 测试改为逐开盘检查点记录（`hedge_log`）；`decisions` 区分 `None` 与 `{}`；§10.3 改为 Yahoo 三列白名单 |

**第 1 轮**（`.local/runs/astra-harness-v2-core-r1/astra-audit.md`，REVISE，7 个 Blocker）：
| 条目 | astra 指出 | 第 2 版处理 |
| --- | --- | --- |
| B1 对冲时序 | 用收盘价定减仓股数又按收盘价成交是前视；多腿净额可掩盖同向腿；无行情、权益非正不能当通过；显式空目标与无带减仓 | 承诺检查点改为“开盘检查点严格 ≤ L + 每个收盘标记逐腿方向”；盘中／到期离场的同步减仓按开盘已知价格定股数、收盘成交；先减后加、安全取整；对冲只允许单向基础仓（价格漂移不能改变 B 的符号）；无行情或权益非正 → `HEDGE_INVARIANT` 不可判；`{}` 撤销；减仓无带（0.25% 零头容差）；`hedge_drift_max` 报告漂移（§3.5 第 2 条，测试已实现） |
| B2 对照账户状态 | 对照须重放 `queue_state` 与 `fill_state`；v1 批量 `manage` 让对照仓看到从未存在的组合 | 重放两者并保留跨方向代码去重；`manage` 只看本仓，原单与对照同一规则（§3.3、§3.7） |
| B3 快照时点 | FRED 当前版本不能证明当时可得；须列白名单；宽度只用当期发行人集合 | 移除 FRED 字段；白名单三列；宽度与成员只用被评估集合；探针比较全部字段并做注入测试（§3.3、§3.4） |
| B4 盲测复用 | 独立注册表没有注销 v1 入口；预算与 B2 的有效性 | 移交记录绑定 v1 注册表头、原承诺与面板；v1 出现任何封批即 `HOLDOUT_REUSED`；两半各一次、读前预留、恢复只认原摘要；说明 B2 的 Bonferroni 有效性（§3.8） |
| B5 假通过 | v1 允许实现未冻结；成员 MAC 域不一致；Researcher 入口 | 封批与盲测硬性要求 v2 规则与实现都已冻结、锚点与移交核对；两侧同一 v2 成员函数并有阳性用例；清单绑定钩子、设置、权限与快照脚本；Researcher 真实权限探针（§3.1、§3.8、§3.10） |
| B6 Sleeve C 混杂 | 对冲费用改变权益与股数，AST 相同不保证规格相同 | 改为影子对冲账 + 基础成交流与 `base_trial` 逐笔相同的实证检查；真实组合效果另报（§3.9） |
| B7 观察区 | 用户清单出现研究候选违反宪法 | 用户 2026-12-10 v2 指令明确要求每日清单底部有“研究观察，非正式指令”区。处理：正式清单（MD 正文的动作部分、JSON、`content_sha256`）只含当前有效的 v2 晋级策略；研究观察写在独立附录文件（自带哈希），MD 只在正式清单之后以链接与摘要呈现并逐行标注“研究观察，非正式指令”，不进正式 JSON；三个输入（只有研究候选、只有开发合格、晋级后降级）都必须得到空的正式动作（v2-4 测试） |
| Advisory | H4 回撤取全账户；ETF 跌破最低档的处理；2026 缺值；D2／D3 的统计表述；D7 的未舍入判定；`gate-v2.json` 四处不一致 | 全部采纳：§3.5 第 5 条、§3.3 缺值规则、§2 与 §3.8 的统计表述（含 DSR 偏度理由更正）、D7 判定口径；`gate-v2.json` 改为 D3 由预算派生、删除 FRED 字段、容差单位写明、语义以带测试的代码为准 |

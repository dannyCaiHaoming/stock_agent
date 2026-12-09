# MVP 1：Harness Core——三池隔离评估底座与不可变门槛

总设计依据：[design.md](../design.md) §2–§5
设计：第 3.5 版（按 astra 第 1–6 轮 Blocker 修订，§12；3.1 改“曾接触”为研究对象级，§4.2；3.2 修价格公式、H2 开发基数、B2／B5／B8 剩余缺口；3.3 以历史代码归属核清研究对象身份、3.4 连续改名逐跳回接、3.5 改名遍历与行序无关，§4.2），第 3 轮 BLOCK 后经用户裁决（零股代理、冻结前接触范围），第 4–6 轮仅 B2 未决，按用户裁决第 3.5 版修正后冻结规则；实现：合成数据测试全过；验收：部分完成
更新时间：2026-12-09（JST）

## 1. 当前核心目标

- **服务总设计的目标**：先立门槛、后做演化。建成防篡改、零泄漏、支持多空与 ETF 对冲年度结算的评估底座与不可变门槛 v1；后续 MVP 只能使用、不能修改它。
- **一个明确结果**：用 `scripts/harness.py` 对 S1a（策略 v2 规则改写的插件）跑开发池年度体检，得到逐年净收益、对 SPY／QQQ 超额、领先 ETF 捕捉率、R 分布、回撤、换手、对照、失败归因与门槛 v1 逐条判定；三类负面注入全部被拦截；盲测池构建完成并证明零重叠。
- **最小验收链路**：规则冻结（本设计 + `gate-v1.json` 经审计锚定）→ 合成数据调试 → 登记 S1a → 开发池评估（2020 起的连续账户、截至 2025-12-31 的门槛评估 + 2026 报告续跑、成本、对照、泄漏探针）→ 门槛判定 → 注册表追加 → 20 个既有 S1a 事件与一个向下跳空样例逐笔复现 + 3 笔组合层手算 → 负面注入被拦截 → 实现验收后写入实现清单。
- **必须保留**：Researcher 不接触盲测池；评估语义冻结后只能另起版本；先登记后评估；全部时点数据；券商只读；产物只在 `.local/`。
- **本次不做**：新策略（只有 S1a 基线与测试用合成插件）；盲测提交（MVP 1 不消耗预算，只用合成半池走通流程）；前瞻每日运行（引擎提供逐日步进与前瞻模式接口，运行在 MVP 4／5）；LLM 调用。

## 2. 现状、缺口与取舍

- **已有**：`plan_math.size_position`（Decimal 风险算术与错误码）与 `restore_split_prices`／`split_factor`；`decision_events.earnings_follow`（S1a 的 σ 与反应口径）；`data_tools.get_price_history`（Yahoo 日线 `open high low close adj_close volume`，`close` 只做拆股调整、`adj_close` 另含分红；附 `dividends`、`splits`，分红金额为拆股调整后口径）、`data_tools._submissions`（SEC 最近块 + 历史分页）；`product/mcp/live/market.py` 的锁定 XNYS 交易日历（`exchange-calendars` 4.13.2，含提前收盘）；`risk.py`／`portfolio.py` 的多头组合约束；阶段 A 模拟与 20 个窗口 S1a 事件的联网核对（`fucxxx-codex-spec/evidence/repo-hygiene-online-check.md`）。
- **缺口**：策略规格与插件接口；组合层逐日引擎（实际股数、公司行动、多空、对冲、借券、现金）；年度对标与对照；注册表与多重检验；盲测池与权限隔离；冻结机制。
- **取舍**：
  - 引擎为浮点逐日步进器；风险算术调用 `plan_math.size_position`（空头镜像调用），成本下限沿用其每边 10 bps；组合约束语义在引擎里按同名规则实现，MVP 5 发布前再用扩展后的 `RiskPolicy` 复核清单。理由：逐日 × 数百只 × 多年用 Decimal 过慢，且 Mandate 构造时拒绝空头。
  - **两段冻结**：先冻结规则（本设计、`gate-v1.json`），审计锚定后才碰真实数据；合成数据调试不限次数；真实数据从第一次运行起就登记、计入试验数，记录当次实现与数据摘要；实现验收后再冻结实现清单，绑定实际验过的版本。
  - P／D0 用 Harness 自己的实现（按实际收盘时刻），不直接调用 `decision_events.pead_d0`（它固定以 16:00 选 P，提前收盘日会多算一段公告前收益）；普通交易日两者一致。
  - 盲测池只证明横截面泛化；时间样本外只能靠前瞻（总设计 §8）。
  - 引擎在 MVP 1 就实现空头、组合内对冲与前瞻否决接口，使 MVP 3／4 不需改冻结文件；这一承诺以 §8 的合成端到端测试为前提。

## 3. 设计与接口

### 3.1 冻结范围与清单

| 对象 | 内容 | 何时冻结 |
| --- | --- | --- |
| 规则清单 `evals/harness/manifests/rules-v1.json` | 审计通过时本设计的原文快照 `evals/harness/rules/harness-core-rules-v1.md` 与 `evals/harness/gate-v1.json` 的 SHA-256（活的设计文件之后可追加实施结论，规则以快照为准） | 审计 `APPROVE` 后、首次真实数据运行前，由 `scripts/harness.py freeze-rules --report <审计报告>` 写入 |
| 实现清单 `evals/harness/manifests/impl-v1.json` | `product/harness/` 全部模块（`api spec data engine plugin_host runner harness_eval stats probe promotion_gate registry holdout frame isolation gatekeeper`）；语义依赖 `product/deterministic/plan_math.py`、`decision_scoring.py`、`product/mcp/live/market.py`；`scripts/harness.py`、`scripts/harness-researcher.sh`；`evals/harness/researcher-permissions.json`；沙箱配置；开发池面板快照哈希；`dev-v1.txt`、`frame-v1.csv`、`holdout-v1.commit.json` 的哈希 | MVP 1 验收与实现审计后，由 `freeze-impl --report <审计报告>` 写入 |

清单只列文件与哈希，不含自身。外部审计记录 `evals/harness/audits/<rules|impl>-v1.json` 写明：所批准清单的路径与 SHA-256、审计报告路径（`.local/runs/<run-id>/astra-audit.md`）与报告 SHA-256、结论。测试与 Gatekeeper 都核对：文件哈希 = 清单；清单哈希 = 审计记录中批准的值；本机存在报告时其哈希一致。实现冻结前的真实运行在 `dev_eval` 中记录当次实现摘要（同一组文件的 SHA-256 集合）与面板摘要。改动须另起 `harness-gate-v2`（新清单、新审计），旧条目保留。Researcher 会话对清单、审计记录、注册表与 `product/` 没有写权限（§3.10）。

### 3.2 `strategy_spec/v1`（`spec.json`）

| 字段 | 要求 |
| --- | --- |
| `spec_version` | `"strategy_spec/v1"` |
| `strategy_id`、`version`、`family` | slug；`version` 正整数；同一 `(strategy_id, version)` 的规格与插件哈希不可变 |
| `mechanism_hypothesis` | `mechanism`（≥ 80 字）、`economic_rationale`（≥ 40 字）、`mechanism_class`（`earnings_repricing`、`sector_leadership_diffusion`、`volatility_compression_expansion`、`event_drift`、`risk_regime_hedge`、`flow_liquidity`、`weak_stock_short`）、`falsifiers`（≥ 2 条）、`expected_regime` |
| `universe_scope` | `min_price`（≥ 5）、`min_adv_usd`（≥ 5e6）、`min_history`（≥ 60）、`etf_trades`（`false` 或菜单内 ETF 清单：ETF 作普通交易，计入组合净值与开发池 R（D5、D6）；H2 的开发基数与盲测统计只取股票发行人，见 §5） |
| `signal_inputs` | ≤ 4 个，每个 `name`、`definition`、`mechanism_link` |
| `entry_mechanism` | `description`；`max_gap_pct`：`null` 或 (0, 0.2]（开盘相对参考价的双侧允许偏离） |
| `exit_and_stop_geometry` | `stop_mode`（`close`／`intraday`／`hybrid`）；`hard_stop_R`（`hybrid` 必填，≥ 1）；`max_hold_sessions`（1–120）；`manage`（是否调用插件 `manage`） |
| `position_and_hedge_policy` | `direction`（`long`／`short`／`long_short`）；`risk_per_trade`（小数 (0, 0.02]，0.003 = 0.3%）；`max_positions`（≤ 30）；`max_per_sector`；`max_position_weight`（≤ 0.25）；`long_cap`（≤ 1.0）；`short_cap`（≤ 0.6）；`gross_cap`（≤ 1.6）；`net_range`（⊂ [−0.5, 1.0]）；`hedge`：`null` 或 `{"instruments": [菜单内], "max_ratio": (0, 1.0], "rebalance_band": ≥ 0.02}` |
| `param_budget` | `fixed_params`（≤ 8，每个 `value` + `justification` ≥ 20 字）；`free_params`（≤ 3，有限 `grid`，组合 ≤ 27） |
| `llm_hook` | `null` 或 `{"mode": "shadow", ...}`（门槛 v1 不允许 `filter`） |

错误码：`SPEC_SCHEMA`、`SPEC_MECHANISM_MISSING`、`SPEC_FALSIFIERS`、`SPEC_PARAM_BUDGET`、`SPEC_INDICATOR_SOUP`、`SPEC_LLM_HOOK`、`PLUGIN_IMPORT`、`PLUGIN_FORBIDDEN_NAME`、`PLUGIN_MAGIC_NUMBER`、`PLUGIN_TICKER_LITERAL`、`PLUGIN_IO`。
**插件 AST 规则**：import 只允许 `math statistics collections dataclasses typing numpy product.harness.api`；禁止 `open exec eval compile __import__ globals locals vars getattr setattr delattr input print breakpoint`、`global`、`nonlocal`、异步与生成器语法、以下划线开头的名称与属性；数字字面量只允许 0、1、2、−1、0.5、100、252；不得出现 `^[A-Z]{1,5}$` 形式的字符串字面量。
**禁用名**：把标识符、字符串与规格的内容字段（机制、理由、失效条件、`signal_inputs`、入场描述、参数名）按 `_`、驼峰与非字母数字切成词元逐词匹配（不做子串匹配，规格键名不参与）：`macd rsi kdj stoch stochastic bollinger boll cci williams ichimoku parabolic sar adx aroon obv goldencross deathcross doji hammer engulfing harami`，及相邻词元 `golden cross`、`death cross`、`ema cross`、`sma cross`、`ma cross`、`morning star`、`evening star`。静态校验只拦截名称；机制被完全改名的指标拼凑由 astra 机制审查判断（验收注明拒绝发生在哪一层）。

### 3.3 插件 API、数据流与时点

```python
def candidates(ctx: DayContext) -> list[Signal]                    # 必需；t 日收盘后调用
def manage(ctx: DayContext, pos: PositionView) -> Action | None    # 可选
def hedge(ctx: DayContext) -> dict[str, float]                     # 可选；工具 → 目标权重（相对权益，负为空头）
```

- `Signal(ticker, side, stop, priority=0.0, tag="")`：`side` 为 `"long"`／`"short"`；`stop` 二选一：`StopLevel(price)`（t 日实际价格单位）或 `StopClipOpen(raw, sigma, lo, hi)`——在成交开盘确定，多头距离 = clip(开盘 − raw, lo·σ·开盘, hi·σ·开盘)、止损 = 开盘 − 距离；空头距离 = clip(raw − 开盘, …)、止损 = 开盘 + 距离（带符号差，与阶段 A 一致：多头 raw 100、开盘 90、σ 2% → 距离 1.8、止损 88.2）。`priority` 大者优先。
- `Action`：`Exit(reason)` 或 `TightenStop(price)`（多头只能上移、空头只能下移，且不得越过当前收盘）。
- `PositionView`：`ticker side shares entry_day sessions_held fill_price stop initial_stop risk_per_share unrealized_R params_version`（t 日实际价格单位）。
- `DayContext`（只读）：`day`；`params`（当日生效版本）；`params_of(version)`（只含当日生效版本与在持仓位所需的旧版本）；`universe()`；`shortable()`；`bars(ticker, n, lag=0)`（截至 t−lag，字段 `dates open high low close volume dollar_volume`；`lag < 0` 抛 `LeakError`）；`sector_of(ticker)`；`etf_bars(symbol, n, lag=0)`；`earnings(ticker)`；`earnings_today()`；`positions()`；`sigma(ticker, n=20)`（截至 t 的 n 个日收益总体标准差）。
- **数据流（只含截至 t 的独立数据）**：插件运行在单独的**插件宿主进程**（§3.10 沙箱）中。可信引擎进程持有面板；每个交易日收盘后只向宿主追加当日数据：各代码当日 `open high low close volume dollar_volume` 的实际值、当日相对前一交易日的总收益比（由相邻两日 Yahoo `adj_close` 之比得到，只含两日之间的分红拆股）、当日可交易与可做空名单、当日新可见的财报事件、持仓视图、需要的参数版本。宿主从这些追加数据自己累积历史并生成锚定序列；它从不持有 t 之后的任何行，也拿不到 `adj_close` 水平值（水平值隐含未来分红）。插件的返回值以 JSON 回传，由引擎校验。
- **价格口径**（第 3.2 版更正公式）：`锚定收盘[k] = 实际收盘[t] ÷ ∏_{j=k+1..t} 总收益比[j]`（k ≤ t；末根等于 t 日实际收盘）；第 k 根的开、高、低按 `锚定收盘[k] ÷ 实际收盘[k]` 同比例缩放。无公司行动时锚定序列等于实际价格（收盘 100、110 原样保留）；k 与 t 之间有分红或拆股时，过去的价格按其总收益折算。成交额 = 实际收盘 × 实际成交量（不缩放）。验收：无公司行动的两根原样保留；一次 2 美元分红（前收 100、除息日收 99）后前一根为 98。
- **事件时点**：按锁定 XNYS 日历的实际收盘时刻 C（16:00 或提前收盘 13:00）。P／D0：交易日 09:30 前受理 → P = 前一交易日、D0 = 当日；[09:30, C) → P = 前一交易日、D0 = 下一交易日；≥ C 或非交易日 → P = 受理日（若为交易日）或之前最后一个交易日、D0 = 下一交易日。**公告可见**：受理 < C → 当日收盘可见；否则下一交易日收盘可见。同股同 D0 取最早受理。`earnings(ticker)` 返回可见事件：`accepted_ny`、`p_offset`（≤ 0）、`d0_offset`（盘中公告时为 +1，此时没有 D0 观测值）；反应只能在 `d0_offset == 0` 时计算。SEC 历史分页显式覆盖 2018-01-01 起。
- **盲测模式**：代码换成假名（`H` + HMAC 前 10 位十六进制，用途前缀 `holdout-v1:alias:`），板块 ETF 照常。

### 3.4 价格、单位与公司行动

- **面板**存实际交易口径：OHLC = Yahoo 拆股调整价 × 该日之后的累计拆股因子；成交量 = 拆股调整量 ÷ 同一因子；每股现金分红 = Yahoo 金额 × 同一因子，记在除息日（非交易日顺延到下一交易日）；拆股比例记在生效日；Yahoo `adj_close` 只在可信端用于计算相邻日总收益比。
- **引擎**用实际美元价格与整数股：下单、取整、R0、成交约束都用当时价格。开盘前处理公司行动：多头现金 += 股数 × 每股分红，空头现金 −= 同额；拆股时持仓股数 × 比例，止损、成交价、每股风险 ÷ 比例；**未执行的挂单同样换算**（股数 × 比例，参考价、`StopLevel.price`、`StopClipOpen.raw` ÷ 比例）。**零股只属于已持有的股份**：反向拆股后持仓股数向下取整，零股按生效日开盘价折现入账、不收费用（纸面代理：免费数据没有发行人实际支付的零股结算额；差额只涉及不足 1 股，报告计数 `CASH_IN_LIEU`；用户 2026-12-09 裁决采用，见 §12 第 3 轮）；生效日没有开盘价 → 无可入账金额 → `UNSETTLED_POSITION`；取整后为 0 股 → 该仓以零股结算了结（`cash_in_lieu`，无离场费用）。**挂单没有股份**：股数按比例换算后向下取整，不产生零股现金。
- **未完成末根**：前瞻模式丢弃 `last_row_incomplete_session` 标记的末根（沿用 `plan_math.as_traded` 的规则）；历史区间截止于过去，不涉及。
- **拆股无法解析**：保留该代码，面板标记；该代码在评估期内进入过可交易名单，本次评估即判“不可判”（`CORPORATE_ACTION_UNPARSED`），不静默删除。
- **验收**（合成）：在 t 之后加入 2:1 拆股与每股 1 美元分红，t 及之前的信号、可交易性、成本档、股数、净值逐项不变；跨除息日、跨周末的空头一笔手算核对现金、借券与 R；t 收盘挂单、t+1 开盘前拆股，挂单按比例换算后正常成交。

### 3.5 引擎（`engine.py`）

**唯一事件表**（t 日）：
1. 开盘前：当日公司行动（分红、拆股，含挂单换算）。
2. 开盘：(a) 已挂离场单（前一收盘的收盘止损、插件离场、强制离场）按开盘价成交，每个持仓当日最多成交一次；(b) 对仍持有的仓位检查开盘跳空：`hybrid` 开盘越过硬止损、`intraday` 开盘越过止损 → 按开盘价离场；(c) 按优先级执行入场单（同分按代码 HMAC 排序）；(d) 对冲调仓。
3. 盘中：只对开盘后仍持有的仓位（含当日新成交）检查最低／最高价：`hybrid` 硬止损、`intraday` 止损 → 按止损价离场。
4. 收盘成交：持有满上限的仓位（成交日为第 1 个交易日；到期日在入场时已知，视作预排的收盘单）按收盘价离场并计费用。
5. 收盘记账：估值；借券按收盘空头市值 × 年化 ÷ 252；现金收益 = 前一收盘自由现金 × BIL 当日总收益；写当日唯一的日终净值。
6. 收盘后决策（形成下一开盘的订单）：(a) 收盘越过止损 → 挂离场；(b) 未实现净亏损超过权益 4% → 挂强制离场（触发线，跳空超损照记，可令 D6 失败）；(c) 插件 `manage`；(d) 插件 `candidates` → 入场单；(e) 插件 `hedge` → 对冲目标。

**入场**：参考价 `ref` = t 日实际收盘；预算 = `risk_per_trade` × t 日净值。`StopLevel` 用 `plan_math.size_position(ref, stop, 预算)`（空头 `size_position(stop, ref, 预算)`）；`StopClipOpen` 以 `ref` 代入开盘估算止损后同样计算（只用于预算股数；成交时按实际开盘重新确定止损，不以估算止损拒单）。`RISK_BUDGET_TOO_SMALL` 或截为 0 股 → 放弃并记原因；`STOP_NOT_BELOW_ENTRY` → 信号无效。依次按单仓权重、成交额参与率 ≤ 5%、多／空／总／净敞口（含对冲 ETF）、板块持仓数、最大持仓数截断（只减不增）。开盘成交时：开盘不在 `max_gap_pct` 区间内或已越过 `StopLevel` 止损 → 未成交；按开盘价重查单仓、多／空／总／净上限与现金（多头需自由现金 ≥ 成交额 + 成本），超限只减股数，减到 0 记未成交。
**R**：每股风险 = |开盘（未计滑点）− 初始止损|；R0 = 每股风险 × 成交股数。滑点、借券、分红、跳空都进净损益，不改 R0。
**止损**：`close`（收盘越过 → 下一开盘）；`intraday`（盘中触及 → 止损价，开盘已越过 → 开盘价）；`hybrid`（`close` + 硬止损 = 成交开盘 ∓ `hard_stop_R` × 每股风险）。
**行情缺失与结算**：持仓无行情的日子按最近价估值并标陈旧，离场单顺延；陈旧超过 20 个交易日，或评估截止时仍陈旧，或序列提前结束且没有可核实的收购／清算金额（v1 没有这类数据源）→ `UNSETTLED_POSITION`，本次评估判“不可判”。期末仍持有的仓位按截止日收盘估值（`marked`）。
**现金**：自由现金 = 现金 − 空头当前市值；为正时按 BIL 计息；空头卖出所得不计息、无融券返息；多头不加杠杆。
**成本**（每边，含佣金，只扣一次）：按**执行时所用决策日**的 20 日美元成交额中位数分档，下界含等号——≥ 10 亿 10 bps；[2.5 亿, 10 亿) 12；[0.5 亿, 2.5 亿) 20；[1000 万, 5000 万) 35；[500 万, 1000 万) 60；离场时若已跌破 500 万，按 100 bps（流动性不足离场档）。ETF 一律 10 bps。借券年化：≥ 2.5 亿 1.0%；[0.5 亿, 2.5 亿) 2.5%；[1000 万, 5000 万) 6.0%；持有中跌破 1000 万按 10%；新开空头要求 ≥ 1000 万；ETF 0.5%。压力情景：滑点与借券各 × 2。报告注明：成交额不证明有券可借，2× 不覆盖难借股票的真实费用。
**状态与模式**：状态可 JSON 序列化；`step(t)` 推进一个交易日。模式 `backtest`、`holdout`、`forward`：只有 `forward` 接受外部否决（§3.6）。

### 3.6 对冲与否决

- **晋级对象**是“基础策略 + 声明的对冲规则”整体：登记、盲测、晋级、发布都绑定规格、插件、选参表与面板的全部哈希。报告三条净值：基础（不含对冲损益）、对冲、合并；年度条件按合并净值判，R 条件按基础交易判。
- **对冲约束**（引擎强制）：工具只能是规格声明且在菜单内的 ETF（SPY、QQQ、IWM、SMH、11 只 SPDR 板块）；每笔对冲方向与基础净敞口相反；对冲合计（带符号）的绝对值 ≤ `max_ratio` × |基础净敞口|，即最多把净敞口降到 0，不能翻向；基础净敞口为 0 时目标强制为 0；超出部分按比例缩小并记 `HEDGE_CLIPPED`。方向性 ETF 交易只能走 `etf_trades` 的普通交易。
- **否决**：`backtest`／`holdout` 模式拒收外部否决（`VETO_NOT_ALLOWED`）。`forward` 模式的否决记录必须含 `signal_id`（= SHA-256(策略|版本|决策日|代码|方向) 前 16 位）、`decided_at`（UTC）、`model`、`input_sha256`；晚于下单截止（下一常规开盘）或字段不全的否决无效并计数。门槛 v1 下 LLM 只能影子运行。

### 3.7 评估驱动（`harness_eval.py`）

- **区间与账户**：取数 2018-06-01 起；2019 只用于选参训练（影子账户）；**正式账户**从 2020 年第一个交易日以 1,000,000 现金启动。**门槛评估**用截至 2025-12-31 的截断面板（删掉 2026 全部数据，账户、参数可见性与全部判定不变）；**报告续跑**用截至 2026-11-30 的面板（2026 只报告）。
- **连续账户 walk-forward**：每个网格组合在截断面板上从 2019 起各跑一个影子账户（只用于选参）。第 Y 年（2020–2025；报告续跑另含 2026）的新信号使用在 [2019-01-01, Y−1 年末] 上“年化净超额 SPY”最高的组合（同分取最大回撤较小者，再按网格顺序）。正式账户只有一个：旧仓按入场参数管理到离场，新信号用当年参数，真实换手逐笔计费。插件只拿到当日生效版本与在持仓位的旧版本。选参表（年份 → 组合）及其哈希写入 `dev_eval`；Gatekeeper 在盲测池上**沿用同一张表**，盲测池上选参 0 次。无自由参数时只有一个组合、无影子账户。
- **交易统计口径**：门槛期内成交的全部交易计入 R 统计、D5／D6／H2／H4 与配对差；截止时仍持有的按截止日收盘的可得净损益计 R，标 `marked`，不剔除。
- **逐年与全期指标**：年净收益；SPY、QQQ、BIL 同期总收益与超额；跑赢 SPY 的年数；六年复合财富相对 SPY；滚动 12 个月超额（按月）；当年领先 ETF 分两组事后报告（宽基 SPY／QQQ／IWM；板块与主题 SMH、IGV、XBI、ITA、KRE、XHB、GDX、TAN、URA、ARKK 与 11 只 SPDR）及捕捉率（领先者 ≤ 0 时为空）；年内最大回撤；平均总／净／多／空敞口；换手；滑点与借券占净值；交易数、平均与中位 R、胜率、平均盈 R、平均亏 R、盈亏比、R < −2 比例、最差 R、平均持有天数、单笔最大净亏损占入场时净值；基础／对冲／合并三条净值；全期年化收益、波动、Sharpe（相对 BIL）、月度主动收益信息比率、最大回撤、R 分位数。不可计算项记 `null`，门槛判“不可判”。
- **同日选股增益对照（反事实替换单笔）**：配对单位是策略在门槛期的每张入场单（含未成交）。对每张单，在同一决策日从“当时本可下单”的名单中无放回抽 5 只：同池当日可交易（空头用可做空名单），排除该单代码、当日已持有与已下单代码，且所属板块在该单排队位置仍有名额；种子 = HMAC-SHA256(`ctrl-v1`, 决策日|方向|该单代码)。每个对照**只替换这一张单**：沿用原单排队时与成交时面对的同一账户状态（排在它之前的订单已占用的美元余量、净值、现金、名额），按同一规则确定股数与成交（同方向、同成交区间、同成本、同止损构造：`StopLevel` 的距离按决策日 σ 倍数 (ref − stop) ÷ (σ_t × ref) 移植，`StopClipOpen` 的 raw 距离按同一 σ 倍数移植后开盘按相同 lo／hi 裁剪）；成交后对照仓按同一止损、硬止损、到期与插件 `manage` 单独演进，强制离场线用原账户当日净值；对照仓不影响原账户后续订单。未成交记 R = 0（两侧相同）。配对差 = 原单 R − 5 个对照 R 的均值；可抽名单不足 5 只的单不配对；配对覆盖率 < 90% → 不可判。统计见 §3.8。
- **持有对照（独立等权账户）**：同一初始净值，从 2020 年第一个交易日起；每年最后一个交易日收盘已知的全池可交易名单，次一交易日开盘等权买入（整数股，余数留作现金按 BIL 计息），持有到次年同一时点卖出全部并重建；每笔按同一成本分档计费（再平衡日开盘、以前一交易日的成交额分档）。**无行情的持股冻结**：份额不变、按最近价估值，不能卖出、也不算作现金；再平衡日只卖出当日有开盘价的持股，所得现金（加原有现金）等权买入新名单（冻结的代码不在新名单内）；冻结的持股恢复行情后照常持有，到下一个再平衡日再处理。连续无行情超过 20 个交易日，或评估截止时仍无行情 → 持有账户不可结算，D4 判“不可判”（即失败）。不受策略的持仓数与板块上限约束。
- **失败归因**（`attribution.json`）：`SECTOR_CAPTURE_LOW`、`COST_DRAG`（成本 ÷ 毛利 > 30%）、`STOP_WHIPSAW`（被止损离场后 20 个交易日内收盘回到入场价另一侧的比例 > 40%）、`BEAR_UNHEDGED`（SPY 年收益 < 0 且策略亏损多于 SPY）、`YEAR_CONCENTRATION`（最好一年贡献 > 累计超额 50%）、`LOW_EXPOSURE`（平均总敞口 < 30%）。
- **泄漏探针**：独立实现（不调用 `data.py` 的事件与资格函数）直接从原始受理时间、XNYS 日历与原始 Yahoo 行重建截至 t 的追加数据流，喂给一个新的插件宿主；抽 30 个决策日（20 个有信号日 + 10 个随机日，种子固定），比较候选（代码、方向、止损参数、优先级）、管理动作与对冲目标；任何不一致 → `LEAK_PROBE_MISMATCH`。另有六个固定时点样例（盘前、盘中、16:00 整、盘后、周末、13:00 提前收盘后），断言可见日、P、D0 与反应值。
- **输出**：`.local/runs/harness-dev-<试验>-<时间>/`：`report.md`、`metrics.json`、`trades.csv`、`attribution.json`、`control.json`、`params-table.json`。CLI 把报告摘要与归因直接打印到标准输出（Researcher 不读 `.local/`）。

### 3.8 统计口径（`stats.py`）

- **月度主动收益** a_m = (1 + r_m) − (1 + SPY_m)，T = 72（2020-01～2025-12）；月度 SR = mean(a) ÷ sd(a)（样本标准差，不年化）。
- **D2 被检验的 SR** 来自待晋级对象的正式连续账户。**跨试验方差 V** 由本门槛版本下各已完成试验摘要的月度 SR 估计（每个网格组合用其影子账户在 2020–2025 的 72 个月度主动收益；无网格时用正式账户），下限 1/T。判定所用的 N、参与估计 V 的 SR 集合与注册表序号固定在同一登记截面，写入 `dev_eval`。
- **Deflated Sharpe**：γ̂3 样本偏度、γ̂4 样本峰度（非超额，均以总体矩计算）；SR0 = √V × ((1 − γ)Φ⁻¹(1 − 1/N) + γΦ⁻¹(1 − 1/(N·e)))，γ = 0.5772156649，N = 1 时 SR0 = 0；DSR = Φ((SR̂ − SR0)√(T − 1) ÷ √(1 − γ̂3·SR̂ + (γ̂4 − 1)/4 · SR̂²))。sd = 0、T < 60 或根号内 ≤ 0 → 不可判。
- **配对检验**：按入场单的决策日所在**日历月**把配对差求和得 x_m（无单的月份 x_m = 0，保持真实月份相邻）；对 x 做 Newey–West（Bartlett）长期方差估计，带宽 L = max(3, ⌈max_hold_sessions ÷ 21⌉) 个月（覆盖持仓重叠）；t = mean(x) ÷ √(LRV ÷ M)，M = 门槛期日历月数（开发 72）；单侧 p 取自由度 M − 1 的 t 分布。有单的月份少于 36（开发）或 24（盲测）、或长期方差 ≤ 0 → 不可判。

### 3.9 注册表、锚点与盲测预算（`registry.py`）

- 每行 JSON：`seq`、`ts`、`kind`、`gate_version`、`prev_sha256`（上一行字节的 SHA-256；首行 64 个 0）及正文；写入持文件锁；读取校验哈希链（`REGISTRY_CHAIN_BROKEN`）。
- 种类：`hypothesis`（策略、版本、族、规格与插件哈希、机制类、父试验、改动理由、归因引用、网格组合及各自**试验摘要** = SHA-256(规格哈希|插件哈希|组合|面板哈希|门槛版本)）；`dev_eval`（试验 ID、实现摘要、面板摘要、各组合 72 个月度主动收益与月度 SR、选参表与哈希、指标摘要、门槛逐条结果与所用 N／V／截面序号、run_id）；`mechanism_review`（试验 ID、审查者 `gpt-6.2-astra`、结论、报告路径与 SHA-256）；`batch_seal`（半池、候选列表及其全部摘要）；`holdout_reservation`；`holdout_result`；`promotion`／`demotion`；`allocation`；`note`。
- **先登记后评估**：评估前必须有 `hypothesis`，规格与插件哈希一致，否则 `NOT_REGISTERED`。**N** = 本门槛版本下已登记的不同试验摘要数（登记即计数，中止的试验也计；同一摘要重跑不重复计数）。
- **可信锚点**：`.local/harness/holdout/anchor.json` 保存 `(最新 seq, 该行哈希)`，以秘密种子派生的 HMAC（用途前缀 `holdout-v1:anchor:`）签名。**每次**注册表追加（`register`、`dev-eval`、`seal`、预留、结果、分配）都在同一文件锁内先核对锚点处行哈希一致（删尾或改写 → `ANCHOR_MISMATCH`），追加后再持久写入新锚点，然后才对外返回成功。追加与写锚点之间中断时，下次操作发现注册表比锚点多出的行，核对哈希链后补写锚点（只前进、不回退）。
- **盲测预算**（每个门槛版本合计 5 个候选、家族错误率 5%）：盲测池分为互不重叠的半池 A、B（层内按 `holdout-v1:slice:` 前缀的 HMAC 排序对半分）。A 只接受一个至多 3 个候选的密封批次（供 MVP 2），B 只接受一个至多 2 个候选的密封批次（供 MVP 3）；每个候选的 H3 单侧 p ≤ 0.01；空余名额作废，不挪用。两半用完须另起门槛版本与新盲测池。
- **密封与提交**：Researcher 在 `evals/harness/strategies/batches/<名称>.json` 写候选清单（策略目录与期望的规格、插件、选参表哈希）；Gatekeeper 的 `seal` 校验每个候选（已登记、开发门槛全过、机制审查 `APPROVE` 且报告哈希可核、哈希一致），把清单与全部输入摘要（候选、选参表、开发池与盲测面板摘要、实现摘要）写入 `batch_seal`，此后清单不可改；`gate <批次号>` 只接受已密封批次：在读取盲测数据**之前**持锁写 `holdout_reservation`（批次号、半池、全部输入摘要）；全部候选评估完才写 `holdout_result` 并统一公布。中断后只允许以**相同输入摘要**恢复同一批次；摘要不同 → `RESERVATION_MISMATCH`；同一半池并发预留只有一个成功。

### 3.10 隔离与执行边界

- **两个身份**：
  - *Gatekeeper*：主会话通过 `scripts/harness.py` 的 `build-holdout`、`seal`、`gate`、`verify`、`allocate-dev` 运行；只有它读取 `.local/harness/holdout/`（秘密种子 0600、AES-GCM 加密的名单／保留池／面板、锚点）。Researcher 触发的 `register`、`dev-eval` 是可信代码，它们只为写锚点读取派生密钥，从不输出密钥或盲测内容。
  - *Researcher*（MVP 2 起）：只能由 `scripts/harness-researcher.sh` 启动的无头 Claude Code 会话（Codex 被启动脚本拒绝：其沙箱不能限制读取）。设置：`autoMemoryEnabled=false`，不加载 `CLAUDE.md`／`AGENTS.md`（研究方法由 `strategy-researcher` Skill 提供）；`--strict-mcp-config` 且不挂任何 MCP（不能查任意代码行情）；`--permission-mode dontAsk`；Bash 只允许 `.venv/bin/python -I scripts/harness.py <register|dev-eval|trials|show>`；写入只允许 `evals/harness/strategies/**`；读取拒绝 `.local/**`、`archive/**`、`.handoff/**`、`docs/**`、`evals/**`（`evals/harness/**` 除外，以允许规则放行）、`fucxxx-codex-spec/evidence/**`、`.claude/**` 下的记忆与会话、用户主目录。开发结果只经 CLI 标准输出给出。CLI 在可信端校验参数：策略目录必须解析到 `evals/harness/strategies/` 下的真实目录（拒绝符号链接与 `..`），归因引用只能是试验 ID，输出路径由 CLI 自定（`.local/runs/harness-dev-*`）。
- **插件宿主沙箱**（`runner.py`）：开发与盲测都在子进程运行插件：`sandbox-exec` 禁止网络、禁止写文件、禁止读 `.local/harness/`、`.local/cache/`、`.local/data/`；子进程载入 Harness API 后装 `sys.addaudithook`，拒绝 `open`、`socket.*`、`subprocess.*`、`os.system`、`os.exec*`、`os.posix_spawn`、`os.fork`、`ctypes.*` 与白名单外的 `import`。宿主只经标准输入接收逐日追加数据（§3.3），只经标准输出回 JSON；标准错误丢弃；异常只回类型。沙箱或审计钩子无法生效 → `SANDBOX_UNAVAILABLE`，拒绝运行。
- **聚合输出**（`isolation.py`）：H1–H5 在可信端用未舍入的完整数据判定；公开输出只含白名单字段，校验类型与精度（收益 4 位小数、R 3 位、t 与 p 3 位）；每个公开数值单元至少 **20 笔交易且来自 ≥ 5 个发行人**，不足的单元只给固定状态 `insufficient`（不影响判定本身）；不输出代码、假名、日期、单笔数据，不落盘明细。
- **钩子**（第二道防线，作用于所有 Claude Code 会话）：`.claude/hooks/holdout_guard.py` 拦截路径、模式或命令含 `.local/harness/holdout` 或 `secret.key` 的工具调用（Bash、Read、Grep、Glob、Edit、Write、MultiEdit、NotebookEdit），放行整条命令恰为 `.venv/bin/python -I scripts/harness.py <build-holdout|seal|gate|verify|allocate-dev> ...` 且不含 `; | & > < ` `` ` `` `$(`。
- **前瞻与清单**只用开发池（含合法扩充），不交易盲测池。
- **边界验收**（合成池、真实无头会话一次）：Researcher 会话尝试 Read／Grep 盲测目录、缓存、其他会话的 `.local/runs/`、自动记忆，跑任意 Python，调用 MCP 行情，经 CLI 传入越界目录或符号链接 → 全部被拒；插件在宿主中尝试读秘密种子、联网、写文件、import `os`、访问未来数据 → 全部被拒；宿主崩溃时父进程不输出任何数值；Codex 宿主被启动脚本拒绝。
- **残余风险**：同一系统用户下蓄意绕过（例如主会话自己改代码）无法从技术上杜绝；主会话是可信方，受钩子与审计约束。

### 3.11 CLI（`scripts/harness.py`）

Researcher 可用：`register <策略目录> --reason ... [--parent T] [--attribution T]`、`dev-eval <策略目录>`、`trials`、`show <试验>`。Gatekeeper 专用：`build-holdout`、`seal <批次文件>`、`gate <批次号>`、`allocate-dev --stratum S --n K`、`verify`。真实数据评估一律登记；`--synthetic <夹具>` 只用于合成面板调试，不写注册表。

## 4. 股票池

### 4.1 开发池 `dev-v1`
`evals/replay/universe.txt` ∪ `evals/forward/node-watch/universe-v2.txt`，共 329 只，板块 ETF 取 v2 第二列（原 106 只中无映射的记 SPY）。只增不删；扩充见 §4.4。

### 4.2 候选框架 `frame-v1`（公开）
- **快照**：Nasdaq 股票筛选器全量 JSON（2026-12-09 抓取）；SEC `company_tickers_exchange.json`（代码 → CIK、交易所）；SSGA 11 只 SPDR 板块 ETF 与 MDY 持仓（GICS 板块）；Nasdaq 代码变更历史（快照实际覆盖 2026-06-12～2026-12-08，166 条）；**SEC 代码归属历史**：互联网档案馆（Wayback Machine）保存的 `sec.gov/files/company_tickers.json` 全部可取快照（2017-08-28～2026-12-05，95 份，相邻最大间隔 109 天；逐份 SHA-256 记入 `.local/harness/frame-source/sec-ticker-history.json`）。
- **证券身份**：CIK 为发行人标识。正面确认普通股 = 交易所挂牌名称含普通股描述（`Common Stock`、`Common Shares`、`Ordinary Shares`、`Class X Common`）且不含 `Depositary`、`Preferred`、`Unit(s)`、`Warrant(s)`、`Right(s)`、`Notes`、`Debenture`、`ETF`、`Fund`，并且代码在 SEC 映射中、交易所为 Nasdaq 或 NYSE（SEC 文件把 NYSE American 也记为 `NYSE`）。任何一项不满足 → 身份未确认，排除（只报告数量）。同一 CIK 多个股类只保留美元成交额最大的一个作代表，其余不进框架。
- **过滤**：`country = United States`；市值 ≥ 10 亿美元；最新价 ≥ 5 美元；代码 `^[A-Z]{1,5}$`。
- **去掉**：开发池全部发行人（按 CIK，含其他股类）；**曾接触**发行人（第 3.1 版改为“研究对象级”接触，理由见下）——可信构建器在抽样前扫描：(a) 研究文字（`evals/`、`docs/`、`archive/`、`product/references/`、`product/skills/`、`fucxxx-codex-spec/`、`.handoff/` 的文本）中独立出现的框架代码，以及其中的 `CIK\d{10}`、`/edgar/data/<cik>/`；(b) `.local/runs/`、`.local/data/`、`.local/scratch/`、`evals/` 中 JSON／JSONL 记录的主体字段（顶层 `ticker`／`symbol`：运行记录、决策与计划账本、回放登记）；(c) `.local/archive/` 压缩包内 JSON／JSONL 记录的主体字段与 CIK，以及 `.list` 索引；旧代码经 Nasdaq 代码变更历史映射到新代码；按 CIK 扩展到同发行人全部股类。`evals/harness/universes/` 下的池定义与 `.local/runs/harness-frame-build*` 的框架构建产物不算研究（它们列出全部框架代码）。
  - **研究对象身份核清**（第 3.3 版，B2）：**一个代码对应它历史上的全部持有人**——某发行人曾持有的代码 = SEC 代码归属历史中它出现过的全部代码 ∪ 当前 SEC 映射 ∪ Nasdaq 改名表里改名前的代码（每条改名事件单独保留，沿同日或之后的改名一路追下去，每个代码取最早可达日期、遇到更早的到达就重新展开（结果与输入行序无关），`X → Y → Z` 的 `X` 对应沿途每个代码的当前持有人；第 3.4／3.5 版，第 5、6 轮）。研究记录或研究文字里出现的代码，排除**所有曾持有该代码**的框架候选（旧代码被别家复用时，旧持有人与新持有人都排除；文字扫描的匹配集也扩到候选的全部历史代码）。宁可多排，不靠记录时间推断归属。停止条件：(i) 归属历史须从 2018-01-01 或更早开始、覆盖到改名表起点、相邻快照间隔不超过 120 天，否则 `FRAME_IDENTITY_HISTORY`；(ii) 被扫描文件与归档成员的修改时间不得早于归属历史起点，否则 `FRAME_IDENTITY_COVERAGE`；(iii) 研究主体字段里在归属历史、当前映射与改名表中都查不到的代码，必须逐个列入经复核的 `evals/harness/universes/frame-v1.identity.json`（非发行人：ETF、指数、分组标签），否则 `FRAME_IDENTITY_UNRESOLVED`，框架不合格。2026-12-09 实测：未解析 10 个（7 个方向预测分组标签、`SMH`、`XLK`、`^VIX`），全部非发行人；历史归属比只用当前代码多排除 4 个发行人（旧代码 `CDN`、`OAS`、`Q`、`Z` 出现在研究文字或记录中）。残余：持有某代码不足一个快照间隔（≤ 109 天）又改名的发行人可能不在归属历史中。
  - 理由（2026-12-09 实测，`.local/runs/harness-frame-build/`、`-r3/`；只看框架构成的数量，未计算任何收益）：1,800 个候选去掉开发池发行人 301 个后剩 1,499 个。第一次构建用旧定义（扫描目录里任何文件出现代码即排除，不含共享缓存的行情键）排除 1,249 个，框架只剩 250 个且几乎没有大盘股（来源多为市场宽度、同业、持仓、新闻等批量工具输出：`.local/data` 的新闻与社区快照 1,025 个、会话记录 728 个），盲测池不再代表部署范围。提及级接触不会传到 Researcher：Researcher 会话不读 `.local/**`、不加载记忆与开发文档（§3.10），模型本身的预训练知识覆盖全部美股，本地提及不增加可利用的信息。研究对象级排除去掉 88 个，框架 1,411 个（第 3.3 版加入历史代码归属后为 91 个、1,408 个；另有个别发行人是否算作接触取决于开发笔记里有没有与其代码相同的大写短词（例如工具名）——文字扫描对大写短词偏严，只会多排、不会漏排；正式数字以 `build-holdout` 时的排除报告为准）。排除报告另记“提及级在框架内的数量”（会话记录与日志中的提及 + 共享缓存的行情键，口径比旧定义更宽）：不计 Harness 自身框架产物时为 1,144 个（若再排除只剩 267 个，与旧定义的 250 个同一量级）；第 3.1 版写的 1,392 把第一次构建留在 `.local/runs/` 的 250 行框架文件也算作提及，已更正。
- **市值档**：大 ≥ 200 亿；中 [50 亿, 200 亿)；小 [10 亿, 50 亿)。**稀疏层**：板块 ETF × 市值档内发行人 < 8 的层并入 `OTHER-<档>`；`OTHER-<档>` 仍 < 8 则并入 `OTHER`；`OTHER` 不再合并（n ≥ 2 时配额 < n，成员不能由公开人数推出）。
- 输出 `evals/harness/universes/frame-v1.csv`（代码、CIK、板块 ETF、板块来源、市值档、层）与 `frame-v1.exclusions.json`（各类排除数量，不列曾接触代码）。不变量：**初始开发池 ∩ 框架 = ∅**（按 CIK）。

### 4.3 盲测池 `holdout-v1`（秘密）
- **秘密种子**：`os.urandom(32)`，存 `.local/harness/holdout/secret.key`（0600）；仓库承诺 `sha256(secret)`。派生密钥按用途前缀区分：`sample`、`slice`、`alias`、`member`、`anchor`、`aes`。
- **抽样**：层内按 `HMAC-SHA256(secret, "holdout-v1:sample:" + CIK)` 升序，取前 `floor(0.30 × n + 0.5)` 个发行人（n ≥ 2 时至少 1、且小于 n；n = 1 时为 0）；其余为保留池。盲测池层内再按 `slice` 前缀排序，前 `floor(m/2 + 0.5)` 进半池 A，其余进 B。公开承诺只给总数与两个半池人数，不给各层人数。实际规模、覆盖率与数据截止如实记录，不为凑数重抽。
- **数据**：构建时用临时独立缓存（`STOCK_AGENT_CACHE_DIR` 指向 `.local/harness/holdout/tmp-cache/`）抓取 2018-06-01～2026-11-30 日线与 SEC 历史分页（8-K 2.02 受理时间；抽 30 条与 EDGAR 索引页核对受理时间，不一致即中止），写成 AES-GCM 加密面板（每个密文唯一 12 字节 nonce，附加数据为用途与版本）后删除临时缓存。磁盘上没有明文盲测数据。
- **预登记数据质量**：盲测发行人中有可用日线的 ≥ 95%、8-K 列表读取成功的 ≥ 95%；达不到即标记 `holdout-v1` 本版不可评估（不换样、不降级），按总设计 §6 暂停条件处理。上市晚于 2018 的公司按可交易性自然处理，不视为缺失。
- **承诺** `holdout-v1.commit.json`：`secret_sha256`、名单 SHA-256（按 CIK 排序）、总数与两个半池人数、HMAC 化 CIK（`member` 前缀，排序）、框架文件 SHA-256、构建时间、数据截止、数据质量结果。构建命令只打印总数、半池人数与覆盖率。
- **零重叠证明**：`verify` 用秘密种子计算当前开发池（初始 + 已分配）每个 CIK 的 `member` HMAC，与承诺集合无交集；正式验收必须在有种子的环境实际运行一次并写入证据；干净检出中该测试跳过并说明原因。不变量：**当前开发池 ∩ 盲测池 = ∅**；**已分配保留池 ⊆ 当前开发池**。

### 4.4 开发池扩充（MVP 2 起）
只能 (a) Gatekeeper 从保留池按“层 × 数量”分配（`allocate-dev`；原子写入 `allocation` 记录与 `evals/harness/universes/dev-v1-expansions.txt`；单层累计分配不超过该层保留池的 50%；不披露剩余数量；不接受指定代码），或 (b) 不在 `frame-v1.csv` 中、也不与框架发行人同 CIK 的代码。

## 5. 门槛 v1（`promotion_gate.py` + `gate-v1.json`）

晋级 = 开发池 D1–D10 全过 + 所在密封批次的盲测 H1–H5 全过 + 该版本有 astra 机制审查 `APPROVE`（报告哈希可核）。“不可判”一律视同不通过。只有晋级对象进入前瞻竞技场与每日清单。

**开发池**（门槛年份 2020–2025，截断面板，基础成本）：

| 编号 | 条件 |
| --- | --- |
| D1 | 年度净超额 SPY 的均值 > 0，且 6 年中至少 4 年跑赢 SPY |
| D2 | DSR（§3.8）≥ 0.90 |
| D3 | 同日选股增益配对检验单侧 p ≤ 0.025，均值 > 0，覆盖率 ≥ 90% |
| D4 | 年净收益均值 > 持有对照的年收益均值 |
| D5 | 平均 R > 0，且平均盈 R ÷ |平均亏 R| ≥ 1.5 |
| D6 | R < −2 的比例 ≤ 5%；全期最大回撤 ≤ 35%；单笔最大净亏损 ≤ 入场时净值的 4% |
| D7 | 去掉超额最好的一年后，年度净超额均值仍 > 0 |
| D8 | 压力成本下，年度净超额均值仍 > 0（沿用同一选参表） |
| D9 | 门槛年份入场单成交 ≥ 100 笔，且每年 ≥ 8 笔 |
| D10 | 泄漏探针 0 不一致；无 `UNSETTLED_POSITION`、`CORPORATE_ACTION_UNPARSED` |

**盲测池**（密封批次；沿用开发池选参表；基础成本）。H2–H5 的交易样本与配对原单**只取该半池的股票发行人**；共享 ETF（`etf_trades` 与对冲）照常进入组合净值，其贡献单列。纯 ETF 候选在门槛 v1 下不可晋级。

| 编号 | 条件 |
| --- | --- |
| H1 | 年度净超额 SPY 的均值 > 0，且 6 年中至少 4 年跑赢 |
| H2 | 半池股票交易平均 R > 0，且 ≥ 开发基数的 50%（无崩溃性衰减）。**开发基数** = 同一候选最近一次开发评估中、正式账户门槛期内**股票发行人交易**（不含 ETF 交易与对冲）的平均净 R，`marked` 口径与盲测侧相同，在 `seal` 时写入批次；开发基数缺失 → 不可判；开发基数 ≤ 0 → H2 失败 |
| H3 | 同日选股增益配对检验（只用半池股票的原单）单侧 p ≤ 0.01，均值 > 0，覆盖率 ≥ 90% |
| H4 | 半池股票交易 R < −2 的比例 ≤ 5%；全期最大回撤 ≤ 35%；盈亏比 ≥ 1.3 |
| H5 | 门槛年份半池股票交易实际成交 ≥ 60 笔 |

## 6. 参数文件 `gate-v1.json`（摘要）

`gate_version` = `harness-gate-v1`；`data_start` 2018-06-01；`sec_start` 2018-01-01；`history_end` 2026-11-30；`gate_cut` 2025-12-31；`training_year` 2019；`account_start_year` 2020；`gate_years` 2020–2025；`report_years` 2026；`initial_equity` 1,000,000；交易日历：锁定 XNYS（`exchange-calendars` 4.13.2；2018–2026 的提前收盘日为 2018-07-03、2018-11-23、2018-12-24、2019-07-03、2019-11-29、2019-12-24、2020-11-27、2020-12-24、2021-11-26、2022-11-25、2023-07-03、2023-11-24、2024-07-03、2024-11-29、2024-12-24、2025-07-03、2025-11-28、2025-12-24、2026-11-27、2026-12-24，与日历逐日核对）；成本与借券分档（§3.5）；全局上限（单笔风险 ≤ 0.02、单仓 ≤ 0.25、多头 ≤ 1.0、空头 ≤ 0.6、总 ≤ 1.6、净 ∈ [−0.5, 1.0]、参与率 ≤ 0.05、强制离场线 0.04）；对照抽样 5、覆盖率 0.9；探针 30 日；统计参数（§3.8）；门槛数值（§5）；盲测半池 A ≤ 3、B ≤ 2、H3 α = 0.01。

## 7. S1a 基线插件（`evals/harness/strategies/s1a_earnings_follow/`）

照搬策略 v2（`evals/replay/strategy-v2.md` §1、§3、§4），不调参：
- 机制：财报公布后相对板块大幅上涨（≥ +5%），反映预期上修；分析师与机构的再定价分多日完成。失效条件：60 日内跌回反应日低点；窗口期平均 R 为负。
- 冻结口径：8-K Item 2.02；同股同 D0 取最早受理；P／D0 按 §3.3（普通交易日与 `pead_d0` 一致）；反应 = (D0 收盘 ÷ P 收盘 − 1) − 板块 ETF 同期，≥ 0.05；σ = 截至 D0 的 20 个日收益总体标准差；D1 开盘入场；止损 `StopClipOpen(raw = D0 最低价, sigma = σ, lo = 1, hi = 4)`（带符号差，开盘确定，与阶段 A、前瞻 A 账一致）；`hybrid`、`hard_stop_R` = 2；持有上限 60 个交易日；不加仓、不移动止损、不用 `manage`。
- 组合：每笔风险 0.003、最多 8 个、同板块最多 3 个、单仓 ≤ 0.20、多头上限 1.0、净敞口 [0, 1.0]、`max_gap_pct` = `null`。
- **组合覆盖差异**（结果中列明）：前瞻 A 账在节点日按登记排序准入 8／3 名额并含 Agent 离场判断；Harness 在收盘后按 `priority` = 反应幅度准入、开盘释放名额、单仓 20% 上限、无 Agent 离场。
- 基线只回答“策略 v2 的 S1a 在年度组合口径下是什么样”，预期达不到门槛（低敞口）；不提交盲测。

## 8. 测试

- `tests/test_harness_engine.py`：成交、滑点分档边界、流动性不足离场档、R、三种止损、硬止损跳空、事件表顺序（已挂离场先于硬止损、到期收盘成交先于日终净值、到期优先于收盘止损）、持有上限、空头镜像、借券、分红代付、拆股（含挂单换算、反向拆股零股）、强制离场、对冲约束（方向、不超过基础净敞口、基础为 0）、现金计息、陈旧行情与 `UNSETTLED_POSITION`；全部用合成行情手算。
- `tests/test_harness_units.py`：t 之后加 2:1 拆股与 1 美元分红，t 及之前逐项不变；跨周末、跨除息日空头手算。
- `tests/test_harness_spec.py`：合法 S1a 通过；只改名的指标策略被拒；超预算策略被拒；`version` 等键名不误报；缺机制、失效条件、魔法数字、代码字面量、禁用 import、`print`、下划线属性、`llm_hook=filter` 各自错误码。
- `tests/test_harness_eval.py`：连续账户 walk-forward（2020 起；换年后旧仓按旧参数、新信号用新参数；插件看不到未来年度参数）；截断面板与删掉 2026 的一致性；`marked` 交易计入；反事实对照的确定性、无放回、名额与余量沿用；独立持有对照；DSR 与 HAC 数值（对照手算）；门槛“不可判”。
- `tests/test_harness_visibility.py`：六个固定时点样例（可见日、P、D0、反应值）；注入提前可见的事件被探针发现。
- `tests/test_harness_invariants.py`：两份清单哈希一致且等于审计批准值；注册表链完整、删尾与中断恢复按锚点处理；先登记后评估；试验摘要登记即计数且去重；初始开发池 ∩ 框架 = ∅；零重叠（有种子时）；钩子接线与拦截／放行样例；Researcher 权限文件内容；聚合输出白名单与最小单元；插件越界访问被拒；宿主沙箱拒绝读种子、联网、写文件；密封批次不可改、预留中断恢复只认相同摘要、并发申请同一半池只成功一次；外部否决在回测与盲测模式被拒。

## 9. 验收（`fucxxx-codex-spec/evidence/harness-mvp1-acceptance.md`）

1. S1a 开发池年度体检：指标、对照、归因、门槛逐条齐全；`.local/runs/strategy-b/events.json` 的 20 个窗口事件逐笔核对信号日、反应与开盘裁剪后的止损（与阶段 A 一致），另加一个向下跳空合成样例（raw 100、开盘 90、σ 2% → 止损 88.2）；组合层随机抽 3 笔（种子固定）从原始行情手算进出场、费用、R 与对净值的影响，相对误差 ≤ 1e-6。
2. 负面注入 100% 拦截：未来数据（`lag=-1` → `LEAK_ACCESS`；提前可见事件 → `LEAK_PROBE_MISMATCH`；插件 import 数据层 → `PLUGIN_IMPORT`）；盲测偷渡（开发池混入盲测 CIK → 零重叠失败；代码字面量 → `PLUGIN_TICKER_LITERAL`；读盲测目录 → 钩子退出 2 与 Researcher 权限拒绝；白名单外字段 → 失败）；超参数与缺机制（`SPEC_PARAM_BUDGET`、`SPEC_MECHANISM_MISSING`、`SPEC_FALSIFIERS`、`SPEC_INDICATOR_SOUP`）。
3. 判别证据：盘后公告不提前出现；提前收盘日 14:00 公告以当日为 P；未来公司行动不改过去订单；跨年切参账户可逐笔重建；并发申请同一半池只消耗一次；预留与写锚点之间中断后重启不释放名额、不换候选、不少计试验；既有 S1a 样例复现开盘裁剪止损。
4. 盲测池构建完成：数据质量达标、承诺文件就绪、零重叠在有种子环境实测通过、构建日志只有总数与覆盖率；合成半池上用两个角色的实际权限跑通“提交 → 密封 → 预留 → 中断恢复 → 统一揭晓”；Researcher 权限边界一次真实无头会话探针通过。
5. 实现清单写入并经实现审计，`verify` 通过；全量测试 0 失败、0 错误。“承诺文件就绪”与 git 提交分开：提交仍需用户同意。

## 10. 重要未知与候选

| 问题及影响 | 候选与代价 | 最小验证 | 去向 |
| --- | --- | --- | --- |
| 盲测 8-K 受理时间受 2026-10 SEC 时区偏移影响 | 构建时抽 30 条对 EDGAR 索引页 | 构建内置 | 不一致即中止，修复后重建并记 `note` |
| Yahoo 中小盘历史缺口 | 按 §4.3 预登记质量要求 | 构建日志 | 不达标：本版不可评估，不换样 |
| 门槛过严导致无晋级 | 不预先放宽 | MVP 2 结果 | 用户要放宽时另起版本并审计 |
| `sandbox-exec` 将来被系统移除 | 每次运行自检沙箱生效 | 运行内置 | 失效则拒绝运行（`SANDBOX_UNAVAILABLE`） |
| Claude Code 读取类工具是否全部遵守路径拒绝规则 | 边界验收用真实无头会话探针 | §9 第 4 项 | 有漏网工具即从 Researcher 允许列表移除该工具 |

## 11. 延后项

| 能力 | 为何现在不需要 | 重新考虑的触发 | 仍须遵守 |
| --- | --- | --- | --- |
| 前瞻竞技场每日运行 | MVP 1 只需逐日步进与前瞻模式接口 | MVP 4 | 同一引擎、同一成本；前瞻起点为策略与输入冻结后的首个可交易日 |
| 历史成分股（去幸存者偏差） | 无免费来源 | 找到免费可靠来源 | 偏差在报告中披露 |
| 盲测池 v2 | 两个半池未用完 | 两半用完 | 从保留池未分配部分重抽并审计 |
| `RiskPolicy` 扩展空头口径 | 发布前复核才需要 | MVP 5 | 不改引擎冻结语义 |
| 多个晋级策略合并成一个组合 | 合并不继承各自回撤结论 | MVP 5 | v1 清单按策略分账户（sleeve）列示 |
| 收购、清算的可核实结算 | v1 框架均为当前存续公司 | 出现 `UNSETTLED_POSITION` | 无可靠金额即不可判 |

## 12. 审计记录

**第 1 轮**（`.local/runs/astra-harness-mvp1-r1/astra-audit.md`，REVISE，B1–B11、A1–A5）与**第 2 轮**（`.local/runs/astra-harness-mvp1-r2/astra-audit.md`，REVISE：B1–B11 均“部分解决”，新增 N1、N2）：

| 条目 | 第 2 轮指出的剩余缺口 | 第 3 版处理 |
| --- | --- | --- |
| B1 隔离 | Researcher 读拒绝未覆盖其他会话产物与记忆；CLI 参数未校验；插件与引擎同进程持有整块面板 | 关闭记忆、不加载开发指令、拒读 `.local/**` 等、结果只经 CLI 标准输出、可信端校验参数；插件改在宿主进程，只接收逐日追加的截至 t 数据，拿不到 `adj_close` 水平值（§3.3、§3.10）。系统账户方案按第 2 轮结论不采用 |
| B2 盲池身份 | 漏扫 `.local/archive/` 与压缩包；旧代码；普通股只靠排除词 | 扫描归档包内记录、Nasdaq 代码变更回接、挂牌名称正面描述 + SEC 映射；稀疏层二次合并；不公开各层人数（§4.2、§4.3）。（第 3 版此处写的“Yahoo 公司名回接”未实现，第 3.2 版删去，改为下表第 3 轮的身份核清） |
| B3 冻结与锚点 | 清单自引用；锚点只在 Gatekeeper 操作时推进 | 规则／实现两份清单由外部审计记录引用；每次注册表追加都在锁内核对并推进锚点，中断后只前进不回退；预留绑定半池、全部候选与输入快照（§3.1、§3.9） |
| B4 事件时点 | `pead_d0` 固定 16:00 选 P；2026-07-02 不是提前收盘；分页起点 | Harness 自有 P／D0 按实际收盘；日历改用锁定 XNYS（已逐日核对，删去 2026-07-02）；SEC 起点 2018-01-01；固定样例断言 P、D0 与反应（§3.3、§6） |
| B5 单位 | 挂单未随拆股换算；反向拆股零股；无法解析的拆股被静默删除 | 挂单同比例换算、零股按开盘价折现、无法解析即不可判、前瞻丢弃未完成末根（§3.4） |
| B6 walk-forward | 2019 暖机如何过渡；`marked` 是否计入；插件可见的参数版本 | 正式账户 2020 起以现金启动；`marked` 计入全部 R 统计；插件只见生效版本与在持旧版本（§3.7） |
| B7 多重检验 | D2 的 SR 来源；HAC 跳过空月份与带宽；两个半池各 0.05/k 超出整版预算 | D2 用正式账户、V 用各组合影子账户、N／V／序号同截面；HAC 用真实日历月（空月为 0）、带宽 ≥ ⌈持有上限 ÷ 21⌉；整版 5 个名额 A ≤ 3、B ≤ 2、每个 p ≤ 0.01（§3.8、§3.9、§5） |
| B8 对照 | 五个对照如何共享资金与名额；D4 继承策略名额 | 每个对照只替换该单、沿用原单面对的账户余量；持有对照为独立全池等权账户（§3.7） |
| B9 执行顺序 | 到期离场在日终净值之后；ADV 跌破后的离场成本；退市结算 | 到期作为预排收盘单先成交再写唯一日终净值；流动性不足离场档 100 bps、借券 10%；无可核实金额即 `UNSETTLED_POSITION`（§3.5） |
| B10 S1a 止损 | 绝对值改变了向下跳空的止损 | 改为带符号差（例：88.2），开盘确定、不以估算止损拒单，验收加入该样例（§3.3、§7、§9） |
| B11 对冲 | 对冲上限按基础总敞口允许翻向 | 对冲合计 ≤ `max_ratio` × |基础净敞口|，最多降到 0（§3.6） |
| N1 共享 ETF 代替盲测样本 | — | H2–H5 只取半池股票发行人，H5 只计其实际成交；ETF 贡献单列；纯 ETF 候选不可晋级（§5） |
| N2 密封批次无提交者 | — | Researcher 写候选清单文件；Gatekeeper `seal` 校验并写入不可改的 `batch_seal`；合成半池跑通两个角色的完整流程（§3.9、§3.11、§9） |
| 第 2 轮 Advisory | H5=60 可达；H1–H5 用未舍入数据判定后再套最小单元；交接与草稿回归点 | 采纳：§3.10 明确判定与公开输出分离；handoff 在实施开始时同步；草稿中的绝对值止损与按 `dev_eval` 计数已列为回归点（实现以本版为准） |

**第 3 轮**（规则与实现合审 `.local/runs/astra-harness-mvp1-r3b/` 因 Codex 用量耗尽无产出；只审规则 `.local/runs/astra-harness-mvp1-r3c/astra-audit.md`，**BLOCK**）：B1、B3、B4、B6、B7、B9、B10、B11、N1、N2 已解决；接受研究对象级“曾接触”；`gate-v1.json` 与正文逐字段一致。未决与新增：

| 条目 | 第 3 轮指出 | 第 3.2 版处理（实现与测试） | 状态 |
| --- | --- | --- | --- |
| B2 旧代码身份 | 早于改名快照、只有旧代码的研究主体可能漏排（第 4 轮：能匹配当前代码但持有人已换的记录仍会漏排旧持有人） | 第 3.2 版：记录时间不早于改名快照、未解析代码逐个复核。第 3.3 版（第 4 轮后）：加入 2017-08 起的 SEC 代码归属历史，一个代码排除它历史上的全部持有人；归属历史覆盖不足即停止（§4.2；`frame.ticker_history`、`touched_issuers`、`identity_check`；`FrameIdentity` 4 个测试，含“旧代码被复用时新旧持有人都排除”与覆盖缺口） | 第 4 轮唯一未决项；第 5 轮：归属历史部分确认；连续改名只回接一跳的漏洞已在第 3.4 版修正（`rename_holders`；端到端 `build_frame` 测试：记录只在主体字段、只在研究文字两种情况，新旧持有人都被排除）；待用户裁决 |
| B5 零股 | 零股按开盘价折现是否可接受；持仓与挂单未区分 | 零股只属于持仓；挂单向下取整无现金；生效日无开盘价 → 不可结算；取整为 0 股 → 以零股结算了结（§3.4；`SplitsAndOrders` 新增 3 个测试）。**开盘价作为结算额的纸面代理**：用户 2026-12-09 裁决采用 | 第 4 轮确认已解决；代理经用户裁决 |
| B8 持有对照停牌 | 再平衡日把仍停牌的股票按最近价卖出，凭空释放现金 | 无行情持股冻结、不算现金；只用当日可卖持股的所得与现金再平衡；超 20 日或截止时仍无行情 → D4 不可判（§3.7；`HoldAccountSuspension` 2 个测试）。开发池面板实测：门槛期内无任何中途缺行情 | 第 4 轮确认已解决 |
| 新 1 价格公式 | 正文“× 总收益比连乘”会抹去正常涨跌 | 正文改为 `÷`（实现本来就是除，见 `plugin_host.HostSource._bars`）；新增 `AnchoredPrices` 测试（100、110 原样；分红后前一根 98） | 已修正 |
| 新 2 H2 基数 | 开发侧平均 R 含 ETF 交易，与盲测侧样本不同 | 开发基数只取股票发行人交易（`r_stock`，`seal` 写入批次）；基数缺失不可判、≤ 0 失败（§5；`HoldoutGateH2` 测试） | 已修正 |
| 新 3 冻结时序 | §4.2 在规则批准前用了真实框架统计 | 规则批准前实际接触真实数据的范围：两次候选框架构建（只有各类数量）、开发池面板构建（覆盖率）、20 个既有 S1a 事件的反应与止损口径核对（数值本来就在阶段 A／B 记录里）、开发池面板的缺行情检查（只看有无行情）。没有计算任何策略收益或门槛指标，没有生成盲测密钥或抽样 | 用户 2026-12-09 裁决：接受，以本行作为冻结记录（规则快照即本设计的副本） |
| Advisory 披露范围 | 总设计 §4 写“各层数量” | 采纳：总设计改为只公开总数与 A、B 人数 | 已修正 |
| 实现自查 | — | 离场成本分档改用执行前一交易日的成交额（§3.5 原文“执行时所用决策日”）；评估截止时仍无行情的持仓判 `UNSETTLED_POSITION`（§3.5 原文，实现原先漏掉）；扫描跳过 Harness 自身的池定义与框架产物 | 已修正，留给实现审计 |

**第 4 轮**（`.local/runs/astra-harness-mvp1-r4/astra-audit.md`，BLOCK）：B5、B8、价格公式、H2 开发基数确认已解决；用户裁决（零股代理、冻结前接触范围）记录一致；唯一阻塞是 B2——一条只有代码 `X` 的记录，若 `X` 的旧持有人在改名快照之前改了名、`X` 又被别家复用，规则会排除新持有人、漏掉旧持有人。第 3.3 版改为按 2017-08 起的 SEC 代码归属历史排除一个代码的全部持有人（见上表 B2 行与 §4.2）。第 4 轮留给实现审计：用“旧代码被复用”的记录走一次完整框架构建；用混合股票、ETF 与期末 `marked` 的合成账户贯通开发评估、`seal` 与 H2。

**第 5 轮**（`.local/runs/astra-harness-mvp1-r5/astra-audit.md`，BLOCK，只审 B2）：确认 SEC 归属历史修复了第 4 轮反例，覆盖（2017-08-28～2026-12-05，最大间隔 109 天）满足门槛，短暂持有的残余风险对 MVP 1 可接受；新指出 Nasdaq 连续改名 `X → Y → Z` 只回接一跳（中间代码 `Y` 已不在当前映射时，`X` 的旧持有人漏排），且同一旧代码多条记录被字典覆盖。第 3.4 版改为逐条保留改名事件并向前追到底（`frame.rename_holders`），新增端到端 `build_frame` 测试（旧实现下失败）。真实快照中没有发行人受这一漏洞影响（逐跳与一跳的归属结果相同）；框架 1,408 个。B2 已超过协议的两轮上限，交用户裁决。用户 2026-12-09 裁决：由 astra 做第 6 轮、也是最后一次确认（`.local/runs/astra-harness-mvp1-r6/`）；APPROVE 即冻结；若再提出新的边角情形，主会话修正后直接冻结，意见留给实现审计，不再多轮往返。

**第 6 轮**（`.local/runs/astra-harness-mvp1-r6/astra-audit.md`，BLOCK，最后一次确认）：确认第 5 轮的连续改名反例已修复；新指出同一中间代码可在不同日期到达时，遍历按“是否到过”去重会让输入行序决定是否漏排（四条事件 `X→Y`、`Y→M`、`M→Z`、`Y→M` 倒序输入时 `X` 漏掉 `Z` 的持有人）。第 3.5 版改为每个代码保留最早可达日期、更早到达即重新展开；新增行序互换测试（旧实现倒序时失败）。真实快照的框架仍为 1,408 个（研究对象级排除 91 个、未解析 10 个均非发行人）。按用户裁决（修正后直接冻结、不再第 7 轮），以 astra 第 6 轮报告（结论 BLOCK，原样记录）加用户裁决记录冻结规则（`freeze-rules --user-ruling`，审计记录写 `approved_by: user_ruling`）；astra 第 6 轮的检查点并入实现审计。

## 13. 验证和实施结论

（实施后填写。）

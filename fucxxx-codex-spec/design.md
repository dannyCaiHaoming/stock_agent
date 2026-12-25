# Design：美股多策略发现、无污染验证与每日交易清单 Harness（2026-12-09）

设计状态：总设计已定（用户 2026-12-09 指令，自主推进协议见 §6）；MVP 1 已验收：规则按用户裁决冻结，实现经 Gemini 修正确认 APPROVE 后冻结（2026-12-09，§9）。MVP 2 已验收：12 轮演化无开发合格者，半池 A 未用。MVP 3 已验收：多空策略 6 个完成轮，最好的 T0020 除 D2 外全过，复判后无开发合格者，半池 B 未用；MVP 4 阶段验收：前瞻竞技场与 LLM 影子双轨建成，预演通过，研究账 T0020 已冻结（前瞻起点 2026-12-10）。MVP 5 已验收：每日清单只来自可信截面里的晋级策略，门槛 v1 下真实清单为空。MVP 1–5 收口。**Harness v2（2026-12-10 起，§10）**：v2-0 诊断完成，v2-1 设计待审计。
更新时间：2026-12-10（JST）

来源：
- 用户 2026-12-09 指令（产品宪法、四层架构、MVP 1–5 路线、开发栅栏、双 Agent 协议），本文 §2–§6 按它展开；未写进本文的细节以该指令为准。
- 前一路线（交易计划生命周期顾问，2026-11-28 起）的总设计存档：[docs/history/design-lifecycle-2026-11-28.md](../docs/history/design-lifecycle-2026-11-28.md)；它的 L1、R1、H1、E1 子设计与结论保留在 `designs/`（§7）。
- 审计：Codex `gpt-6.2-astra` 只读审计，报告在 `.local/runs/<run-id>/astra-audit.md`，采纳与不采纳记在各子设计“审计记录”与本文 §9。

---

## 0. 当前位置

- **当前状态**：MVP 1–5 已建成并验收（MVP 4 为阶段签署）。门槛 v1 下没有策略晋级（MVP 2、3 两个盲测半池都未使用），每日清单如实为空；最好的候选 T0020 作内部研究账前瞻记账（含 LLM 影子），不进清单。下一步由用户决定：提交、是否建立每日定时运行、实现第 2 版与门槛 v2（见 [handoff.md](handoff.md)）。
- **已经可用（前一路线，保留）**：`trade-plan`／`plan-review` 单股纸面计划（功能冻结，不再扩张）；前瞻 v2 每日扫描（`scripts/forward-nodes.py`，作为长期 Baseline 对照组原样运行）；stock-data MCP 的 `as_of` 时点工具。
- **仍未打通**：机制化策略的统一评估、未接触股票池的盲测、年度组合对标、每日交易清单。
- **限制**：纸面；券商永久只读；免费公开数据（Yahoo 日线、SEC EDGAR、SSGA／Nasdaq 公开名单）；股票池按当前成分构造，有幸存者偏差（§8）。

### MVP 划分

| MVP 与子设计 | 最小可交付结果 | 直接依赖 | 设计／实现／验收 | 关键限制 |
| --- | --- | --- | --- | --- |
| 1 [Harness Core](designs/harness-core.md) | 策略规格与插件接口；开发池／盲测池隔离；年度组合评估（多空与 ETF 对冲口径）；不可变门槛 v1 与只追加注册表；S1a 开发池年度体检 | 已具备 | 设计第 3.5 版／规则与实现已冻结（2026-12-09）／已验收（S1a 不晋级，盲测池 425 未使用） | MVP 1 验收前不写任何新策略 |
| 2 [机制化多头快循环](designs/harness-long.md) | `strategy-researcher` Skill、失败归因、≥ 10 轮登记演化、最优候选一次性盲测 | MVP 1 冻结 | 设计第 2.1 版／已验收：12 轮、N = 38，复判后无开发合格者，半池 A 未用 | 不得改评估器、成本或门槛 |
| 3 [空头与多空策略](designs/harness-hedge.md) | 多空策略探索（个股空头、菜单 ETF 普通空头），按门槛 v1 整体评判；对冲模块的配对消融延至实现第 2 版 | MVP 1（引擎已含空头口径）、MVP 2 底座 | 设计第 3 版／已验收：6 个完成轮、N = 56，复判后无开发合格者，半池 B 未用 | v1 引擎不能保证“对冲不翻向”，本 MVP 不报告模块增益 |
| 4 [前瞻竞技场与 LLM 影子](designs/harness-llm.md) | 研究账前瞻双轨记账（官方账 vs 影子账）、时点隔离、否决时序、确定性重放 | MVP 1 引擎、已过线底座 | 设计第 2.1 版／阶段签署：预演通过、研究账 T0020 冻结（前瞻起点 2026-12-10） | 历史回放不能证明 LLM 增益（记忆污染），只能前瞻；LLM 改变正式清单须另定准入规则并审计 |
| 5 [每日交易清单](designs/harness-daily.md) | 盘后统一入口、可信注册表截面、只载入已晋级策略、Daily Action List（MD + JSON）、发布核对、对账与降级 | MVP 1–4 | 设计第 2.1 版／已验收：门槛 v1 下真实清单为空 | 无晋级策略时清单如实为空；多个晋级策略按分账户（sleeve）列示，不合并 |

各 MVP 子设计在该 MVP 开始时写定（含全部参数），先交 astra 审计再实施；本文只保留方向与跨 MVP 约束。

### 跨 MVP 待决项

| 问题 | 当前决定或候选 | 何时必须解决 |
| --- | --- | --- |
| 门槛 v1 与成本口径的具体数值 | MVP 1 子设计 §5、§6 提出，astra 审计后冻结 | MVP 1 实施前 |
| 盲测池抽样规则与规模 | MVP 1 子设计 §4 | MVP 1 实施前 |
| 前一路线 L1 的 NVDA 真实前瞻用例 | 保留在 handoff；不占用 Harness 主线 | 用户参与时 |
| `.local/archive/` 两个归档包是否永久删除 | 等用户决定（AGENTS 红线） | 全部 MVP 收口时一并列出 |

### 整体验收到哪一层
- 已证明：无（Harness 从本日起建设）。前一路线已证明的只有计划记录、三线结算算术与 S1a 的“历史弱证据”。
- 未证明：任何策略跑赢 SPY；盲测池泛化；前瞻有效性；LLM 增益。

---

## 1. 背景：为什么换方向

- 前一路线的结论（[存档总设计 §5.1](../docs/history/design-lifecycle-2026-11-28.md)、[strategy-v2.md](../evals/replay/strategy-v2.md)）：大盘股 60 日方向判断约等于抛硬币；买入侧只有 S1a 财报后跟随有弱证据；Agent 的判断都没通过检验，全部放在前瞻 v2 里观察。
- 已有评估分散在 `evals/replay/` 的一次性脚本与 `scripts/score-plans.py`；106／329 只股票在 2019–2025 上已做约 50 次检验，样本内已被反复看过；没有未接触股票池，也没有“年度组合对标 SPY 与热门板块 ETF”的统一口径。
- 用户 2026-12-09 决定：产品升级为能自主发现、无污染验证并淘汰策略的 Harness，最终只把通过硬门槛的策略汇成每日纸面交易清单。这取代了 2026-11-28 “不要机械规则控制买卖”的否决（存档 §7），但同时加了更硬的约束：策略必须源于可证伪的市场／经济机制，禁止指标汤（§4 第 3 条）。

## 2. 产品目标（产品宪法摘要）

- **用户与场景**：用户每个交易日收盘后看一份清单，只来自已晋级策略，写明 `BUY` / `SHORT` / `HEDGE` / `HOLD` / `REDUCE` / `EXIT`、标的、方向、股数与权重、参考价与允许成交区间（限价有效日）、1R 失效位、硬止损、持有上限、组合对冲比例，以及策略 ID／版本与触发机制。
- **衡量单位**：自然年（及滚动年度）组合扣费净表现：扣除滑点、手续费、空头借券费后，年度净收益跑赢同期 SPY（并报告 QQQ），力争接近当年领先的热门板块 ETF。
- **风格**：抓热门主线与高波动大机会，多赚少亏（截断亏损、拿住赢家），支持并鼓励空头与对冲（指数／板块 ETF 对冲、弱势股做空）。
- **门槛隔离**：未通过盲测门槛的候选绝不进入用户清单，只记在内部实验账本。晋级对象是“基础策略 + 声明的对冲规则”整体，绑定规格、插件、选参表与数据快照的哈希。
- **LLM 的位置**：门槛 v1 下 LLM 钩子只能影子运行（前瞻双轨记账），不改变正式清单；要让 LLM 改变清单，须事先定义独立准入规则并经审计、另起门槛版本。
- **非目标**：自动下单或任何账户写入；付费数据；期权；日内交易；单纯 K 线形态、指标金叉死叉或参数网格拼凑的策略。
- **即使程序能运行也算失败**：门槛或成本在看到结果后被改；Researcher 看到盲测池行情或个股明细；注册表被改写或漏登记；没晋级的策略出现在清单；清单里的指令追不到策略版本；坏年份被删、样本被挑。

## 3. 整体设计

### 3.1 四层闭环

```mermaid
flowchart LR
    R["Layer 3 Researcher（strategy-researcher Skill）"] -->|登记假设| REG["evals/harness/registry.jsonl（只追加、哈希链）"]
    R -->|写规格与插件| S["Layer 1 Strategy Genome：evals/harness/strategies/<id>/"]
    S --> DEV["Layer 2 开发池评估（walk-forward、成本、对照）"]
    DEV -->|结构化失败归因| R
    DEV -->|开发门槛通过| G["Layer 4 Gatekeeper：盲测池一次性检验（只回聚合指标）"]
    G -->|晋级| ARENA["前瞻竞技场（每日纸面实跑）"]
    ARENA --> LIST["每日交易清单（MD + JSON）"]
    ARENA -->|漂移| DEMOTE["降级回实验池"]
    DEV --> REG
    G --> REG
```

| 层 | 职责 | 谁能改 |
| --- | --- | --- |
| 1 策略规格层 | `strategy_spec/v1`（机制假设、失效条件、股票池范围、入场、止损与离场几何、仓位与对冲、参数预算、`llm_hook`）+ 受约束 Python 插件 | Researcher |
| 2 三池评估层 | 开发池（walk-forward、成本、随机入场与持有对照、归因）；盲测池（仅 Gatekeeper）；前瞻竞技场（同一引擎逐日步进） | 冻结（§4 第 2 条） |
| 3 研究演化层 | 读归因报告、提出假设或变异、先登记后评估 | Researcher（Agent 判断） |
| 4 门槛与发布层 | 门槛判定、盲测提交预算、晋级与降级、每日清单 | 门槛冻结；发布器按 MVP 5 |

### 3.2 组成与目录（MVP 1 建立，后续 MVP 复用）

- `product/harness/`：Harness 库代码（确定性，不调用模型）。评估语义相关的模块在 MVP 1 验收后冻结：规格校验、时点数据面板、组合引擎、评估驱动、门槛、注册表、盲测 Gatekeeper。文件清单与接口见 [MVP 1 子设计 §3](designs/harness-core.md)。
- `evals/harness/`：门槛与成本参数文件、冻结清单、注册表、股票池（开发池名单、公开候选框架、盲测池承诺文件）、策略规格与插件、审计摘要。
- `scripts/harness.py`：命令行入口（登记、开发池评估、盲测提交、构建盲测池、校验）。
- `.local/harness/holdout/`（git 忽略）：盲测池名单、密钥与独立缓存，只有 Gatekeeper 命令可读；`.local/runs/<run-id>/`：评估运行产物。
- 复用：`product/deterministic/plan_math.py`（`size_position` 风险算术、成本下限）；`product/mcp/data_tools.py`（Yahoo 日线、SEC 8-K）与 `product/mcp/live/` 的缓存与时点；`decision_scoring` 的纽约时区；`risk.py`／`portfolio.py` 的组合约束语义在引擎中以浮点实现，MVP 5 发布前按扩展后的 `RiskPolicy` 复核（理由：逐日回测热路径用 Decimal 太慢，且现有 Mandate 硬限多头）。

### 3.3 共享接口与权威位置

| 接口 | 权威定义 |
| --- | --- |
| `strategy_spec/v1` 与插件 API | MVP 1 子设计 §3.2–§3.3，代码 `product/harness/spec.py`、`product/harness/api.py` |
| 引擎成交、成本、止损、空头与对冲口径 | MVP 1 子设计 §3.4–§3.5，参数在 `evals/harness/gate-v1.json` |
| 门槛 v1 | MVP 1 子设计 §5，参数在 `evals/harness/gate-v1.json` |
| 注册表记录 | MVP 1 子设计 §3.7 |
| 盲测池构造与隔离 | MVP 1 子设计 §4 |

### 3.4 已确认、各 MVP 必须保留的要求

来源：用户 2026-12-09 指令；AGENTS.md。
1. 券商永久只读：不下单、改单、撤单、转账，不做任何账户写入；凭据与完整账户号不进仓库、Agent 上下文或网页。
2. 在 `main` 上工作；commit、push 各自需要用户同意（全部 MVP 收口后一并列出）。
3. 运行产物只放 `.local/runs/<run-id>/`；Harness 的隐私数据只放 `.local/harness/`。
4. 不重写既有 MCP 数据层与 `plan_math.py`；不引入付费数据源；实验脚本与策略插件不写入 `product/`。
5. `scripts/forward-nodes.py` 与前瞻 v2 账本原样运行，作为 Baseline 对照组。
6. 全量测试 `.venv/bin/python -m unittest discover -s tests -t .` 必须 0 失败、0 错误。

## 4. 不变条件（机械强制）

1. **先立门槛、后做演化**：MVP 1 验收前不写任何新交易策略（S1a 只是把策略 v2 已有规则改写为插件，作基线）。
2. **权力分立（两段冻结）**：规则（MVP 1 子设计与 `evals/harness/gate-v1.json`）经 astra 审计后写入规则清单，才能碰真实数据；实现（`product/harness/` 全部模块与语义依赖、CLI、Researcher 权限、面板快照与股票池承诺）在 MVP 1 验收与实现审计后写入实现清单（`evals/harness/manifests/`，审计记录在 `evals/harness/audits/`）。测试与 Gatekeeper 运行时都核对哈希；不一致则测试失败、评估器拒绝运行。任何变更须另起版本号（`harness-gate-v2`）并附 astra 审计 `APPROVE` 记录。
3. **反指标汤**：规格必须写机制假设、经济理由与 ≥ 2 条可观察的失效条件；自由参数 ≤ 3、网格组合 ≤ 27；插件只能 import 白名单模块，不得出现指标名（MACD、RSI、KDJ、布林、金叉死叉等）、K 线形态名、未在规格中声明的魔法数字、股票代码字面量。机制合理性另由 astra 抽审（MVP 2 起，盲测提交前必须有 `APPROVE`）。
4. **防污染**：盲测池名单用秘密种子的 HMAC 分层抽样，只存 `.local/harness/holdout/`；仓库只存承诺（密钥哈希、名单哈希、总数与 A、B 两个半池人数、HMAC 化代码；不公开各层人数）。Claude Code 钩子拦截任何触及该目录的工具调用（Gatekeeper 命令除外）；Gatekeeper 在盲测运行中给插件假名代码、吞掉插件输出、只回白名单聚合字段，不落盘个股明细。
5. **时点**：插件在第 t 日只能看到 t 日收盘及之前的数据（只读切片视图），成交在 t+1 开盘；事件按可见时点出现；评估器随机抽日做“截断重算一致性”泄漏探针。
6. **先登记后评估**：没有对应 `hypothesis` 记录（规格与插件哈希一致）的评估被拒绝；每个网格组合计为一次试验，进入多重检验惩罚。
7. **诚实报告**：没过门槛就报告“无晋级”与根因；不事后改门槛、不删坏年份、不挑样本。

## 5. 跨 MVP 关键参数（摘要，数值以 MVP 1 子设计与冻结的 `gate-v1.json` 为准）

| 项 | 决定 |
| --- | --- |
| 历史区间 | 2018-06-01 起取数；2019 只用于选参训练；正式账户 2020 年初以现金启动；门槛年份 2020–2025（6 个完整年，用截至 2025-12-31 的截断数据判定）；2026-01-01～11-30 只报告不计门槛（开发池含按 2026 上半年涨幅挑的热门股，有挑选偏差） |
| 前瞻 | 每个晋级对象从其策略与输入冻结后的首个可交易日起；前瞻竞技场与每日清单用同一引擎逐日步进（前瞻 v2 旧账的 2026-12-01 起点只适用于旧账） |
| 开发池 | `evals/replay/universe.txt` ∪ `evals/forward/node-watch/universe-v2.txt`（329 只）；MVP 2 扩充只能来自 Gatekeeper 分配的保留池或候选框架之外的名字 |
| 盲测池 | 候选框架（Nasdaq 全美上市普通股快照，经 SEC CIK 确认身份，美国公司、市值 ≥ 10 亿美元、价格 ≥ 5 美元）按发行人去掉开发池与“曾接触”者，按板块 × 市值档分层，每层按秘密种子 HMAC 排序取 30%，再对半分成两个半池：A 接受一个至多 3 个候选的密封批次（MVP 2），B 至多 2 个（MVP 3），每个候选单侧 p ≤ 0.01，整版家族错误率 5% |
| 成本 | 每边（含佣金）按 20 日美元成交额分档 10／12／20／35／60 bps，ETF 10 bps（下限即 `plan_math` 的每边 10 bps）；空头借券年化 1%／2.5%／6%，ETF 0.5%，无返息；现金收益按 BIL；压力情景滑点与借券各 2× |
| 门槛 v1 | 开发池（截至 2025-12-31 的截断面板）：年度超额 SPY（均值 > 0 且 ≥ 4/6 年）、Deflated Sharpe ≥ 0.90（N = 登记的试验摘要数）、同日选股增益配对检验、持有对照、盈亏比、尾部与回撤、去掉最好年份、2× 成本、样本量、泄漏探针；盲测：沿用开发池选参表、盲测统计只取半池股票发行人、H3 单侧 p ≤ 0.01、无崩溃性衰减 |

## 6. 自主开发与双 Agent 协议

- **Claude Opus（主会话）**：设计、子设计、plan、实现、测试、验收、`design.md`／`handoff.md`／README 回写。
- **Codex `gpt-6.3-astra`（只读审计）**：`codex exec -s read-only -m gpt-6.3-astra -c model_reasoning_effort=medium`，不加载 Codex 全局记忆；报告写 `.local/runs/<run-id>/astra-audit.md`，结论 `APPROVE` / `REVISE` / `BLOCK`，逐条标 `Blocker` 与 `Advisory`。审计范围：总体架构与 MVP 边界、关键参数、评估器与隔离的防泄漏、演化候选的机制合理性。用户 2026-12-13 更新审计顺序：Codex `gpt-6.3-astra`（medium）首选，不可用时改用 Claude Opus 5.5 独立子 Agent（high），两者都不可用才用 Gemini `gemini-4-neon`（high；T3 `delegate_task`，任务限定只读、只写一份报告、不碰盲测私有目录），不是轮流（此前为 `gpt-6.2-astra` high → Gemini，历史审计记录保持原样）。报告写 `.local/runs/<run-id>/`，格式相同。
- **每个 MVP 闭环**：设计与决策 → astra 审计（Blocker 最多 2 轮复审；Advisory 逐条记采纳与否）→ plan 与实现、全量测试 → 验收证据 `evidence/harness-mvp<N>-acceptance.md` → 移除 plan、回写、自动进入下一个 MVP。
- **只在三种情况暂停找用户**：同一 Blocker 两轮仍无共识；免费数据源全面失效且无降级路径；需要 commit／push 或永久删除既有大型归档（开发不中断，收口时一并列出）。

## 7. 与前一路线的关系

| 前一路线资产 | 处置 |
| --- | --- |
| `trade-plan`、`plan-review`、`plan/v1`、`score-plans.py` | 保留可用，功能冻结；三线结算的成本口径（每边 10 bps）是 Harness 成本下限 |
| 前瞻 v2（`scripts/forward-nodes.py`、`evals/forward/node-watch/`） | 原样运行，作为 Baseline 对照组；不改账本、不改登记 |
| 策略 v2 的 S1a | 改写为 Harness 插件，作 MVP 1 基线体检对象；规则不变 |
| L1 真实前瞻用例（NVDA）、E1 采集验收 | 留在 handoff，按用户参与推进，不占 Harness 主线 |
| `decision-card`、`stock-research` 等 Skill 与 MCP 工具 | 保留；MVP 4 的 LLM 钩子沿用 `plan-review` 两步法 |
| L1／R1／H1／E1 子设计 | 保留在 `designs/`，状态以各自子设计为准 |

## 8. 已知风险与未验证假设

- **盲测池只是横截面样本外**：与开发池共用 2019–2026 的时间段，Researcher 知道这些年的行情（2020 崩盘、2022 熊市、AI 主线）。按年份过拟合的策略也可能在盲测池过关；缓解靠随机入场配对、去掉最好年份、多重检验惩罚，最终只有前瞻能证明。
- **幸存者偏差**：开发池与候选框架都是当前存活、当前市值达标的公司；历史成分股不可免费获得。相对对照（随机入场、同池持有）部分抵消，年度对 SPY 的超额会被高估。
- **热门板块 ETF 基准是事后选的**：只作捕捉率报告，不作门槛。
- **门槛可能过严**：DSR 加盲测 Bonferroni 下，很可能没有策略晋级；按宪法如实报告“无晋级”，不放宽。
- **LLM 增益只能前瞻证明**：历史回放已证明模型记得 2026-07 之前的行情与新闻（存档 §5.1），MVP 4 只能做前瞻配对，证据积累慢。
- **免费数据质量**：Yahoo 复权与缺口、SEC 受理时间曾整体偏移（`evals/signals/data-correction-8k-timestamps-2026-10-27.md`）；数据缺失显式标记，不静默忽略。

## 9. 审计记录

- 第 1 轮（2026-12-09，`.local/runs/astra-harness-mvp1-r1/astra-audit.md`）：REVISE，11 条 Blocker、5 条 Advisory，全部按 MVP 1 子设计 §12 处理；总设计随之补充：晋级对象含对冲规则、LLM v1 只影子、前瞻起点、盲测 30% 与两个半池、成本统一、清单分账户。唯一未照搬的是“Gatekeeper 独占系统用户”，以宿主权限边界 + 沙箱子进程替代（理由见子设计 §12）。
- 第 2 轮（`.local/runs/astra-harness-mvp1-r2/astra-audit.md`）：REVISE，B1–B11 均部分解决，新增 N1（共享 ETF 代替盲测样本）、N2（密封批次无提交者）；接受以宿主权限边界 + 沙箱替代系统账户。处理见子设计 §12；总设计随之改为：正式账户 2020 起、盲测半池 A ≤ 3／B ≤ 2 且 p ≤ 0.01、盲测统计只取半池股票。
- 第 3 轮（只审规则，`.local/runs/astra-harness-mvp1-r3c/astra-audit.md`；此前规则与实现合审因 Codex 用量耗尽无产出）：BLOCK。B1、B3、B4、B6、B7、B9–B11、N1、N2 已解决，接受研究对象级“曾接触”；B2（旧代码身份）、B5（零股）、B8（持有对照停牌）仍有缺口，另有价格公式笔误、H2 开发基数口径、冻结前接触真实框架统计三项。主会话按 astra 要求修改为子设计第 3.2 版（§12 第 3 轮表）；零股的开盘价代理、冻结前真实数据接触与是否再审，按 §6 交用户裁决。
- 第 4–6 轮（`.local/runs/astra-harness-mvp1-r4/`、`-r5/`、`-r6/`）：用户裁决零股代理与冻结前接触范围后，B5、B8、价格公式、H2 基数在第 4 轮确认；B2 在第 4–6 轮逐步收窄（旧代码复用 → SEC 代码归属历史；连续改名只回接一跳 → 逐跳；遍历受行序影响 → 最早可达日期），每轮的反例都已修正并有测试。按用户裁决，第 6 轮后修正即冻结规则，冻结记录同时保存 astra 的 BLOCK 原文与用户裁决（子设计 §12）。
- 实现审计（Gemini 4 Neon，Codex 用量耗尽时按用户指示替代 astra）：A、B 两份 BLOCK 共 8 个 Blocker，全部修正并加测试；修正确认 APPROVE 后 `freeze-impl`（2026-12-09 06:47 UTC）。逐条见子设计 §12 与验收证据末节。
- MVP 2 设计审计（astra，`.local/runs/astra-harness-mvp2-design/`、`-r2/`）：第 1 轮 REVISE（4 个 Blocker：最终 N 统一复判、预算可被突破、批次作者、无晋级分支）→ 第 2 版；第 2 轮 REVISE（2 个新 Blocker：总 N 超 60 的处置、S1a 不占候选名额）→ 第 2.1 版，按 astra 的实施决定直接实施。逐条见 MVP 2 子设计 §5。
- MVP 3 设计审计（astra，`.local/runs/astra-harness-mvp3-design/`、`-r2/`、`-r3/`）：第 1、2 版 BLOCK（v1 引擎不能保证对冲不翻向；配对消融混杂）→ 第 3 版采纳 astra 的关闭方式（只做整体评判的多空策略、对冲模块验证延至实现第 2 版）→ APPROVE。逐条见 MVP 3 子设计 §5。
- MVP 4 设计审计（astra，`.local/runs/astra-harness-mvp4-design/`、`-r2/`）：第 1 版 REVISE（4 个 Blocker）→ 第 2 版 REVISE（部分解决与 2 个新 Blocker，astra 给出确切修法）→ 第 2.1 版实施。MVP 5 设计审计（`.local/runs/astra-harness-mvp5-design/`、`-r2/`）：第 1 版 REVISE（5 个 Blocker）→ 第 2 版 REVISE（部分解决与 2 个新 Blocker）→ 第 2.1 版实施。两次都按 astra 给出的确切修法收敛，未出现两轮仍无共识的分歧。

---

## 10. Harness v2（2026-12-10 起）

来源：用户 2026-12-10 指令（Harness v2：实现第 2 版 + 分层门槛 v2 + 多机制策略与持仓管理升级，MVP v2-0 → v2-4 自主推进）。产品宪法（§2）不变；v1 的全部冻结资产只读（§4 第 2 条），v2 的规则、清单、注册表、盲测切片显式版本隔离。

### 10.1 要解决的瓶颈（v2-0 诊断已量化，[evidence/harness-v2-mvp0-diag.md](evidence/harness-v2-mvp0-diag.md)）

1. **名额抽签**：同一套入场信号的年度结果由“哪几个右尾信号抢到名额”决定（2026 年 T0013→T0015 的 −15.6、T0020 的 −15.3 个百分点，主体都是两笔赢家拿不到名额）；空头与多头共用名额与板块计数。
2. **对冲不能验证**：v1 引擎的对冲调仓可让净敞口翻向（harness-core §13）。
3. **机制与菜单过窄**：v1 的 24 个试验几乎都是财报跳空；主题 ETF 不可交易；2026 的 XLE 主线没有任何试验抓到。
4. **D2 与目标错配**：要求年化 IR ≈ 1.4，且对右偏仓位不利；单年集中（T0020 的 86.7%）却能过门槛。
5. **LLM 影子只能开仓否决**：63 天预演 14/14 KEEP。

### 10.2 MVP 划分

| MVP 与子设计 | 最小可交付结果 | 依赖 | 状态 |
| --- | --- | --- | --- |
| v2-0 诊断 | 2026 逐笔归因与私帐去标识模式 | v1 注册表 | 已完成（[证据](evidence/harness-v2-mvp0-diag.md)） |
| v2-1 [实现第 2 版与门槛 v2](designs/harness-v2-core.md) | 引擎 v2（对冲检查点、多空名额隔离、MFE）、`market_state` 接口、主题 ETF 菜单、门槛 v2 与三层状态、v2 注册表与 `demote`、盲测 v2 移交与一次密封 | v2-0 | **已完成**：实现审计 5 轮后 APPROVE；2026-12-09T20:09Z 冻结规则与实现、移交盲测（[证据](evidence/harness-v2-mvp1-acceptance.md)） |
| v2-2 [三条机制线](designs/harness-v2-sleeves.md) | Sleeve A（财报领涨 + 不对称赢家保护）、B（非财报主题／板块扩散）、C（独立对冲模块 + 配对消融），每条 N ≤ 15 | v2-1 冻结 | 研究轮次收口，**无候选**（16 个试验、摘要 26／45；不密封、盲测未动用；[证据](evidence/harness-v2-mvp2-acceptance.md)） |
| v2-3 [LLM 持仓事件影子](designs/harness-v2-llm-events.md) | 影子账 `REDUCE`／`EXIT`／`PROTECT_WINNER`，两步法、隔离、迟到作废 | v2-2 的候选 | 工程完成（[证据](evidence/harness-v2-mvp3-acceptance.md)）；研究账待候选 |
| v2-4 [多 Sleeve 每日清单](designs/harness-v2-daily.md) | 正式清单（动作、JSON、`content_sha256`）只含当前有效的 v2 晋级策略；前瞻研究候选（含 LLM 影子轨与规则轨的差异）只在独立的研究观察附录（自带哈希，逐行标注“研究观察，非正式指令”，不进正式 JSON）；验收含“只有研究候选且有影子差异 → 正式动作为空、附录照常列出差异”；自动降级 | v2-1–v2-3 | 工程完成（[证据](evidence/harness-v2-mvp4-acceptance.md)），实现审计中 |
| v2 加固 [实现 2.1](designs/harness-v2-hardening.md) | 修正 astra 设计复核与 Claude 实现复核的全部 Blocker：Researcher 白名单、C 消融截断与 C 线强制、严格锚定与 `verify` 字节绑定、实现版本链；每日层受理磁带、账本链与规则 S、正式 JSON 投影 | v2-1～v2-4 | **已完成**：合审 astra BLOCK → Gemini REVISE（无泄漏类）→ 极速核对 APPROVE；2026-12-10T14:28:47Z 冻结 `impl-v2.1`，`verify` 通过（[证据](evidence/harness-v2-hardening-acceptance.md)） |

### 10.3 v2 新增不变条件

1. v2 代码在 `product/harness_v2/`，只 `import` v1 模块；v1 `verify` 与 v1 清单哈希在 v2 全程保持一致（测试强制）。
2. 门槛 v2 的试验预算按机制线预先固定（每条 15、整版 45），登记时强制；多重检验的力度放在同日选股增益配对检验上（p ≤ 0.05/15），确认性检验仍由盲测承担（每个候选 p ≤ 0.01，整版至多 5 个）。
3. 三层状态：探索研究 → 前瞻研究候选（只进研究账前瞻）→ 正式晋级（只有它进用户清单）。前瞻研究候选绝不混入正式清单的动作、JSON 与哈希；用户 v2 指令要求的“研究观察”只以独立附录呈现。
4. 专用对冲不占名额，只允许单向基础仓，只在两个可证实检查点交易（前一收盘定量的盘前单、开盘后定量的收盘单）；每张单在其定量价格下不翻向、不超过 `max_ratio` × |基础净敞口|；盘中止损等造成的残余在下一检查点消除并计量；需要执行的单无法成交即评估不可判。
5. 回测只用具备时点历史的数据：价格、8-K 受理时间、已有时点宏观面板中的 Yahoo 收盘类三列（VIX、VIX／VIX3M、HYG／IEF 20 日变化；FRED 只有当前版本，不进入）；新闻、社区与一致预期只进前瞻的 LLM 影子（v2-3）。
6. 自主双 Agent 协议：Claude Opus 主控与实现，Codex `gpt-6.3-astra`（medium）只读审计（不可用时依次改用 Claude Opus 5.5 子 Agent high、Gemini `gemini-4-neon` high）；每个设计至多两轮审计，第 2 轮后只剩不触及防泄漏底线的边角情形时，修正并加回归测试后直接实施；只在三种情况停下找用户（防泄漏核心 Blocker 两轮无共识、免费数据源结构性不可用且无降级、全部收口后的 commit／push／定时任务）。

## 11. Harness V3（2026-12-14 起，草案）

用户 2026-12-14 指令：在 V2.1 基础上发展自主交易决策与资本分配能力，V2.1 正式门槛与冻结资产不变，新增隔离的 V3 实验账户。总设计与只读评审见 [designs/harness-v3.md](designs/harness-v3.md)（第 2.4 版；§11 用户 2026-12-14 全部采纳推荐，§11.1–§11.3 用户 2026-12-25 批准 V3-2 的 4 项、V3-3 的 7 项与 C 方法正文的 3 项决定）；问题核实见 [evidence/harness-v3-review.md](evidence/harness-v3-review.md)。要点：只做前瞻；同一冻结数据版本、机械路线差分等价、决策与成交可重放三个前提先行；预测、决策、经济价值三层分别报告，正式实验为期一年，经济价值只作描述；MVP V3-0 → V3-1a → V3-1 → V3-2 → V3-3，V3-4 只由真实失败驱动。

状态（2026-12-25）：V3-0 完成；V3-1a 完成（[验收](evidence/harness-v3-mvp1a-acceptance.md)，实现审计收口 APPROVE）；V3-1 子设计 [designs/harness-v3-mission.md](designs/harness-v3-mission.md) 第 2.1 版，实现收口，预演 10 个历史日 30／30 通过（[证据](evidence/harness-v3-mvp1-acceptance.md)），等实时 3 日 2027-01-05 至 01-07；V3-2 子设计 [designs/harness-v3-book.md](designs/harness-v3-book.md) 审计收口并获批准，实现待 2027-01-08 预演收口后开始；V3-3 子设计 [designs/harness-v3-forward.md](designs/harness-v3-forward.md) 审计收口并获批准，待 V3-2 实现与试验之后实施。

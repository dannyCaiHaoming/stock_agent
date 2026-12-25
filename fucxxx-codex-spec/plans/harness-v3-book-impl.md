# MVP V3-2：自主组合决策 plan

类型：实现
依据：[designs/harness-v3-book.md](../designs/harness-v3-book.md) 第 3.2 版全文（以下“设计”）；上游 [designs/harness-v3.md](../designs/harness-v3.md) 第 2.4 版 §5.4、§5.5、§8、§9；[designs/harness-v3-forward.md](../designs/harness-v3-forward.md) §6.3（只用其中的配对距离、`r60`、`σ60` 定义）；[designs/harness-v3-mission.md](../designs/harness-v3-mission.md)（V3-1 已实现的契约）。
依据版本：代码 `main` @ affaaef，V3 代码摘要 `6556eb52…`；设计文档为 2026-12-25 的工作区版本。
执行者／工作区：主会话（Opus）实现，主工作区，不开分支。
状态：待执行。**2027-01-08 23:35 JST 最后一个实时日结算并生成预演报告之前，不得改动任何 V3 代码**（改动会使计划 `b90f2a90…` 失效）。

## 0. 当前交接
- 核心目标：C、D 每天的决定真正驱动各自的纸面账户，次日回到输入里，形成“研究 → 比较 → 分配 → 持有 → 离场”的连续过程，并可重放；三条路线的差异来自方法，而不是同一份题单。
- 本 plan 只完成：设计 §0 的 1–4 项、§7 的 12 项离线验收，以及 §8 试验所需的程序（试验计划、重复会话、分辨力报告）。
- 作用点：输入（去掉题单与机械信号，补调查包）→ 提交格式（候选清单）→ 执行层（`AgentBook`）→ 次日输入。
- 必须保留：路线 A 与冻结引擎逐日一致；路线 B 的投影、排队与结算结果不变；V1、V2.1 冻结文件逐字节不变，`scripts/harness-v2.py verify` 通过；`product/arena/`、`product/arena_v2/` 不改；V3-1 的签发链、宿主事务、隔离探针与受理规则不变；正式清单的结果级隔离。
- 本次不做：V3-3 的登记、统计与续跑规则；持有中退市的结算；联网检索；新的数据来源；真实模型试验本身（另需实验卡）。
- 授权：用户 2026-12-25 批准设计 §11 的 4 项、§11.1 的 3 项与 §11.2 的 3 项。暂停点：① 防泄漏核心分歧两轮未决；② commit、push；③ 任何调用模型的运行；④ 新的定时任务。
- 产物只放 `.local/runs/harness-v3-book/`。V3 代码一改，warmup 与预演实验都要另起新名，不拼接。

## 1. 工作安排

次序：T1 → T2 → T3 → T7；T4、T5、T6、T12 互相独立，可在 T1 之后任意次序，且都在 T7 之前；T8 依赖 T2；T9 依赖 T7；T10、T11 最后。

| 任务 | 为什么／依赖 | 位置 | 行为判据 |
| --- | --- | --- | --- |
| **T1 显示面板** | 设计 §3“价格口径”；账本、调查包、预览、对照的唯一价格来源 | `mission/visible.py`（新增 `display_panel`、`cash_return`） | 由冻结版本逐只经 `visible.arrays` 构造 `Panel`；同一天在后来版本里算出的开高低收、量、分红、拆股相同；`cash_return` 按 §3 公式，与 `total_return` 单步一致，缺价当日为 0 且不补 |
| **T2 账本核心与等价** | 设计 §3、§4.1、§4.3、§4.4、§7.2；依赖 T1 | 新 `product/arena_v3/book.py` | 公司行动、机械离场、估值、收盘次序、多批次强制离场、缺字段规则、状态序列化与摘要；**先写成交指令注入的等价测试**：T0006 六年真实成交，现金、权益、持仓、离场（日期、价格、原因）、成本与 `Engine2` 逐日差 ≤ 1e-6 美元；五个指定变异都使它失败 |
| **T3 预留、额度与成交** | 设计 §4.2；依赖 T2 | `book.py` | `reserve`、`quotas`、`fill_shares` 是纯函数；全部手算例；9 种动作的生命周期；`REPLACE` 两腿事务；加仓父仓位清空；重试窗口；每个拒绝代码一正一反 |
| **T4 提交格式 v2 与研究下限** | 设计 §1.5、§1.6、§2 | `mission/validate.py`、新 `mission/floor.py`、`mission/reconcile.py` | `context_v2()` 由服务器与宿主共用；按 `schema` 分派，v1 存档仍可校验；整份拒绝与单动作拒绝的代码集合不相交；下限只对 C，宿主按冻结日志前缀重算 |
| **T5 投影、证据编号与提示** | 设计 §1.3、§1.7；防泄漏核心 | `mission/inputs.py`、`mission/evidence.py`、`mission/calc.py`、`mission_server.py`、`mission/prompts.py`、`prompts/` | `project()` 先于一切；会话内编号 `e1`…直接传入计算函数；返回、错误、回执按字段白名单；提示拆为 `common.md`、`format_B.md`、`format_CD.md`、`method_*.md`，C、D 只在方法段不同（字节差分）；`method_C.md` 与设计 §1.7 登记的摘要逐字节一致，`sources_C.json` 升为 `method_sources/v2`；正文提到的工具、字段与政策数值都能在工具清单、格式与 `policy/v2` 里找到；搬入后删除 `designs/harness-v3-method-C.md` 并改设计里的链接 |
| **T6 调查包** | 设计 §1.4；依赖 T1 | 新 `mission/survey.py`；`mission_server.py` 加 `get_survey` | 四组，不含机械信号；同一版本重算逐字节一致；构造函数的参数里没有原面板、磁带、节点或题目 |
| **T7 每日流程** | 设计 §5；依赖 T3–T6 | `mission/rehearsal.py`、`mission/attempts.py`、`mission/visible.py` | 启动：重放 C、D 账本 → 私有输入 → 计划写入四类摘要；服务器与宿主都从受保护状态重生成私有输入并逐字节比较；结算：C、D 各写一行 `book_day/v1`，每日一次、有锚点、可恢复；四个摘要逐日核对；T12 的配对对照写入日记录后不可改 |
| **T8 影子仓** | 设计 §6；依赖 T2 | 新 `product/arena_v3/shadow.py` | 直接调用 `book` 的批次推进（`scope="lot"`），不另写止损逻辑；单独的对冲批次不被检查点回补；两者都结束后才有配对结果 |
| **T12 正式配置** | 设计 §11.1、§1.5；依赖 T1 | `tape.py`（`PROBES_PER_DAY`）、`mission/rehearsal.py` 与 `scripts/harness-v3.py`（模型 ID）、新 `mission/controls.py` | 模型只有一处登记，其他地方引用它；探针 20 只，选法与排序键不变，所以排除名单相同时前 8 只与原来相同；`controls.match` 是纯函数，只读显示面板，按 forward §6.3 的距离取 5 只，返回值含候选与对照的 `r60`、`σ60`、距离、两个横截面标准差与只数，或不可算的原因；结果不进入任何模型可见内容 |
| **T9 试验程序** | 设计 §8；依赖 T7 | `mission/rehearsal.py`、`scripts/harness-v3.py` | 受保护的试验计划绑定主、重复尝试与输入摘要；重复会话走完受理到终态，不结算；80 美元停机线与费用未知即停；换模型后重新做隔离探针，旧证据不能沿用；分辨力报告只认绑定尝试的 `OK` 终态 |
| **T10 隔离与端到端** | 设计 §7 第 6、9–12 项 | `tests/`、`.local/runs/harness-v3-book/` | 探针差分、双世界差分、逐工具扫描、5 日替身端到端、篡改即停、正式清单隔离、变异、全量测试 |
| **T11 审计与收口** | multi-model-dev §3 | `evidence/harness-v3-mvp2-acceptance.md` | 实现审计至多两轮；证据含审计链、反例、手算与变异清单；设计与上游同步 |

### 跨任务接口（名称、参数与返回固定；其余内部实现由执行者决定）

```text
visible.display_panel(panel, day) -> Panel                      # 只含 ≤ day 的交易日
visible.cash_return(c_prev, c, split, div) -> float             # 不可算时 0.0
visible.book_account(state) -> dict；visible.history(events, day) -> list

book.FillInstruction(day, decision_day, seq, ticker, side, price, shares, initial_stop)   # 只供等价测试
book.AgentBook(panel, elig, costs, policy, *, start, equity=1_000_000.0)
    .advance(t, fills=()) -> dict            # 一个交易日 §4.1 第 1–4 步，返回执行明细；fills 只供注入测试
    .decide(decision, t) -> list[dict]       # §4.1 第 5 步，返回逐动作结果
    .preview(decision, t) -> list[dict]      # 在状态副本上运行同一 decide，不改状态
    .state() -> dict；.digest() -> str；.from_state(state, …) -> AgentBook
book.reserve(state, action, prices) / book.quotas(snapshot, orders) / book.fill_shares(order, quota, held, fill_px, open_px, e_ref)

survey.build(view, display, prev_cutoff_utc) -> dict             # survey/v1
floor.check(calls, decision, positions) -> list[(path, code)]
inputs.project(route, public, private) -> (public', private')
controls.match(display, valid, shortlist, day) -> dict            # valid = 当日有效股票集合；每只候选一项，含名单与依据，或 reason
Registry.ref(eid) -> "e7"；Registry.resolve("e7") -> eid         # 不再接受摘要前缀
Host.settle_book(route, day, body)；Host.book_days(route)         # 账本 days-C、days-D，与 days-B 同一事务与锚点
```

- 状态、事件、`book_day/v1`、`survey/v1`、`mission_decision/v2` 的字段以设计为准；金额以美元浮点保存，股数为整数，规范序列化用 `store.canonical`。
- 股数沿用 `plan_math.size_position` 的十进制算法；它只接受“失效位低于入场价”，空头用 `size_position(失效位, lo, 风险预算)` 对调调用；它报 `RISK_BUDGET_TOO_SMALL` 时记 `SIZE_ZERO`。
- 政策数值（1.5%、20%、16、6、1.0、1.3、0.5、120、参与率、`forced_exit_loss`）放一份 `policy/v2` 常量，模型看到的政策文字、校验与账本都从它生成，不各写一份。
- 重放可以直接用最后一个版本的显示面板走完全程（不必每天重建），前提是 T1 的“同一天在后来版本里相同”有测试；`probe_eligible` 与 60 日涨幅仍用当日版本。

## 2. 验证方式

- **先写失败的测试，再写实现**；第 2、3 类用例的预期值先手算写进测试。每个设计审计的反例（B1–B10、R2-1～R2-5 与确认审计的附注 1）都要有对应测试，撤销修法后必须失败。

| 设计 §7 | 承担任务 | 关键输入与断言 |
| --- | --- | --- |
| 1 路线 A、B 不变 | T5、T7、T10、T12 | `scripts/harness-v3.py diff` 对 T0006、T0005 各 1,508 天零差异；`tests/test_arena_v3_route_b.py` 原样通过；同一历史日、探针数固定为 8 时，B 的投影、排队、结算对象逐字节相同（编号字段除外）；另测 20 只：每天取满、20 日内不重复、排除名单相同时前 8 只相同 |
| 2 共用语义等价 | T2 | 见 T2；合成面板另含空头 ETF、拆股、分红；变异：漏扣本金、成本日偏一天、硬止损反向、拆股两次、追踪系数 |
| 3 手算用例 | T2、T3、T8、T12 | 设计列出的全部行情，含 R0 三字段（1,000／300／0.3R）、额度四例（6,000 与 2,000；3,000；4,000／3,000／0；120 股且日终现金 0）、存量重估（81 股可、82 股不可）、强制离场（4,500 > 4,000）、BIL（1,010.10）；配对距离的小板块手算例与五种退化情形，变异：去掉波动率一项、改用原面板、对照不足时补第 6 近 |
| 4、5 拒绝代码与动作 | T3、T4 | 每个代码一正一反；§2 状态表逐格；`WAIT` 四种结局 |
| 6 隐藏信息 | T5、T6、T7、T10 | 真实生成两个只有探针不同的冻结版本，固定时钟，序列含每个研究工具与 7 个计算工具（至少一次引用两个以上证据），C、D 返回逐字节相同；双世界含 4.999／5.001 与磁带成员变化 |
| 7 研究下限 | T4 | X 的行情加 Y 的财报不算覆盖 X；白名单内外错误码；D 不检查；宿主与服务器结果一致 |
| 8 调查包 | T6 | 截止前后一秒的 8-K；财年滚动；并列次序；无机械信号 |
| 9 预览与执行一致 | T3、T7 | 同一最终提交，两边的批准股数、`budget_R0`、拒绝代码逐项相同 |
| 10 重放 | T7、T10 | 5 日替身端到端；从头重放四个摘要一致；篡改任一日即停；中断恢复不重复执行 |
| 11 隔离回归 | T10 | `tests/test_arena_v3_isolation.py` 扩展到新账本与新工具；`scripts/harness-v2.py verify` 全部 `ok` |
| 12 全量与变异 | T10 | `.venv/bin/python -m unittest discover -s tests -t .` 0 失败 0 错误；变异单位加进 `.local/runs/harness-v3-mission-mutation/mutate.py`，用 `.local/runs/harness-v3-tools/run_mutations_parallel.py` 运行 |

- **性质测试**（固定种子的随机行情与随机动作）：除隔夜跳空越过硬止损外现金不为负；各订单额度之和 ≤ 快照余量；预留释放恰好一次；任一时点单代码、多头、总敞口在**新增成交时**不超限；从状态恢复后继续推进与不中断的结果相同。
- **试验程序的检查**（T9）：公式用三组手算清单核对，其中一组是审计反例（只看受理 0.20 通过，只认 `OK` 终态 0.00 不通过，必须得后者）；缺一份清单的日子不可计算；不足 4 天为“无法判定”。
- **替身不能证明的**：真实模型是否会满足研究下限、是否真的产生不同清单、费用与时长——由 §8 试验回答。
- **关键数字手算复核**（收口前）：任选 5 日端到端中的一天，从原始对象独立复算一笔开盘成交、一笔日内成交、一次离场的现金与权益。
- 实现审计：astra（medium）→ Opus 独立子 Agent（high）→ Gemini（high），至多两轮；送审映射含全部改动与依赖文件。
- 判定：离线验收全过且审计收口 = 实现完成。之后写实验卡给用户，确认后才跑 10 日真实模型试验。
- 需特别复核的风险：防泄漏改动（T5）触及三条路线共用的证据链，B 的既有行为容易被误改；`Host` 新增账本后，锚点、恢复与中断测试须对 `days-C`、`days-D` 同样覆盖。

## 3. 临时执行结果
- 未开始。

## 4. 主会话复核与收口
- 未开始。

本文件是临时交接物。有效内容转入 design／证据／handoff 后移除。

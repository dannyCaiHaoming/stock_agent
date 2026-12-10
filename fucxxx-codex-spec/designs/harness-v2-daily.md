# Harness v2 多 Sleeve 每日清单（MVP v2-4）子设计

版本：第 2.1 版（2026-12-10；第 1 轮 3 个 Blocker、第 2 轮 3 个非泄漏 Blocker 全部采纳，见 §5；按协议不再开第 3 轮，修正随实现加回归测试）。上游：总设计 [design.md](../design.md) §10；[harness-v2-core.md](harness-v2-core.md)（门槛 v2、三层状态、`demote`、B7 观察区裁决）；[harness-v2-llm-events.md](harness-v2-llm-events.md)（研究账 v2、影子轨）；v1 [harness-daily.md](harness-daily.md)（本文没有改动的部分一律沿用它）。
加固：[harness-v2-hardening.md](harness-v2-hardening.md)（实现 2.1）D1–D8 覆盖本文的 §2.1 可信截面（字节绑定）、§2.2 官方账（受理磁带、账本代码摘要）、§2.3 正式 JSON（`bindings_basis`、回执）、§2.4 对冲分项与独立核对、§2.5 规则 S（可解析记录、异常与排除路径）。注：冻结实现把 A2、B2 一次密封并拒绝重复试验，§2.1 的“同一试验多次晋级”在合法 v2 流程中不可达，代码保留防御。

## 1. 当前核心目标

- **要做**：`scripts/harness-daily.py run` 改为从 v2 可信截面出发，按机制线（A／B／C）分节列出**当前有效的 v2 晋级策略**的官方账动作；研究候选（含 LLM 影子轨与规则轨的差异）只进独立的研究观察附录；降级熔断自动写注册表 v2 的 `demotion`。
- **不做**：任何下单或账户写入；研究候选、开发合格、已降级策略进入正式动作、正式 JSON 或 `content_sha256`；新闻或 LLM 输出影响正式账；每日入口读取盲测私有目录。
- **v1 路径**：v1 门槛已停止密封与揭晓，v1 晋级永远为零；原行为保留为 `run-v1`、`init-official-v1`（`product/daily/` 不改，`tests/test_daily.py` 照常通过）。核实：v1 冻结清单与 v1 研究账 `ARENA_CODE` 都不含 `scripts/harness-daily.py`、`product/daily/`，改动入口脚本不影响 v1 资产。

## 2. 设计与接口

### 2.1 可信截面与晋级绑定（v2）

- **进程边界**：`product/daily_v2/` 与 `scripts/harness-daily.py` 永不读取盲测私有目录。锚点、密钥与私有文件只由 Gatekeeper 子进程（`scripts/harness-v2.py verify`、`demote`）访问。
- **可信截面**：在 `verify` 子进程之前与之后各读一次 `evals/harness/registry-v2.jsonl` 的完整字节；两次字节相同、`verify` 总判定通过（含 v2 链、锚定、规则与实现清单）、`verify` 报告的行数等于这份字节的行数，才只从这份内存字节解析（再核哈希链）。任一不满足（含核验期间末行被替换而行数不变）→ 写“注册表不可信，本日不发布”，不报告“零晋级”。
- **晋级绑定**（`product/daily_v2/binding.py`，逐个从 `gate_version = harness-gate-v2` 的 `promotion` 出发，全部从同一截面取）：
  1. 同一 `batch_no` 下唯一的 `batch_seal` 与唯一的 `holdout_result`；`holdout_result.invalidated` 不为真；`holdout_result.inputs_sha256 == batch_seal.inputs_sha256`；该试验在 `results` 中 `passed is True`；
  2. 封批候选（试验号、切片、策略目录、规格与插件 SHA-256、选参表原文与 SHA-256、`dev_eval_seq`）：重算选参表 SHA-256 等于候选与晋级记录；规格与插件 SHA-256 三方（候选、晋级、当前文件）一致；
  3. 按 `dev_eval_seq` 取 `dev_eval`：`trial_id` 相同、`tier = dev_qualified`、门槛通过、`params_table_sha256` 与候选相同、`impl_sha256` 等于当前冻结实现 v2 摘要（不等 → `FROZEN_MISMATCH`）；再以当前冻结实现摘要、开发池合并指纹与 `holdout-v2.commit.json` 复算 `batch_seal.inputs_sha256` 并比对（不等 → `FROZEN_MISMATCH`）；
  4. 该试验的 `hypothesis`：规格与插件 SHA-256 相同，`sleeve` 与 `base_trial` 等于规格中的值；
  5. **当前状态**由 `gate.current_status` 从截面重算：晋级之后出现 `demotion` → 排除并写 `DEMOTED`。
  前瞻参数每次由密封选参表推导（表中最新年度的组合，按规格网格展开）。
- **同一试验多次晋级**：沿用 v1（最早的有效晋级建分账户）。
- **Sleeve C 与其基础**：C 晋级者独立成分账户；若其 `base_trial` 也处于有效晋级，C 节标题标注 `SAME_SIGNALS_AS <基础试验>`，说明文字：“共享基础入场信号逻辑；对冲改变真实净值与资金约束（两者的选参组合也可能不同），两分账户的股票股数或成交状态可能不同，按各自官方账独立执行，或只选其一。”
- **研究账永远进不了正式清单**：载入只从 `promotion` 出发、按试验号定位 `evals/harness/arena-v2/official-<试验号>/`，`book.json` 的 `kind` 必须是 `promoted`；`research-*` 不扫描；研究账改名成 `official-*` 会因缺少晋级绑定或 `kind` 不符被拒。

### 2.2 官方账（v2）

- **账本**：`evals/harness/arena-v2/official-<T>/`，`book.json` 由 `daily_v2` 独占创建与校验（v2-3 不写它）。只有 `book.json` 与 `days.jsonl` 都不存在时，首次 `run`（或 `init-official --trial T`）才由截面推导生成；`days.jsonl` 已存在而缺 `book.json` → 停发 `OFFICIAL_BOOK_MISSING`。生成前须确认前瞻起点前一交易日的必需 ETF 齐全、相对冻结开发池的缺失率 ≤ 1% 且非空，否则 `DATA_NOT_READY`、不写 `book.json`。内容：`kind = promoted`、试验号、晋级序号、前瞻起点（晋级写入时间之后的首个常规开盘日）、参数与选参表 SHA-256、规格与插件 SHA-256、开发池摘要、实现 v2 摘要、官方运行代码摘要（白名单：`product/daily_v2/{binding,official,actions,run}.py`、`product/arena_v2/{accounts,regime}.py`、`product/arena/{clock,readiness}.py`；不含附录渲染模块与入口脚本）、`market_state` 构建规则摘要、就绪基线（前瞻起点前一交易日有开盘与收盘的股票集合）、预热期 `market_state` 三列（前瞻起点之前全部交易日，另存 `regime-warmup.json` 并记其摘要；重放时预热日只用它）。前瞻参数严格取密封选参表的最新年度。`book.json` 只提供就绪基线这一项数据质量输入；交易输入全部来自截面与行情，`book.json` 的其余字段每次运行与截面推导值比对，不一致即停发该分账户。
- **官方运行器**（`product/daily_v2/official.py`）：纯 `Engine2` `forward` 模式，无动作参数、无否决、无 LLM；就绪判定覆盖股票池、v2 交易菜单 24 只 ETF、对冲菜单与 BIL，以及当日 `market_state` 三列（缺任一列 → `DATA_NOT_READY`，不写当日记录）；按交易日连续推进、历史前缀逐日比对、只追加。
- **日记录字段**（`days.jsonl`，每行）：`day`、`official`（v1 日记录字段 + 持仓的 `mfe_R`、`unrealized_R`、`is_etf`、成本档；`hedges` 对冲腿；`preopen_orders`（d 收盘生成的盘前单原样）；当日 `hedge_log` 条目；`hedge_invariant`、`unsettled`；当日 `notes` 计数）、`regime`（当日实际喂给引擎的三列值）、`snapshot`、`appended_at`、`arrears_before_append`。重放时已记录日的 `market_state` 三列取自 `regime` 字段，只有新的一日按同一规则从行情构建，避免宏观行情事后补值造成永久的 `REPLAY_MISMATCH`。
- **影子轨**（只供附录）：晋级账的影子轨由 v2-3 的竞技场 v2 日周期写在 `official-<T>/shadow/`（自有 `shadow/book.json` 记录模型配置摘要等，参数与前瞻起点直接沿用 `official-<T>/book.json`），正式运行器不读它。
- **有效前缀**：读 `days.jsonl` 时，第一处不可解析的行、倒序或重复、或 `regime` 三列不全有限的行之前的部分为有效连续前缀；之后的内容不用于任何计算（该分账户停发，不影响其他分账户）。

### 2.3 正式清单内容（每个分账户一节，按 A → B → C 分组，执行日 = d 之后的下一常规交易日）

沿用 v1 §2.2 的 BUY／SHORT／EXIT／到期／HOLD 口径、数量口径（官方账排队股数 + 名义估算）、数据缺失与“历史清单”规则；v2 增加：

- **离场原因**：EXIT 的原因含 `manage:*`（不对称管理）与 `stop_close`；HOLD 附 MFE（R）、当前浮盈（R）与已持有天数。
- **ETF 交易单**（规格 `etf_trades = true` 的 B 策略）：与股票单同格式，标注 ETF 与其成本档。
- **对冲 ① 盘前单**：`preopen_orders` 的 `(ETF, 腿方向, 变动股数)` 按 ETF 合并（同一 ETF 的多条减仓相加；任一条为全平则为全平），渲染成实际交易方向：多头腿加仓 `BUY`、减仓 `SELL`；空头腿加仓 `SHORT`、减仓 `COVER`；全平为 `HEDGE_CLOSE`（列出 d 收盘股数，注明“按执行时实际持股全平，随拆股换算”）。执行说明：下一开盘市价；股数按 d 收盘定量。
- **对冲 ② 开盘后检查点**（给规则，不给股数；与 `Engine2._plan_post_open` 一致）：只减不加、不看调仓带——开盘后以开盘价重算基础净敞口 B（扣除当日收盘到期离场的基础仓）与上限 L = `max_ratio` × |B|；B = 0 或某对冲腿与 B 同向 → 该腿以收盘市价单全平；否则只有对冲腿开盘市值合计 > L 时，以收盘市价单按比例减到 floor(股数 × L ÷ 合计)；不超上限不调整。附：当前对冲腿、执行日预计到期的基础仓、d 收盘的 B 与 `max_ratio`。实际股数在次日对账核对。
- **分账户标题**：试验号、策略 ID／版本、机制线、机制类、状态 `promoted`、晋级序号、前瞻起点、官方账净值、名义规模。
- **输出**：`.local/runs/harness-daily-v2/<d>/action-list.md` 与 `action-list.json`；`content_sha256` = 正式 JSON 去掉 `content_sha256` 字段自身后的规范化正文的 SHA-256。正式 JSON 没有任何研究观察字段（也不含附录哈希）。

### 2.4 发布前核对与对账

- v1 §2.3 的双向逐字段核对照旧（对冲单也逐字段对应 `preopen_orders`），容量核对改为 v2 口径：多空名额分开（`long_slots`／`short_slots`）、同方向板块上限分开、ETF 交易单按其方向占名额；新开仓违例 → 停发该分账户。
- **当日状态**：官方账 d 的记录 `hedge_invariant` 或 `unsettled` 为真 → 停发该分账户（写明原因）。
- **对冲盘前单核对**（对合并全部盘前单之后的结果腿）：B 按 d 收盘、排除挂离场基础仓、不含当晚排队新单；B = 0 时结果为全平；基础仓单向；每条结果腿与 B 反号、股数非负（不翻向）；合计市值 ≤ `max_ratio` × |B|；工具属于规格对冲菜单且与交易仓、排队单不相交；加仓部分在 `_projected_bounds` 的不利情形下满足账户上限。任一违例 → 停发该分账户。
- **对账**（处理 d+1）：v1 §2.4 照旧，另加对冲三个分支：盘前加仓 → 开盘成交，或无开盘价时跳过（引擎行为，不算违例）；盘前减仓或全平 → 部分减仓看 d+1 `hedge_log` 的开盘条目 `legs`；全平最后一腿后无开盘条目，以 `exits` 中 `reason = hedge_rebalance` 核对；减仓无开盘价 → 官方账记 `HEDGE_INVARIANT`；收盘单 → 开盘条目的 `moc` 与收盘持仓、`exits` 一致，或无收盘价 → `HEDGE_INVARIANT`。无法解释的差异写 `reconcile.json` 并在清单顶部警示。

### 2.5 降级熔断

- **账本完整性与降级规则分开**（`product/daily_v2/official.py`，不复用 v1 `demotion()` 的提前返回）：倒序、重复或缺口 → 停发该分账户（不直接降级）；规则 S、D 始终计算——欠账 = 当前已到时点的交易日数 − 有效连续前缀的天数；历史欠账按有效前缀各行的 `appended_at` 重算。账本缺失、`book.json` 不一致等停发原因同样会让欠账增长，所以持续停发 3 个交易日即由规则 S 降级。
- **触发**：规则 S（欠账 ≥ 3，当前或历史）；规则 D（官方账最大回撤严格大于 min(0.35, 1.5 × H)，H = 该试验 v2 `holdout_result` 公开聚合的 `max_drawdown`，缺失取 0.35）。规则 D 只在有效连续前缀上计算，并且只在该前缀先通过重放比对（`verify_history`，同日重跑也执行）之后计算；`REPLAY_MISMATCH` 或面板不可得 → 只停发、不计算规则 D（持续 3 个交易日未修复由规则 S 降级）。
- **写入**：以子进程调用 `.venv/bin/python -I scripts/harness-v2.py demote <T> --reason <原因码与触发数值>`（与 `verify` 同一进程边界）。子进程失败且输出含 `NOT_PROMOTED` → 重建可信截面，确认 `current_status` 已是 `demotion` 即视为幂等成功；其余失败 → 该分账户照样排除并警示 `DEMOTION_WRITE_FAILED`（规则从历史重算，下次运行会再写）。正式 JSON 的 `registry` 保留本次运行起点的截面行数与哈希，`excluded` 记录新写入的 `demotion_seq`。
- **生效**：当次排除；恢复只能另起门槛版本重新晋级。

### 2.6 研究观察附录（独立文件，自带哈希）

- **模块**：`product/daily_v2/appendix.py`（不在官方运行代码摘要内，改动不影响官方账）。
- **来源**：`evals/harness/arena-v2/research-*`（`kind = research`，规则轨与影子轨）与晋级账 `official-<T>/shadow/`；只读，不运行引擎（运行由 v2-3 竞技场日周期负责）。研究账的状态标签取自本次可信截面的最新 `dev_eval` 层级；截面不可信时一律标 `UNTRUSTED_REGISTRY`，不标 `promoted`。
- **内容**（每个账本一节）：试验号、机制线、状态（`arena_candidate`／`dev_qualified`／`promoted` 影子轨）、截至 d 的两轨净值与差、`MISSED` 与作废计数；d 收盘规则轨的待执行动作摘要；影子轨在 d 的决定（`EXIT`／`REDUCE`／`PROTECT_WINNER`／开仓否决），逐条列出与规则轨的差异（`position_id`、代码、规则轨动作、影子轨动作、触发类型、`input_sha256`）。每一行以“研究观察，非正式指令”开头。
- **文件**：`.local/runs/harness-daily-v2/<d>/research-appendix.md` 与 `.json`，`appendix_sha256` 只覆盖附录。`action-list.md` 只在正式内容与 `content_sha256` 之后加一行（附录链接与账本数、差异条数；不含任何代码或动作；同样标注“研究观察，非正式指令”）。附录失败不影响正式清单，正式清单失败照常生成附录。

### 2.7 每日入口

`scripts/harness-daily.py`：`run [--day D]`（v2：可信截面 → 晋级绑定与当前状态 → 官方账初始化或比对、运行 → 降级熔断 → 对账 → 生成并核对正式清单 → 附录 → 输出）；`init-official --trial T`（v2，可选，`run` 会自动执行同一推导）；`run-v1`、`init-official-v1`（原 v1 行为）。截面零晋级时生成空的正式清单。官方编排在 `product/daily_v2/run.py`，入口脚本只解析参数。

## 3. 验收（`evidence/harness-v2-mvp4-acceptance.md`）

1. **三种输入 → 正式动作为空**：① 只有研究候选（研究账有影子差异）；② 只有开发合格（无晋级）；③ 晋级后降级——正式 JSON 无动作（`sleeves` 为空或只含排除原因），附录照常列出差异并逐行标注。
2. **隔离**：研究账改名 `official-*` 被拒；改动附录或晋级账 `shadow/` → 正式 `content_sha256` 不变；正式 JSON 递归检查不含研究字段；`action-list.md` 的附录行不含代码；附录失败不阻断正式清单；截面不可信时附录标 `UNTRUSTED_REGISTRY`。
3. **信任链**：`holdout_result.invalidated = true`（即使 `passed = true`）、`inputs_sha256` 不一致、`dev_eval.impl_sha256` 不一致、`hypothesis` 机制线不符、选参表或策略文件哈希不符 → 不绑定；注册表不可信四例（缺失、未锚定、`verify` 失败、核验期间末行被替换而行数不变）→ “注册表不可信，本日不发布”，不报告零晋级；每日入口全程不打开盲测私有目录（打开即失败的守卫测试）。
4. **降级熔断**：回撤超阈值 → 子进程写一次 `demotion`、重跑不重复写、清单排除；停滞 ≥ 3（含历史补写）→ 同；缺口 < 3 日只停发、≥ 3 日由规则 S 降级；并发已降级（`NOT_PROMOTED`）→ 幂等，不报写入失败；写入失败 → 照样排除并警示。
5. **多 Sleeve 与对冲**：A／B／C 分节与 `SAME_SIGNALS_AS`；多空分名额、分方向板块上限核对；B 的 ETF 交易单（成本档；菜单外或与对冲工具相交被拒）；盘前单合并与方向渲染（`delta = None` 全平、同 ETF 两条减仓、`COVER`／`SELL`）；翻向、超比例或双向基础仓带对冲单 → 停发；当日 `HEDGE_INVARIANT` → 停发；d+1 对冲对账三个分支（含全平后无开盘条目、减仓无开盘价）。
6. **账本守卫**：`days.jsonl` 存在而删掉 `book.json` → `OFFICIAL_BOOK_MISSING`、不重建；基线日未就绪 → 不写 `book.json`；`book.json` 不一致持续 3 日 → 规则 S 降级；重放不一致、倒序、坏 JSON 行、`regime` 残缺 → 不触发规则 D；篡改 `holdout-v2.commit.json` → 复算输入摘要不符、`FROZEN_MISMATCH`；同日两只对冲 ETF 全平的对账。
7. **端到端**（临时目录中的合成 v2 注册表 + 合成面板 + 真实引擎）：晋级 → 自动建账 → 连续两日 `run` → 清单、对账、重放比对；`FROZEN_MISMATCH`、`BOOK_PARAMS`、官方运行代码摘要改动、`market_state` 规则摘要改动各停发；已记录日的 `regime` 在宏观行情补值后仍逐日重放一致。
8. **真实运行**（前提：v2-1 已执行 `freeze-impl`）：在当前注册表上运行一次 `run`，记录 `content_sha256` 与附录哈希（若零晋级，正式清单为空属预期，如实记录）；`run-v1` 回归一次。
9. 全量测试 0 失败；v1 `verify` 与 v1 清单哈希不变。

## 4. 待定与风险

- 晋级账的影子轨与研究账共用竞技场 v2 日周期；日周期未运行时附录写“影子轨本日无记录”，不补写。
- 本地文件在提交前可被同时改写（与 v1 相同的残余风险），提交后以 git 历史核验。

## 5. 审计记录

**第 1 轮**（Gemini 4 Neon，`.local/runs/gemini-harness-v2-daily-r1/audit.md`，REVISE；Codex 额度用尽，按协议由 Gemini 接替）。3 个 Blocker 全部采纳：

| 条目 | 指出 | 第 2 版处理 |
| --- | --- | --- |
| B1 信任链 | 封批候选没有 `impl_sha256` 与机制线；漏查 `holdout_result.invalidated` 与 `inputs_sha256`；未写明不读私有目录 | §2.1 进程边界与五步绑定链（封批 + 揭晓、`dev_eval`、`hypothesis`、复算输入摘要、当前状态）；§3 第 3 项反例 |
| B2 对冲语义 | 开盘后检查点写成“超出调仓带才调整”，与引擎“只减不加、无带、扣除到期仓”相反；盘前单全平、同 ETF 合并、方向映射；日记录字段；当日不可判；d+1 对冲对账分支 | §2.3 ①② 按引擎改写；§2.2 日记录字段；§2.4 当日状态、结果腿核对与三个对账分支；§3 第 5 项 |
| B3 降级熔断 | 进程内调 `demote` 会读私有目录；v1 `demotion()` 遇缺口提前返回，与“持续缺口由规则 S 降级”矛盾；并发 `NOT_PROMOTED` 误报 | §2.5 子进程写入、完整性与规则分开计算、幂等确认；§3 第 4 项 |
| Advisory | `SAME_SIGNALS_AS` 措辞；`content_sha256` 只排除自身、附录行不含代码、不可信截面不标 `promoted`；`book.json` 字段与 `regime` 固化；官方代码摘要只绑定官方模块；停发与规则 S 的关系、`demotion_seq`、补充测试 | 全部采纳（§2.1、§2.2、§2.3、§2.5、§2.6、§3） |

**第 2 轮**（Gemini，`.local/runs/gemini-harness-v2-daily-r2/audit.md`，REVISE）：第 1 轮 B1–B3 全部解决；3 个新 Blocker 均为第 2 版新增机制的契约缺口、不触及防泄漏底线，审计员写明修订并加回归测试后直接实施、无需第 3 轮。全部采纳（第 2.1 版）：
| 条目 | 指出 | 处理 |
| --- | --- | --- |
| N1 自动建账守卫 | 删掉 `book.json` 后会被静默重建；基线日未就绪会固化残缺基线 | 只在 `book.json` 与 `days.jsonl` 都不存在时建账；基线日就绪检查（§2.2；§3 第 6 项） |
| N2 账本归属与参数口径 | 与 v2-3 的 `kind = promoted` 账本参数口径（报告年）与模型摘要冲突，可能误报 `BOOK_PARAMS` 并经规则 S 误降级 | `official-<T>/book.json` 由 `daily_v2` 独占、参数取密封选参表最新年；影子轨元数据在 `shadow/book.json`（§2.2）；v2-3 设计同步改写 |
| N3 规则 D 的输入 | 规则 D 可能基于损坏、倒序或未经重放核验的记录触发不可逆降级 | 有效连续前缀定义；规则 D 只在重放通过后的有效前缀上计算（§2.2、§2.5；§3 第 6 项） |
| Advisory | 列名映射与预热日；前瞻面板构建须在白名单模块内、缺文件报错、输入摘要可用 `impl-v2.json` 的合并指纹；排队单的 ETF 标记、对冲离场按 `kind` 对账与零股现金、盘前单按 `(ETF, 腿方向)` 合并、当次降级的基础不标 `SAME_SIGNALS_AS`；补测试 | 全部采纳，实现与测试中落实 |

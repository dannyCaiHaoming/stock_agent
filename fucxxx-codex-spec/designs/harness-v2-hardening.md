# Harness v2 加固（实现 2.1）子设计

版本：第 3 版，**已冻结为 `impl-v2.1`**（2026-12-10T14:28:47Z）（2026-12-10；astra 合审第 1 轮 BLOCK 的 12 个 Blocker 全部采纳，§2.1、§3.1；第 2 轮 astra 额度用尽、由 Gemini 4 Neon 接替，REVISE 的 4 个非泄漏 Blocker 全部采纳，§2.2、§3.2）。来源：astra 对 v2-2／v2-3／v2-4 三份子设计的独立复核（`.local/runs/astra-harness-v2-review-design/astra-audit.md`，BLOCK，10 个 Blocker）与 Claude 独立实现复核（`.local/runs/claude-harness-v2-review-impl/audit.md`，REVISE，A 部分 7 条全部成立、新 Blocker 5 个）。用户 2026-12-10 决定：留在 v2 内完成全部 Blocker，完成后按 astra → Gemini neon → Opus 的顺序复核。
上游：[design.md](../design.md) §10；[harness-v2-core.md](harness-v2-core.md)（规则 v2 已冻结、实现 v2 已冻结）、[harness-v2-sleeves.md](harness-v2-sleeves.md)、[harness-v2-llm-events.md](harness-v2-llm-events.md)、[harness-v2-daily.md](harness-v2-daily.md)。本文覆盖它们相冲突的条文；没有提到的部分不变。

## 1. 目标与边界

- **要做**：修复会破坏防泄漏隔离、信任链、正式动作或降级正确性的全部问题；凡改动冻结实现文件的，作为**同一门槛 v2 下的实现版本 `impl-v2.1`** 重新审计、冻结。
- **不变**：`gate-v2.json`、规则快照、`rules-v2` 清单（门槛、层级、预算总额与每线 15 个不改）；v1 全部资产；盲测池（未读、未封批）；16 个已登记试验与它们的评估记录（不重写、不删除）。
- **为什么不另起门槛 v3**：没有任何门槛或判定口径改变；A／B 的评估逻辑不变（16 个试验的开发期结论不变），改的是隔离、记账与守卫。实现版本链让“哪段记录出自哪个实现”可核对。
- **代价（如实）**：`seal` 要求候选的 `dev_eval.impl_sha256` 等于当前实现，`impl-v2.1` 冻结后旧评估全部不能直接封批，须在新实现上重评（同一摘要，不占预算）。目前没有候选，所以没有损失。实现版本升级会让既有晋级失去绑定（`FROZEN_MISMATCH`）并经规则 S 降级，所以**实现升级只能在零晋级时进行**（现在为零）。

## 2. 冻结层（`impl-v2.1`）

### H1 Researcher 隔离（astra B1）

- 权限：删除 `Read(./evals/harness/**)`，只允许读 `evals/harness/strategies-v2/**`、`evals/harness/strategies/**`（v1 规格、插件与 notes，不含结果年份数据）与 `evals/harness/gate-v2.json`；显式拒读 `evals/harness/rules/**`、`audits/**`、`manifests/**`、`universes/**`。门槛说明以 Skill 正文为准（已含 D1–D10 与层级，不含报告年诊断）。
- `show`：只输出 `hypothesis` 与 `dev_eval`（不再输出 `mechanism_review`、`promotion`、`demotion`）；`dev_eval` 的指标只保留开发期字段（`report` 与消融的报告期子树一律删除，见 H2）。
- 已发生的暴露如实记入 v2-2 证据：B 线第 1 轮会话读过规则快照（含报告年诊断）——门槛判定只用 2020–2025、盲测是另一批股票，二者不受影响；B 线试验的报告年事后数字不再算干净的样本外。

### H2 Sleeve C 消融：开发期物理截断（astra B2）

- 开发期消融在 `panel.truncated(最后一个门槛年最后交易日)` 上独立运行基础账与影子账；`status`、`confounded`、全部汇总、`hedge_residual_marks`、`cut_days_gate` 只来自这次运行。
- 报告期另用完整面板再跑一次，结果只放在 `ablation.report = {per_year, flags, confounded, hedge_residual_marks}`；`show` 删除整个 `report` 子树。
- 验收：把报告年全部数据替换成另一组数后，开发期消融字典、研究端 `show` 输出与入围决定逐项不变。

### H3 Sleeve C 启动条件、额度与候选选择（astra B3）

- **登记时强制**（`register`，sleeve C）：基础试验必须是当前门槛版本里 A 或 B、规格 `direction = long`、最近一次 `dev_eval` 层级为 `arena_candidate` 或 `dev_qualified`，且等于“最佳基础”（开发合格优先，其次 D3 p 最小，同值取试验号小）；否则 `C_BASE_TIER`／`C_BASE_DIRECTION`／`C_BASE_NOT_BEST`。C 的操作额度 6 个摘要由登记命令强制（`C_BUDGET`），已有的 3 个计入。
- **消融经济条件**（`ablation_pass`，只用开发期）：`status = ok`、`hedge_invariant = false`、熊市年（2020–2025 中 SPY 年收益 < 0）非空且每个熊市年 `dd_overlay < dd_base`、其余年份平均收益差 ≥ −1 个百分点、`hedge_days_share > 0`（即 sleeves §3.3 的原条件，一字不改）。研究账入口和 `seal` 此前只查 `status = ok`，现在都用这个函数。核对 astra 的反例：v2 T0013 熊市年 2022 回撤 16.62% → 16.12%（下降，满足条件），31.15% → 31.34% 是 2020–2025 全期最大回撤；设计条件只看熊市年，事后追加“全期回撤不升”等于改预注册口径，所以不加，证据中如实披露。v2 T0015 熊市年回撤上升、T0012 对冲天数为 0，二者都不满足。
- **候选选择只有一个实现**（`select_candidates`，§5 第 1–4 条）：入围 → 同源去重 → 按 D3 p 升序（同值按试验号）→ 机制审查获 `APPROVE` 者按序取前 5 → 第 1–3 名 A2、第 4–5 名 B2。`seal` 要求批文件逐项等于这个分配（`BATCH_NOT_SELECTION`）。**只有 C 合格而同一入场逻辑没有合格基础代表**时，C 单独作该入场逻辑的代表（仍须消融通过）。
- **研究账候选**（`research_candidates`，§5 第 6 条）：每条线取层级 ≥ `arena_candidate`（C 另须 `ablation_pass`）中 D3 p 最小者；`arena_v2.book.build_research_record` 只接受这个集合里的试验。
- 已登记的 3 个 C 试验（T0012、T0013、T0015，都以 dev 层的 T0008 为基础）保留登记与预算记录，证据中标注“偏离预注册启动条件的探索”；C 剩余额度 3。

### H4 注册表锚定与 `verify` 字节绑定（astra B5，Claude Blocker 5）

- **写入意图**：v2 注册表写入改用 `Registry2`：先把新行的 `(seq, sha256)` 以 MAC 签名写入锚点文件的 `pending` 字段，再追加该行（fsync），再把锚点推进到该行并清除 `pending`。
- **严格锚定**：`Anchor2.check(lines)` 要求锚点 `seq` 等于行数且末行哈希一致；唯一例外是“恰好多 1 行且该行等于签名的 `pending`”（追加后、推进锚点前中断）。其余未锚定尾部一律 `ANCHOR_UNANCHORED_TAIL`：`verify` 失败，任何写入（含 catch-up）拒绝，不会再把外来尾部锚定。
- **字节绑定**：`verify` 只读一次注册表字节，在这份字节上检查哈希链与锚点，再读一次确认未变；报告 `registry = {ok, lines, sha256（所验字节）, anchor_seq, anchor_sha256}`。每日清单在子进程前后各读一次，要求两次相同且 `sha256` 等于子进程报告值，`anchor_seq` 等于行数——“父读 A、子验 B、父再读 A”被拒。
- 不改 v1 的 `registry.py`／`holdout.py`（子类覆盖，v1 锚点与注册表照旧）。

### H5 实现版本链

- 当前实现清单 `manifests/impl-v2.1.json` 与审计记录 `audits/impl-v2.1.json`；清单写明 `supersedes`（`impl-v2` 清单与审计记录的 SHA-256）与本文路径。`freeze-impl` 只写当前版本，已存在即拒绝。
- `verify` 对当前版本做逐文件核对；对被取代的 `impl-v2` 只核对“清单与其审计记录的哈希仍一致”（历史记录未被改写），不要求文件仍一致。
- 每日清单读取当前实现清单的合并指纹（常量与 Gatekeeper 一致，由测试保证）。

### 2.1 第 2 版补充（astra 合审第 1 轮）

- **H1′**：`show` 改从已链接的注册表行投影（不再读可变的运行文件）；`impl-v2` 旧记录的消融 `status`、`confounded` 与跨年残余隐藏（不可与报告年分离）。`dev-eval` 的报告年续跑与报告期消融任何异常都只记 `{"error": "REPORT_RUN_FAILED"}`，开发结果照常登记，研究员看不到报告期的错误。Skill 删除报告年的具体日期。
- **H2′**：开发面板若含无日期的“不可解析拆股”标记，`dev-eval` 拒绝评估（`DEV_PANEL_UNPARSED`）；冻结的开发面板实测为空集。
- **H3′**：C 规格除身份、机制文字、对冲政策与其所需容量（`short_cap`、`gross_cap`、`net_range`）外必须与基础逐字段相同（`c_spec_problem`）；C 插件必须是基础插件原样加一个顶层 `hedge()`（AST 比对，`c_plugin_problem`）；比较“最佳基础”时每个参评基础的文件都须可读且等于登记哈希（否则 `C_BASE_EVIDENCE`，不当作不合格）。审查状态分为批准／有效否决／待审／证据损坏；待审或证据损坏即停止顺延，`seal` 要求五名批准或全部候选已有有效结论（`REVIEWS_INCOMPLETE`）。现有 3 个 C 试验满足规格与插件同一性（只是基础层级不合格）。
- **H4′**：`Registry2.locked()` 把已验链、已验锚的字节钉住：锁内所有读取来自这份字节，追加前要求文件仍是这份字节（`REGISTRY_CHANGED_UNDER_LOCK`），`dev-eval` 在锁内复核评估前读到的登记行。`Anchor2.initialise` 只接受空注册表。
- **H5′**：被取代的 `impl-v2` 清单与审计记录必须存在（缺失即 `IMPL_HISTORY`，所有 Gatekeeper 入口都查）。`freeze-impl` 必须给出与审计报告同目录的 `--audited-version` 文件映射，且全部冻结文件的当前哈希与之相同（`FREEZE_NOT_AUDITED`）；当前有晋级时拒绝升级（`IMPL_UPGRADE_WITH_PROMOTIONS`）。

### 2.2 第 3 版补充（合审第 2 轮，Gemini 4 Neon）

- **H4″**：`dev-eval` 在评估前就于锁内、从钉住的已验字节读取登记行与（Sleeve C）按门槛版本过滤的基础登记；写入时在锁内复核两者的 `(seq, trial_id, strategy_dir, spec/plugin 哈希, panel_fingerprint, gate_version)`。
- **H5″**：`freeze-impl` 另要求批准报告正文写出所给文件映射的 SHA-256（只有本轮审计员针对这份映射出具的批准才可用于冻结），零晋级检查前要求锚点存在（`ANCHOR_MISSING`）。

## 3. 每日清单与竞技场层（不在冻结清单内）

### D1 正式 JSON 不随无关研究记录变化（astra B4，A4）

- 正式 JSON 不再含整表行数与哈希；改为 `bindings_basis`：每个绑定（及被排除的晋级）用到的注册表行的 `(seq, line_sha256)`（`promotion`、`batch_seal`、`holdout_result`、`dev_eval`、`hypothesis`、当前状态行）。整表截面（行数、哈希、`verify` 摘要）写入独立的 `receipt.json`，不进 `content_sha256`。
- 另加 `actions_sha256`：只覆盖 `decision_day`、`exec_day`、`sleeves`、`excluded`、`bindings_basis`、`promotions`（不含生成时间），同一天重跑不变。
- 验收：固定时钟与晋级集，只追加一条无关的 `dev_eval` → `content_sha256` 与 `actions_sha256` 都不变。

### D2 官方代码摘要分层（astra B6，A6；Claude Advisory 6）

- **账本代码**（`book.json` 的 `code`，变化即停发）：决定账本内容与降级的全部模块——`product/daily_v2/official.py`、`product/arena_v2/{accounts,regime,book,tape}.py`、`product/arena/{accounts,book,clock,readiness}.py`、`product/daily/official.py`。由测试按 AST 导入闭包核对：官方账路径导入的 `product/` 模块，要么在这个列表里，要么在冻结实现清单里。
- **清单代码**（每天写进正式 JSON 的 `list_code`，变化不停发、可追溯）：`product/daily_v2/{binding,actions,run}.py`、`product/daily/{actions,binding}.py`。修正清单生成的缺陷不必牺牲已晋级的官方账；账本语义的改动仍然停发（恢复只能另起门槛版本）。附录模块两者都不含。

### D3 规则 S 在任何异常与排除路径上都计算（astra B7，A7）

- `_sleeve` 中建账、推进、重放的任何异常只让该分账户停发，随后照常用“可解析记录”（D5）计算规则 S。
- 绑定失败而注册表当前状态仍是 `promotion` 的试验（`FROZEN_MISMATCH`、策略文件变化等）同样计算规则 S（前瞻起点由晋级时间推导）：持续停发 3 个交易日即降级。
- 截面可信但后续步骤整体失败（`RUN_FAILED`）时，用截面里当前处于晋级的试验与它们的账本计算规则 S。截面不可信时无法写入降级（`demote` 本身也需要可信注册表），如实写明。

### D4 前瞻数据：就绪、缓存与受理磁带（astra B8，Claude Blocker 1、2，A8）

- **就绪**（`readiness_v2`）：v1 规则（ETF 齐全、相对上一已接受快照缺失 ≤ 1%）之外，面板 `meta.missing_prices` 与股票池、必需 ETF 的交集必须为空（抓取失败 ≠ 没有成交），`meta.missing_filings` 与股票池的交集必须为空（申报抓取失败 ≠ 没有财报）。不满足 → `DATA_NOT_READY`，当晚可重跑。
- **缓存**：前瞻面板只在通过上述检查（对照面板自身前一日快照）时写缓存；读到的缓存若不满足同一检查即作废重建。研究账、影子轨与官方账共用。
- **受理磁带（只用于官方账）**：官方账不再“每天重抓全部历史再重放”。建账时把就绪的基线面板存为磁带，之后每个交易日：新抓面板 F 通过就绪后，只把 F 在 d 日的一行追加到磁带（OHLCV、拆股、分红照 F；复权价按 F 的当日总回报比例接在磁带前一有效日之后；新申报只收日期晚于磁带最后一日、不晚于 d 的条目；F 对历史的修订一律不采用、只计数记入当日 `tape_notes`）。引擎与重放只用磁带。每行日记录写 `tape_sha256`（磁带到该日的指纹），`book.json` 写基线指纹。读取时磁带指纹必须等于最后一条记录（或基线）的值，否则 `TAPE_MISMATCH` 停发（规则 S 照算）。写入顺序：新磁带先存为 `tape.next.npz` → 追加日记录 → 改名为 `tape.npz`；中断后按指纹自动恢复。
- 磁带位置 `.local/harness/panels/official-v2/<T>/`（约 25 MB，不入库）；丢失即无法继续记账，由规则 S 降级——残余风险，需本机备份。
- 研究账与影子轨仍按新面板重放（只影响研究附录，不降级）；数据修订造成的 `REPLAY_MISMATCH` 如实停记。

### D5 账本完整性：只停发、不立即降级（Claude Blocker 3）

- 每个官方账的建账、推进、追加在同一把文件锁内（`.local/harness/locks/official-v2-<T>.lock`）；追加后 fsync。
- `days.jsonl` 末尾没有换行符的残行（追加中断）移到 `days.partial-<UTC 毫秒>.txt` 并截断，写警示，不冻结账本。
- **规则 S 用“可解析记录”**：每行能解析成含 `day`、`appended_at`、`official.equity` 的记录即算（同一天取第一条）；倒序、重复、中间坏行只让该分账户停发（有效前缀规则不变，规则 D 与发布仍只用通过重放的有效前缀）。于是“交换两行”不再立即降级；问题持续、欠账到 3 个交易日才由规则 S 降级。

### D6 清单渲染（Claude Blocker 4）

- 只有在注册表可信、没有 `RUN_FAILED`、并且（零晋级，或每个分账户都已发布且动作为空）时，才写“no actions today”；否则逐个列出“No list published for <T>: <原因>”。

### D7 对冲单（astra B10，A10）

- 对冲动作附带原始盘前分项 `items`（每条 `(ETF, 腿方向, 变动股数或全平)`）与说明：执行日若该 ETF 拆股，引擎逐条按比例换算并向下取整。
- 对账：按执行日的拆股比例逐条换算后再合并比较；加仓未成交只在执行日确实没有开盘价时接受（否则 `HEDGE_ADD_UNRECONCILED`）。
- 发布核对补多头对冲加仓的现金下界（与 `Engine2._projected_bounds` 的 `cash_lo` 相同口径）。

### D8 其他守卫

- `check_sleeve` 的“动作与记录一致”改为独立核对：每个排队单恰好对应一个 BUY／SHORT（同 `signal_id`、股数），每个挂离场的持仓恰好对应一个 EXIT，每个盘前分项都被某个对冲动作覆盖；反向亦然。
- 建账时预热期 `market_state` 行须连续且完整（从第一行到前瞻起点前一交易日没有缺日、三列全有限），否则 `DATA_NOT_READY`。
- 附录：研究账一律以“研究账”标注并附当前开发层级；试验已晋级时注明其官方账为 `official-<T>`，不标 `promoted`。晋级账影子轨只在试验当前状态为 `promotion` 时运行，降级后停记并注明。

### D9 LLM 持仓事件（astra B9，A9；Claude Advisory 1）

- **`ESTIMATE_DOWN` 实现**：读本机一致预期存档（`retrieved_at` 严格早于决策收盘）；周期按 `(year, end_date)` 匹配，取基线快照的 `+1y` 期末日；基线 = 入场决策日收盘后的第一个快照，或动作账中该仓位最近一次 `ESTIMATE_DOWN` 触发时的快照（从 `actions.jsonl` 恢复，重放确定）；只有在在 [上一决策收盘, 本次收盘) 内取回的快照（含上一收盘时刻，与 v2-3 §2.1 一致）相对基线 EPS 均值下修 ≥ 3%（按 |基线| 计；基线为 0 不触发）才触发。
- **负面来源缺失**：申报或一致预期抓取失败时一律不调用模型（`NO_CALL` + `data_errors`）：开盘前当晚重跑，过开盘记 `MISSED`（默认动作，软离场照常执行，不会被 `PROTECT_WINNER` 撤销）。
- **开仓否决适配**：交给 v1 否决包的申报与新闻条目先经同一显式时区检查（裸日期、无时区时间作废，计入 `rejected_after_decision`）。
- **GDELT 时间**：`seen_at` 按构造是 UTC 分钟（`context_tools.py`），`LiveFetch.news` 补 `Z` 后再检查；真实样例重跑。

### 3.1 第 2 版补充（astra 合审第 1 轮）

- **D1′**：`bindings_basis` 只含正式绑定所需字段的规范化投影（无物理序号、无整行哈希、无 `dev_eval` 指标）；序号、行哈希与降级序号只进 `receipt.json`。验收覆盖“同一晋级前面插入研究行”。
- **D2′**：可信绑定（`binding.py`、`product/daily/binding.py`）、编排与降级决定／写入（`run.py`）、生产装配（新 `product/daily_v2/env.py`，入口脚本只调用它）都是账本代码；清单代码只剩 `product/daily_v2/actions.py`、`product/daily/actions.py`。导入闭包测试从 `official.py`、`binding.py`、`env.py` 出发。
- **D4′**：前瞻面板只在全部池内代码与必需 ETF 当日都有有效 bar 时缓存；`market_state` 行只在整段历史完整时缓存，读到不完整的缓存即作废。磁带：复权价从最后一个有限值接续；新抓历史与磁带在最近共同交易日相差超过 5%（补记时数据源已应用之后的拆股）时，新行价格、分红、成交量按该比例放回磁带口径；必需 ETF 与账户持有、排队、对冲的代码（“必需代码”）出现无法接续的复权价、找不到参考日或新的不可解析拆股 → 不就绪；其他代码记空行与备注。
- **D5′**：日记录逐行带前一行哈希与自身哈希；有效前缀要求链完整。规则 S 的“已记录”只算自身哈希完好、追加时间在该交易日就绪之后且不晚于当前时间的记录（预写的未来记录不抵扣）；`STALL_HISTORY` 只读有效前缀里的追加时间。读取逐行解码、任何损坏都不抛错。
- **D6′**：正式 JSON 分别记当前晋级数 `promotions` 与成功绑定数 `bound`；当前晋级但未能绑定或降级写入失败的试验逐个渲染为“未发布”，不写“零晋级”。
- **D7′**：Markdown 列出每个对冲分项；独立核对从账本推导对冲动作的方向、股数与全平语义并逐项比对发布值。
- **D9′**：`ESTIMATE_DOWN` 的基线取入场决策收盘之后的首个快照；跟踪最新快照的 `+1y` 财年，财年滚动时以新财年的首个快照重建基线；阈值用十进制比较；存档有损坏行即作为数据错误（不调用，开盘前重试，过开盘 `MISSED`）。

### 3.2 第 3 版补充（合审第 2 轮，Gemini 4 Neon）

- **D4″**：前瞻面板改由 `product/arena_v2/forward.py` 构建：与冻结的 `build_panel` 相同的循环，但向数据工具传 `as_of` = 目标交易日 23:59:59（纽约），之后的拆股一律还原，价格、分红、成交量即当日实际交易口径；之后的拆股比例不可读时标记为不可解析。磁带**不再重缩放任何新行**：新抓历史与磁带在最近至多 5 个共同交易日上一致地相差超过 5%（各比值彼此相差不超过 1%），才视为口径变化——必需代码不就绪（`PRICE_BASIS_CHANGED`），其他代码当日记空行；单日修订被忽略；拆股当日照引擎换算。（第 2 版的“按单一参考日重缩放”在拆股日会把价格永久折半，撤销。）
- **D4‴**：`market_state` 行的历史完整性对照 XNYS 交易日历，整日缺失也算缺口。
- **D7″**：同一 `(ETF, 腿方向)` 的盘前分项净和为 0 时不应有对冲动作；清单若有，独立核对报 `NO_SOURCE`。

## 4. 验收（`evidence/harness-v2-hardening-acceptance.md`）

1. 冻结层：权限文件不再允许读规则、审计、清单、盲测承诺目录（测试读取 JSON 核对）；`show` 不输出 `promotion`／`demotion`／`mechanism_review` 与任何报告期字段；替换报告年数据后开发期消融不变；C 登记的四种拒绝与额度 6；`ablation_pass` 拒绝 T0013 型反例；`select_candidates` 的去重、排序、只有 C 的情形，`seal` 拒绝不等于选择结果的批文件；未锚定尾部（含 4 行伪造晋级）被 `verify` 与写入拒绝；中断追加（签名 `pending`）可恢复；`verify` 报告所验字节哈希；“父读 A、子验 B、父再读 A”被拒；实现版本链的 `supersedes` 与历史核对。
2. 每日层：追加无关 `dev_eval` 后两种哈希不变；账本代码导入闭包测试；改动 `product/daily/actions.py` 只改 `list_code`、不停发；`panel_for`／`regime_for` 异常与绑定排除路径上规则 S 照算；申报抓取失败 → 不就绪、不缓存、当晚可恢复；缓存污染后自动重建；迟到的 bar 或数据修订不再造成 `REPLAY_MISMATCH`（磁带）；磁带被篡改 → `TAPE_MISMATCH`；中断后磁带自动恢复；交换两行、重复行、残行不立即降级，持续 3 日降级；渲染不再在停发时写“no actions”；拆股执行日的对冲分项与对账；无开盘价才接受加仓未成交；多头对冲加仓现金下界；预热行有缺口不建账。
3. 竞技场层：`ESTIMATE_DOWN` 基线、重置与“只看新快照”；申报抓取失败时软离场不被保护；否决包拒绝裸日期；GDELT 时间被接受；`shadow_book` 的单元测试（降级后停记）。
4. 全量测试 0 失败；关键修正做变异检查（撤销 → 测试失败 → 恢复 → 通过）。
5. 审计：astra（额度不足时 Gemini neon，再不足时 Opus）设计与实现合审，至多 2 轮；冻结 `impl-v2.1` 需审计结论 `APPROVE`；冻结后 `verify` 全部通过。

## 5. 不做与残余风险

- 研究账不用磁带（数据修订会让研究账停记，只影响附录）。
- 磁带只存在本机；丢失即由规则 S 降级。
- 漏跑后补记的交易日恰为除息日、且其后又有拆股时，共享数据工具在 `as_of` 下只还原价格、不换算分红，当日分红偏小（只在补记窗口内出现，补记窗口最长 2 个交易日，否则规则 S 先降级；改共享数据工具会影响全部研究，暂不改）。（极速核对 Advisory；本条在确认核对之后补写，设计文档不在冻结清单内。）
- 截面不可信时无法写入降级；与 v1 相同的残余风险是提交前本地文件可被同时改写，提交后以 git 历史核验。
- `entry_digest` 是 AST 结构摘要，同义改写可改变摘要；由机制审查人工核对跨线等价入场（astra Advisory，不改）。

## 6. 审计记录

**合审第 1 轮**（astra，`.local/runs/astra-harness-v2-hardening-r1/astra-audit.md`，BLOCK）：原 Blocker 中 B5、B8、Claude 2、Claude 5 确认关闭，其余部分关闭；12 个新 Blocker（报告年经旧消融状态与报告期错误外泄、无日期拆股标记、业务读取未钉住已验字节、实现链与批准未绑定送审字节、C 改基础与审查未完即可封批、正式摘要经整行哈希依赖研究内容、绑定与降级被划为清单代码、缓存与磁带的三个数据反例、规则 S 对损坏账本、绑定失败渲染为零晋级、`ESTIMATE_DOWN` 三个时点反例、对冲分项与独立核对）全部采纳（§2.1、§3.1）。astra 同时确认其设计复核中 T0013 的反例引错（全期回撤当作熊市年回撤）。

**合审第 2 轮**（astra 额度再次用尽、报告为空，按协议由 Gemini 4 Neon 接替；`.local/runs/gemini-harness-v2-hardening-r2/audit.md`，REVISE）：第 1 轮 12 个 Blocker 中 9 个关闭、#3、#4、#8 部分关闭；明确判定**没有任何破坏防泄漏隔离的 Blocker**。4 个新 Blocker（`freeze-impl` 未要求报告绑定映射摘要与锚点、`dev-eval` 锁外读取 C 基础、磁带单参考日重缩放在拆股日折半价格、`market_state` 历史完整性不查整日缺失）与 Advisory（净和为 0 的对冲分项、`register` 重复读基础与门槛版本过滤、`show` 识别旧记录的键、基线 ETF 复权价）全部采纳（§2.2、§3.2）。按协议第 2 轮后不开第 3 轮；冻结 `impl-v2.1` 需要结论 `APPROVE`，因此只对这 4 项做一次范围极小的极速核对。

**极速核对**（冻结所需；astra 额度仍用尽，由 Gemini 4 Neon 执行）：第 1 次（`.local/runs/gemini-harness-v2-hardening-quick/audit.md`，REVISE）确认第 2 轮 4 项中 3 项关闭，指出 `forward.py` 以完整时间戳传 `as_of`、收盘当晚会被数据工具拒为未来时间（非泄漏）；改传裸日期并加真实截止规则的时钟回归测试后，第 2 次确认（`.local/runs/gemini-harness-v2-hardening-quick2/audit.md`）**APPROVE**，报告写明所核映射摘要 `33a658bc…`。2026-12-10T14:28:47Z `freeze-impl` 写入 `manifests/impl-v2.1.json`（40 个文件，`supersedes` 记录 `impl-v2` 清单与审计摘要），随后 `verify` 全部通过。


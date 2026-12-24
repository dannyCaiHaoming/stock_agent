# MVP V3-1：Mission 入口与路线 B plan

类型：实现
依据：[designs/harness-v3-mission.md](../designs/harness-v3-mission.md) 第 2.1 版（设计审计收口）全文；上游 [designs/harness-v3.md](../designs/harness-v3.md) 第 2.1 版 §3.3、§4、§4.3、§5.1–§5.5、§8 V3-1、§9。
依据版本：`main` @ 289f5d3 + 未提交的 V3-1a 实现（`product/arena_v3/`、`scripts/harness-v3.py`、`tests/test_arena_v3_*.py`，实现审计最后一次 K4 确认核对中）。本 plan 在 V3-1a 收口后开始改代码；V3 代码改动会改变实验配置摘要，warmup 另起新实验，不拼接。
执行者／工作区：主会话（Opus 5.5）实现，主工作区，不开分支。
状态：待执行（V3-1a 收口后开始）

## 0. 当前交接
- 核心目标：让 B、C、D 三条路线能在同一冻结版本、同一工具集上各自独立研究并提交一份可校验、可证明按时、可追溯证据的决定；路线 B 的决定能真正驱动账户；预演回答“能否每天跑通、费用与时长多少”。
- 本 plan 只完成：子设计 §0 的 1–8 项（采集与签发链、`stock-mission` 服务器、启动器与宿主事务、提示、`validate.py`、路线 B、正式日状态、预演命令）及其测试、变异检查与离线验证；SEC 冷启动与增量采集的实测（联网，不调模型）。
- 本次不做：`AgentBook` 与 C、D 的执行（V3-2）；登记、正式起点、正式账本 `evals/v3/`（V3-3）；联网检索；定时任务。
- 必须保留：V1、V2.1 冻结文件逐字节不变，`scripts/harness-v2.py verify` 通过；V3-1a 的不变条件（路线 A 与冻结引擎等价、可得性规则、唯一终态、事务与锚点）；不读盲测私有目录；不原地重跑宏观面板脚本；运行产物只放 `.local/`；券商只读。
- 授权：用户 2026-12-14 要求严格按多模型工作流完成整个 V3 设计。暂停点：① 任何调用模型的运行（CLI 隔离实测、预演）之前给实验卡并等用户确认；② 实时 3 个交易日需要定时任务或用户当晚手动触发（用户决定）；③ 防泄漏核心分歧两轮未决；④ 数据源结构性不可用；⑤ commit／push。
- 必读：子设计全文；V3-1a 证据；`product/arena_v3/` 现有模块；`product/mcp/live/sec_client.py`、`sec.py`、`product/mcp/data_tools.py`（SEC 部分）、`ownership_tools.py`、`calc_tools.py`、`product/harness_v2/engine.py`（`_decide_plugin`、`_queue`、`_decide`）、`product/arena/llm.py`（v1 会话隔离与初始化事件核对）。

## 1. 工作安排

| 任务 | 为什么／依赖 | 位置 | 行为判据 |
| --- | --- | --- | --- |
| T1 SEC 采集 | 设计 §1.1；签发链的原始对象 | `product/arena_v3/sec_collect.py` | `RecordingSecClient` 包装 `SecClient`，缓存目录为本次运行独有（沿用 V3-1a 的 `run_scoped_cache` 做法，不写共享缓存）；同一 URL 一次采集只取一次，重读到不同字节即该来源 `SEC_URL_CONFLICT`（不覆盖）；每个 URL 记 `{url, sha256, retrieved_at（宿主时钟）, 来源元数据}`，字节入 `Store`；采集清单按 §1.1 的 1–6 项；失败按四类计数，暂时失败 > 1% 即该来源未就绪，结构性缺失只认事先登记的名单（文件 `product/arena_v3/sec_structural.json`，含理由，初始为空） |
| T2 冻结 SEC 读取 | §1.2；第 2 轮 N1、A1；第 1 轮 B1、B2 | `product/arena_v3/sec_frozen.py` | `FrozenSecClient(store, url_map)`：`fetch` 只按 URL 从映射返回记录，映射外即 `SOURCE_UNAVAILABLE_AT_CUTOFF`，`cache.read` 只读 `Store`；不构造 `SecClient`、不调 `settings.cache()`；`acceptance_index(cik)`：recent 与每个历史分页的原始 `acceptanceDateTime` 先用 `snapshot.parse_ts` 严格解析，不可核的申报及其依赖隔离，跨页冲突自查（不用 `setdefault`）；解析器输出时刻与严格解析结果不一致即隔离；XBRL 只保留受理号在索引中、CIK 与表格一致、受理时刻 ≤ 截止的行，再交现有解析器，解析后复核；Form 4、13F 只用适配层组装（13F 先按受理时间过滤，再取最近两份，XML URL 必须属于该基金该受理号的冻结依赖，发行人匹配不唯一即“不确定”）；缺失返回“缺失／不完整 + 原因”，不解释为零 |
| T3 签发链 | §2；第 2 轮 N2 | `product/arena_v3/issuance.py`；`snapshot.py` 的 `freeze_day`／`SnapshotView` | 回执账 `receipts.jsonl`（`ChainLedger`，与实验同锁同锚点，走待受理意图事务）；回执行与锚点持久化之后读宿主时钟追加**回执完成证明**（绑定回执行摘要与账头）；`contemporaneous` 只接受完成证明 < 截止的回执；版本受理持久化之后追加**版本完成证明**，须在 `[cutoff_utc, next_open_utc)`；派生对象绑定程序摘要与输入摘要列表；`SnapshotView(formal=True, expected=…)` 核对受理行、两种完成证明、锚点、依赖闭包，任一缺失或不符即拒绝；模拟时钟永不签发；`freeze_day` 解除 `CONTEMPORANEOUS_NOT_AVAILABLE` 只经本模块的签发入口 |
| T4 Mission 工具层 | §3.2、§3.4、§3.5；第 2 轮 A8 | `product/arena_v3/mission_tools.py`、`chart.py` | 每个工具是 `(SnapshotView, sec_frozen, 参数) → 结果` 的纯函数；参数结构固定（无 `as_of`／版本／路径参数），代码集合按池过滤（直接、嵌套、返回值），池外 `OUT_OF_UNIVERSE`；计算工具逐个登记（7 个），以截止时刻为计算时点；`get_chart` 用 numpy 栅格化 + 自写 PNG（zlib + CRC），周／月未完成标记；同一公共查询在不同宿主时刻结果摘要逐字节相同 |
| T5 调用记录与证据 | §3.3；第 2 轮 A2 | `product/arena_v3/evidence.py` | 每次调用一行宿主记录（序号、工具、参数、结果摘要、时刻）；可引用证据只登记成功的研究数据与来源链有效的派生结果，含完整摘要、标的范围、类别（单标的事实／公共事实／派生／假设）；含假设依赖的派生保留假设属性；字段路径引用由宿主核对记录、标的、期间、单位与数值；研究对象清单由宿主按调用生成；提交绑定日志前缀摘要与证据集合 |
| T6 服务器生命周期 | §3.1；第 2 轮 N3、N4；第 1 轮 B4 | `product/mcp/mission_server.py`、`product/arena_v3/session.py` | 启动即 `LOCKED`；实例身份 + 挑战值写宿主日志；放行记录绑定尝试、实例、挑战值与配置摘要，只消费一次；每次调用前核对心跳 ≤ 5 秒、启动器进程存活、未撤销；重启得新实例并重新锁定；状态机 `LOCKED → INPUT_REQUIRED → ACTIVE → SUBMIT_PENDING → SUBMITTED`／`CLOSED_FAILED`，`get_mission_input` 原子放行，并发调用不能提前通过；首次最终校验通过即在同一临界区冻结提交、证据集合与日志前缀；待定期间只允许查询或幂等重传 |
| T7 `validate.py` | §7；上游 §5.3 | `product/arena_v3/validate.py` | `mission_decision/v1` 结构、数值范围、题目与候选的恰好覆盖、持仓冲突规则、证据引用（本会话可引用证据或公共输入）；返回 `ok` 或逐条 `(字段路径, 代码)`；模型不能提供 `action_id`、身份、时间、预算字段 |
| T8 宿主事务：尝试、受理、收尾、资格、预算 | §5；第 2 轮 N4、N5；第 1 轮 B5、B6 | `product/arena_v3/attempts.py` | 尝试预登记（启动前）；服务器只写请求目录，宿主在实验锁下串行受理：意图 + 提交对象 → 持久化 → 读时钟写完成证明（`committed_at`）；受理键 `(experiment_version, route, route_version, decision_day)`，同请求返回原结果，不同提交只记事件；`committed_at ≥ next_open_utc` 记 `LATE`；收尾核实模型身份、用量、费用并引用受理行；资格材料完成时刻 < 开盘才 `OK`，否则 `MODEL_FAILED: ELIGIBILITY_INCOMPLETE_AT_OPEN`；预算按 §5 的固定规则；恢复只补可证明的部分 |
| T9 启动器 | §4 | `scripts/harness-v3.py mission` | 按 §4 的参数组合启动 `claude -p`，工作目录为运行目录下的空目录；实时读 `stream-json` 初始化事件，核对服务器集合、工具集合、无内置工具与 Skill、模型 ID；核对实例自报结构后写放行记录；会话期间写心跳；结束后收尾。测试用一个假的 `claude` 可执行文件（输出预制的初始化事件并直接调用工具层）；真实 CLI 的最小组合实测放进实验卡 |
| T10 提示与方法正文 | §6；第 2 轮 A7 | `product/arena_v3/prompts/`（`common.md`、`method_B.md`、`method_C.md`、`method_D.md`、`sources_C.json`）、`prompts.py` | 共同模板只有一个方法段占位；渲染后登记完整提示摘要、模板摘要、方法段摘要与拼接顺序；字节差分：C、D 只在方法段不同；C 的来源清单含路径、SHA-256、选取段落；C 正文不含读文件、加载 Skill、子 Agent、保存决策、参考案例、信号统计、共享 references 的指令（测试按关键词断言） |
| T11 路线 B | §8；第 2 轮 A3、A4；第 1 轮 B9 | `product/arena_v3/ranked.py` | `TapeEngine.step_until_queue(t)`／`finish_queue(t, signals)`：两步合起来等于原 `step(t)`（含 `apply_manage`、对冲目标、`_plan_preopen_hedges`，空候选日同样执行），每个交易日各一次；`_queue` 前状态存为不可变对象；B 私有输入的名额与板块容量按 `_queue` 实际口径，另列待退出持仓；`RankedEngine`：分数降序 → `sha256(代码)` → 发射序号，映射为有限优先级，`take=false` 先滤掉；三次模拟（`mechanical`、`ranked_all`、`agent`）从同一保存状态的隔离副本出发，不改主账户；逐候选映射 `cand_id → emit_index → queue_input_index → queue_result → order_no`；B 的必须检查名称并入 `daily.must_names` |
| T12 正式日状态 | §9；第 2 轮 N6；第 1 轮 B10 | `product/arena_v3/daily.py`（或拆出 `calendar.py`） | 截止前采集尝试（事件）与截止后路线日终态（唯一）分开；研究数据未就绪：B、C、D `DATA_NOT_READY`，A 正常，B `finish_queue(t, [])`；执行行情到开盘仍不足：全部 `DATA_NOT_READY`，账户“当日不可判定”；截止后取得的行情只进标记的机械补账对象；每个预期交易日一条日历记录；题目窗口按此前 20 个 XNYS 交易日的日历位置；`MISSED`／`DATA_NOT_READY` 优先级；前缀核对接受有失败证明的无版本日与机械补账对象 |
| T13 预演命令 | §11；第 2 轮 A5 | `scripts/harness-v3.py rehearsal` | 10 个固定历史日期按截止 `retroactive` 冻结，模拟时钟设在截止后 30 分钟（永不签发 `contemporaneous`）；实时日两阶段（`collect` 截止前、`run` 截止后）；报告按 §11 的表分项（分母 39），按路线与历史／实时分开；只在用户确认实验卡后调用模型 |
| T14 隔离与不变条件 | §13 第 5、10 项；§14 | `tests/test_arena_v3_isolation.py` 扩展 | 新增的服务器、回执账、提交账、证据日志、预算不足、初始化失败、锚点损坏、缓存不可用纳入同一夹具，`daily_v2` 正式动作与摘要不变；Mission 进程中在线客户端构造、`settings.cache()`、缓存读写、`curl_cffi` 调用次数为零；会话前后 `evals/`（V3 账本除外）、`product/`、`.local/harness/` 与共享缓存摘要不变 |
| T15 SEC 实测 | §1.1 成本与分母；§15 风险 | `scripts/harness-v3.py collect --measure` | 联网、不调模型：611 只的冷启动与一次增量，各类请求数、字节数、时长、四类失败计数、完整性分项；结果写证据并登记 |

接口约定（跨任务）：
- 版本身份沿用 V3-1a 的清单摘要；签发链新增的对象：`receipt/v1`（实验、配置摘要、决策日、截止、`started_at`、`finished_at`、来源类别、`{url: sha256}` 映射摘要）、`receipt_proof/v1`（回执行摘要、账头、`persisted_at`）、`version_proof/v1`（版本行摘要、账头、`persisted_at`）。
- 服务器与宿主之间只经运行目录下的文件交换：`host-log.jsonl`（服务器写，实例自报）、`release.json`（启动器写，一次性）、`heartbeat.json`（启动器写）、`requests/<seq>.json`（服务器写，不可变）、`receipts/<seq>.json`（宿主写）。
- `mission_input/v1`：`{public: {题目, 市场状态, 版本, 决策日}, private: {路线, 账户, 持仓, 挂单, 名额, 板块计数, 权益, 待退出, T0006 候选（仅 B）}, budget}`。
- `mission_decision/v1` 字段按上游 §5.3；B 只允许 `scores[]`、`take[]`、`notes`。
- 状态终态沿用 `status/v1` 的 7 种。

## 2. 验证方式
- 每个任务先写定向反例测试，再实现；N1–N6 与第 1 轮 B1–B10 的每个反例都要在撤销对应修法后失败（变异检查，进程内替换或变异副本，脚本放 `.local/runs/harness-v3-mission-mutation/`）。
- 关键反例（不限于此，按设计 §2、§5、§9、§13 全部列出的情形）：
  - 签发链：回执写前未迟、持久化后迟；截止后才恢复的待受理回执；版本受理跨开盘；完成证明绑错账头；同 URL 两次内容不同；节点前缀被改；派生对象替换；复制清单只改标签。
  - SEC：受理时间 7 位小数／无时区；第三页才有受理号；跨页冲突；缺受理号但 `filed` 早于决策日的 XBRL 事实；截止后 1 秒受理；13F 最新一份截止后受理；共享缓存预置不同值时只返回冻结值。
  - 服务器：锁定期调用；旧放行记录；同一尝试重启服务器；放行后启动器退出（心跳过期）；输入与其他工具并发；待定期间研究；两份不同提交并发；回执丢失。
  - 资格：按时提交但收尾迟到；资格持久化跨开盘；迟到证明与重复终态竞争。
  - 路线 B：分数等于机械次序且全接受时与 `TapeEngine` 逐日一致（开发期真实面板 T0006 全程）；同分、同代码多候选、全部跳过、名额不足、板块竞争、跳过最高分、昨夜挂单今日成交、今日止损或待退出、重放恢复。
  - 正式日：周五正常、周一缺失、周二恢复（截止后补到、开盘后补到、一直不能补齐）；窗口第 20 与第 21 个交易日同题。
- 手算核对：随机 3 个题目的 `y20`、1 个 B 排序日的优先级映射与排队结果、1 张周线图的聚合 OHLCV 与 PNG 摘要，从原始对象独立复算。
- 全量测试：`.venv/bin/python -m unittest discover -s tests -t .` 0 失败、0 错误；`scripts/harness-v2.py verify` 全部 `ok`。
- 离线集成：替身模型（脚本直接调用工具层并提交）跑完一个历史日的 B、C、D 全流程，账本、证据、资格齐全；不调用真实模型。
- 实现审计：astra（medium）至多 2 轮，按协议处理。
- 判定：离线全部通过 + 审计收口 = 实现完成；预演（真实模型）在用户确认实验卡后执行，其结果单独判定。

## 3. 临时执行结果
- 状态（2026-12-15 JST）：实现审计第 1 轮 BLOCK（14 个 Blocker）、第 2 轮（最后一轮）BLOCK（9 项残余 + N1–N4），全部复核成立并修正，修法无分歧；确认核对（只核未关闭项，映射 `e70f4a0f…`）BLOCK：B3、B9、B13、B14／N4、N2 残余与新 C1–C4，全部复核成立并修正，修法无分歧；第二次确认核对（映射 `d3cf64f9…`）BLOCK：新增 D1–D5（放行前配置复核、并发绑定、未采集／未运行日的归属与报告、真实计划 SEC 就绪、预演入口并发重入）与 A2，全部复核成立并修正；第三次确认核对（映射 `ccc04970…`；astra 返回 502 不可用，由 Opus 5.5 独立子 Agent 接替）**APPROVE**，Advisory AD1–AD3 已修正并加测试与变异单位；Advisory 修正的极小确认（映射 `adbe18fc…`）REVISE：AD2、AD3 正确，AD1 剩启动期窗口 R1，已改为启动许可；R1 的确认（映射 `4f1fe259…`）REVISE：启动期窗口关闭，剩“清理重试处第三次中断”的边角残余，按审计员修法改为路线持有当日锁副本并加回归测试，按协议不再送审。实现最终版：全量 1,759 个 0 失败 0 错误，变异 83 个单位全部 `ok`，手算不变，`scripts/harness-v2.py verify` 全部 `ok`，V3 代码摘要 `0b59c4e2…`。
- 第 1 轮后的修正：签发链与宿主事务改为“每行一事务、锚点持久化后取时、中断证明作废、只读锚定前缀”；签发器从清单导出受理行；实时日只经回执输入，研究就绪从回执对象重算；SEC 就绪逐项登记（`sec/structural.json`）；服务器正式模式强制、SEC 映射取自签发回执；待定期间只接受同一决定、研究与冻结同锁；一键一启动、全天预算预留、真实日固定三路线、路线版本全覆盖、预演实验身份不符即停止；启动器按模式选程序、初始化与实现摘要严格核对、收尾资料与退出码；当日计划、B 的日记录与报告行进入锚定账本；`sha256(代码)` 同分；回显字段不可引用、对账按决定判定；报告只认登记计划的 39 个键。
- 验证：全量测试 1,728 个 0 失败 0 错误；变异 47 个单位全部 `ok`；手算 3 项在新代码上重跑不变；`scripts/harness-v2.py verify` 全部 `ok`。
- 冒烟：12-14 两次采集，数据源到美东 20:43 仍未发布当日日线，4 次 `DAY_BARS_MISSING` 均记录；因审计后大改代码而停止，修正后另择交易日重做。
- 预演准备受阻（12-15 JST）：`rehearsal-prepare`（实验 `v3-rehearsal-b2419fdf`）在首日 10-20 记 `DATA_NOT_READY: PRICES_FETCH_FAILED: TECH`。原因是 Bio-Techne（TECH）已被 Merck KGaA 以每股 73 美元现金收购，12-02 开盘前从 Nasdaq 摘牌；Yahoo 现在对 TECH 只返回最后报价、不返回任何日线（响应 `indicators.quote` 为空）。12-14 的旧预演实验当时还取到了 TECH 到 11-30 的历史（冻结面板对象仍在内容寻址存储中）。股票池登记 611 只含 TECH，实时日每晚也会因同一原因未就绪；V3 目前没有退市规则——属“数据源结构性不可用、无登记的降级路径”。用户 12-15 选择“登记退市规则”，规则见子设计 §9.1，实现与审计见证据 §10a、§11；12-24 又遇 IRDM（12-17 被收购摘牌），按同一决定补子设计 §9.2（证据 §10b）；又因 IP 分拆的错误还原补子设计 §9.4（证据 §10c）；审计两轮与极小确认已收口；用户已确认实验卡；首次真实探针拒绝后修正启动隔离（证据 §10d），窄审计两轮与极小确认已收口，前 3 个历史日已跑（证据 §10e；两处要改，用户决定修复后跑完 10 天，修正见 §10f；10 个历史日已跑完，30／30 受理，见 §10g；待实时 3 日），当前代码摘要 `6556eb52…`，预演身份 `v3-rehearsal-f73cf8f8`。
- 待做：预演实验与 SEC 采集按新代码重新准备（实验身份已变，`rehearsal-prepare`、`sec-collect`，联网、不调模型）；实验卡给用户确认；确认后 `rehearsal-plan`、`cli-probe --approved`、10 个历史日、3 个实时日、`rehearsal-report`。

## 4. 主会话复核与收口
- 2026-12-15 JST，实现部分收口：T1–T15 的离线部分完成；实现审计两轮 + 三次确认核对 + Advisory 修正的极小确认与 R1 确认，全部 Blocker 与已复现的 Advisory 修正，每项有测试与变异单位（83 个全部 `ok`），手算 3 项不变，全量 1,759 个 0 失败 0 错误。审计链、反例、修法与未采纳理由见 [evidence/harness-v3-mvp1-acceptance.md](../evidence/harness-v3-mvp1-acceptance.md) §11；设计的实现落点补在子设计 §2、§11。
- 未完成（按 §2 判定单列）：真实模型预演（T13 的模型部分）与实时 3 日，须用户确认实验卡；真实 CLI 初始化字段、`--setting-sources ""` 的认证、真实 SEC 新口径采集、费用与时长只能在预演中实测。预演结束、结果写入证据后移除本计划。

本文件是临时交接物。有效内容转入 design／证据／handoff 后移除。

# 当前开发交接

更新时间：2026-12-25（JST，Harness V3：V3-1a、V3-1 实现收口；V3-1 预演 10 个历史日通过，等实时日 2027-01-05 至 01-07；V3-2、V3-3 设计均已批准；V3-2 的 plan 已写，待 2027-01-08 后实施）
主会话／协调负责人：Claude Code（Opus 5.5）；Claude 额度不足时由 Codex CLI（`gpt-6.2-astra`）接任，接任前先核对本文件与实际 git 状态。
项目根与主工作区：`/Users/caihaoming/Documents/stock_agent`，分支 `main`（不开分支）。
本文件由主会话维护；子会话返回本区结果和状态，不更新此处。

## 当前焦点
- **Harness V3（2026-12-14 用户指令：自主交易决策与资本分配）**：用户 12-14 “照建议做”（设计 §11 十项全按推荐），并要求**严格按 [多模型协作开发工作流](../docs/workflow/multi-model-dev.md) 完成整个 V3 设计**（主控 Opus 实现；审计 astra → Opus 子 Agent → Gemini；每个 Blocker 修正做变异检查）。
  - V3-0 诊断：**完成**，[evidence/harness-v3-mvp0-diag.md](evidence/harness-v3-mvp0-diag.md)。
  - V3-1a 冻结、磁带与机械差分：**完成**（2026-12-14）。代码 `product/arena_v3/` 顶层模块 + `scripts/harness-v3.py`（diff／measure／warmup），代码摘要 `31452f5c…`；路线 A 在开发期真实面板上与冻结 `Engine2` 逐日一致（T0006、T0005 各 1,508 天）；warmup 实验 `v3-warmup-a0265d8f` 9 天全部 `OK`。实现审计 astra：两轮 + 极速核对 + 三次确认核对，最后一次 **APPROVE**（K4 改为分层响应缓存 + 同运行补抓）。验收 [evidence/harness-v3-mvp1a-acceptance.md](evidence/harness-v3-mvp1a-acceptance.md)。
  - V3-1 Mission 入口与路线 B：子设计 [designs/harness-v3-mission.md](designs/harness-v3-mission.md) **第 2.1 版**（§2、§11 补了实现落点与登记差异）；**实现完成（离线 + 审计收口，2026-12-15）**：astra 第 1 轮 BLOCK（14 项）、第 2 轮 BLOCK（9 项残余 + N1–N4），全部复核成立并修正（签发链与宿主事务的事务化与证明作废、签发只认每日循环受理的版本、实时日只经回执输入、输入身份、SEC 逐项登记就绪、一键一启动与全天预算、受保护的当日计划与可恢复结算、隔离探针证据、登记的预演计划与报告口径）；确认核对 BLOCK（B3、B9、B13、B14／N4、N2 残余 + C1–C4：同身份换账户、探针缺配置证据与跨实验不可用、`window_days` 改名回显、历史入口不可恢复、实时实验可事后选择、模拟时钟与真实登记时刻混比、开盘前写入无版本计划、计划账本尾部）全部修正；第二次确认核对 BLOCK（D1–D5：放行前配置复核、并发首次绑定、未采集／未运行实时日的归属与报告、真实计划 SEC 就绪重算、预演入口并发重入；A2 规范字节尾部）全部修正；第三次确认核对 **APPROVE**（astra 不可用，Opus 子 Agent 接替），其 Advisory AD1–AD3（中断时仍等待路线、SEC 逐名核对 companyfacts、计划内实时日必须带计划）已修正；极小确认 REVISE（AD1 启动期窗口 R1）已改为路线启动许可；R1 确认 REVISE 的边角残余（清理重试处第三次中断）按审计员修法改为路线持有当日锁副本，按协议不再送审——**实现部分收口**（离线全部通过 + 审计收口）；真实模型预演待实验卡确认。活动计划 [plans/harness-v3-mission-impl.md](plans/harness-v3-mission-impl.md)，证据 [evidence/harness-v3-mvp1-acceptance.md](evidence/harness-v3-mvp1-acceptance.md)。全量 1,759 个 0 失败 0 错误；变异 83 个单位全部 `ok`；V3 代码摘要 `0b59c4e2…`。代码改动使预演实验 `v3-rehearsal-eaeaff0f` 过期，真实预演前要按新代码重新 `rehearsal-prepare` 与 `sec-collect`，再 `rehearsal-plan` 登记计划。12-14 的实时采集冒烟因数据源未发布当日日线全部 `DAY_BARS_MISSING`，修正后另择交易日重做。预演准备受阻（12-15 JST）：`rehearsal-prepare`（实验 `v3-rehearsal-b2419fdf`）在首日 10-20 记 `DATA_NOT_READY: PRICES_FETCH_FAILED: TECH`。原因是 Bio-Techne（TECH）已被 Merck KGaA 以每股 73 美元现金收购，12-02 开盘前从 Nasdaq 摘牌；Yahoo 现在对 TECH 只返回最后报价、不返回任何日线（响应 `indicators.quote` 为空）。12-14 的旧预演实验当时还取到了 TECH 到 11-30 的历史（冻结面板对象仍在内容寻址存储中）。股票池登记 611 只含 TECH，实时日每晚也会因同一原因未就绪；V3 目前没有退市规则——属“数据源结构性不可用、无登记的降级路径”。**用户 12-15 选择“登记退市规则”**；主会话进一步核实冻结开发面板（T0006／T0005 登记指纹 `648ac63f…`）本来就没有 TECH（`NO_PRICE_ROWS`），因此规则定为“登记名字在 V3 前瞻面板中一律没有行情”（与冻结输入一致，不钉旧历史），写入子设计 §9.1；astra 设计审计第 1 轮 REVISE（B1–B3）、实现审计第 1 轮 REVISE（一项：资格核验与身份各读一次策略）、第 2 轮 REVISE（一项：股票池侧同类残余）均已修正；全量 1,770 个 0 失败 0 错误，变异 97 个单位全部 `ok`，V3 代码摘要 `7e976728…`；只核第 2 轮残余的极小确认 **APPROVE**，§9.1 收口；12-24 按该身份准备预演又因 IRDM（12-17 被 Rocket Lab 收购摘牌，数据源时有时无）在首日停止；按用户同一决定补“冻结之后才退市”的规则（子设计 §9.2：钉住退市前历史、按决策日退出题目），设计审计 REVISE 已修订，实现审计第 1 轮 REVISE 一项（原始回应核对的误差容许过宽）已修正，第 2 轮确认关闭该项、另指出一处边角（同日多笔分红的舍入顺序）也已修正并加回归测试，按协议不再送审，§9.2 收口（全量 1,791 个 0 失败 0 错误，变异 110 个全部 `ok`，代码摘要 `579a6c4e…`）；同时更正实时采集时段为美东 18:00–19:15（§9.3）。12-24 以 `v3-rehearsal-ee581254` 准备完成后，核对发现 IP 因 12-07 分拆被数据层错误还原、历史价格高 11.8%，改为预演直接用冻结面板、实时另加冻结期核对（子设计 §9.4，证据 §10c；审计第 1 轮 REVISE：B1 复权价水平经模型工具泄露未来拆股、B2 无当日日线的名字仍可出题，均已修正；第 2 轮 REVISE：B2 关闭，B1 剩收益率与路线 B 总额两条精度泄漏，改为模型可见的数全部由显示价格重建；全量 1,805 个 0 失败 0 错误，变异 132 个全部 `ok`，代码摘要 `046ac858…`），极小确认 APPROVE，§9.4 收口；`v3-rehearsal-65aa9eea` 的 `rehearsal-prepare`（29 天）与 `sec-collect` 均就绪，12-01 至 12-21 的补跑（`v3-warmup-7315238f`）15 天全部 `OK`；用户 12-24 确认实验卡：先跑隔离探针加前 3 个历史日，实时日 2027-01-05 至 01-07，实时日用定时任务触发（临近再建）。首次真实探针**拒绝**（CLI 内建插件；另查出上下文带真实日期与目录），启动隔离已修正（设计 §4，证据 §10d）；窄审计第 1 轮 REVISE（核对写法过宽、不看位置与次数、环境只登记名字）三项已修正，改为按登记结构逐段比较、环境由程序构造；第 2 轮 REVISE 只剩一项（命令与证据各自解析 CLI 路径），改为每次启动只解析一次（全量 1,810 个 0 失败 0 错误，变异 153 个全部 `ok`，代码摘要 `b6910ed8…`），极小确认 APPROVE（启动隔离收口）；`v3-rehearsal-40caaa84` 准备完成，计划 `790fa35a…`，真实探针通过，**前 3 个历史日 9／9 全部受理、首次提交全部合格，合计 3.60 美元**（证据 §10e）。发现两处要改：计算工具的引用路径格式没有告诉模型（22 次只成功 2 次），财务报表的 `retrieved_at` 泄露真实抓取日期。**用户 12-24 决定修复后直接跑完 10 个历史日**（150 美元先停下回报不变）。修正中又发现任务输入带实验名 `v3-rehearsal-…`，一并处理（设计 §3.4、§9.4 规则五，证据 §10f；窄审计两轮：第 1 轮时间关卡认法过窄、第 2 轮只剩不存在的时差这一边角，均已修正并加回归测试，按协议不再送审；全量 1,819 个 0 失败 0 错误，变异 167 个全部 `ok`，代码摘要 `6556eb52…`），`v3-rehearsal-f73cf8f8` 准备完成，计划 `b90f2a90…`，真实探针通过，**10 个历史日 30／30 全部受理、首次提交全部合格，9.23 美元、21 分钟**（证据 §10g）。发现：三条路线对共同题目的打分几乎相同（平均差约 0.013，与重跑噪声同量级，86% 的打分只看价格），V3-2 设计须先解决分辨力。**用户 12-24 决定按主会话建议**：提交并推送 V3；保持现状跑实时日 2027-01-05 至 01-07（之前不得再改 V3 代码；建定时任务、补跑到 01-04、CLI 若更新须重做探针）；恢复前瞻节点每日扫描。V3 已提交并推送（4baed48、38edb0e、30e3bf8）。T3 定时任务已建：01-05 12:30 补跑 `v3-warmup-35f238ff` 到 01-04；01-06、01-07、01-08 各 08:10 采集、12:05 运行、23:35 结算（最后一次兼出预演报告），入口 `.local/runs/harness-v3-tools/live.sh`（拒绝计划外日期、代码摘要不符即停）。实时采集到签发的全链路还没有在真实时段成功跑通过（12-14 冒烟全部 `DAY_BARS_MISSING`），**用户 12-25 同意先试跑**（美东 12-28，不调用模型，另一实时实验，不占正式实时日）：12-27 12:30 补跑到 12-24、12-29 08:10 采集、12:05 只签发（`live.sh collect|issue 2026-12-28`），三个一次性 T3 任务已建。数据源 12-22 日线曾整体缺收盘价，12-23 美东 20:21 复查已补上，补跑不再受阻；前瞻节点每日扫描自 12-15 起中断，12-24 15:12 手动补扫时 Yahoo 在约 30 次请求后回 403（302 只记 `data_missing`，判断未执行；当天此前已有四次以上整批下载，约为一个实时日的五倍；12-25 01:12 单次请求已恢复），改由新建的 T3 任务补回（每周二至周六 08:05，首次 12-25，从 12-15 起扫）；实时日前后不要安排额外的整批下载。每日存档采集自 12-15 起缺 12-15／16／17／21、12-22 中断。
  - V3-2 自主组合决策（C、D 执行层）：子设计 [designs/harness-v3-book.md](designs/harness-v3-book.md) **第 3.2 版，设计审计收口（2026-12-25；3.1 版并入 V3-3 决定的三项正式配置：Opus 5.6、探针 20 只、对照按波动率配对；3.2 版把 C 的方法正文换为用户提供的第 2 版，[定稿](designs/harness-v3-method-C.md)，主会话自检，随实现审计核对）**：astra 两轮 REVISE（10 项、5 项）全部核实并修正，两项防泄漏修正由 Opus 独立子 Agent 极小确认 **APPROVE**（astra 额度用尽时接替）。依据 [evidence/harness-v3-2-diag.md](evidence/harness-v3-2-diag.md)。用户 2026-12-25 “照建议”批准 §11 全部 4 项，另有 C 方法正文的 3 项（book §11.2），已回写 [harness-v3.md](designs/harness-v3.md) §11.1、§11.3；实施 plan [plans/harness-v3-book-impl.md](plans/harness-v3-book-impl.md)（T1–T12，待执行）。实施不得早于实时预演最后一天结算（2027-01-08 23:35 JST）；真实模型试验另需实验卡。
  - V3-3 独立前瞻验证：子设计 [designs/harness-v3-forward.md](designs/harness-v3-forward.md) **第 3 版，设计审计收口（2026-12-25）**：astra 两轮 REVISE（9 项、10 项）全部核实并修正，四项防泄漏修正由 Opus 独立子 Agent 极小确认（REVISE 1 项 → **APPROVE**）。依据 [evidence/harness-v3-3-plan-diag.md](evidence/harness-v3-3-plan-diag.md)：现行规则跑不完长期实验、单一模型撑不到 24 个月、收益比较分辨力低。**用户 2026-12-25 “照建议”批准 §11 全部 7 项**，已回写 [harness-v3.md](designs/harness-v3.md) §11.2；须赶在 V3-2 试验之前就位的三项已并入 V3-2 的设计与 plan。实施 plan 待 V3-2 实现收口后再写。美国夏令时（2027-03-14 起）前须把采集与扫描任务提早一小时。
  - **待用户确认（届时）**：V3-2 的 10 日真实模型试验（先给实验卡）；V3-3 的登记内容与定时任务。股票池 611 只已于 2026-12-25 确认。
  - 约束：`contemporaneous` 只经宿主签发链（截止前证明的回执 + `[cutoff, next open)` 内证明的版本）；V3 的任何代码改动都会改变实验配置摘要，warmup／预演／实时实验另起新名，不拼接——实时 3 天期间不得改 V3 代码。
- 当前 MVP／任务：**Harness v2**（用户 2026-12-10 指令：实现第 2 版 + 分层门槛 v2 + 多机制策略与持仓管理升级，MVP v2-0 → v2-4 自主推进，无需等用户审查；总设计 [design.md](design.md) §10）。
  - v2-0 诊断：**完成**，[evidence/harness-v2-mvp0-diag.md](evidence/harness-v2-mvp0-diag.md)。
  - v2-1：**完成**（[evidence/harness-v2-mvp1-acceptance.md](evidence/harness-v2-mvp1-acceptance.md)）。设计 astra 两轮；实现审计 5 轮（astra 1、Gemini 4，第 5 轮 APPROVE）；2026-12-09T20:09Z 已 `freeze-rules`、`transfer-holdout`（A2 220、B2 205）、`freeze-impl`，`verify` 全部通过。**维护约束**：不要原地重跑 `scripts/build-macro-panel.py`（会改变已绑定的 regime 快照，`dev-eval` 将拒绝）；备份在 `.local/runs/harness-v2-baseline/macro-frozen/`。
  - v2-2：**研究轮次收口，无候选**（[证据](evidence/harness-v2-mvp2-acceptance.md)）：5 轮 16 个试验（摘要 A 9、B 14、C 3，共 26／45），无 `arena_candidate`／`dev_qualified`，不密封、盲测未动用；剩余预算保留。最接近的 T0006（A）D3 p 0.00337（门槛 ≈ 0.00333），A 线一直卡 D7。流程发现：`manage` 需规格 `exit_and_stop_geometry.manage = true`，已写入 Skill。
  - v2-3：工程完成（[证据](evidence/harness-v2-mvp3-acceptance.md)）；无候选所以无研究账。
  - v2-4：工程完成（[证据](evidence/harness-v2-mvp4-acceptance.md)）；实现审计两轮（第 2 轮 2 个非泄漏 Blocker 按协议修正并加回归测试）；真实运行 12-09 零晋级、正式清单为空。
  - **v2 加固（实现 2.1）：已完成并冻结**（用户 12-10 决定在 v2 内修完 astra 设计复核 BLOCK 与 Claude 实现复核 REVISE 的全部 Blocker；设计 [designs/harness-v2-hardening.md](designs/harness-v2-hardening.md)、证据 [evidence/harness-v2-hardening-acceptance.md](evidence/harness-v2-hardening-acceptance.md)）。门槛与规则快照不改；冻结层作为同一门槛下的 `impl-v2.1`（`impl-v2` 清单保留为历史，`supersedes` 记录）。审计链：合审第 1 轮 astra BLOCK（12）→ 第 2 轮 Gemini 4 Neon REVISE（4，无泄漏类；astra 额度用尽）→ 极速核对 REVISE（1）→ 确认 APPROVE；2026-12-10T14:28:47Z `freeze-impl`（绑定送审映射 `33a658bc…`），`verify` 全部通过；真实每日清单零晋级、正式清单为空。**之后的约束**：旧实现上的 16 个试验评估不能直接封批（须在新实现上重评，同一摘要不占预算）；晋级之后账本代码（含 `product/daily_v2/{official,binding,run,env}.py`、`product/arena_v2/{accounts,engine,regime,tape}.py` 等）任何改动都会停发、3 个交易日后降级，只有两份 `actions.py` 可事后修；官方账磁带在 `.local/harness/panels/official-v2/<T>/`，需本机备份。
  - 全量测试 1,491 个，0 失败（1 个条件跳过）。
- **审计通道**（用户 2026-12-13 更新）：Codex `gpt-6.3-astra`（medium）首选 → Claude Opus 5.5 独立子 Agent（high）→ Gemini `gemini-4-neon`（high），前一个不可用才换下一个，见 [docs/workflow/multi-model-dev.md](../docs/workflow/multi-model-dev.md) §3。以下为当时记录：12-10 04:40–约 10:30 JST astra 额度用尽期间的审计由 Gemini 完成；10:35 JST 实测 astra 已恢复，之后的审计回到 astra。
- **v1 运行约束**：盲测池已移交 v2；**不得再运行 v1 的 `scripts/harness.py seal`／`gate`**（v2 用移交记录检测，出现即判 `HOLDOUT_REUSED`）。v1 研究账 research-T0020 照常（首个前瞻日美东 12-10，约 12-11 08:00 JST 后运行 `scripts/harness-arena.py daily`）。
- **环境**：2026-12-10 05:00 JST 起 Yahoo、SEC 连接已恢复（此前 SSL 中断期间靠本机缓存）。
- 最新有效设计：总设计 [design.md](design.md)；v1 子设计 harness-core（冻结）、harness-long、harness-hedge、harness-llm、harness-daily；v2 子设计 harness-v2-core（规则已冻结）、harness-v2-sleeves、harness-v2-llm-events、harness-v2-daily。
- 项目有效指令与 Skill 主入口：[AGENTS.md](../AGENTS.md)“开发协作”；Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`（2026-12-10 读取主入口、`references/execution.md`、`references/design-and-plan.md`）。

## 活动工作
| 工作 | 执行上下文／真实 ID | 工作区 | 活动 plan／任务依据 | 当前状态 | 交付／证据位置 |
| --- | --- | --- | --- | --- | --- |
| Harness 研究账前瞻（T0020，LLM 影子） | 每个交易日美东收盘两小时后运行 `scripts/harness-arena.py daily`（尚未建立定时任务，等用户决定） | 主工作区 | [designs/harness-llm.md](designs/harness-llm.md) | 已冻结，等待首个前瞻日 2026-12-10 | `evals/harness/arena/research-T0020/`；运行产物 `.local/runs/harness-arena-research-T0020/` |
| L1 真实前瞻用例 | 主会话 + 用户 | 主工作区 | 子设计“验收”的执行步骤 | NVDA 于美东 12-04 盘后（21:45Z）交 NT 10-Q（0001045810-26-000095），10-Q 顺延到 12-09。理由：董事会独立调查 CEO 与 Megaspeed 前高管的关系及出口管制；识别出 ICFR 重大缺陷；FY2026 10-K 的 ICFR 结论与 PwC 意见、此前两季 10-Q 的披露控制结论不再可依赖；正在重新评估台湾受管制产品出货。原文 `.local/runs/nvda-nt10q-20261205/nt10q.htm`。价格：12-04 收 138.81（当日 −7.8%，在 NT 公布前），12-07 约 130.87（−5.7%，SPY −1.0%）；一致预期几乎没动（Q4 EPS 2.880 → 2.880，目标价均值 246.7 → 238.2，11-19 对 12-07）。`get_filing_text` 已能读 NT 10-Q／NT 10-K（12-08，未提交；实测读到这份 NT 全文 11,175 字）。本会话的 MCP server 是旧进程，`dev-research.sh` 的产品运行会起新进程 | [evidence/position-lifecycle-acceptance.md](evidence/position-lifecycle-acceptance.md) |
| 每日采集（一致预期、社区、新闻，原 106 只） | T3 定时任务 `stock_agent 每日采集`（周二至周六 06:40 JST，首次 12-05） | 主工作区 | E1 设计第 1 项 | 12-04 主会话手动补跑：预期 106 只、社区（6 只 unsupported）已写；新闻部分第一次被 10 分钟上限打断，单独重跑后 147/212 成功、65 次 `IncompleteRead`。12-05 06:40 首次定时运行（美东仍为 12-04）补齐：新闻 65/65、0 失败，社区补写 81 只；12-04 三类数据齐全。12-08 06:40 写美东 12-07（周一）：预期 106、社区 100（6 只 unsupported 照旧）、新闻 212/212，0 失败。还差 12-09 JST 写美东 12-08 一次 | `.local/data/history/`；日志 `snapshot-run.log`、`news-run.log` |
| 前瞻 v2 每日扫描 | T3 定时任务 `stock_agent 前瞻節點每日掃描`（12-25 恢复，周二至周六 08:05 JST，入口 `.local/runs/harness-v3-tools/node_scan.sh`；原任务 12-15 后停止） | 主工作区 | registration-v2.md | 运行中 | `evals/forward/node-watch/nodes-v2.jsonl`、`judgments-v2.jsonl`；日志 `.local/runs/node-watch/logs/daily.log` |

## 待处理
- 等待用户决定（Harness v2 收口，2026-12-10）：
  1. **commit**：2026-12-10 用户同意“commit v2”，已在 `main` 分四组提交——4a43f8d（实现第 2 版、门槛 v2 与冻结清单）、68bfbb1（竞技场 v2、每日清单 v2、Skill）、1c310bf（v2 注册表与 16 个试验）、bf98a0e（设计、证据与 `docs/workflow/multi-model-dev.md`）。`.handoff/` 不入库；盲测私有目录、密钥与锚点留在 `.local/`。
  2. **push**：2026-12-10 用户同意“先 commit & push”，v2 全部提交（4a43f8d～4a28359）与加固提交已推送到 `origin/main`。
  2a. **v2 加固（实现 2.1）已提交**：三组提交（冻结层与清单、每日与竞技场层、文档与证据），同日推送。
  3. **每日定时运行**（美东收盘两小时后，约 JST 08:00 之后）：`.venv/bin/python -I scripts/harness-arena.py daily`（v1 研究账 T0020）→ `.venv/bin/python -I scripts/harness-arena-v2.py daily`（v2 研究账与晋级账影子轨；目前没有账本，空跑）→ `.venv/bin/python -I scripts/harness-daily.py run`（v2 清单；目前零晋级，清单为空）。是否建立 T3 定时任务由用户决定。
  4. **v1 停用说明**：盲测池已移交 v2，`scripts/harness.py seal`／`gate` 不再运行（运行即让 v2 判 `HOLDOUT_REUSED`）；`run-v1` 清单保留可复现。
  5. **v2-2 后续**：剩余预算 A 6、B 1、C 3（C 操作上限 6；先前写的 12 有误）。C 线 3 个试验偏离预注册启动条件，B 线第 1 轮会话读过含报告年诊断的规则快照（v2-2 证据 §6）。三条线的 Researcher 都建议不再在已检验的层面花额度；是否以新的机制假设继续（例如 A 线那笔 −7.06R 的逐笔跳空归因、A 线牛市年的结构性低敞口），由用户定。
  6. 竞技场账本位置：`evals/harness/arena/`、`arena-v2/`（沿用前瞻账本放 `evals/` 的先例）是否接受。
- 等待用户决定（前一路线）：
  - ④ 财报前减半（按登记没采用；大亏比例 6.6% → 0.9%，代价约每笔少 0.2R）；
  - 已按策略 v2 改的默认风险 0.3% 与“复核默认不上移止损”是否保留（可回退）；
  - L2 范围（11-30 提出的修订建议）；
  - `.local/archive/` 里两个归档包（共 353M）是否永久删除；
- 已解决（2026-12-05 用户确认）：Codex App 的定时任务已全部停用；moomoo 连接恢复，12-05 定时补跑 0 失败，不改传输。
- 已提交（2026-12-08 用户要求“先跑 A”，76fa966、ed4dbd2）：`get_filing_text`／`list_filing_documents` 支持 NT 10-K、NT 10-Q；`dev-research.sh` 拒绝嵌套启动。
- 开发指示审计与消融已按用户同意的建议收尾并提交（[evidence/context-audit.md](evidence/context-audit.md) §10）。
- 已核实（2026-12-07）：历史回放越界 Codex 241/896 次，只有 5 次看到本样本之后的信息。复算后已有结论都不变，见 context-audit §11 与两份 key-moments 结果文件末尾的补充。
- 已处理（见上）：回放 Agent 自己调用 `dev-research.sh` 嵌套启动运行（出现过 2 次）。
- 实际阻塞：无。
- 待清理资源：`.local/archive/`（等用户决定）；`.local/archive/cache-quarantine-20261204/` 的 4 条坏缓存记录（确认不需要后可删）。

## 下一步
- **Harness（主线）**：v2-0 到 v2-4 已收口（v2-2 无候选）。等用户对“待处理”中 Harness v2 六项的决定；在此之前，每个交易日美东收盘两小时后可手动运行上面第 3 项的三条命令。v1 研究账首个前瞻日为美东 12-10（约 12-11 08:00 JST 后运行）。
  - 审计顺序：Codex `gpt-6.3-astra`（medium）→ Claude Opus 5.5 独立子 Agent（high）→ Gemini `gemini-4-neon`（high），前一个不可用才换。
  - 注意：本项目的 `.claude/hooks/holdout_guard.py` 会拦截任何含盲测私有目录、密钥文件名或回跳到私有目录的路径（包括主会话自己的编辑命令与提示词文本），编辑相关代码或文档用 Edit／Write 工具，测试里的路径字面值要拆开写。
  - 不要原地重跑 `scripts/build-macro-panel.py`（会改变已冻结的 regime 快照）；前瞻三列用 `product/arena_v2/regime.py`。
- 前一路线（保留，不占主线）：
  1. 12-09（JST）定时采集后核对美东 12-08 的写入；与 12-07 合起来完成 E1 采集验收（美东 12-05 是周六，没有交易）。
  2. NVDA 10-Q（顺延到 12-09）交了就和用户一起按 L1 子设计“验收”的执行步骤跑真实前瞻用例。
  3. L1 收口后提交 L2 登记（E1 设计里的实验卡）。
- 每个交易日收盘后：定时任务跑 `scripts/forward-nodes.py daily`（前瞻 v2，作 Harness 的 Baseline 对照组，原样运行）。
- 2027-03-31 起每季度评估前瞻 v2（评估前先处理并披露 [复核与设计](../docs/analysis/review-2026-12-04-chatgpt-astra.md) §2.4 的问题）。
- 谁负责：主会话（Claude Opus）+ astra／Gemini 只读审计；前一路线的真实前瞻用例需要用户参与。
- 当前授权允许继续到哪里：用户 2026-12-10 授权的 Harness v2（v2-0 → v2-4）已完成；commit、push、定时任务与 v2-2 是否继续各自等用户决定（已列在“待处理”）。
- 运行前提：开发池面板缓存在 `.local/harness/panels/`；首次联网跑批量脚本时陈旧缓存 key 会重新下载，可能触发 Yahoo 限流。

## 收口状态
- 子 design／总 design 已回写位置：L1 收口修复与结论写进 L1 子设计；E1 新子设计含实施结论；总设计 §0 MVP 表与 roadmap 已加 E1 行。
- 文档入口同步情况：README（简介、使用、安装、目录表、文档地图）、AGENTS.md（重排并新增常用命令与金融研究纪律）、CLAUDE.md、roadmap 已同步；PRODUCT.md 并入总设计 §2、§3.9、§3.11、§7 后存档。
- 活动 plan 是否已移除：`plans/l1-close-impl.md`、`plans/expectation-evidence-impl.md`、`plans/harness-core-impl.md`（Harness MVP 1）、`plans/harness-long-impl.md`（MVP 2）、`plans/harness-hedge-impl.md`（MVP 3）、`plans/harness-llm-impl.md`（MVP 4）已执行完并移除；MVP 5 未建独立 plan（设计审计后直接实施，结论写入子设计与验收证据）。
- 子会话归档与临时资源清理的实际结果：两个 Sonnet 子 Agent（S1 L1 收口、S2 E1）已结束；astra 复核产物在 `.local/runs/astra-review-20261204/`，ChatGPT 原文在 `.local/runs/chatgpt-share-20261204/`。
- commit／push／发布的实际状态及用户决定：H1 第 1–9 项与 SEC 修复已提交并推送（3b25e3b、f6c7ab3）；第 10 项（18a01db）与第 11 项（ff9a159）已提交并推送；L1 收口修复与 E1 已提交并推送。

新会话应核对实际环境后继续。已结束工作从活动表移除；本文件保留当前状态，不累积逐轮日志，不替代设计或证据。

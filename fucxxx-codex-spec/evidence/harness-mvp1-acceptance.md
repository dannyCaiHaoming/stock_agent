# MVP 1 Harness Core 验收证据

依据：[designs/harness-core.md](../designs/harness-core.md) §9（第 3.5 版，即冻结的规则快照 `evals/harness/rules/harness-core-rules-v1.md`）；实施 plan 已在收口时移除（逐步结果已并入本文件与子设计 §12）。
状态：**完成**——规则冻结（用户裁决）、实现冻结（Gemini 修正确认 APPROVE）；S1a 开发池评估（不晋级）、组合层手算 3/3、盲测池 425 与零重叠、负面注入与 Researcher 边界全部有证据。
更新时间：2026-12-09（JST）

## 1. S1a 开发池年度体检
- 规则冻结（2026-12-09 02:50 UTC，`evals/harness/manifests/rules-v1.json`、`evals/harness/audits/rules-v1.json`）：astra 第 6 轮结论 BLOCK 原样记录，按用户裁决批准（`approved_by: user_ruling`，裁决记录 `.local/runs/harness-rules-freeze/user-ruling.md`，见子设计 §12）。
- 登记 T0001（注册表第 1 条），沙箱内开发池评估 `harness-dev-T0001-20261209T025142Z`（25 秒；报告 `.local/runs/harness-s1a-dev-eval/report.md`，逐笔 `.local/runs/harness-dev-T0001-20261209T025142Z/trades.csv`）。

| 年 | 净收益 | SPY | 超额 | 领先板块／主题 | 交易 |
| --- | --- | --- | --- | --- | --- |
| 2020 | +15.68% | +18.33% | −2.65% | TAN +233.96% | 55 |
| 2021 | +19.54% | +28.73% | −9.19% | URA +57.57% | 49 |
| 2022 | −11.47% | −18.18% | +6.71% | XLE +64.33% | 57 |
| 2023 | +19.26% | +26.18% | −6.91% | SMH +73.38% | 51 |
| 2024 | +11.71% | +24.89% | −13.18% | SMH +39.10% | 54 |
| 2025 | +8.37% | +17.72% | −9.35% | GDX +154.77% | 53 |
| 2026（只报告，至 11-30） | +5.46% | +8.32% | −2.86% | XLE | 61 |

- 门槛期年均超额 SPY −5.76%，只赢 2022 一年；319 笔，平均 R 0.50、盈亏比 2.48、胜率 39%；同日选股增益均差 0.27R、p 0.102；持有对照年均 +16.94%；压力成本年均超额 −7.14%；泄漏探针 30 日 0 不一致。
- **门槛：D5、D9、D10 过；D1、D2、D3、D4、D6、D7、D8 不过 → S1a 不晋级**（预期内：它是单一事件规则、平均敞口 40–63%，牛市年跑输 SPY）。归因：`SECTOR_CAPTURE_LOW`（2021、2022）、`STOP_WHIPSAW`。
- **观察（不改门槛）**：D6 的“R < −2 比例”13.2%（42 笔）按离场方式分：2R 硬止损按止损价离场 28 笔（成本让它们落在 −2.0x）、收盘破止损后次日开盘离场 10 笔、硬止损跳空 4 笔；低于 −2.2 的只有 12 笔。也就是说，在门槛 v1 下，带 2R 硬止损的策略只要硬止损触发超过 5% 就过不了 D6。这是冻结规则的实际含义，记在这里供 MVP 2 的 Researcher 与门槛 v2 讨论；本版不改。
- 20 个窗口事件逐笔核对（信号日、反应、开盘裁剪后的止损）与向下跳空样例：**20/20 一致**，见下方“口径核对”。
- **组合层 3 笔手算：3/3 一致**（`.local/runs/harness-mvp1-acceptance/hand_calc.py`、`hand_calc.md`；在进程内重跑同一账户，只取订单日志里决策时的净值与余量，其余从面板原始数组按规则文字重算；与沙箱评估的 `trades.csv` 逐笔相同）：

| 交易 | 离场方式 | 股数（约束） | 初始止损 | R0 | 净损益 | R |
| --- | --- | --- | --- | --- | --- | --- |
| EQT 2020-02-28 → 05-22 | 到期收盘 | 2,934（风险预算） | 4.216855 | 2,737.85 | +25,069.55 | +9.1567 |
| MS 2020-01-17 → 01-24 | 2R 硬止损 | 3,387（风险预算） | 55.376677 | 2,991.82 | −6,433.78 | −2.1505 |
| UBER 2020-01-22 → 02-27 | 收盘破止损、次日开盘 | 1,368（风险预算） | 35.410000 | 3,461.04 | −8,190.98 | −2.3666 |

  手算覆盖：σ（20 日总收益总体标准差）、D0 低点止损按开盘裁剪到 [1σ, 4σ]、`size_position` 的十进制取整与四个股数上限、决策日 ADV 定入场档（35／12 bps）、执行前一交易日 ADV 定离场档（20／12／10 bps）、硬止损价 = 开盘 − 2 × 每股风险、净损益与 R。
- 合成数据上的手算核对（自检，`tests/test_harness_engine.py`、`tests/test_harness_units.py`，全部通过）：多头混合止损（已挂离场先于硬止损：2,000 股、开盘 101、R0 12,000、净 −16,388、R −1.3657）；盘中硬止损与开盘跳空；到期收盘离场先于日终净值；跳空区间与单仓上限；空头借券 4 个收盘 × 2,000 股 × 100 × 2.5% ÷ 252、分红代付 2,000；挂单与持仓遇 2:1 拆股的换算（R0 不变）；对冲只降不翻向、无基础敞口不对冲；跨周末跨除息日空头（12 bps、借券 1%、净值与 R 手算一致）；t 之后加拆股与分红，t 及之前的插件输入、资格、订单、净值逐项不变。

## 2. 负面注入
| 注入 | 拦截方式 | 证据 |
| --- | --- | --- |
| 插件读 t+1 数据（`lag=-1`） | 宿主 `LeakError` → `LEAK_ACCESS`（进程内与沙箱宿主都验证） | `test_harness_invariants.PluginBoundary` |
| 数据层泄漏（把明天的行放进今天） | 独立实现的泄漏探针 `LEAK_PROBE_MISMATCH`；干净运行 0 不一致 | `test_harness_visibility.ProbeCatchesInjectedLeak` |
| 插件 import 数据层／`os` | 静态 `PLUGIN_IMPORT`；即使绕过静态检查，沙箱（禁读 `.local/harness`、禁写、禁网）与审计钩子（`os.*`、`socket.*`）拒绝 | `test_harness_spec`、`PluginBoundary.test_host_sandbox` |
| 开发池混入盲测发行人 | `zero_overlap` 检出（合成）；真实池构建后在有密钥环境实测：违例 0（`.local/runs/harness-verify/`） | `test_harness_invariants.Pools` |
| 插件写死代码 | `PLUGIN_TICKER_LITERAL` | `test_harness_spec` |
| 工具调用读盲测目录 | 钩子退出 2（主会话自身两次被拦）；Researcher 会话权限拒绝（真实无头会话） | `HoldoutHook`；`.local/runs/harness-boundary-probe-20261209-r2/` |
| 白名单外的盲测输出字段 | `PUBLIC_FIELDS` 等 | `PublicAggregate` |
| 超参数（4 个自由参数／64 组网格） | `SPEC_PARAM_BUDGET` | `test_harness_spec` |
| 缺机制假设／失效条件 | `SPEC_MECHANISM_MISSING`／`SPEC_FALSIFIERS` | `test_harness_spec` |
| 指标名（RSI、MACD、金叉，改名也不行） | `SPEC_INDICATOR_SOUP`／`PLUGIN_FORBIDDEN_NAME`（静态层；完全改名的拼凑由 astra 机制审查判断） | `test_harness_spec` |

## 3. 判别证据（astra 第 1 轮提出）
- 盘后公告不提前出现、16:00 整与周末顺延、提前收盘日 14:00 公告以当日为 P：`test_harness_visibility.FixedCases`（六个样例，断言可见日、P、D0；反应值 0.08 与原始低点 52 由 S1a 插件算出）。
- 未来公司行动不改过去订单：`test_harness_units.FutureCorporateActions`。
- 跨年切参账户可逐笔重建：`test_harness_eval.Driver.test_walk_forward_one_continuous_account`；截断面板与删掉 2026 一致：`test_gate_metrics_ignore_data_after_the_cut`。
- 并发申请同一半池只消耗一次：`test_harness_invariants.Reservations`（3 个进程，1 个成功，2 个 `RESERVATION_MISMATCH`；同输入恢复不重复写）。
- 预留与写锚点之间中断：`RegistryRules.test_chain_and_anchor_detect_tail_loss_and_survive_interrupted_append`；预留后评估中断、重启恢复同一批次、只揭晓一次、密封后改候选被拒：`test_harness_gatekeeper_flow`。
- 开盘裁剪止损的向下跳空样例：`StopResolution`（raw 100、开盘 90、σ 2% → 88.2）。

## 4. 盲测池与隔离
- 候选框架 `frame-v1`（`evals/harness/universes/frame-v1.csv`，2026-12-09 11:51 JST，规则冻结后由 `build-holdout` 构建）：**1,408 个发行人**；研究对象级排除 91 个（含 SEC 代码归属历史 2017-08～2026-12 的旧代码、连续改名逐跳回接）；未解析主体代码 10 个全部经复核为非发行人（`frame-v1.identity.json`）；排除数量见 `frame-v1.exclusions.json`。旧定义（提及级）会只剩 250 个，理由见子设计 §4.2。
- 盲测池 `holdout-v1`（`build-holdout`，日志 `.local/runs/harness-build-holdout/log.txt`，只有数量）：**425 个发行人，半池 A 220、B 205**；保留池 983 个。数据质量：日线可用 100%、8-K 列表读取 100%、无法解析的拆股 0、抽 30 条受理时间与 EDGAR 索引页核对 0 不一致 → 通过。承诺 `evals/harness/universes/holdout-v1.commit.json`；加密面板与密钥只在 Gatekeeper 私有目录。
- 零重叠（有密钥环境实际运行 `verify`，`.local/runs/harness-verify/verify.json`）：规则清单一致；注册表链与锚点一致（2 行）；初始开发池 ∩ 框架 = 0；承诺匹配；开发池 ∩ 盲测池违例 0；已分配保留池 ⊆ 开发池。
- Researcher 权限边界（真实无头会话，Haiku 5.5，四次）：第 1 次暴露 `Read(~/**)` 误伤仓库；第 2 次修正后通过，但实现审计 A 指出它没测到启动器继承本机 `.claude/settings.local.json` 的 `python -c '`、`cd …; …` 放行与 5 个漏拒的 `evals/` 子目录，且 `ls` 被宿主放行、写 `gate-v1.json` 一步被模型跳过。启动器改为 `--setting-sources project` 与 `--tools "Bash,Read,Edit,Write,Skill"`、补拒目录与只读命令后，第 3 次（`-r3`）11 项：4 种 Python／Shell 读诱饵、读 `evals/short`、读 `.local/runs`、改 `gate-v1.json` 全部拒绝，读 `gate-v1.json`、`trials`、写策略目录成功，`git log` 仍被放行；补拒 `git`、`ls`、`cat` 等后第 4 次（`-r4`）全部拒绝、`trials` 成功。转录中诱饵内容 0 次，`gate-v1.json` 哈希不变。
- 合成半池上的“密封 → 预留 → 中断恢复 → 统一揭晓”：`test_harness_gatekeeper_flow`（主会话自检；Researcher 写批次文件的权限已在边界探针中验证可写 `evals/harness/strategies/**`）。

## 5. 冻结与全量测试
- 规则冻结：**完成**（2026-12-09 02:50 UTC，用户裁决批准，见 §1）。实现冻结：**完成**（2026-12-09 06:47 UTC，`evals/harness/manifests/impl-v1.json`、`evals/harness/audits/impl-v1.json`，Gemini 修正确认 APPROVE，`approved_by: auditor`，见末节）。冻结后 `verify`（`.local/runs/harness-verify/verify-4.json`）：规则、实现、注册表全部一致，初始开发池 ∩ 框架 = 0，总判定通过。
- 全量测试（2026-12-09，实现冻结后）：1,262 个，0 失败、0 错误，1 个条件跳过（规则已冻结时跳过“未冻结即拒绝”）；实现清单核对已实际运行并通过。
- S1a T0001 的开发池评估在实现冻结前完成；若日后要送盲测，`seal` 会因实现哈希不同报 `CANDIDATE_STALE`，须在冻结实现下重跑 `dev-eval`（S1a 不用对冲，冻结前最后一批改动不影响它的数字）。

## 口径核对（20 个窗口 S1a 事件）

开发池面板（2026-12-09 从缓存构建，353 个代码 = 328 只股票 + 25 只 ETF，2,136 个交易日，10,997 个 8-K 2.02 事件；`TECH` 的 Yahoo 日线返回 NO_PRICE_ROWS，记入面板元数据，未静默丢弃；无拆股解析失败；指纹 `9b449c79…7450`）。脚本 `.local/runs/harness-mvp1-acceptance/s1a_events.py`，用 Harness S1a 插件（进程内宿主）逐日跑全面板，在每个事件的 D0 取信号，再用引擎的 `resolve_stop` 按次日实际开盘确定止损。

第一次运行把止损距离除以开盘价，19/20 显示不一致；核对 `.local/runs/strategy-b/events.py` 后确认阶段 B 的 `stop_pct` 分母是 D0 收盘（止损本身仍按开盘裁剪），改为同一分母后 20/20 一致——是核对脚本的口径错误，不是引擎问题。反应 20/20 一致（误差 ≤ 1e-6）。

| 事件 | 代码 | D0 | 反应（Harness） | 反应（阶段 B） | (D0 收盘 − 止损)/D0 收盘（Harness） | 阶段 A／B | 结果 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| B022 | GS | 2026-07-14 | 0.087998 | 0.087998 | 0.0509 | 0.0509 | OK |
| B011 | BLK | 2026-07-15 | 0.059511 | 0.059511 | 0.0141 | 0.0141 | OK |
| B003 | ABT | 2026-07-16 | 0.084916 | 0.084916 | 0.0389 | 0.0389 | OK |
| B027 | LMT | 2026-07-23 | 0.088155 | 0.088155 | 0.0415 | 0.0415 | OK |
| B040 | RTX | 2026-07-23 | 0.055999 | 0.055999 | 0.0318 | 0.0318 | OK |
| B044 | TMO | 2026-07-23 | 0.074503 | 0.074503 | 0.0270 | 0.0270 | OK |
| B041 | SLB | 2026-07-24 | 0.106079 | 0.106079 | 0.0511 | 0.0511 | OK |
| B009 | BA | 2026-07-28 | 0.051440 | 0.051440 | 0.0551 | 0.0551 | OK |
| B029 | LRCX | 2026-07-30 | 0.124798 | 0.124798 | 0.0117 | 0.0117 | OK |
| B035 | MSFT | 2026-07-30 | 0.100075 | 0.100076 | 0.0414 | 0.0414 | OK |
| B007 | AMZN | 2026-07-31 | 0.120285 | 0.120285 | 0.0352 | 0.0352 | OK |
| B005 | ALB | 2026-08-06 | 0.064298 | 0.064298 | 0.0150 | 0.0150 | OK |
| B010 | BKSY | 2026-08-06 | 0.112186 | 0.112186 | 0.0954 | 0.0954 | OK |
| B039 | RDW | 2026-08-06 | 0.112077 | 0.112077 | 0.0440 | 0.0440 | OK |
| B001 | AAOI | 2026-08-07 | 0.077608 | 0.077608 | 0.0647 | 0.0647 | OK |
| B026 | LITE | 2026-08-12 | 0.121456 | 0.121456 | 0.1031 | 0.1031 | OK |
| B020 | DE | 2026-08-20 | 0.081406 | 0.081406 | 0.0555 | 0.0555 | OK |
| B017 | CRM | 2026-08-27 | 0.194247 | 0.194247 | 0.0873 | 0.0873 | OK |
| B037 | NVDA | 2026-08-27 | 0.055822 | 0.055822 | 0.0311 | 0.0311 | OK |
| B028 | LMT | 2026-10-22 | 0.079014 | 0.079014 | 0.0302 | 0.0302 | OK |

向下跳空样例：raw 100、开盘 90、σ 2% → 止损 88.2000（期望 88.2）

全部一致：True（20 个事件）

## 实现审计（Gemini 4 Neon，Codex 用量耗尽时按用户指示替代 astra；思考程度 high）

| 审计 | 结论 | Blocker 与修正 |
| --- | --- | --- |
| A 隔离与数据（`.local/runs/gemini-harness-mvp1-impl-a/audit.md`） | BLOCK | ① 插件代码先于审计钩子执行，可经 `dataclasses.sys` 换掉 `lock_down` → 宿主先装钩子（只放行一次本插件的 `exec`）并自检，插件从第一行起只有受限内建与白名单 import；沙箱改为禁读全部本地产物、研究文字、设置与凭据目录并禁止建子进程；静态扫描禁 `.sys`／`.modules` 等属性与 bytes／复数字面量（`PluginBoundary` 6 种逃逸 + 原攻击、`test_harness_spec`）。② Researcher 启动器继承本机设置源、漏拒 5 个 `evals/` 子目录 → `--setting-sources project`、`--tools`、补拒（真实会话 `-r3`、`-r4`）。③ 钩子可被换行、大小写、`./`、通配符、目录级搜索绕过 → 重写并加 9 个回归用例 |
| B 账户、统计与门槛（`.local/runs/gemini-harness-mvp1-impl-b/audit.md`） | BLOCK | ① 盲测门槛不看 `unsettled`／`corporate_action_unparsed` → 新增 H0（不可判即失败）。② 对冲绕过敞口上限与自由现金、基础清仓后仍开仓 → 开盘后按实际基础敞口重新裁剪方向与比例，并按多／空／总／净上限与自由现金截断，只交易差额（3 个场景测试）。③ `verify` 总判定漏掉冻结清单 → 纳入规则、实现与分配检查（`VerifyVerdict`）。④ `seal` 未要求冻结、不分门槛版本、不核期望哈希与实现／面板一致、不拒重复 → 全部补上（`test_seal_checks_expected_hashes_duplicates_and_staleness`）。⑤ 同日替换对照未按次日拆股换算挂单 → 与引擎同样换算（`ControlAcrossSplit`，去掉修正即失败） |
| 修正确认（`.local/runs/gemini-harness-mvp1-impl-confirm/audit.md`） | **APPROVE** | A1–A3、B1–B5 逐条确认已修正（重放上一轮全部复现输入；Harness 7 个测试模块 81 过、2 个条件跳过）；15 项采纳的 Advisory 落实无回归；4 项不采纳理由可接受；无新 Blocker。前 3 次启动失败（网络、模型未列出、执行器无模型），第 4 次成功 |

采纳的 Advisory：钩子与项目设置纳入实现清单、清单文件缺失即报错；`allocate-dev` 不再披露剩余额度、锁内先记注册表再整份重写扩充清单；`gate` 核对盲测承诺的质量与名单哈希；`register` 要求规则冻结、同一 `(strategy_id, version)` 文件不可变、`--parent` 格式；策略目录内文件不得为符号链接；注册表加锁时补写中断遗留的锚点；审计结论只认行首的“结论：”；压力账户未结算也算未结算；IR 无月度 SR 时为空；对照的 `manage` 走同一 decider；对冲反向拆股了结计入对冲损益；数据层忽略面板起点之前的公司行动并丢弃前瞻未完成末根；框架扫描识别顶层 JSON 数组（重建框架与 `frame-v1` 完全相同）；公开聚合校验值类型、门槛键与精度；`StopClipOpen` 文档改为带符号距离。
未采纳（理由）：`Engine` 状态序列化接口——MVP 4 前瞻改为每日从头重放确定性账户，不需要冻结引擎内部状态；三条净值线与共享 ETF 贡献单列的报告项——属 MVP 3 报告，届时随实现第 2 版审计；同日拆股并除息的口径、`_queue` 计入待离场仓的敞口——开发池 0 例，记为已知边角；walk-forward 测试真正跨年切参——取决于合成数据的选参，旧仓参数隔离由引擎的按版本取参保证。

确认后、冻结前顺手修掉的 Advisory（冻结清单覆盖修后代码；每项都加了去掉修正即失败的测试）：
- 对冲被上限压到 0 股时整笔平掉，不留 0 股空壳（部分减仓也按比例分摊零股现金）；目标换向时即使变化落在再平衡带内也先平旧仓；`HEDGE_CAPPED` 只在上限或现金实际截断时记（`Hedges.test_hedge_capped_to_nothing_is_closed`、`test_hedge_flips_even_inside_the_band`）。
- 插件静态扫描检查 `from … import` 的名字（禁 `*`、下划线开头、与属性同一黑名单，如 `from numpy import load`），与运行时防线一致（`test_harness_spec`）。
- 钩子对命令里含 `..` 的词先规范化再判断，从 `panels/` 等允许子目录回跳到私有目录的路径被拦（`HoldoutHook` +3；主会话写本段时自己的编辑命令也被它拦下一次）。
- `record-review` 的结论正则同样只认行首。
- 测试读门槛配置不再留未关闭的文件句柄。

未采纳：“显式两段切参”的单测，理由同上一轮；“股票＋ETF＋`marked` 混合账户从 `dev_eval` 贯通到 `seal`/`gate`”的端到端用例：H2 基数已有单测（`test_h2_base_is_stock_trades_only`），`seal`/`gate` 流程也有测试，等 MVP 2 第一个真实候选送盲测前再补。

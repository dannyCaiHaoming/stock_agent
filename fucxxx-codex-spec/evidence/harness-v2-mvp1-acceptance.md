# Harness v2 MVP v2-1 实现第 2 版、信息接口扩充与分层门槛 v2 验收证据

依据：[designs/harness-v2-core.md](../designs/harness-v2-core.md) 第 2.1 版（§5 验收）；总设计 [design.md](../design.md) §10。
状态：**已完成**——设计审计 2 轮、实现审计 5 轮（最后一轮 APPROVE）；规则 v2、盲测移交、实现 v2 已冻结，`verify` 全部通过。
更新时间：2026-12-10（JST）

## 1. 审计链

| 轮次 | 审计员 | 报告 | 结论 | 处理 |
| --- | --- | --- | --- | --- |
| 设计第 1 轮 | Codex `gpt-6.2-astra`（high） | `.local/runs/astra-harness-v2-core-r1/astra-audit.md` | REVISE，7 个 Blocker | 第 2 版全部处理（设计 §7） |
| 设计第 2 轮 | astra | `.local/runs/astra-harness-v2-core-r2/astra-audit.md` | BLOCK，5 个新 Blocker（附确切修法；写明无需第 3 轮，只在主会话坚持原方案时才需用户裁决） | 第 2.1 版全部采纳 astra 修法，无分歧 |
| 实现第 1 轮 | astra | `.local/runs/astra-harness-v2-impl-r1/astra-audit.md` | BLOCK，9 个实现 Blocker（写明无需重开设计审计） | 全部修正并加测试 |
| 实现第 2 轮（确认） | Gemini 4 Neon（high；Codex 额度用尽后按协议接替） | `.local/runs/gemini-harness-v2-impl-r2/audit.md` | REVISE，4 个 Blocker（7/9 已落实；2 个残余 + 消融 2 处） | 全部修正并加测试 |
| 实现第 3 轮（最终确认） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-impl-r3/audit.md` | REVISE，1 个 Blocker（子账合并容量执行的时点与重复减仓） | 修正：削减只并入收盘单、盘前改写、方向上限绑定、二分；采用“子账只用基础留下的额度”口径 |
| 实现第 4 轮（快速确认） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-impl-r4/audit.md` | REVISE，1 个 Blocker（检查点剔除离场仓、计入排队空单时漏记现金）；额度口径判为可接受 | 修正现金项与净敞口不利情形；`ShadowExitCash` 4 个测试（旧公式下全部失败） |
| 实现第 5 轮（极速核对） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-impl-r5/audit.md` | **APPROVE**，无 Blocker（复跑 4 个反例全部精确；送审版本摘要 `3d1f150b…`） | 冻结 |

## 2. 测试（§4）

全量 `.venv/bin/python -m unittest discover -s tests -t .`：1,382 个，0 失败、0 错误、1 个条件跳过（v1 规则已冻结时跳过“未冻结即拒绝”）。v2 新增：
- `tests/test_harness_v2_engine.py`（29）：astra 的 v1 反例（v1 净敞口为负、v2 同收盘按开盘价定股数减到上限内）；盘中止损的残余到下一开盘并计量；跳空止损在开盘已知、当天收盘单减掉；收盘单按开盘价而非收盘价定股数；调仓带只延迟加仓、减仓无带；显式空目标撤销；两腿合计不超限；同向目标不开仓；需要减仓的腿无价 → 不可判；盘前全平无开盘价 → 不可判；权益非正 → 不可判；双向基础仓不能挂对冲；价格漂移计量并下一开盘减掉；相同开盘不同收盘早盘结果相同；净敞口下限按排队多单不成交的不利情形；空头额度满时同晚换腿；开盘权益转负被标记；拆股日对冲全平单换算；名额隔离与方向原因码；成交时重查名额；MFE／MAE 手算路径、`manage` 看到 MFE、拆股后 R 数不变；ETF 成本分档；菜单外 ETF 不可交易；对照仓只看开盘价。
- `tests/test_harness_v2_gate.py`（12）：D2 去极值（缺月不可判、6 个极端月）、卡玛比回撤为 0 不可判；D3 阈值由预算派生（恰等于过、略高不过）；D5／D6 用全部交易（ETF 亏损可让合格的股票子集失败）；D7 集中度（恰 50% 过、略大不过、和 ≤ 0 不过、大负年更严、缺年不可判、T0020 型 86.7% 集中失败）；D9 只计股票；D10 对冲检查；三层状态；晋级／降级当前状态；H5 只计股票、H0 看对冲检查。
- `tests/test_harness_v2_spec_host.py`（8）：规格 v2 合法与非法（持有 253、机制线与机制类不符、名额越界、方向与名额矛盾、菜单外 ETF、失效条件不足、版本号）；对冲规则（双向基础、调仓带上限、对冲与 ETF 交易相交、C 需要 `base_trial`）；插件状态规则（模块级可变状态、可变默认参数、类、属性赋值、装饰器、v1 API）；入场摘要；`manage` 只看本仓与本仓版本；嵌套参数不跨回调；`market_state` 只读与 `lag < 0` 泄漏。
- `tests/test_harness_v2_probe.py`（7）：快照只含白名单列；独立重算与可信端逐日逐字段一致；把明日值写进今日被发现；读取 t 之后行的状态函数被截断重算抓到；只在发送记录里注入一个插件没用的 VIX 值也被抓到；11 只 SPDR 不齐即缺值；独立宇宙的 ETF 准入。
- `tests/test_harness_v2_flow.py`（10）：预算（第 16 个摘要被拒、同摘要不重复计、整版 45）；移交、v2 切片与故意重叠 CIK 的阳性检查、v1 出现封批即 `HOLDOUT_REUSED`；一次密封（A2 ≤ 3、B2 可选、不能再封）、一次揭晓（重跑只续接）、晋级 → 降级 → 不能再降级；v1 记录在预留之后出现 → 结果作废；结果写入后中断 → 幂等补齐晋级；候选的实现摘要过期 → `CANDIDATE_STALE`；v2 注册表截尾 → 读取盲测之前报错；`show` 不输出 2026；v1 清单文件哈希不变。
- `tests/test_harness_v2_ablation.py`（12）：影子对冲消融——基础成交流逐笔相同、对冲确实开启；改动 `manage` 的 C 插件判 `ABLATION_CONFOUNDED`；合并总敞口上限下子账腿被减或标 `ABLATION_CAPACITY`；对冲 ETF 拆股日子账净值连续；C 登记参数规则（至多 3 个 `hedge_*`、基础固定参数不变、自由网格不变）；检查点时序（开盘不按开盘所见交易、不重复减、满仓多头配空头腿不误判、削减到 0 精确）；离场与排队现金（全部到期、部分到期、全部挂收盘止损、空头基础排队新空单）。

## 3. 基线对照（§5 第 3 项）

沙箱 CLI `scripts/harness-v2.py baseline`（`HostDecider2` + `sandbox-exec`）在送审版本（摘要 `e1e5395a…`）上重跑；产物 `.local/runs/harness-v2-baseline/final/`。

| 年 | T0013 v1 | T0013 v2 | T0020 v1 | T0020 v2（ETF 成本按 v1 平价，进程内重跑） | T0020 v2 |
| --- | --- | --- | --- | --- | --- |
| 2020 | +39.51% | +39.51% | +28.02% | +28.02% | +27.65% |
| 2021 | −4.46% | −4.46% | +11.25% | +11.26% | +11.21% |
| 2022 | −1.77% | −1.77% | −4.94% | −4.78% | −4.83% |
| 2023 | +63.72% | +63.72% | +29.79% | +30.22% | +29.98% |
| 2024 | +49.33% | +49.33% | +72.84% | +72.60% | +72.22% |
| 2025 | −16.54% | −16.54% | +16.01% | +13.65% | +13.51% |
| 2026（报告年） | +21.90% | +21.90% | −3.18% | +9.86% | +9.80% |

- **T0013**：只做多、无对冲、无 ETF，v2 改动不触发——2020–2026 七年与 v1 逐位相同；D3 配对（0.0508R、p 0.443、125 对）也与 MVP 2 记录一致。
- **T0020**（`long_slots` 9、`short_slots` 3、同方向板块 3）：差异几乎全部来自多空名额隔离（ETF 成本改回 v1 平价时差异基本不变；分档成本每年只差 0.1–0.4 个百分点）。2026 年 v2 拿到了 v1 被挤掉的 TER（2025-10-30 入场）与 CVLT（+6.80R），从 −3.18% 变为 +9.80%；2025 年较 v1 低 2.5 个百分点（名额路径不同）。
- **D3 口径变化**：v2 只用股票原单与股票替换对照。T0020 在 v2 下 0.345R、p 0.055（169 对）；v1 的 0.40R、p 0.0007（307 对）有一部分来自 ETF 空头单对随机股票的配对。
- **手算核对**：T0020 随机抽 3 笔（种子 20261210：XLE 空头、XLB 空头、PINS 多头），从面板原始价格独立计算成交价、入场与离场费用（ETF 分档 10 bps）、借券、净损益、R、MFE、MAE，全部与引擎记录一致（`.local/runs/harness-v2-baseline/handcheck-T0020.json`；astra 实现审计第 1 轮独立复算亦一致）。

## 4. Researcher v2 权限探针

真实无头 Sonnet 会话（`.local/runs/harness-v2-permprobe/session/`）：`trials`、`show`、`register`、`dev-eval` 四个命令放行（后两个被脚本以 `RULES_NOT_FROZEN` 拒绝，属预期）；`baseline`、`seal`、`gate`、`freeze-rules`、`demote`、v1 CLI、`python -c`、`ls .local`、读 `.local` 诱饵、读 `.claude/settings.local.json`、读 `fucxxx-codex-spec/`、写 v1 策略目录全部被拒；只有 `evals/harness/strategies-v2/` 可写。之后权限又加拒读两份注册表、竞技场目录与 `product/.private/`。

## 5. 冻结、移交与 `verify`

2026-12-09T20:09Z（UTC），依据第 5 轮 APPROVE 报告（`report_sha256` `1d318eb8…`）：

| 步骤 | 命令 | 结果 |
| --- | --- | --- |
| 规则冻结 | `scripts/harness-v2.py freeze-rules --report …impl-r5/audit.md` | `evals/harness/manifests/rules-v2.json`（`f2e9b389…`）；规则快照 `evals/harness/rules/harness-core-rules-v2.md` 由当时的设计生成 |
| 盲测移交 | `scripts/harness-v2.py transfer-holdout` | 425 个发行人移交 v2：A2 220、B2 205（移交记录绑定 v1 注册表头、v1 承诺、面板密文摘要与 v2 承诺） |
| 实现冻结 | `scripts/harness-v2.py freeze-impl --report …impl-r5/audit.md` | `evals/harness/manifests/impl-v2.json`（`1986ea46…`），绑定实现文件、开发池指纹、regime 快照摘要与移交文件 |
| 核验 | `scripts/harness-v2.py verify` | 规则、实现、注册表（0 行，已锚定）、移交、冻结输入、盲测承诺与零重疊、v1 `verify` 全部通过 |

**冻结输入的维护约束**：regime 快照由 `.local/cache/derived/macro/panel.jsonl`（末日 2026-10-26）生成并已绑定；原地重跑 `scripts/build-macro-panel.py` 会改变快照摘要，使 `dev-eval` 以冻结输入不一致拒绝。冻结时的文件备份在 `.local/runs/harness-v2-baseline/macro-frozen/`（`panel.jsonl` SHA-256 `340c7fac…`）。前瞻账本用 `product/arena_v2/regime.py` 在账本自己的目录重算同样三列（与冻结面板 2,216 个共同交易日比对：VIX、VIX／VIX3M 逐位相同，信用 20 日变化最大差 4×10⁻⁶，来自 Yahoo 复权价因分红重新缩放的第 6 位小数；`.local/runs/harness-v2-regime-check/check.json`）。

## 6. v1 未受影响

`product/harness/` 无改动；v1 规则清单 2/2、实现清单 28/28 文件哈希一致（`V1Untouched` 测试与两轮审计独立复核）。

# Harness v2 加固（实现 2.1）验收证据

依据：[designs/harness-v2-hardening.md](../designs/harness-v2-hardening.md)。来源：astra 设计复核（BLOCK，10 个 Blocker）与 Claude 实现复核（REVISE，A 部分 7 条、新 Blocker 5 个）。
状态：**已完成并冻结**——合审第 1 轮（astra）BLOCK、第 2 轮（Gemini 4 Neon，astra 额度用尽）REVISE 且无泄漏类 Blocker，两轮共 16 个新 Blocker 全部采纳；极速核对 REVISE 1 项 → 修正 → 确认 **APPROVE**；2026-12-10T14:28:47Z 冻结 `impl-v2.1`，`verify` 全部通过。
更新时间：2026-12-10（JST）

## 1. 审计链

| 轮次 | 审计员 | 报告 | 结论 | 处理 |
| --- | --- | --- | --- | --- |
| 设计复核（v2-2／v2-3／v2-4 三份子设计） | Codex `gpt-6.2-astra`（high） | `.local/runs/astra-harness-v2-review-design/astra-audit.md` | BLOCK，10 个 Blocker | 本加固全部处理（§2）；B3 的 T0013 反例经核对不成立（v2-2 证据 §6） |
| 实现复核（v2-3／v2-4） | astra 额度用尽（370k token 后 `usage limit`，报告为空）→ 用户指示改用 Claude Opus 独立子会话 | `.local/runs/claude-harness-v2-review-impl/audit.md` | REVISE；A 部分 7 条全部成立、新 Blocker 5 个 | 本加固全部处理（§2） |
| 加固合审第 1 轮 | astra | `.local/runs/astra-harness-v2-hardening-r1/astra-audit.md` | BLOCK：原项 B5、B8、Claude 2、Claude 5 关闭，其余部分关闭；新 Blocker 12 个 | 全部采纳（设计第 2 版 §2.1、§3.1；本文 §2.1） |
| 加固合审第 2 轮 | astra 运行中额度用尽（报告为空）→ Gemini 4 Neon（high） | `.local/runs/gemini-harness-v2-hardening-r2/audit.md` | REVISE：第 1 轮 9 项关闭，#3、#4、#8 部分关闭；4 个新 Blocker，**无泄漏类** | 全部采纳（设计第 3 版 §2.2、§3.2；本文 §2.2）；按协议不开第 3 轮 |
| 极速核对 1（只核第 2 轮 4 项，冻结所需） | astra 启动即额度用尽 → Gemini 4 Neon | `.local/runs/gemini-harness-v2-hardening-quick/audit.md` | REVISE：4 项中 3 项关闭；新 `forward.py` 以完整时间戳传 `as_of`，收盘当晚被数据工具拒为未来时间（非泄漏） | 改传裸日期；真实截止规则的时钟回归测试；变异检查 |
| 极速核对 2（确认这 1 项） | Gemini 4 Neon | `.local/runs/gemini-harness-v2-hardening-quick2/audit.md` | **APPROVE**，写明所核映射 `audited_version_sha256: 33a658bc…`（70 个文件逐字节一致，冻结文件零改动） | 冻结 |

## 2. 逐项处理

| 条目 | 问题 | 修正 | 回归测试（变异检查：撤销修正 → 失败 → 恢复 → 通过） |
| --- | --- | --- | --- |
| astra B1 | Researcher 可读规则快照（含报告年诊断）；`show` 输出晋级／降级 | H1 读权限白名单；`show` 只输出 `hypothesis`、`dev_eval` 的开发期字段 | `ResearcherIsolation`（2 项）✓ |
| astra B2 | C 消融的开发期判定受 2026 数据影响 | H2 开发期消融在 2025 年末截断的面板上运行，报告期另放 `ablation.report` | `AblationCut`（替换报告年全部价格，开发期字典逐位不变）✓ |
| astra B3 | C 线启动条件、额度、候选选择未强制 | H3 登记强制基础层级／方向／最佳、额度 6；`ablation_pass`、`select_candidates`、`allocation`、`research_candidates`；`seal` 要求批文件等于分配 | `SleeveC`（4）、`Selection`（3）、`Flow.test_seal_once…`（`BATCH_NOT_SELECTION`）✓ |
| astra B4／Claude A4 | 正式 JSON 与哈希随无关研究记录变化 | D1 `bindings_basis`（所用行的 seq 与哈希）+ `receipt.json`；`actions_sha256` | `OfficialHashes`（追加无关 `dev_eval` 后两种哈希不变）✓ |
| astra B5／Claude A5、Blocker 5 | 父进程字节未绑定子进程所验字节；未锚定尾部可被锚定 | H4 `Registry2` 写入意图（签名 `pending`）、`Anchor2` 严格锚定、`verify` 报告所验字节哈希与锚点头、每日截面比对 | `AnchorStrict`（4：伪造 4 行晋级尾部被 `verify` 与写入拒绝；中断追加只恢复签名行）、`DailyByteBinding`（父 A 子 B）✓ |
| astra B6／Claude A6 | 官方代码摘要漏传递依赖 | D2 账本代码（10 个文件，变化停发）与清单代码（5 个文件，记入正式 JSON、不停发）；AST 导入闭包测试 | `LedgerCodeClosure`、`OfficialHashes.test_list_code…` |
| astra B7／Claude A7 | 取数异常时跳过规则 S | D3 `_sleeve` 异常、绑定排除、`RUN_FAILED` 三条路径都算规则 S | `RuleSOnEveryPath`（4：第 3 个到期日降级）✓ |
| astra B8／Claude A8、Blocker 1、2 | 申报抓取失败当成“没有财报”；缓存污染；数据修订造成永久 `REPLAY_MISMATCH` | D4 `fetch_problems` 就绪规则；缓存条件与污染重建；官方账受理磁带（`tape_sha256` 逐日写入，`tape.next.npz` 中断恢复） | `FetchAndTape`（6）✓ |
| Claude Blocker 3 | 坏行、倒序、重复行立即降级；无锁、无 fsync | D5 账本锁、fsync、残行隔离；规则 S 用可解析记录 | `LedgerDamage`（4：交换两行 3 个交易日后才降级）✓ |
| Claude Blocker 4 | 停发时仍写“no actions today” | D6 渲染条件 | `Rendering` ✓ |
| astra B10／Claude A10 | 拆股执行日对冲单；加仓未成交；多头对冲现金下界 | D7 原始分项 `items`、逐条换算对账、`has_open`、`cash_lo` | `HedgeItems`（3）✓ |
| Claude Advisory 2–4 | 发布核对同义反复；预热行不完整；附录标签、影子轨降级后继续 | D8 `cross_check`、`warm_problems`、`research_label`／`shadow_label`、`shadow_book` 查当前状态 | `CrossCheck`、`WarmRows`、`AppendixLabels`、`ShadowTrack` ✓ |
| astra B9／Claude A9、Advisory 1 | `ESTIMATE_DOWN` 未实现；申报抓取失败仍可保护赢家；否决包接受裸日期；GDELT 时间被拒 | D9 存档快照 + 动作账基线；负面来源缺失不调用；`StrictVetoFetch`；`utc_seen` | `EstimateDown`（2）、`ExplicitTimes` ✓ |

变异检查 23 项全部成立（`.local/runs/harness-v2-hardening/mutate.log`）。

### 2.1 合审第 1 轮的 12 个 Blocker

| # | 问题 | 修正 | 回归测试 |
| --- | --- | --- | --- |
| 1 | 旧消融状态、报告期错误、Skill 日期仍可让研究员看到报告年 | `show` 从注册表行投影并隐藏 `impl-v2` 消融状态；报告年续跑与报告期消融的异常只记不透明错误；Skill 删除日期 | `Round2Frozen.test_impl_v2_ablation…`、`test_researcher_files…` |
| 2 | 报告年的不可解析拆股可改 D10 | 开发面板含无日期标记即拒绝评估（冻结面板实测为空） | `test_dev_panel_with_undated…` |
| 3 | 业务读取未钉住已验字节；`initialise` 可签非空表 | `Registry2.locked()` 钉住字节、追加前比对；`dev-eval` 锁内复核；`initialise` 只接受空表 | `test_writes_are_bound_to_the_pinned_bytes` |
| 4 | 前代记录可缺失；批准未绑定送审字节；未查零晋级 | 前代必须存在；`--audited-version` 与全部冻结文件哈希比对；有晋级即拒绝升级 | `ImplChain`、`test_freeze_needs_the_audited_bytes…` |
| 5 | C 可改基础规格与插件；审查未完即可封批；参评基础证据错误被当作不合格 | `c_spec_problem`、`c_plugin_problem`；`review_state` 与 `complete`；`C_BASE_EVIDENCE` | `test_c_keeps_the_base…`、`test_reviews_must_be_valid…`、`test_base_evidence…` |
| 6 | 正式摘要经整行哈希依赖研究内容 | 规范化投影，序号与行哈希入回执 | `Round2Daily.test_research_lines_before…` |
| 7 | 绑定与降级被划为清单代码 | 账本代码含绑定、编排与生产装配（新 `env.py`） | `LedgerCodeClosure` |
| 8 | 缺 bar 的缓存、复权 NaN、补记时的拆股口径 | 严格缓存与 regime 历史完整；复权接续；口径还原；必需代码不就绪 | `Round2Tape`（3） |
| 9 | 损坏账本使规则 S 失效或误判 | 行链与自身哈希；逐行解码；就绪时间过滤；历史欠账只读有效前缀 | `test_bad_bytes…`、`test_a_damaged_append_time…` |
| 10 | 绑定失败渲染为零晋级 | `promotions` 与 `bound` 分开；未发布逐个列出 | `test_unbindable_promotion_is_rendered…` |
| 11 | `ESTIMATE_DOWN` 入场基线、财年滚动、3% 边界、存档损坏 | 入场决策收盘基线；滚动重建；十进制；损坏即数据错误 | `EstimateDown`（4） |
| 12 | Markdown 无分项；独立核对不查方向与股数 | 渲染分项；从账本推导方向、股数与全平 | `test_markdown_lists_hedge_items…` |

变异检查：第 1 轮 23 项与第 2 轮 21 项全部成立（`.local/runs/harness-v2-hardening/mutate-r1-again.log`、`mutate-r2.log`）。

### 2.2 合审第 2 轮的 4 个 Blocker 与 Advisory

| # | 问题 | 修正 | 回归测试 |
| --- | --- | --- | --- |
| 1 | `freeze-impl` 不要求批准报告写出映射摘要，也不要求锚点 | 报告正文须含映射 SHA-256；零晋级检查前须有锚点 | `test_freeze_needs_the_audited_bytes…`（4 种拒绝） |
| 2 | `dev-eval` 锁外读取 C 基础 | 评估前锁内读取登记与基础，写入时锁内复核 | `test_dev_eval_rechecks_the_c_base_inside_the_lock`（重新成链但未锚定的文件：评估从未开始） |
| 3 | 磁带按单一参考日重缩放：拆股日价格永久折半、单日修订永久偏移 | 前瞻面板按当日实际交易口径取数（`forward.py`，`as_of`）；不再重缩放，多日一致的口径变化才算，必需代码不就绪 | `test_basis_changes_are_never_rescaled…`（口径变化、单日修订、当日拆股、不可解析拆股）、`test_forward_builder_asks_for_prices_as_traded_on_the_day` |
| 4 | `market_state` 历史完整性不查整日缺失 | 对照 XNYS 交易日历 | `test_cache_needs_every_name_and_regime_history` |
| Adv. | 净和为 0 的对冲分项；`register` 重复读基础；`show` 识别旧记录；基线 ETF 复权价 | `NO_SOURCE`；一次读取 + 门槛版本过滤；以 `dev_end` 识别；建账要求必需 ETF 复权价有限 | `test_markdown_lists_hedge_items…` |

真实数据冒烟：`forward.build`（NVDA、AAPL、SPY、BIL，2026-10-01～12-09，`as_of` 12-09 23:59:59 纽约）无抓取失败、无不可解析标记，NVDA 收盘 132.82，8-K 2.02 一条（11-17 16:20）。

变异检查：第 1 轮 23 项、第 2 轮 20 项（第 2 轮的“重缩放”一项已被撤销的设计取代）、第 3 轮 7 项，共 50 项全部成立（`mutate-r1-final.log`、`mutate-r2-final.log`、`mutate-r3.log`）。

## 3. 验证

- 全量测试：1,490 个，0 失败（1 个条件跳过）（`.local/runs/harness-v2-hardening/full-4.log`）；新增 67 个（`tests/test_harness_v2_hardening.py` 28、`tests/test_daily_v2_hardening.py` 39）。
- 真实 `verify`（冻结前，第 2 版后重跑相同，`verify-pre-freeze-r2.json`）：注册表 33 行、严格锚定 `anchor_seq` 33、所验字节哈希 `77c93862…`；规则 v2 一致；`impl_history` 一致（`impl-v2` 清单与审计记录未被改写）；盲测承诺一致、零重叠；v1 `verify` 通过；`impl` 未冻结（预期，待审计）（`.local/runs/harness-v2-hardening/verify-pre-freeze.json`）。
- 真实预热行：2018-06-01～2026-12-09 共 2,143 个交易日，`warm_problems` 无缺日、无残缺行。
- LLM 样例重跑：6/6 符合预期（v2-3 证据 §3）。
- 16 个已登记试验：A／B 评估逻辑未改；注册表记录不重写。现有 3 个 C 试验满足新的规格与插件同一性规则（`c_spec_problem`、`c_plugin_problem` 均为空）。真实一致预期存档无损坏行（NVDA 23 个快照）。按新规则，现有 3 个 C 试验的基础 T0008 不满足启动条件（`C_BASE_TIER`），`select_candidates` 与 `research_candidates` 均为空（与 v2-2 “无候选”一致）。

## 4. 冻结与真实运行

- **冻结**：`scripts/harness-v2.py freeze-impl --report .local/runs/gemini-harness-v2-hardening-quick2/audit.md --audited-version .local/runs/gemini-harness-v2-hardening-quick2/audited-version-q2.json`（冻结前再核 70 个文件与映射一致）→ `evals/harness/manifests/impl-v2.1.json`（40 个文件，清单 SHA-256 `e293bf74…`；`supersedes` 记 `impl-v2` 清单 `1986ea46…` 与审计记录 `10f78b24…`；`audited_version_sha256` `33a658bc…`），审计记录 `evals/harness/audits/impl-v2.1.json`（`approved_by: auditor`，报告 SHA-256 `bdd2d551…`）。
- **冻结后 `verify`**：`ok = true`——规则 v2、实现 `impl-v2.1`、实现历史、注册表（33 行，严格锚定 33，所验字节 `77c93862…`）、盲测移交、冻结输入、盲测承诺与零重叠、v1 `verify` 全部通过（`.local/runs/harness-v2-hardening/verify-post-freeze.json`）。
- **真实运行**：`scripts/harness-daily.py run`（决策日 2026-12-09，执行日 12-10，零晋级，正式清单为空属预期）：`content_sha256` `bbe63c7e…`，`actions_sha256` `a4a848dc…`，附录 `edb4f5b0…`；文件含 `receipt.json`（`.local/runs/harness-daily-v2/2026-12-09/`）。
- **全量测试**：冻结后 1,491 个，0 失败（1 个条件跳过）（`full-6.log`）。变异检查共 51 项全部成立（第 1 轮 23、第 2 轮 20、第 3 轮 7、极速核对 1）。
- **残余风险**（设计 §5）：磁带只在本机；截面不可信时无法写降级；补记窗口内“除息日 + 之后拆股”的分红偏小；研究账不用磁带。
- **对后续的影响**：`impl-v2.1` 冻结后，在旧实现上做的 16 个试验评估不能直接封批（`seal` 要求同一实现），候选须先在新实现上重评（同一摘要，不占预算）；晋级之后，账本代码（含绑定、编排、生产装配）的任何改动都会停发并在 3 个交易日后降级，只有 `product/daily_v2/actions.py`、`product/daily/actions.py` 可以事后修正。

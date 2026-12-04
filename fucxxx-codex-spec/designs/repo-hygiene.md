# MVP H1：工程整理与资料回补（2026-12-04）

总设计依据：[总设计](../design.md)（当前路线）；AGENTS.md“只做当前任务需要的最小改动”。
来源：用户 2026-12-04 要求——检查文档结构；核对 fucxxx-codex-spec 资料是否回补；移除开发岔路留下的代码与测试产物；核对功能是否按最新 roadmap 与分析实现；遵循 fucxxx-codex-spec。
设计：已定（2026-12-04，主会话；第 9–11 项为同日追加）；实现：完成（S1、S2、S3 由 Sonnet 子 Agent 执行，Skill 与文档由主会话执行）；验收：主会话复核通过，见下；第 1–11 项均已提交并推送（用户 2026-12-04 同意）
更新时间：2026-12-04 JST

## 当前核心目标
- 新会话只读 handoff、roadmap 与相关 design，就能知道当前在做什么、已经证明了什么、下一步是什么，不用翻聊天或 `.local/`。
- 仓库里不留跑不起来的代码；策略 v2 的证据能在仓库内找到产生它的代码。
- 不改变任何已确认的产品行为、登记口径或用户决定。

## 现状与缺口（2026-12-04 盘点）
| 类别 | 发现 | 证据 |
| --- | --- | --- |
| spec 资料 | `designs/decision-card.md` 状态仍写“实现：未开始”，结论表为空；实际 0cb36e7、5ea1d8c 已实现，11-30 用户停止验收 | 设计头部、git log |
| spec 资料 | `designs/position-lifecycle.md` 状态停在“返工 2 次、319 个测试”；返工 2、5 的规则只在 plan 里 | 设计头部、`plans/position-lifecycle-rework2.md`、`rework5.md` |
| spec 资料 | 已结束的 plan 未移除：`decision-card-impl`（路线已停）、`position-lifecycle-rework1`～`5`（已完成） | `plans/` |
| spec 资料 | 12-01～12-03 的策略研究线（阶段 A、B、确认轮、大盘过滤、市场节点、前瞻 v1、R1）不在总设计里，只在 handoff 的日志段落 | 总设计 §5、handoff“待处理” |
| spec 资料 | AGENTS.md 登记的总设计仍是 Decision-First | AGENTS.md“开发协作” |
| 入口文档 | roadmap 停在 11-30，没有策略研究线、策略 v2 与前瞻 v2；已停止路线和挂起待办占了大半篇幅 | `docs/roadmap.md` |
| 入口文档 | handoff 混入大量历史日志；代码基线（a276755）、“本轮改动（88a0cee）”已过期 | `fucxxx-codex-spec/handoff.md` |
| 文档结构 | 分析文档分散：根目录 `研究.md`、`docs/review-2026-11-11.md`、`docs/analysis/` | 目录 |
| 死代码 | 5 个测试模块导入 2026-10-12 瘦身时已删的模块，一直无法运行；`product/web/trades.py` 导入已删的 `product.web.read_only`，同样无法导入 | 全量测试 5 个导入错误；逐模块导入检查 |
| 证据可复现 | 策略 v2 的全部检验脚本只在已忽略的 `.local/runs/`（如 `strategy-b/common.py`、`market-nodes/test.py`、`s1a-fair/run.py`）；本机数据丢失则无法复现 | 结果文件中的路径 |
| 测试产物 | `.local/runs/` 1,338 个目录（1.1G），其中约 1,095 个（595MB）没有被任何入库文件提到；`evals/results/` 下有 5 个 2026-09 瘦身前的未入库目录 | 引用扫描 |
| 小缺陷 | 昨天的 SEC 修复把 curl 错误 35（TLS 握手被断开）归为不重试的 TLS_ERROR；断网或网关重置时直接失败，不退避重试 | 2026-12-04 断网时 `SEC_TLS_ERROR` |

## 范围与决定
**做：**
1. **spec 回补**：
   - 决策卡子设计写最终结论；
   - 生命周期子设计更新状态，并入返工 2、5 的规则；
   - 移除 6 份已结束的 plan；`position-lifecycle-impl.md` 第一轮保留，第二轮（见第 10 项）把剩下的真实前瞻用例步骤写进子设计“验收”后也移除；
   - 总设计新增“L 阶段策略研究”一节；
   - AGENTS.md 总设计指针改为生命周期设计。
2. **入口文档**：
   - roadmap 只保留当前路线、仍有效的结论与相关文件；已停止的 Decision-First 全节、挂起待办移到 `roadmap-history.md`；
   - handoff 改写为当前焦点、活动工作、阻塞、下一步；
   - README 加文档地图。
3. **文档结构**：分析类文档集中到 `docs/analysis/`：
   - `研究.md` → `docs/analysis/research-2026-11-21.md`；
   - `docs/review-2026-11-11.md` → `docs/analysis/review-2026-11-11.md`；
   - 同步全部链接（`archive/` 除外）。第一轮总设计留在 `docs/` 根；第二轮改为按 Skill 归位，见第 10 项。
4. **删除死代码**：
   - 5 个无法导入的测试模块：`test_portfolio_intake`、`test_tiger_vertical_slice`、`test_tiger_web`、`test_trading_journal_cli`、`test_trading_journal_privacy`；
   - `product/web/`（`trades.py` 无法导入，无调用方）；
   - 同步 AGENTS.md、README 与 `docs/data/tiger-readonly-broker-data.md` 中的提及。git 历史可恢复。
5. **证据代码入库**：
   - 把策略研究线各实验的脚本原样复制到 `evals/replay/lab/<实验目录>/`，目录名与 `.local/runs/<实验目录>/` 一一对应；
   - 只复制 `.py`、`.sh`，不复制数据与输出；
   - 写 README，说明脚本内路径仍按 `.local/runs/` 写，重跑时先复制回去。
6. **测试产物归档**：
   - 归档范围：`.local/runs/` 中没有被任何入库文件提到、且最后修改早于 2026-11-28 的目录；`evals/results/` 下未入库的瘦身前目录；
   - 先打包到 `.local/archive/`（可恢复），核对清单后删除原目录。
7. **小修复**：curl 错误 35 归为 NETWORK_ERROR，交给 fetch 退避重试；证书校验失败（60）仍立即停止，不重试。
8. **功能核对**：对照 roadmap 与复盘分析，逐项列出“已实现 / 未实现 / 与新证据不一致”，写进本设计结论；需要用户取舍的不改，只报告。

9. **产品入口对齐策略 v2（2026-12-04 追加）**：
   - **依据**：功能核对发现三处不一致。用户 12-03 要求“把分析全部实现”，12-04 又要求“按最新 roadmap 与分析实现”，两次都晚于 11-28 定参数的时间。改动都可回退：参数改回，模板不选就不生效。
   - **9a `trade-plan` 新增模板 `earnings_follow`（财报后跟随，对应策略 v2 的 S1a）**：
     - 适用：最近一次业绩公告后的第一个交易日，个股相对所属板块 ETF 涨 ≥ 5%。
     - 入场：之后的第一个开盘，限价挂单 1–2 个交易日。
     - 失效位：反应日最低价，限制在入场参考价下方 1–4 个日波动之间（日波动 = 近 20 日收盘涨跌幅的标准差 × 价格，由 `technical_stats` 给出）。
     - 持有期上限：87 个日历日（约 60 个交易日）。
     - 同一板块 ETF 进行中的计划最多 3 个。Agent 用 `list_trade_plans` 核对，不写进工具。
     - 放弃事实、持有依据照常必填。
   - **9b 混合止损进入纸面结算（只对 `earnings_follow`）**：
     - `plan` 与 `simple_exit` 两条线增加硬止损，价位 = 成交价 − 2 ×（成交价 − 初始失效价）。
     - 成交日之后，某天开盘 ≤ 硬止损：按开盘价全部卖出；盘中最低价 ≤ 硬止损：按硬止损价全部卖出。成交当天也检查盘中最低价；限价成交当天无法知道先后，按先成交处理，偏保守。
     - 缺最低价的日子不做盘中检查，标 `missing_low`。
     - `hold` 线不变。`catalyst_event` 与旧记录的结算逐字不变。
   - **9c 默认风险预算由 1,000 美元（1%）改为 300 美元（0.3%）**：依据 ⑧ 只做 S1a 的历史最大回撤 70–82R，按“回撤不超过账户 20%”换算。用户给了预算照用。11-28 定的 1% 由此取代，记入生命周期子设计。
   - **9d `plan-review` 浮盈保护改为默认不上移失效位**：
     - 写明证据：保本上移降低收益（阶段 A）；浮盈 2R 后的跟随止损配对 ΔR 为负（⑦）。
     - 只有新的公开事实削弱了持有依据、但还没到放弃条件时，才考虑上移，并写明是哪条事实。
     - 对 `earnings_follow` 计划，跌破平台、遇到财报本身都不是离场理由（②④）。
   - **9e 只读工具 `earnings_follow_levels(ticker, as_of=None)`**：
     - **为什么要有**：9a 的入场条件与失效位必须和阶段 A 检验过的 S1a 定义一致，交给 Agent 心算会走样，所以由 Python 算。
     - **算法**：沿用 `classify_decision_event` 的取数方式，包括时点截止、板块 ETF 映射、3 年收盘价、8-K 2.02 列表；用 `decision_events.pead_d0` 定 D0。
       - 找最近一个 D0 已收盘的业绩公告；
       - 反应 = D0 相对前一交易日的收盘涨幅 − 板块 ETF 同期涨幅；
       - σ = D0 及之前 20 个日收盘收益的总体标准差，同阶段 A 的 `sigma`；
       - 入场参考价取 D0 收盘；
       - 失效位 = 参考价 − 限制在 [σ·参考价, 4σ·参考价] 之间的 (参考价 − D0 最低价)；
       - 硬止损预估 = 参考价 − 2 ×（参考价 − 失效位）。实际结算按成交价算。
     - **返回字段**：`accession`、`accepted_ny`、`d0`、`p_date`、`reaction_excess`、`qualifies`（≥ +0.05）、`d0_is_last_session`（D0 是否就是最近一个完成的交易日，只有 true 时才能按“次日开盘”入场）、`entry_ref`、`d0_low`、`sigma`、`stop_raw`、`stop_bounded`、`bound_applied`（`none | widened_to_1sigma | tightened_to_4sigma`）、`hard_stop_preview`、`benchmark`、`provenance`。
     - **找不到时**：没有板块映射或近 120 个交易日内没有业绩公告，返回 `eligible=false` 与原因，不报错。
   - **分工**：9a、9c 的工具部分与 9b、9e 由 Sonnet 子 Agent 实现（`plan_ledger.py`、`plan_math.py`、`decision_events.py`、`decision_tools.py`、`server.py`、测试）；两份 Skill 的文字由主会话写。
   - **验收**：
     - 新增单元测试覆盖四种情形：盘中触发、隔日跳空触发、成交当日触发、缺最低价；
     - 原有计划测试全部不改、全部通过；
     - 全量测试 0 错误。

10. **第二轮：按 Skill 模板归位（2026-12-04 同日追加）**：
   - **依据**：用户指出 `docs/` 仍然乱、spec 做法不齐。原因是第一轮只读了 Skill 主入口与收口参考，没有对照“信息放在哪里”表和模板：总设计（两份，含已停止的）放在 `docs/` 根且没有 MVP 划分表；已执行完的 plan 留着；handoff 没按模板分节；`docs/data/` 的旧阶段文档没处理。
   - 总设计移到 `fucxxx-codex-spec/design.md`，新增 §0（当前位置、MVP 划分、跨 MVP 待决项、整体验收到哪一层）；文档导航只保留 README 一份。
   - `docs/` 只留 `roadmap.md`、`analysis/`、`data/`、`history/`：Decision-First 总设计、`roadmap-history.md`、`frozen-versions.md` 移到 `docs/history/`；roadmap 中截至 2026-11 的旧阶段表与早期结论移到 `history/roadmap-history.md` 末节。
   - `docs/data/` 里三份旧阶段文档（`live-sdk-contract.md`、`sec-yahoo-moomoo-research-supplement.md`、`free-source-capability-matrix.md`，分别对应已移除的旧 SDK 选型、OpenD、已删的 `product/profiles/`）与 `docs/product/portfolio-intake.md`（待重写的 Skill）移到 `archive/docs/`；删除与 `product/mcp/live/` 逐字节相同的 `personal-research-approval.json`，测试改读产品内那份。
   - 生命周期子设计的“返工 1–5”五节按主题合并为一节，修正过期的默认预算与模板描述；`plans/position-lifecycle-impl.md` 移除；handoff 按模板重写。

11. **开发入口文件对齐官方实践（2026-12-04 同日追加，用户要求）**：
   - **依据**：官方文档 code.claude.com/docs/en/memory（单个文件少于 200 行；具体、简洁、分节；定期清理过期或冲突的指令；HTML 注释不进上下文；CLAUDE.md 用 `@AGENTS.md` 共用一份）；agents.md 与 Codex 的 AGENTS.md 指南（写明构建与测试命令、安全注意事项；Codex 合并上限 32 KiB）。金融研究部分参考 Harvey, Liu & Zhu（2016）、Bailey & López de Prado（2014）与 arXiv:2611.18934。
   - **CLAUDE.md**：删除和 AGENTS.md 重复、内容停在 Decision-First 的“Session Learnings”块（插件 11-21 后未运行），仍有效的条目并入 AGENTS.md；只保留 Claude Code 专用的三条，维护说明写在 HTML 注释里。
   - **AGENTS.md**：重排为当前形态与入口、常用命令（含全量测试命令）、目录、硬性约束、架构原则、金融研究纪律、开发协作。删去已不成立的“旧测试跑不起来属预期”。研究纪律原来散在 Claude 私有记忆里，现在两个宿主共用。
   - **PRODUCT.md 并入总设计**（用户 12-04 指出它作用不大：重点在 `docs/` 与 spec 目录，产品也已不是最初的样子）：长期目标与验收原则进总设计 §2，实际组成、数据流与不变条件进新增的 §3.11，券商只读的准入条件进 §3.9，长期方向与瘦身时移除的部分进 §7。原 10 月版本存档为 `docs/history/product-direction-2026-10.md`，根目录不再有 PRODUCT.md，设计权威只剩总设计一份。
   - **README、roadmap**：使用说明以当前入口为准，安装加 `server` 依赖；roadmap 的“目标与原则”改为指向总设计与 AGENTS.md，不再维护第三份。
   - **不改**：产品运行的隔离方式（`dev-research.sh` 不加载这些文件）、任何代码与 Skill 行为、模型分工、spec 流程。只用一份根目录 AGENTS.md，不用嵌套 AGENTS.md 或 `.claude/rules/`：根目录有 CLAUDE.md 时，Claude Code 不读子目录的 AGENTS.md；Codex 也不读 `.claude/rules/`。

**不做（及理由）：**
- 已暂停但可恢复的脚本（`forward-run.sh`、`forward-groups.sh`）、Decision-First 代码与记录：用户 11-22、11-30 决定“暂停／保留”，不是放弃。
- `product/skills-pending/`、`product/intake/`、`product/broker/`、`product/trading_journal/`：阶段 3、6 由用户决定暂缓；能导入、测试通过。
- 无引用的 `audit-*.py` 等统计脚本：它们是 `evals/signals/` 等已登记结论的产生代码。
- `.local/cache/`（12G）：数据缓存，含时点快照，不属于测试产物。

## 验收
- 全量离线测试 0 错误、0 失败（删除前 1,109 个中 5 个导入错误）。
- 入库 Markdown 的相对链接全部能解析（`archive/` 除外）。
- `plans/` 为空（第二轮后）。handoff、roadmap、总设计、各子设计之间的状态一致。
- `evals/replay/lab/` 覆盖结果文件里引用的每个策略研究脚本，且不含凭据或联系身份。
- 归档包能列出全部被移出的目录；被入库文件提到的目录一个不少。
- 删除与移动没有改变产品代码的行为。验证方式：对比删除前后的测试数量与结果，被删的只有那 5 个无法导入的模块。

## 验证和实施结论
| 结论 | 基线／条件 | 验证层次与结果 | 证据位置 | 未覆盖或限制 |
| --- | --- | --- | --- | --- |
| 全量离线测试 1,104 个通过，0 错误、0 失败（删除前 1,109 个，其中 5 个导入错误） | main 897ce55 + 本 MVP 未提交改动 | 主会话独立复跑 `.venv/bin/python -m unittest discover -s tests -t .` | 本表 | 被删的只有 5 个无法导入的测试模块；测试运行会在 `.local/runs/tmp*` 写临时目录并自行清理 |
| 死代码已删：5 个测试模块、`product/web/` | 同上 | 实现者 `git grep` 确认没有其他导入方；主会话逐模块导入检查，删除前只有 `product.web.trades` 失败 | git 差异 | git 历史可恢复 |
| 分析文档集中到 `docs/analysis/`；roadmap 精简（Decision-First 全节与挂起待办移到 roadmap-history）；handoff 重写；README 加文档地图；AGENTS.md 总设计指针更新 | 同上 | 链接检查：315 个入库 Markdown（不含 `archive/`）的相对链接 0 个断开；修了 11 个，其中 5 个指向本次移除的 plan，6 个是瘦身前留下的断链 | 本表 | 链接锚点（`#…`）没有校验 |
| spec 回补：决策卡、生命周期、R1 子设计更新状态与结论；返工 2、5 的规则并入生命周期子设计；总设计新增 §5.1；移除 6 份已结束 plan | 同上 | 第一轮后 `plans/` 只剩 `position-lifecycle-impl.md`；第二轮也已移除（见第 10 项的结论行） | `designs/`、总设计 §5.1 | — |
| 策略研究线的检验代码入库：15 个目录、41 个 `.py`，在 `evals/replay/lab/` | 复制于 2026-12-04 | 主会话 `cmp` 逐个比对，与 `.local/runs/` 原文件一致；实现者扫描，没有凭据或联系身份 | `evals/replay/lab/README.md` | 脚本路径按 `.local/runs/` 写；`breakdown-cause` 里有仓库绝对路径 |
| 测试产物归档：`.local/runs` 920 项（558M）→ 76M；`evals/results/` 5 个瘦身前目录（1.2G）→ 271M；原目录已删除 | 归档规则见“范围与决定”第 6 项 | `gzip -t` 通过；归档顶层条目数 920 = 清单 920；保留 418 项（入库文件点名 242、引用的通配模式 81、11-28 之后 95） | `.local/archive/`（含清单 `runs-unreferenced-before-20261128.list`） | 保留规则只看入库文件；只在聊天或记忆里提到的目录会被归档，可从归档包恢复 |
| SEC 错误 35 改为可重试（NETWORK_ERROR）；证书错误 60 仍立即停止 | `sec_client.py` | 新增单元测试；SEC 与 TLS 测试 26 个通过；联网恢复后用最终代码强制刷新 NVDA 申报列表，成功 | `tests/test_live_tls.py` | 没有在真实环境中复现错误 35 |
| 功能核对完成；产品入口与策略 v2 的三处不一致已对齐（第 9 项） | 读代码、设计与记录（自检） | 见下节 | 下节 | NVDA 申报状态因断网未核对 |
| 9b 混合止损进入纸面结算（**联网核对**：16 个回放计划离场日 16/16 与阶段 A 一致；QCOM、TSLA 在 11-05 按硬止损离场；`score-plans.py` 显示修正） | `plan_math.py`、`scripts/score-plans.py` | 新增 6 个结算测试：盘中触发、隔日跳空、成交当日、缺最低价、`catalyst_event` 与旧记录逐字不变、`hold` 线不受影响；原有计划测试的断言全部没改，只有“默认预算”一条按第 9c 项改成 300 | `tests/test_plan_math.py` `HardStopTests` | 限价成交当天的盘中先后无法知道，按先成交处理（偏保守） |
| 9e `earnings_follow_levels` | `decision_events.py`、`decision_tools.py`、`server.py` | 12 个新测试含手算例子；**联网核对**：20 个窗口 S1a 事件的 D0 与反应 20/20 与阶段 B 一致；失效位 13/20 相同 | `tests/test_decision_events.py`、[evidence/repo-hygiene-online-check.md](../evidence/repo-hygiene-online-check.md) §1 | 计划须在开盘前冻结，参考价用 D0 收盘；次日跳空高开时失效位比阶段 A 宽（7/20） |
| 第 9 项后全量测试 1,125 个通过，0 错误 | 本 MVP 全部未提交改动 | 主会话独立复跑 | 本表 | — |
| 收口后发现并修复：4 条 SEC 缓存记录的正文是半截 JSON（2026-12-03 08:24–10:36Z，urllib 时期，没有 Content-Length 的断连被当作成功）。其中 SNDK 因申报内容没变，之后的正确响应与 12-01 的旧记录相同，查询一直取到较新的坏记录，导致每次扫描都记 `data_missing` | `sec_client.py` 与本地缓存 | 以 `{`/`[` 开头的 JSON 正文必须能完整解析，否则记 `SEC_RESPONSE_TRUNCATED` 并退避重试，不写缓存（新增测试）；4 条坏记录移到 `.local/archive/cache-quarantine-20261204/`（可移回）；SNDK 改走缓存后能正常读取；全量 1,126 个测试通过 | `tests/test_live_tls.py` | 缓存遗留问题：同一请求的内容回到旧版本时，查询仍取“最近获取”的另一条记录。有了正文校验，坏记录不会再写进来，这里只登记，不改缓存逻辑 |
| 发现：阶段 A 混合止损先查盘中硬止损、后执行已安排的开盘离场，偶尔记成更差的价格 | 窗口 50 个 S1a+S2 事件中 2 次 | 让混合止损看起来更差；不改变任何结论；纸面结算按正确顺序 | evidence §3 | 2019–2025 未重算 |
| 第 10 项：spec 资料按 Skill 归位（总设计移到 `fucxxx-codex-spec/design.md` 并补 §0；`docs/` 只留 roadmap、analysis、data、history；四份旧阶段文档进 `archive/docs/`；返工规则按主题合并；最后一份 plan 移除；handoff 按模板重写） | main f6c7ab3 + 未提交改动 | 主会话自检：全部移动用 `git mv`；链接由脚本按旧位置解析、按新位置重算，再全量检查：341 个 Markdown 的 138 个相对链接与锚点 0 个断开；全量测试 1,126 个通过 | `.local/runs/doc-tidy-20261204/`（`relink.py`、`checklinks.py`） | `archive/` 内其他旧文件的链接不检查；证据文件里引用已移除 plan 的历史文字保留原样 |
| 第 11 项：开发入口文件对齐官方实践（AGENTS.md 114 行、11.5 KB；CLAUDE.md 去掉重复的过期块；PRODUCT.md 并入总设计后存档；新增“金融研究纪律”与常用命令） | main 18a01db + 未提交改动 | 主会话自检：命令与路径逐项核对存在（`dev-research.sh` 的模式、`decision_tools.py`、`risk.py` 只被测试引用等）；链接 0 断开；全量测试通过 | 本设计第 11 项 | 指令遵循效果没有实测；`/doctor prompt-audit` 没有运行 |

## 功能核对（对照 roadmap 与 2026-12-03 复盘）
证据层次：主会话读代码、设计与记录核对（自检），没有新的模型实跑。

**roadmap**
| 项 | 状态 | 说明与下一步 |
| --- | --- | --- |
| L1 可用性 | 实现完成；三个固定用例通过；**真实前瞻用例未完成（还没到时点）** | 联网恢复后查询：截至美东 12-03，NVDA 的 Q3 10-Q 还没交（最近一份是 07-26 季度；11-17 有业绩 8-K）。截止日是美东 12-04，交了或出现 NT 10-Q（顺延到 12-09）之后，再和用户一起跑 `trade-plan` |
| L2、L3 | 未开始 | L2 范围待用户确认（11-30 提出的三个候选改动见 `evals/replay/lifecycle-2026h2/results-batch2.md`） |
| 策略历史检验、策略 v2 | 完成 | 见总设计 §5.1、`evals/replay/strategy-v2.md` |
| 前瞻 v2 | 首跑通过（12-03 回补 12-01～12-02）；之后没有再运行；SEC 已修 | 每日定时由用户设置；下一次运行会回看 7 个交易日补上漏掉的节点 |

**复盘分析（`docs/analysis/strategy-review-2026-12-03.md`）**
| 项 | 状态 |
| --- | --- |
| 改进方向 ①～⑧、“最该先做的 3 个” | 全部按登记跑完并有结论，见 `designs/strategy-review.md`；⑥按登记只进前瞻 |
| 盲区 1–4（财报、组合、跌破、赢家管理） | 由 ④⑧②⑦ 覆盖 |
| 盲区 5（消息面进资料包） | 前瞻 v2 尽力取 GDELT 新闻；③的回放没有新闻（试查 2/5 成功），结论注明“无新闻” |
| 盲区 6–8（熊市延伸、同业联动、期权隐含波动） | 延后，触发条件写在 R1 设计“延后项” |
| “自己骗自己”清单 1、3、8 | 已执行：按月聚类标准误；每个结果文件写“约 50 个登记检验”；取不到数据的节点记 `data_missing` |

**产品入口与策略 v2 的不一致（已按第 9 项对齐）**
| # | 原不一致 | 处理 |
| --- | --- | --- |
| 1 | `plan-review` 在浮盈约 2R 以上时，要判断是否上移失效位 | 改为默认不上移，写明阶段 A 与 ⑦ 的证据；只有新事实削弱持有依据时才上移 |
| 2 | `trade-plan` 默认每笔风险 1% | 改为 0.3%（⑧）；用户给了预算照用 |
| 3 | 策略 v2 唯一的买入规则 S1a 没有对应的计划模板；混合止损与板块上限只在前瞻 A 账执行 | 新增 `earnings_follow` 模板与 `earnings_follow_levels` 工具；纸面结算加硬止损；Skill 核对同板块上限 |

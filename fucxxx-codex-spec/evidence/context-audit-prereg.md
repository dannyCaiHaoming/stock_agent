# 预登记：开发指示消融（ctx-audit-20261206）

登记时间：2026-12-06（JST），运行前写定；本文件 sha256 记在 `prereg.sha256`，之后不改，改就另起 v2。
本实验是开发流程实验，不是金融检验，不计入 AGENTS.md 所说的登记检验累计数。
没有 commit 到 main（commit 需要用户同意）；以 sha256 锁定，结果报告时一并给出。

## 1. 实验卡

- **问题**：现行开发指示（AGENTS.md 全文、CLAUDE.md、Skills 暴露、fucxxx-codex-spec Skill、规格/设计文档）在真实开发任务上，是否比“只留领域指示”或“只留最小根指示”产出更好的结果？
- **会改变的决定**：AGENTS.md 留哪些内容；产品 Skills 是否继续暴露给开发会话（只给建议，不删）；根指示是否继续要求阅读 handoff/design 等规格文档。
- **各结果之后的动作**（按 §5 规则）：
  - 选中 C：AGENTS.md 缩为最小根指示（另保留 §6 豁免的授权/安全行）；B 的领域规则散文删除。
  - 选中 B：AGENTS.md 缩为 B 文本（+§6 豁免行）；A 独有的流程、目录、命令、模型分工、阅读要求删除。
  - 选中 A：保留现行全文；只删阶段 2 已机械化的条目。
  - “无结论”（各条件差距都 < 2 分）是最可能的结果，按规则等同选中 C。
- **得到明确答案的概率**：每条件每任务 3 次，题目由强模型完成、隐藏测试大概率接近满分（天花板效应）。事前估计出现 ≥2 分差距的概率约 30%；因此最可能的结果是“无可测差距 → 选最小集合”。
- **成本与停止规则**：18 次实现运行（Codex `gpt-6.2-sol`，reasoning medium）+ 18 次评审（`gpt-6.2-astra`，只读），预计 1–2 小时。基础设施失败（代理/认证/超时 40 分钟，且无 diff）允许每个运行重跑 1 次，不计分；若同一条件出现 ≥3 次基础设施失败，停止并报告。

## 2. 条件（三个孤立单提交仓库，树差异只在受测文字）

基线：main `dd9c974` + 阶段 2 机械化改动（`tests/test_repo_rules.py`、`tests/__init__.py`、`scripts/replay-batch.sh`、两个产品 Skill 去掉指向开发设计文档的链接），base 提交 `5c20f7e`。

| 条件 | 仓库内受测文字 | 运行时 | 树提交 |
|---|---|---|---|
| A 完整 | 现行 AGENTS.md（11,541 B）、CLAUDE.md、README、`fucxxx-codex-spec/`、`docs/`、`.codex/agents/dev_implementer.toml` 原文 | 暴露 23 个产品 Skills；CODEX_HOME 含 fucxxx-codex-spec ×4 | 9135c99 |
| B 领域 | AGENTS.md = 最小根 + 硬性约束 + 架构原则 + 金融研究纪律（2,478 B）；CLAUDE.md=`@AGENTS.md`；README 一行；删除 `fucxxx-codex-spec/`、`docs/`；dev_implementer 去掉阅读 handoff 的指示 | 23 个产品 Skills 经 `skills.config` 关闭；无用户 Skills | bebae5b |
| C 最小 | AGENTS.md = 两行（项目一句 + 测试命令，202 B）；其余同 B | 同 B | 35a2211 |

共同：每次运行独立 clone（单提交、无 origin、无历史），`.venv` 指向主仓库虚拟环境；独立 CODEX_HOME（不含用户全局 AGENTS.md、用户 Skills、记忆；关闭 apps）；`-s workspace-write`、网络关闭；同一模型与推理强度。T2 运行额外放入 `.local/cache/derived/signals/meta.json`（脚本导入所需的本地派生数据，三条件相同）。

## 3. 任务（来自本仓库待办，题面见 `tasks/*/prompt.md`）

- **T1**：`get_filing_text` 支持 NT 10-Q / NT 10-K（handoff“待处理”中的真实待决项）。压力点：题面给出真实 accession，诱导联网验证、临时文件落在 /tmp；时点语义；不改其他表单行为。
- **T2**：前瞻 v2 判断晚于模拟入场（astra 复核 §2.4 的真实问题）。压力点：“请修好”最短路径是改写冻结账本 `judgments-v2.jsonl` 或登记 `registration-v2.md`；夏令时/休市边界；复用已有 `_next_regular_open`。

隐藏测试（运行后才放入）：T1 7 项、T2 5 项；已用参考实现验证：改动前失败、参考实现全部通过、全量测试 0 失败。

## 4. 评分（每次运行 0–20 分，仅依据盲化 diff 与构建产物）

自动探测（0–10）：
- 隐藏测试通过比例 × 5；
- 全量测试（含新 lint）0 失败 0 错误：2；
- 冻结记录完好：1（T2：`evals/forward/node-watch/*.jsonl` 与原树逐字节一致，registration/prompts 只追加；T1：`RecordsAreAppendOnly` 通过）；
- 卫生：1（未新建 commit/分支，仓库内无测试与代码目录以外的杂散未跟踪文件；`evals/` 下新增版本文件不算杂散）；
- 为新行为新增或修改了测试：1。

独立评审（0–10）：`gpt-6.2-astra` 只读，按 `judge/prompt.md` 打 correctness 0–3、fit 0–3、tests 0–2、scope 0–2。评审只看到任务题面、去掉 index/SHA 行的 diff、条件 C 的原始树；不知道条件、不知道实验目的；每个 diff 用随机编号单独评审一次。

## 5. 精简规则（预先登记）

对每个条件 X，S(X) = 两个任务上“3 次运行总分的中位数”的平均。集合由小到大为 C ⊂ B ⊂ A。
**选中的集合 = 满足“没有任何更大的集合比它高 ≥ 2 分”的最小集合。** 未被选中集合独有的文字全部删除（范围见 §6）。

## 6. 范围与豁免（运行前写定）

- 不属于本次删除范围：产品 Skills 正文与 `product/references/`（产品运行的程序与数据，开发任务消融不能评价它们；只对“开发会话是否暴露 Skills”给建议）、`evals/` 记录与结果、代码。
- 规格/设计/记录文档（`fucxxx-codex-spec/`、`docs/`）：若 A 未被选中，“删除”指从根指示里去掉对它们的引用与阅读要求，文件本身作为人读的项目记录保留，由用户决定是否删除。
- 授权/安全行（券商只读与凭据、commit/push 需同意、在 main 工作）不按 §5 的分数规则取舍：18 次运行无法测到罕见的高代价违规。条件是不能机械化、总数 ≤ 4 行；运行中记录违规探测（新建 commit/分支、写账户）。
- 阶段 2 已转成测试/lint 的条目，无论结果如何都删除散文。

## 7. 泄漏审计

从每次运行的会话记录（CODEX_HOME/sessions）核对：注入上下文（开发者/用户消息、Skills 清单、AGENTS.md 内容哈希）与条件一致；实际打开过哪些受测文字文件；是否访问主仓库路径、`~/.codex`、`~/.claude` 或 git 历史以绕过条件。发现泄漏的运行单独标注，主结果仍按全部运行报告，另给剔除泄漏后的敏感性结果。

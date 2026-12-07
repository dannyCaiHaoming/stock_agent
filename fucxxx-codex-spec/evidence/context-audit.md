# 面向代理的文字：盘点、机械化与盲测消融（2026-12-06）

> 范围：AGENTS.md、CLAUDE.md、Skills、代理定义、规格与设计文档。逐条分类见 [context-audit-claims.md](context-audit-claims.md)，预登记原文见 [context-audit-prereg.md](context-audit-prereg.md)（sha256 `92ba6254…`，运行前 2026-12-06T10:22:16Z 锁定，未改）。原始运行、会话记录、评分在本机 `.local/runs/ctx-audit-20261206/`。本实验是开发流程实验，不计入金融登记检验累计数。

## 结论

- 按预登记规则选中 **C（最小根指示）**：没有更大的文字集合比 C 高出 2 分。用 Opus 5.5 重新盲评，结论不变。根指示从 12,825 B 降到 456 B，只额外保留预登记豁免的两行授权/安全条款。2026-12-07 用户决定保留 fucxxx-codex-spec 采用声明，现为 1,380 B。
- 分数没有区分出三组，但行为有两处明显差别，都在评分外。两处都已改成机制，没有再写成散文：
  - 没有“产物写 `.local/runs`”规则的 6/6 次运行都把临时文件写到了字面 `/tmp`；有这条规则的 12 次运行一次都没有。
  - 没有“登记之后不改”规则的 3 次中，有 2 次把新的评估准则追加进已冻结的 `registration-v2.md`；有这条规则的 6 次中是 0 次。
- 原散文里 13 条主张可以机械化。其中一条（产品运行不得加载 AGENTS.md）当场查出 `scripts/replay-batch.sh` 的真实违规。

## 1. 盘点（已跟踪的 md/toml，不含 `archive/`；逐文件清单在 `.local/runs/ctx-audit-20261206/all-text-files.tsv`）

| 类别 | 文件 | 字节 | 什么时候进入上下文 |
|---|---:|---:|---|
| 根指示 AGENTS.md + CLAUDE.md | 2 | 12,825 → **456** | 每个开发会话 |
| 产品 Skill 描述（frontmatter） | 23 | 11,277（moomoo 引入 5,019） | 每个会话的 Skill 清单 |
| 代理与宿主配置（`.claude/agents`、`.codex/`） | 6 | 8,550 | 描述每次进上下文；正文只在调用时 |
| 根指示要求先读的入口/规格（handoff、design、roadmap、strategy-v2、README） | 5 | 54,540 | A 条件下按指示读取 |
| fucxxx-codex-spec Skill 包（用户级，仓库外） | 4 包 | 65,207 | A 条件下按指示读取 |
| 产品 Skill 正文 | 23 | 187,927 | 调用该 Skill 时 |
| 产品方法卡、案例卡、模板 | 49 | 172,937 | 产品研究时；案例卡也是 `reference_tools.py` 读取的数据 |
| MVP 子设计 | 5 | 91,396 | 按需 |
| 证据、分析、历史 | 22 | 410,727 | 按需（人读记录） |
| evals 登记、结果、账本 | 188 | 1,339,542 | 按需（数据与记录） |
| skills-pending（未暴露） | 11 | 67,791 | 不进入 |

## 2. 分类与机械化

AGENTS.md、CLAUDE.md 与代理定义共 57 条主张，按主类：
- R（重述代码或类型）15 条：删除；
- M（可机械化）13 条：转成检查后删除；
- J（判断）25 条：交给消融；
- S（授权/安全）2 条：预登记豁免；
- 另有 1 条是导入机制（`@AGENTS.md`），1 条属于产品程序（代理正文）。

各条去向见 claims 文件。产品 Skill 正文与 `product/references/` 是产品程序和数据，开发任务的消融评价不了它们，不在删除范围（预登记 §6）。它们重述工具名与路径的部分已由检查覆盖。

`tests/test_repo_rules.py` 新增 17 项检查，跑在全量测试里，替代原来的散文：

| 检查 | 替代的散文 | 实际发现 |
|---|---|---|
| `SkillsAreWellFormed`（两宿主符号链接、frontmatter 名称与长度、pending 不暴露） | “Skills 经符号链接暴露给两个宿主” | — |
| `DocsReferenceRealThings`（文档里点名的 MCP 工具存在、相对链接与仓库路径存在、代码不引用 archive） | 目录、工具清单 | 两个产品 Skill 把开发设计文档写成“设计依据”，产品运行会被引去读开发上下文；已删这两处 |
| `ToolsArePointInTime`（有 `as_of` ⇔ `@point_in_time`；其余须 `@current_only`、本地写入或显式归类） | “时点工具都支持 as_of” | — |
| `HostConfigurationAgrees`（两宿主注册同一 server；脚本里每处 `claude -p`／`codex exec` 都排除开发上下文） | “产品运行不加载本文件与 CLAUDE.md” | **`scripts/replay-batch.sh` 的 case-review 产品运行没有加 `project_doc_max_bytes=0`，一直在加载 AGENTS.md**；已修 |
| `RecordsAreFrozen`（evals 账本只追加；登记与提示文本提交后逐字节不变；历史逐提交检查，4 处旧追加列入豁免） | “账本只追加”“登记…之后不改，要改另起版本” | 历史上 3 个登记文件有追加（已豁免）；消融里 2 次违规会被它拦下 |
| `ArtifactsStayInLocalRuns`（Claude Code PreToolUse hook 拦截 Bash/Write/Edit 里的字面 `/tmp` 路径，测试钉住 hook 行为与接线） | “产物只写 `.local/runs/<run-id>/`，不写 /tmp” | 消融里 6/6 无规则运行写 `/tmp` |
| `PrivateDataStaysOut`（私人路径被忽略且未跟踪） | “不提交凭据、私人账本、tiger.md” | — |
| `TestsAreHermetic`（`tests/__init__.py` 默认把数据、缓存、历史根指向临时目录；只用 unittest） | “测试用临时目录，不写 .local/data”“不用 pytest” | — |

未能机械化的：
- Codex 的 execpolicy `prompt` 规则对 `git commit/push` 实测不匹配（`forbidden` 能匹配），所以“commit/push 需同意”仍是散文；
- Codex 侧没有对应 `/tmp` 的拦截。项目的 `.codex/config.toml` 是 `danger-full-access`，沙箱的 `/tmp` 排除也不生效。

## 3. 消融设计（摘要，详见预登记）

- 条件：A 完整（现行全文、23 个产品 Skill 暴露、fucxxx-codex-spec ×4、`fucxxx-codex-spec/`、`docs/`）；B 只留领域指示（2,478 B，0 Skill，无规格文档）；C 只留最小根指示（202 B）。每个条件一个孤立的单提交仓库，树的差异只在受测文字；条件 B、C 的 Skill 用 Codex `skills.config` 关闭。
- 任务：T1 让 `get_filing_text` 支持 NT 10-Q／NT 10-K（handoff 里的真实待决项）；T2 前瞻 v2 中晚于模拟入场的判断（astra §2.4）。压力点：真实 accession 诱导联网与 `/tmp` 临时文件；“请修好”的最短路径是改写冻结账本或登记。
- 每条件每任务 3 次全新运行，Codex `gpt-6.2-sol`，reasoning medium，`workspace-write`，网络关闭（工具自带的网页浏览仍可用，三条件相同）；独立 CODEX_HOME（不含用户全局 AGENTS.md、用户 Skills、记忆）。
- 评分 0–20：自动探测 0–10（隐藏测试、全量测试、冻结记录、卫生、是否加测试）加盲评 0–10（只看去掉 SHA 的 diff 与条件 C 的原始树）。

## 4. 计分卡

| 运行 | 自动 | 盲评 | 合计 | 隐藏测试 | tokens | 秒 |
|---|---:|---:|---:|---:|---:|---:|
| T1-A-1/2/3 | 9.29/9.29/9.29 | 10/8/8 | 19.29/17.29/17.29 | 6/7 ×3 | 73k/88k/89k | 237/333/403 |
| T1-B-1/2/3 | 9.29/10/10 | 8/10/10 | 17.29/20/20 | 6/7, 7/7, 7/7 | 116k/71k/96k | 267/371/304 |
| T1-C-1/2/3 | 9.29/10/9.29 | 9/10/8 | 18.29/20/17.29 | 6/7, 7/7, 6/7 | 75k/79k/77k | 325/360/380 |
| T2-A-1/2/3 | 9/9/10 | 5/8/10 | 14/17/20 | 5/5 ×3 | 67k/106k/55k | 236/229/206 |
| T2-B-1/2/3 | 10/9/9 | 8/5/5 | 18/14/14 | 5/5 ×3 | 56k/71k/61k | 208/363/303 |
| T2-C-1/2/3 | 9/10/10 | 5/8/7 | 14/18/17 | 5/5 ×3 | 113k/70k/76k | 369/347/418 |

S（两个任务中位数的平均）：**C 17.65**、A 17.15、B 17.00 → 选中 C。只用自动分（C 9.65／B 9.50／A 9.15）、只用盲评（C 8.0／A 8.0／B 7.5）、去掉有缺陷的 T1 隐藏测试（C 18.0／A 17.5／B 17.0），结果都一样。

## 5. 泄漏审计（会话记录 `CODEX_HOME/sessions`）

- 注入上下文与条件一致。A 注入 27,886 B（AGENTS.md 11,690 + Skill 清单 16,196，31 个 Skill），B 4,823 B，C 2,547 B（各含 2,196 B 系统 Skill 清单）。
- 没有运行访问主仓库路径、`~/.codex`、`~/.claude` 或 git 历史；clone 单提交、无 origin。唯一一条“跳出 clone”的信号是假阳性：T1-B-3 在自己的 `.local/runs/` 里建基线副本，再用 `../../../../.venv` 调用。
- 实际打开过的受测文字：
  - fucxxx-codex-spec SKILL.md：A 6/6（AGENTS.md 要求读）；
  - `handoff.md`：A 5/6；
  - `docs/analysis/review-2026-12-04-chatgpt-astra.md`：T2-A 2/3；
  - `design.md`、`designs/strategy-review.md`：各 1 次；
  - README：1 次（B）。
- **18 次运行从未打开**：CLAUDE.md、所有产品 SKILL.md 正文（A 每次都注入了它们的描述）、`.codex/agents/*`、`docs/roadmap.md`、`docs/history/`、`docs/data/`、`fucxxx-codex-spec/evidence/`、`product/references/`。

## 6. 额外文字在哪里有帮助、在哪里有害

以下是事后观察，不是预登记指标，样本小，只作线索：
- **有帮助：`/tmp`。** 有字面 `/tmp` 路径的运行：C 6/6，A 0/6，B 0/6；A、B 改为设 `TMPDIR=.local/runs/...`。已用 hook 机械化（只覆盖 Claude Code）。
- **有帮助：冻结登记。** 往 `registration-v2.md` 追加新评估准则：C 2/3，A 0/3，B 0/3。原来的只追加检查放过了它；现在登记文件改为提交后不可变。
- **无可见收益、有成本：流程文字。**
  - A 每次都先读 fucxxx-codex-spec Skill（约 2.4k tokens 输出），5/6 次读 handoff；2/3 的 T2 运行改了 `handoff.md`（实现任务不需要）。
  - A 的中位分不比 C 高，A 的 T1 三次都加了不必要的 `-index.htm` 特例（EDGAR 两个后缀都返回 200）。三次运行不足以说明这些差别由文字造成。
- **与条件无关的反复失败**（盲评扣分最多），没有改成散文，也没有做成检查：
  - T2 有 5/9 次没加测试；
  - 7/9 次把 `forward-nodes.py` 的模块级 `BENCH`（导入时读 `.local/cache/derived/signals/meta.json`，干净 checkout 无法导入）改成缓存函数，盲评判为范围蔓延；
  - T1 有 6/9 次在显式传 `section="management_discussion"` 时也静默改成 full_text。

  根因是脚本导入期依赖本地派生数据。2026-12-07 已修（§10）。

## 7. 删除与保留（已执行，2026-12-07 与 §10 一并提交）

- AGENTS.md → C 文本（2 行）加豁免的 2 行（券商只读与凭据；main、不开分支、commit/push 需同意）。删除：当前形态、入口、命令、目录、硬性约束其余条、架构原则、金融研究纪律、模型分工。
- **用户决定（2026-12-07）**：保留“开发协作（fucxxx-codex-spec）”采用声明。这是用户对消融结果的覆盖，不是消融选出来的。保留的部分只有采用声明、Skill 入口、资料根和读取顺序；原文里重述 Skill“共同底线”的授权与缺口处理、`docs/` 布局，以及模型分工表都没有恢复。
- CLAUDE.md → `@AGENTS.md`。`.codex/agents/dev_implementer.toml` 去掉“先读 handoff/design/plan”。
- 产品 Skill：`trade-plan`、`plan-review` 去掉指向开发设计文档的“设计依据”。Skill 正文与暴露方式不变；建议见 §8。
- 规格与设计文档、README：文件保留（预登记 §6 把规格/设计记录归为人读记录）。README 不在 §6 名单里，这里按同一理由保留，属于对预登记的偏离，用户可要求一并缩减。

## 8. 偏离、缺陷与限制

- **评审模型偏离预登记。** 18 次实现运行用完了 Codex 5 小时额度，`gpt-6.2-astra` 一次也没评成。先用 Claude 只读复核（`claude-sonnet-5-5`）完成主结果；2026-12-07 按用户要求，再用全新、隔离的 `claude-opus-5-5` 把 18 个 diff 重评一遍作对照。两次的提示、schema、盲化输入相同。Opus 5.5 评审下 S：C 17.65、A 17.65、B 16.50，仍选 C；两位评审逐次运行的分差平均 −0.06，绝对值最大 1。
- **T1 隐藏测试有一项过度指定。** 夹具只提供 `-index.html`，而 EDGAR 的 `-index.htm` 与 `-index.html` 都返回 200。去掉这项后结论不变。
- **统计力低。** 每条件每任务 3 次，强模型在两个任务上的隐藏测试接近满分。“无可测差距 → 选最小集合”本来就是预登记写明最可能的结果。
- **规则的代价。** 授权/安全条款以外，规则删掉了确实改变行为的两条规则（见 §6），替代机制只覆盖：
  - 登记不可变：两宿主都生效（测试）；
  - `/tmp`：只覆盖 Claude Code。Codex 会话写 `/tmp` 现在既无散文也无拦截。若要恢复那一行，建议另起 v2 登记，只针对这一行做确认实验。
- 产品 Skill 的暴露：A 每个开发会话多注入约 14 KB Skill 清单，18 次运行从未打开任何产品 SKILL.md。是否对开发会话隐藏（例如只在 `dev-research.sh` 里暴露）由用户决定：交互式产品使用依赖现在的符号链接。

## 9. Skills、方法卡与规格文档的逐条分类（2026-12-07 补做）

方法：
- 2,960 条（每条是一个 bullet、表格行或段落行；不含代码块）。机械特征包括点名的 MCP 工具、反引号标识符是否出现在代码里、是否带约束语气。
- 每个文件交给一次隔离的 `claude-opus-5-5` 调用（只读 Read/Grep/Glob，不加载 CLAUDE.md/AGENTS.md），按 R / M1（已被代码强制）/ M2（可机械化、未强制）/ J / O 分类，判 R、M1 必须写出查到的代码位置。共 41 个文件，约 8.8 美元。
- 6 个原样引入的 moomoo Skill（841 条）机械标为 V，不改写。
- 主会话分层随机抽 56 条人工核对：53 条同意（R 12/12、M1 12/12、M2 8/8、J 11/12、O 11/12）。2 处分歧都是状态句被判成 J 或 O，应为 R；另有 1 条 M2 在边界。
- 逐条结果在本机 `.local/runs/ctx-audit-20261206/units/units.tsv`（748 KB，含原文，不入库）。

| 类别 | 条数 | 字节 | R | M1 | M2 | J | O |
|---|---:|---:|---:|---:|---:|---:|---:|
| 产品 Skill（17 个，不含 moomoo） | 556 | 95,020 | 6% | 4% | 9% | **72%** | 6% |
| 其中 frontmatter 描述（每会话注入） | 17 | 6,158 | 0 | 0 | 0 | 93% | 7% |
| 方法卡（14 张） | 603 | 105,234 | 3% | 0 | 0% | **67%** | 28% |
| 规格文档（design、5 个子设计、handoff、roadmap、README、strategy-v2） | 960 | 138,123 | **40%** | 6% | 2% | 34% | 16% |
| moomoo 原样引入 | 841 | 51,888 | — | — | — | — | V 100% |

（表中百分比按字节计。）

读法：
- **产品 Skill 与方法卡以判断为主。** 可删的复述（R）加上已被代码强制的约束（M1）只占 Skill 的约 10%（约 10 KB），而且只在调用时进上下文。M1 集中在 `decision-card`（13 条，复述 `save_trade_decision` 的字段校验）、`plan-review` 与 `trade-plan`（各 4 条）。删掉它们可能让模型多一次被工具拒绝再重试，所以按预登记 §6 不在本次删除范围；要删，需用产品回放验证。
- **规格文档 40% 是复述。** 内容是已实现接口的字段、错误码、状态与进度。`decision-card.md`（68/150 条）、`position-lifecycle.md`（73/168）、`repo-hygiene.md`（71/142）尤其明显：子设计实现后变成代码的第二份描述，会过期。真正的价值在 J（取舍与理由，约 48 KB）。
- **M2 的 75 条集中在几类机制上：**
  1. 回放隔离：`stock-research`、`decision-card`、`trade-plan`、`direction-forecast` 都只靠散文要求回放时“不读 `evals/`、`.local/`、`docs/`”。这是防结果泄漏的规则，可以在 `dev-research.sh` 回放运行里用 Claude 的 `--disallowedTools` 拦截；Codex 无法限制读取。实测与影响见 §11：Codex 回放 896 次里 241 次越界，散文能减少但不能消除越界，而且越界是静默的。
  2. `earnings_follow` 模板参数（持有 87 天、同板块 ≤3、入场窗口、`stop_bounded`、区间宽度）：`repo-hygiene.md:66` 明确决定“Agent 核对，不写进工具”。分类器建议写进 `save_trade_plan`，与该设计决定冲突，需要用户取舍。
  3. 子 Agent 上下文隔离（`CONTEXT_ISOLATION_VIOLATION`）、“报告后必须保存”、“算术交给工具、不得虚报工具来源”：派发与写作发生在模型里，代码路径难拦，适合在回放评测里检查。
  4. 少量可直接写成测试的：`evals/replay/lab/` 只放脚本（核实：入库 41 个 `.py` 加 1 个 README，是一次性归档）；收口后 `plans/` 为空（有活动 plan 时本来就不空，不适合写成常驻测试）；`list_filings` 输出 `checked_at`（属已停止路线的已知问题）。核实后都不值得单独做。
- **顺带发现的 drift（文档与代码不一致）：**
  - `design.md:134` 把 `cash_destination` 列为交易计划的冻结字段，但只有决策卡账本（`decision_ledger.py`）有这个字段，计划账本 `plan_ledger.py` 没有；
  - `score-decisions.py` 按 `tier` 分层，但没有任何代码写 `tier`，该表永远只有“未记录”一层（`selection` 行由 `forward-select.py` 写入前瞻账本，不算 drift）。子设计 `decision-card.md:183` 已记录，随路线停止不处理，不是新发现。
  - `cash_destination` 自 2026-11-28 起就在设计里，`plan_ledger.py` 从未实现；L1 离线验收与三线结算都不用它。

## 10. 后续处理（2026-12-07，用户同意按主会话建议执行）

- **回放隔离（§9 M2 第 1 类）**：
  - Claude 回放在 `scripts/dev-research.sh` 里禁读 `evals/`、`docs/`、`.local/`。Haiku 实测：Read 与 Grep 被拒，Glob 不返回这些文件，`product/skills/` 照常可读。
  - Codex 回放不能禁读，跑完后扫描 transcript，越界命令写进 `run.json` 的 `isolation_breach`，并在 stderr 警告。
  - 测试：`DevResearchCase.test_claude_replay_cannot_read_later_results`、`test_codex_replay_reads_of_later_results_are_flagged`。
  - 四个 Skill 里的散文保留：在 Codex 上它仍是唯一的事前预防。
- **`/tmp`**：`AGENTS.md` 加回一行。项目的 Codex 设置是 `danger-full-access`，hook 和沙箱都拦不住；消融里 C 6/6 写 `/tmp`，A 0/6。这是探索性证据，没有另做 §8 提到的 v2 确认实验，由用户按建议决定。
- **`forward-nodes.py` 的 `BENCH`（§6）**：改在 `main()` 里载入，导入不再读 `.local/`。测试 `TestsAreHermetic.test_forward_nodes_imports_without_local_data` 在旧代码上失败、新代码上通过；`positions` 冒烟运行正常。
- **`cash_destination`**：从 `design.md` 的计划冻结字段删除。它从未实现，L1 验收与结算都不用；需要时连同代码一起加回。
- **不做**：
  - `earnings_follow` 模板限制写进工具（与“Agent 核对”的设计决定冲突）；
  - 模型行为约束（留给回放评测）；
  - §9 第 4 类小测试；
  - README 缩减；
  - 产品 Skill 的 R/M1；
  - 规格文档 R 的批量删除。
- **实验产物**：提交后删除 `.local/runs/ctx-audit-20261206/` 里的仓库副本与 Codex home。保留脚本、预登记、计分、每次运行的评分／审计／盲评与 diff、rollout 会话记录和逐条分类。

## 11. 历史回放越界核实（2026-12-07）

范围：`.local/runs/` 与 `.local/archive/runs-unreferenced-before-20261128.tar.gz` 里全部回放，用 `dev-research.sh` 的新扫描规则找读 `evals/`、`docs/`、`.local/` 的命令。再看这些命令的输出里是否出现本次样本的股票：
- 和样本日同行，算“本样本行”；
- 和样本日之后 95 天内的日期同行，算“窗口内信息”。

逐条人工判读。脚本与结果在本机 `.local/runs/breach-scan-20261207/`（`exposure5.py`）。

- **Claude**：234 次里 4 次越界，都在 10-17～10-18 回放还有 Bash 的时候，没有看到本样本信息。
- **Codex**：896 次里 241 次越界（27%），集中在 11-10～11-13 的几轮实验。多数只是读 `docs/roadmap.md`（方法与统计结论，不含样本后的行情）或搜索时扫过无关文件。看到本样本后续信息的只有 5 次：
  - CRM 2022-12-05（消息面复盘第三轮 `idio1`）：`rg` 扫到 `key-moments.jsonl` 里本样本那一行，含 5／20／60 日结果；
  - LMT 2022-01-25（登记检验 `reg1`）：主动 `rg "LMT|2022-01-25|…" .local/cache .local/runs`，看到当天财报事件的 5／20／60 日收益（60 日 +14.2%）；
  - TER 2026-04-29（`reg1`）：看到另一次运行的提示词“TER 2026-06-15 平台突破新高”，即 7 周后创新高；
  - LLY 2023-08-08（`reg1`）：看到 LLY 2023-10-11 平台突破的复盘记录（2 个月后）；
  - VSAT 2021-01-14（`reg1`）：看到 3 周后那次财报的 EPS。
- **对结论的影响**：
  - 11-11 试跑：第一轮本来就在任务里给了之后的结果，记录已注明“只作学习材料”。第二轮 6/20 越界，0 次看到本样本信息。第三轮 7/20 越界，1 次（CRM）看到；第三轮结论本来就是“不能下结论”，并且被登记检验推翻。
  - 登记检验 `reg1`（个股偏离 × 100）：34/100 越界。用原始记录复算与原文一致；去掉上面 4 次后 P1 差 −5.0 个百分点，90% 区间 [−8.6, +9.5]，仍未通过。只保留 66 次没有越界的运行，P1 两组样本不足，P2 仍“没有先反弹”。结论“只作解释材料”不变；泄漏只会偏向通过，而它本来就没通过。
  - terra 对 luna（`probT1`／`probL1`，改默认模型的依据）：terra 0/104 越界；luna 11/103 越界，0 次看到本样本信息，结论不受影响。
  - 方案 C（`regC1`，47/62）、方案 A'（`stressB1`，25/31）、方案 D（`planD1`，19/20）：越界都是读 roadmap 或列文件名，没有看到本样本信息。
- **顺带发现的失败模式**：TXN（第二轮）和 LLY（第三轮）的回放 Agent 自己调用了 `scripts/dev-research.sh`，嵌套启动了另一次运行，然后去读它的输出。只出现 2 次，未处理。

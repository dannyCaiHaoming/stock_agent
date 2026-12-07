> 结果（2026-12-06）：消融按预登记 §5 选中 C。下表“消融 A 独有”“消融 B”的条目全部从根指示删除；S 类按 §6 豁免保留；M 类已转成 `tests/test_repo_rules.py` 的检查。详见 [context-audit.md](context-audit.md)。

# AGENTS.md / CLAUDE.md / 代理定义：逐条主张分类（2026-12-06）

类别：**R** 重述程式码或型別（刪除）· **M** 可機械化（已轉成檢查後刪除，括號內為檢查）· **J** 無法化約的判斷（保留候選，交給消融決定）· **S** 授權/安全（預登記 §6 豁免）

## AGENTS.md（11,541 B）

| # | 主张（缩写） | 类 | 去向 |
|---|---|---|---|
| 1 | 只提供研究建议的 Agent Package；宿主负责研究编排、Python 只做数据/计算/校验/持久化 | J（前半 R：README 已写） | 并入“架构原则” |
| 2 | 当前形态：交易计划生命周期顾问…纸面、普通股多头 | R（design.md §0、README） | 删除 |
| 3 | 入口：handoff / design / roadmap / strategy-v2 | R（README 文档地图） | 删除；是否保留阅读要求由消融决定 |
| 4 | 中文沟通，标识符保留英文 | J（偏好） | 消融 A 独有 |
| 5 | Python ≥ 3.11、`.venv/bin/python`、extras `live`/`server` | R（pyproject.toml） | 只留 `.venv/bin/python` 一词进最小根 |
| 6 | 全量测试命令，必须 0 失败 0 错误 | J（门槛）+ R（pyproject `[tool.unittest]`） | 最小根 |
| 7 | 仓库不用 pytest | M（`TestsAreHermetic.test_suite_is_unittest_only`） | 删除 |
| 8 | 单个模块的命令 | R（unittest 用法） | 删除 |
| 9 | dev-research.sh 模式、默认模型、模型依据 | R（脚本头部 usage） | 删除 |
| 10 | 调试与批量回放优先用 Codex，Claude 额度留给交互 | J（预算偏好；用户记忆已有） | 消融 A 独有 |
| 11 | 产品运行不加载本文件与 CLAUDE.md | M（`HostConfigurationAgrees.test_product_runs_never_load_dev_context`；当场抓到 `replay-batch.sh` 违规并修复） | 删除 |
| 12 | score-plans / forward-nodes daily 命令 | R（脚本 docstring） | 删除 |
| 13 | MCP server 路径，注册在 `.mcp.json` 与 `.codex/config.toml` | M（`test_both_hosts_register_the_same_server`） | 删除 |
| 14 | 目录：Skills 经两个符号链接暴露 | M（`test_both_hosts_link_to_product_skills`） | 删除 |
| 15 | 目录：各 Skill 的用途清单 | R（Skill 描述每次都注入上下文） | 删除 |
| 16 | moomoo Skills 原样引入、只作参考 | R（`product/vendor/moomoo-skills.md`） | 删除 |
| 17 | skills-pending 不暴露 | M（`test_pending_skills_are_not_exposed`） | 删除 |
| 18 | advocate/skeptic 定义位置；主线程是 CIO；不用于开发 | R（代理描述已注入）+ J（不用于开发） | 消融 A 独有 |
| 19 | references 内容；统计按当时已知；事件表由 build 脚本生成 | R（`reference_tools.py` docstring、MCP 工具描述） | 删除 |
| 20 | MCP 模块清单 | R（目录树） | 删除 |
| 21 | 时点工具都支持 `as_of` | M（`ToolsArePointInTime`：`as_of` ⇔ `@point_in_time`，其余须 `@current_only` 或显式归类） | 删除 |
| 22 | deterministic / 暂缓模块 / evals / archive 目录说明 | R（目录树、design.md） | 删除 |
| 23 | archive 只读、不被代码引用 | M（`test_archive_is_not_referenced_by_code`） | 删除 |
| 24 | `.local/` 布局（data/cache/runs） | R（`settings.py` docstring） | 删除；“产物写 runs/<run-id>”见 27 |
| 25 | 券商永久只读；凭据与完整账户号不进仓库/上下文/网页 | S（代码层已由 `test_tiger_readonly_adapter` 覆盖；Agent 行为层不可测） | 豁免保留 1 行 |
| 26 | 不提交凭据、私人账本、tiger.md、私人会话 | M（`PrivateDataStaysOut`） | 删除 |
| 27 | 产物只写 `.local/runs/<run-id>/`，不写 /tmp 或主目录 | J（Agent 行为，测试抓不到） | 消融 B |
| 28 | 测试用临时目录，不写 `.local/data` 或 `evals/` | M（`tests/__init__.py` 默认把数据/缓存/历史根指向临时目录 + `test_package_points_data_roots_away_from_the_repo`） | 删除 |
| 29 | 承载事实的数据保留 source_id / as_of / retrieved_at | J（新数据代码的设计不变量；MCP server instructions 已对模型声明） | 消融 B |
| 30 | 账本只追加；新模式另开文件 | M（`RecordsAreAppendOnly`：35 个 evals 记录逐提交与工作区只追加） | 删除 |
| 31 | 登记、提示、判据运行前提交，之后不改；要改另起版本 | M（同上，“之后不改”）+ J（“运行前提交”） | 消融 B |
| 32–34 | 架构原则：不自建控制层；不把主观判断编码成规则；最小改动 | J | 消融 B |
| 35–43 | 金融研究纪律 1–9（实验卡、时点与成交、记忆泄漏、多重检验、公平对照与成本、先归因、不机械买卖、信息范围、如实） | J（其中“每边 10bp”“下一开盘成交”在 `plan_math.py` 已有常量与实现，属 R） | 消融 B |
| 44 | fucxxx-codex-spec：Skill 入口路径、资料根布局、docs 布局 | R（Skill 自己定义） | 消融 A 独有 |
| 45 | 开发状态以 handoff + git 为准；读取顺序 | J（流程） | 消融 A 独有 |
| 46 | 只读任务只报告；缺口处理 | R（Skill“共同底线”） | 消融 A 独有 |
| 47 | 在 main 上工作，不开分支；commit、push 各自需要同意 | S（Codex execpolicy 的 `prompt` 规则实测不匹配，未能机械化） | 豁免保留 1 行 |
| 48 | 模型分工表与换主会话规则 | J（用户 11-22 决定；用户记忆已有） | 消融 A 独有 |

## CLAUDE.md（1,284 B）

| # | 主张 | 类 | 去向 |
|---|---|---|---|
| C1 | `@AGENTS.md` 导入 | — | 保留（机制） |
| C2 | 规则只写 AGENTS.md；自动记忆只记偏好 | J | 消融 A 独有 |
| C3 | 产品实跑走 dev-research.sh（排除 CLAUDE/AGENTS、关自动记忆） | M（#11 的 lint） | 删除 |
| C4 | 开发会话直接调用产品 Skills 要说明受开发上下文影响 | J | 消融 A 独有 |
| C5 | 派 Sonnet 子会话要写明可写文件与测试命令 | J | 消融 A 独有 |
| C6 | advocate/skeptic 只用于产品研究 | J（同 #18） | 消融 A 独有 |

## 代理定义

| 文件 | 主张 | 类 |
|---|---|---|
| `.claude/agents/{advocate,skeptic}.md` 工具清单 | 列出可用 MCP 工具 | M（`test_named_mcp_tools_exist`） |
| 同上正文 | 产品研究角色、上下文隔离 | 产品程序，不在本次删除范围 |
| `.codex/agents/dev_implementer.toml` | 先读 handoff/design/plan；只写分派文件；如实报告；产物写 runs | J（流程）；消融 A 独有 |

# 开发入口

只提供研究建议的美股研究 Agent Package。用仓库内 `.venv/bin/python`；全量测试 `.venv/bin/python -m unittest discover -s tests -t .`，必须 0 失败、0 错误。

- 券商接入永久只读：不下单、改单、撤单、转账，不做任何账户写入；凭据与完整账户号不进仓库、Agent 上下文或网页。
- 在 main 上工作，不开分支；commit、push 各自需要用户同意。
- 运行产物只放 `.local/runs/<run-id>/`，不写 /tmp 或家目录。

## 开发协作（fucxxx-codex-spec）

本项目采用 fucxxx-codex-spec。涉及设计、计划、实施、复核、恢复或收口时，即使用户没点名，也用该 Skill 分流；小修改只核对约束、修改、验证，普通问答直接回答。

- 多模型分工与审计协议见 [docs/workflow/multi-model-dev.md](docs/workflow/multi-model-dev.md)：审计按 Codex `gpt-6.3-astra`（medium）→ Claude Opus 5.5 独立子 Agent（high）→ Gemini `gemini-4-neon`（high）的顺序，前一个不可用才换下一个；每个设计或实现至多两轮审计。

- Skill 入口：Claude Code `~/.claude/skills/fucxxx-codex-spec/SKILL.md`，Codex `~/.codex/skills/fucxxx-codex-spec/SKILL.md`；阶段能力 `fucxxx-codex-spec-init`、`-design`、`-plan` 在同一包根。
- 项目资料根 `fucxxx-codex-spec/`：`design.md` 总设计，`designs/` 子设计，`plans/` 活动 plan（结束即移除），`evidence/` 证据，`handoff.md` 开发状态。
- 开发状态以 `handoff.md` 和实际 git 状态为准（`.handoff/` 是旧插件快照，只作参考）。开始相关工作时先读 Skill 所需内容，再按任务选读 handoff、相关 design 和活动 plan；阶段、范围、基线变化或上下文压缩后回读。

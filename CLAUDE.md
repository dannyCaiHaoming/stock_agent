# Claude Code 开发入口

@AGENTS.md

## Claude Code 专用

- 项目规则只写在 AGENTS.md，两个宿主共用；本文件只放 Claude Code 特有的事。自动记忆只记个人偏好与纠正，不记项目规则。
- 产品实跑优先走 `scripts/dev-research.sh claude …`。它会排除 CLAUDE.md、AGENTS.md，并关闭自动记忆，保证开发规则与研究结论不进入产品运行。在开发会话里直接调用产品 Skills 时，要说明结果受到开发上下文影响。
- 开发实现派给 Sonnet 子会话时，在派单里写明只可写的文件与测试命令；`advocate`、`skeptic` 两个子 Agent 只用于产品研究。

<!--
维护说明（HTML 注释在载入上下文时会被去掉，不占 token）：
- 2026-12-04 移除了 context-handoff 插件写入的“Session Learnings”块。该插件 2026-11-21 之后没有再运行，块内的决定停在已停止的 Decision-First，并且在 AGENTS.md 里重复了一份。仍然有效的条目已并入 AGENTS.md 的“硬性约束”“金融研究纪律”“开发协作”。
- 官方建议：单个文件控制在 200 行以内；定期运行 `/doctor prompt-audit` 查找过期或互相冲突的指令；必须强制的约束用 hook 或代码白名单，不只靠文字。
-->

# Harness 冻结清单

- `rules-v1.json`：规则清单（门槛参数 `evals/harness/gate-v1.json` 与审计时的设计快照 `evals/harness/rules/`），astra 规则审计 `APPROVE` 后由 `scripts/harness.py freeze-rules` 写入；写入前不得运行真实数据评估。
- `impl-v1.json`：实现清单（`product/harness/` 全部模块、语义依赖、CLI、Researcher 权限、开发池面板指纹、股票池文件），MVP 1 验收与实现审计后由 `freeze-impl` 写入。
- 每份清单的外部审计记录在 `evals/harness/audits/`，记录批准的清单 SHA-256 与审计报告哈希；改动任何文件须另起 `harness-gate-v2`。设计：`fucxxx-codex-spec/designs/harness-core.md` §3.1。

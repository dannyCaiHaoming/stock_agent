# 策略研究线实验脚本快照

用途：策略研究线（2026-12-01 至 12-03）各检验的产生代码快照，2026-12-04 从 `.local/runs/<目录>/` 原样复制，只含 `*.py`、`*.sh`，不含数据与输出。

| 目录 | 结果与登记 |
| --- | --- |
| `strategy-skeleton`、`strategy-b`、`market-nodes`、`s1a-fair`、`hold-breakdown`、`hold-earnings`、`breakdown-cause`、`winner-management`、`portfolio-risk`、`memory-probe-h1`、`node-2026h2` | `evals/replay/<同名目录>/` 下的 `registration*.md`、`results*.md` |
| `memory-probe` | 2026 下半年记忆测试，见 `evals/replay/node-2026h2/registration.md` |
| `anon-step0`、`anon-step0b` | `evals/replay/anon-backtest/` |
| `node-watch` | 前瞻节点清单与熔断测试，见 `evals/forward/node-watch/` 与 `docs/analysis/strategy-review-2026-12-03.md` |

重跑：脚本内路径按 `.local/runs/<目录>/` 与绝对仓库路径写，重跑前把脚本复制回 `.local/runs/<目录>/`，从仓库根运行；依赖 `.venv` 与本地 `.local/cache/` 缓存，多数不联网。部分脚本调用模型，运行前先看对应登记。

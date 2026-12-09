# MVP 5 每日交易清单 验收证据

依据：[designs/harness-daily.md](../designs/harness-daily.md) §3（第 2.1 版）。
状态：**完成**——门槛 v1 的可信截面下零晋级，真实清单为空；有晋级时的机械链路由合成夹具与真实引擎记录证明。
更新时间：2026-12-10（JST）

## 1. 设计审计
- 第 1 版（astra，`.local/runs/astra-harness-mvp5-design/astra-audit.md`）：REVISE，5 个 Blocker（晋级未绑定实际官方账、降级可删、日记录不足以区分 EXIT／HOLD、股数口径混用、核对与对账允许“有来源但内容错误”）→ 第 2 版。
- 第 2 版确认（`-r2/`）：REVISE，2 项关闭、3 项部分解决、2 个新 Blocker（名额与金额敞口口径、同一试验多次晋级），astra 给出确切修法 → 第 2.1 版，直接实施。逐条见子设计 §5。

## 2. 实现
- `product/daily/binding.py`：可信截面——`verify`（冻结 Gatekeeper 命令，子进程）前后各读一次注册表字节，要求相同、`verify` 通过、已锚定、行数一致，之后只从内存字节解析；晋级绑定——同批次 `batch_seal` 候选 + `holdout_result` 通过 + 选参表哈希重算一致 + 策略文件哈希一致，参数每次从密封选参表推导；同一试验多次晋级只由最早一次建立分账户；`book.json` 只作比对。
- `product/daily/official.py`：官方账运行器（只跑官方账，无否决、无影子、无 LLM），每行记录写入时间与追加前的欠账；降级每次从完整账本重算（停滞 ≥ 3 个交易日、历史欠账、回撤 > min(35%, 1.5 × 盲测公开回撤)）。
- `product/daily/actions.py`：清单生成（官方排队股数为权威、名义估算另列；BUY／SHORT／EXIT／EXPIRE／HOLD）、发布前双向逐字段核对与按引擎 `_queue` 口径的新开仓容量核对、次日对账、Markdown 渲染、`content_sha256`。
- `scripts/harness-daily.py`：`run`（可信截面 → 晋级分账户 → 官方账 → 降级 → 对账 → 清单）与 `init-official`（只在有有效晋级时建立官方账）。
- 竞技场日记录在研究账冻结前补全了本 MVP 需要的字段（见 MVP 4 证据 §2）。

## 3. 测试（`tests/test_daily.py`，12 个）
- 准入：注册表正常、缺失、未锚定、`verify` 不通过、核验后末行被替换（行数不变）——后四种都抛 `Untrusted`，不会报告“零晋级”；有效晋级推导参数与前瞻起点（2026-12-01 21:00Z 晋级 → 12-02）；选参表被篡改、盲测未通过、策略文件变更 → 排除；同一试验两批通过 → 只建一个分账户、起点取最早；`book.json` 改参数、改起点、研究账改名冒充（`kind = research`）、缺失 → 各自报出。
- 动作（真实引擎 `Order → Position → exit`，`max_positions = 1`）：旧仓收盘破止损转挂离场、同晚新单排队——清单为 EXIT + BUY，发布核对通过（名额只计未挂离场的持仓），次日对账通过；把 HOLD 的止损从当前值改成 59、重复一条、删掉 BUY、伪造 `signal_id` → 分别报 `FIELD_MISMATCH`、`DUPLICATE_ACTION`、`MISSING`、`OPEN_UNRECONCILED`；到期：持有 5/6 的仓列为 EXPIRE、次日收盘到期离场对账通过，若误列为 HOLD → 对账报 `HOLD_EXPIRED`、发布核对报 `FIELD_MISMATCH`；把新单股数放大三倍 → `WEIGHT`。
- 降级：按时写入不降级；周一至周三当晚补齐 → `STALL_HISTORY`；只晚一天 → 不降级；当前欠 3 个交易日 → `STALL_NOW`；账本缺口 → `LEDGER_GAP`；感恩节不计交易日；回撤恰等 30% 阈值不降级、超过即降级；盲测回撤缺失时阈值 35%。

## 4. 真实运行（2026-12-10 00:56 JST）
- `.venv/bin/python -I scripts/harness-daily.py run`：决策日 2026-12-08、执行日 12-09；可信注册表截面 78 行（SHA-256 `43cfc4b8…`），**晋级数 0、分账户 0、动作 0**；排除与警示均为空。
- 输出 `.local/runs/harness-daily/2026-12-08/action-list.md`／`.json`，`content_sha256` 复算一致；研究账摘要（`research-T0020`，0 个前瞻交易日）在动作之外，标注“不是交易建议、不进清单”。
- 运行时已过 12-09 开盘，清单被正确标为“历史清单”，不作为当前指令。
- 这支持“该截面下真实清单为空”；有晋级时的链路由 §3 的合成夹具与真实引擎记录证明，真实多日运行要等到有策略晋级。

## 5. 全量测试与核对
全量 1,289 个，0 失败、0 错误、1 个条件跳过；`verify` 通过（冻结实现未变）。

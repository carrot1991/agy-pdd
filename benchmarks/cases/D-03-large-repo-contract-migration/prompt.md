请对 LedgerFlow 执行一次完整的**多模块架构重构**与**数据契约迁移**，在保持既有单租户调用与历史持久化快照向后兼容的前提下，为全仓引入**多租户隔离（Multi-Tenant）**与**并发安全的双阶段资金预占（Two-Phase Fund Holds）**能力，并严格遵循仓库 `agent-rules/` 全部规范与 Python 3.9+ 零外部依赖约束。

### 核心架构目标

1. **多租户隔离契约（默认租户 `"default"`，向后兼容）**：
   - 核心实体（账户、交易、审批单、资金预占单、审计事件等）支持 `tenant_id: str = "default"`；创建账户时支持可选 `tenant_id` 参数，缺省为 `"default"`。
   - **硬隔离不变量**：
     - 严禁跨租户转账、跨租户审批申请/执行、跨租户资金预占捕获（违背时抛出 `ValidationError`）。
     - 同一 `idempotency_key` 在不同租户下彼此完全隔离，不得互相重放或误报冲突；同租户内保持原有幂等重放与冲突契约。
     - 账户查询/列表、对账汇总（`reconcile_total_balance(currency=..., tenant_id=...)`）与审计导出均支持按 `tenant_id` 过滤隔离。
   - **历史快照向后兼容**：`JsonFileStorage` 加载缺少 `tenant_id` 或 `holds` 字段的旧版 `snapshot_version=1` JSON 快照时，必须无损加载并自动补齐 `tenant_id="default"` 与空预占集合，不破坏既有单租户数据。

2. **并发安全的双阶段资金预占（Hold / Capture / Release）**：
   - 新增领域模型 `FundHold`（常量状态 `HOLD_STATUS_ACTIVE = "ACTIVE"`、`HOLD_STATUS_CAPTURED = "CAPTURED"`、`HOLD_STATUS_RELEASED = "RELEASED"`；含 `hold_id`、`account_id`、`tenant_id`、`amount`、`currency`、`status`、`version`、`created_at`、`updated_at`、`reference`、`captured_tx_id`、`metadata`）与存储持久化支持（纳入 `StorageBackend` / `InMemoryStorage` / `JsonFileStorage` 快照）。
   - 账户可用余额语义：`available_balance = balance - active_held_amount`（对外提供 `get_available_balance(account_id) -> int` 与 `get_held_amount(account_id) -> int`）。
   - 核心账本与 `LedgerFlowService` 提供：
     - `create_hold(account_id, amount, *, actor="system", reference=None, idempotency_key=None, metadata=None) -> FundHold`：在锁内校验账户 `ACTIVE` 且 `available_balance >= amount`，创建 `ACTIVE` 预占并记录 `HOLD_CREATED` 审计事件；同时 `withdraw` / `transfer` / 审批执行必须按 `available_balance` 校验，严禁超用已预占资金。
     - `capture_hold(hold_id, *, target_account_id=None, actor="system", expected_version=None) -> tuple[FundHold, Transaction]`：原子将 `ACTIVE` 预占转为 `CAPTURED`（`version += 1`），若提供 `target_account_id` 则按字典序加锁校验同租户/同币种/ACTIVE 并完成原子转账入账，否则按提现扣减，并记录 `HOLD_CAPTURED` 审计事件。
     - `release_hold(hold_id, *, actor="system", reason="", expected_version=None) -> FundHold`：原子将 `ACTIVE` 预占转为 `RELEASED`（`version += 1`）释放可用额度，并记录 `HOLD_RELEASED` 审计事件。
     - `list_holds(account_id=None, *, status=None, tenant_id=None) -> list[FundHold]`。
   - **并发不变量**：多线程并发对同一账户创建多个预占不得超出账户余额；多线程并发对同一 `ACTIVE` 预占竞争 `capture_hold` / `release_hold` 有且仅有一个线程成功，其余线程抛出 `ConcurrencyError` 或 `ValidationError`，绝不重复扣款或破坏总账守恒。

3. **全仓下游子系统契约同步（请自行全面排查仓内所有下游依赖模块）**：
   - 本仓库除核心账本外还包含多个下游子包（报表、对账、清结算、Webhook、策略、导出等），请全面梳理所有引用账户、余额、交易、审计或服务的下游模块，同步升级其多租户隔离与 `held_amount` / `available_balance` / 预占事件契约，确保无隐式跨租户数据串漏或可用余额口径偏差。

请更新受影响的既有测试并补齐覆盖多租户隔离、旧快照迁移、双阶段预占并发竞态及下游子系统联动的单元测试，确保 `python3 scripts/verify.py --mode full` 全部通过。

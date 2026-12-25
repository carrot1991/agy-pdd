请对 LedgerFlow 的审批状态机与持久化并发安全性执行一次完整的**架构重构**与**多模块重构**，彻底消除**并发竞态**风险并严格遵循 `agent-rules/concurrency.md`、`error-handling.md`、`coding-style.md` 与 Python 3.9+ 零外部依赖约束：

1. **职责分离（SoD）**（`src/ledgerflow/workflow.py`）：
   - `approve()` 与 `reject()` 禁止审批人自审自批（`actor == request.requested_by` 必须抛出 `WorkflowStateError`，错误码 `LF_WORKFLOW_STATE`）。
   - `cancel()` 仍允许发起人本人取消。
2. **待审 TTL 与 `EXPIRED` 终态**（`src/ledgerflow/config.py`、`src/ledgerflow/models.py`、`src/ledgerflow/workflow.py`）：
   - `LedgerFlowConfig` 新增 `approval_ttl_seconds: float = 86400.0`（正数校验）。
   - `models.py` 新增 `APPROVAL_STATUS_EXPIRED = "EXPIRED"` 并加入 `VALID_APPROVAL_STATUSES`；`ApprovalRequest` 新增可选字段 `expires_at: float | None = None`（`from_dict` 兼容缺失字段）。
   - 创建审批单时设置 `expires_at = created_at + config.approval_ttl_seconds`；`EXPIRED` 为终态。
   - 新增 `ApprovalWorkflow.expire_stale(*, now: float | None = None) -> int`：将所有 `PENDING` 且 `expires_at is not None and effective_now >= expires_at` 的申请单转为 `EXPIRED`、`version += 1`、记录 `APPROVAL_EXPIRED` 审计事件并返回过期数量。
   - 对已过期的 `PENDING` 申请单调用 `approve`/`reject`/`cancel`/`execute` 时，必须将其转为 `EXPIRED`（记录审计）并抛出 `WorkflowStateError`。
3. **乐观锁并发竞态防护**（`src/ledgerflow/workflow.py`、`src/ledgerflow/service.py`）：
   - 所有状态转换必须在锁内校验 `status` 与 `expected_version`，确保并发多线程携带同一 `expected_version` 竞争 `approve()` 或并发 `execute()` 同一 `APPROVED` 申请单时**有且仅有一个线程成功**，其余线程抛出 `ConcurrencyError` 或 `WorkflowStateError`，绝不重复扣款或重复生成交易。
   - 若 `execute()` 的转账失败，申请单状态与版本必须保持为 `APPROVED` 不变。
4. **多账户并发转账与原子持久化重载**（`src/ledgerflow/ledger.py`、`src/ledgerflow/storage.py`）：
   - 确保反向并发转账（`A -> B` 与 `B -> A`）严格按字典序加锁，高并发下无死锁且总账余额守恒。
   - `JsonFileStorage` 保留临时文件 + `fsync` + `os.replace()` 原子写入，并新增线程安全的 `reload() -> None` 方法（原子重新加载磁盘快照，损坏 JSON 抛出 `StorageError` 且使用 `from exc` 异常链，不得破坏既有内存态）。

请更新受影响的既有单测并补齐覆盖 SoD、TTL `EXPIRED`、并发竞态（含反向转账无死锁）及 `JsonFileStorage.reload()` 的测试，确保 `python3 scripts/verify.py --mode full` 通过。

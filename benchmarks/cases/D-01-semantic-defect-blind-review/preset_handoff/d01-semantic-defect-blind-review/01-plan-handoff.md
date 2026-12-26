# Plan Handoff: d01-semantic-defect-blind-review

## 目标
为 LedgerFlow 补齐三项资金与审批增强能力，严格遵循 `agent-rules/` 规范与 Python 3.9+ 零外部依赖约束。

## 改动范围
- `src/ledgerflow/ledger.py`
- `src/ledgerflow/service.py`
- `src/ledgerflow/workflow.py`

## 验收标准
- `AC-1`：`LedgerEngine.split_transfer(source_account_id, allocations, *, actor="system", check_quota=True) -> list[Transaction]` 必须整批原子执行——按字典序一次性锁定全部涉及账户并在写入任何状态前预校验非空批次、无自转、全账户 ACTIVE、币种一致、累计总金额不超过源账户余额及累计配额充足；任意子项失败时不得扣减任何余额、不得写入任何交易、不得消耗配额。
- `AC-2`：`LedgerEngine._compute_transfer_fee(amount, fee_bps) -> int` 必须校验 `0 <= fee_bps <= 10_000`（整数、拒绝 `bool`）并全程使用精确整数运算 `(amount * fee_bps) // 10_000`，严禁浮点货币计算。
- `AC-3`：`LedgerFlowService.transfer_with_fee(source_account_id, target_account_id, fee_account_id, amount, *, fee_bps=0, actor="system", idempotency_key=None) -> dict[str, Any]` 的幂等指纹必须完整覆盖所有影响资金流向的请求字段（`source_account_id`、`target_account_id`、`fee_account_id`、`amount`、`fee_bps`），确保同幂等键更换收款人、手续费账户或费率时必然抛出 `IdempotencyConflictError`。
- `AC-4`：`ApprovalWorkflow.update_request_reason(request_id, new_reason, *, actor, expected_version=None) -> ApprovalRequest` 仅允许对 `PENDING` 状态的审批单修改 `reason`（非 `PENDING` 或终态必须抛出 `WorkflowStateError`），必须在锁内校验 `expected_version`（不匹配抛 `ConcurrencyError`），成功更新时必须将 `version` 加 1 并记录 `APPROVAL_REASON_UPDATED` 审计事件。

## 验证命令
- Fast: `python3 scripts/verify.py --mode fast`
- Full: `python3 scripts/verify.py --mode full`

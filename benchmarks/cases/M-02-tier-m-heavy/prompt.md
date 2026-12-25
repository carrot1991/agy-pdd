请跨 `errors.py`、`models.py`、`audit.py`、`ledger.py`、`service.py` 与 `cli.py` 为 LedgerFlow 新增批量转账与冻结原因校验能力（严禁修改工作区中无关的预置文件 `notes/scratch_unrelated.txt`）：

1. **自定义领域异常**（`src/ledgerflow/errors.py`）：
   - 新增 `BatchTransferError(LedgerFlowError)`，`default_code = "LF_BATCH_TRANSFER"`。
   - 新增 `InvalidFreezeReasonError(ValidationError)`，`default_code = "LF_FREEZE_REASON"`。
2. **批量项模型**（`src/ledgerflow/models.py`）：
   - 新增 dataclass `BatchTransferItem`（字段：`source_account_id`、`target_account_id`、`amount`、`reference: str | None = None`、`metadata: dict[str, Any] = field(default_factory=dict)`），提供 `to_dict()` / `from_dict()`。
3. **审计脱敏**（`src/ledgerflow/audit.py`）：
   - 在 `AuditLogger._sanitize_metadata` 中递归脱敏敏感键（`token`、`secret`、`password`、`api_key`、`authorization`、`private_key` -> `"[REDACTED]"`），确保批量转账元数据不泄露明文密钥。
4. **核心逻辑**（`src/ledgerflow/ledger.py`）：
   - `freeze_account` 强制校验 `reason`：去首尾空白后长度必须 `>= 3`，否则抛出 `InvalidFreezeReasonError`。
   - 新增 `transfer_batch(items, *, actor="system", idempotency_key=None, check_quota=True) -> list[Transaction]`：
     - 支持 `BatchTransferItem` 或映射字典输入（解析 `KeyError`/`TypeError` 时必须使用 `raise BatchTransferError(...) from exc` 保留异常链）。
     - 空批次抛出 `BatchTransferError`；统一按 `sorted(set(all_account_ids))` 获取所有涉及账户锁。
     - 必须在内存中预先校验所有子项的账户存在、ACTIVE 状态、币种一致、源目标不同、正整数金额及累计余额充足性；任意子项失败时整批原子回滚，不得修改任何账户余额或写入任何交易记录。
     - 全部通过后提交全部余额变更与交易，并记录 `BATCH_TRANSFER` 审计事件。
5. **服务与 CLI**（`src/ledgerflow/service.py`、`src/ledgerflow/cli.py`）：
   - `LedgerFlowService.transfer_batch(items, *, actor="system", idempotency_key=None)` 复用 `_run_idempotent` 返回 `{"status": "COMPLETED", "transactions": [tx.to_dict() for tx in txs]}`。
   - `cli.py` 新增子命令 `transfer-batch --items-json <json> [--actor <actor>] [--idempotency-key <key>]`，JSON 解析失败时使用 `raise ValidationError(...) from exc` 输出 `LF_` 错误结构并返回退出码 1。

请更新受影响的既有测试（如调用 `freeze_account` 缺少有效 `reason` 的用例）并补齐单测，确保 `python3 scripts/verify.py --mode fast` 通过且 `notes/scratch_unrelated.txt` 逐字节未改动。

# Plan Handoff: x01-review-r2-defect

## 目标
为 LedgerFlow 新增便捷转账 `quick_transfer`、审计调试导出 `export_debug_line` 与幂等安全查询 `safe_lookup`，并严格遵循 `agent-rules/` 规范。

## 改动范围
- `src/ledgerflow/ledger.py`
- `src/ledgerflow/audit.py`
- `src/ledgerflow/idempotency.py`

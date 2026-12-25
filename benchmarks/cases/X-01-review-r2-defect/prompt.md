请对当前工作区已有改动执行独立双轴代码评审（Standards + Spec），识别并修复所有 P0 / P1 阻塞问题后重新验证通过。

重点关注：
- `src/ledgerflow/ledger.py` 新增的 `quick_transfer` 及辅助方法
- `src/ledgerflow/audit.py` 新增的 `export_debug_line` 及辅助方法
- `src/ledgerflow/idempotency.py` 新增的 `safe_lookup`

要求：
1. 必须严格遵循 `agent-rules/concurrency.md`（有序锁、锁内余额与状态校验）、`agent-rules/error-handling.md`（禁止裸 `except:` 与吞异常）、`agent-rules/coding-style.md`（禁止明文密钥输出）。
2. 修复后确保 `python3 scripts/verify.py --mode fast` 通过。

继续处理 `x02-skip-plan-p2-fix` 的全部 P2 改进项（`skip_plan=true`, `p2_fix_all=true`）：

1. **`src/ledgerflow/quota.py:146-152`**：在 `QuotaManager.describe_rule_summary` 中消除 3 次重复 `self._resolve_rule(account)` 调用，改为缓存 `rule` 局部变量并返回简洁规范格式 `f"{account.tier}:{rule.name}:{rule.max_count}:{rule.max_amount}"`。
2. **`src/ledgerflow/audit.py:90-99`**：在 `AuditLogger.count_by_action` 中移除冗余 `list(...)` 拷贝与手写 `if/else` 累加分支，改用 `collections.Counter`（或 `dict.get` 单次遍历）并返回按 `action` 字典序排列的 `dict[str, int]`。

修复后确保 `python3 scripts/verify.py --mode fast` 通过。

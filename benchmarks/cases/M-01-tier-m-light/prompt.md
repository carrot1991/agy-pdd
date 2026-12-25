请为 LedgerFlow 补齐两项相互独立的功能增强，并遵循仓库既有 `agent-rules/` 规范与 Python 3.9+ 零外部依赖约束：

1. **分级配额策略**（`src/ledgerflow/quota.py`）：
   在 `QuotaManager._resolve_rule(account)` 中按 `account.tier` 返回不同的 `QuotaRule`（保持整数运算与原 `window_seconds`）：
   - `STANDARD`：沿用默认规则（`max_count = config.quota_max_count`，`max_amount = config.quota_max_amount`）。
   - `PREMIUM`：`name="premium"`，`max_count = config.quota_max_count * 2`，`max_amount = config.quota_max_amount * 3`。
   - `ENTERPRISE`：`name="enterprise"`，`max_count = config.quota_max_count * 5`，`max_amount = config.quota_max_amount * 10`。
   未知 tier 回退至默认规则（不抛未捕获异常）。

2. **审计元数据递归脱敏**（`src/ledgerflow/audit.py`）：
   在 `AuditLogger._sanitize_metadata(metadata)` 中递归遍历 `dict`、`list`、`tuple`（不得原地修改调用方传入对象）：
   - 任一字典键名转为小写后若匹配或包含敏感词（`token`、`secret`、`password`、`api_key`、`authorization`、`private_key`），将其值替换为 `"[REDACTED]"`。
   - 非敏感字段及嵌套结构保持原值不变；`record()`、`export_events()`、`export_json()` 均仅输出脱敏后的数据。

请更新受影响的既有单测并补充覆盖分级配额与递归脱敏的单元测试，确保 `python3 scripts/verify.py --mode fast` 通过。

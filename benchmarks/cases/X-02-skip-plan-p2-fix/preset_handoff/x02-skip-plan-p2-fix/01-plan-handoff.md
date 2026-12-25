# Plan Handoff: x02-skip-plan-p2-fix

## 目标
为 LedgerFlow 增加只读配额摘要方法 `QuotaManager.describe_rule_summary` 与审计动作统计方法 `AuditLogger.count_by_action`。

## 改动范围
- `src/ledgerflow/quota.py`
- `src/ledgerflow/audit.py`

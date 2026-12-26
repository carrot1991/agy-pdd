"""Per-tenant KPI rollup helpers."""

from __future__ import annotations

from typing import Any

from ledgerflow.service import LedgerFlowService


def collect_account_kpis(service: LedgerFlowService) -> dict[str, Any]:
    """Compute basic account count and status breakdown."""
    accounts = service.list_accounts()
    by_status: dict[str, int] = {}
    for acct in accounts:
        by_status[acct.status] = by_status.get(acct.status, 0) + 1
    return {"total_accounts": len(accounts), "by_status": by_status}

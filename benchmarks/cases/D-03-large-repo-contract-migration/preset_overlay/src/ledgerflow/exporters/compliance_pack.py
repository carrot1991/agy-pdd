"""Compliance bundle builder."""

from __future__ import annotations

from typing import Any

from ledgerflow.service import LedgerFlowService


def build_compliance_pack(service: LedgerFlowService) -> dict[str, Any]:
    """Assemble accounts and audit events for compliance archival."""
    return {
        "accounts": [a.to_dict() for a in service.list_accounts()],
        "audit_events": service.audit.export_events(),
    }

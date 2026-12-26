"""Maps LedgerFlow audit events to external webhook payloads."""

from __future__ import annotations

from typing import Any

from ledgerflow.models import AuditEvent
from ledgerflow.service import LedgerFlowService

_ACTION_MAP: dict[str, str] = {
    "ACCOUNT_CREATED": "account.created",
    "ACCOUNT_FROZEN": "account.frozen",
    "DEPOSIT": "transaction.deposit",
    "WITHDRAW": "transaction.withdraw",
    "TRANSFER": "transaction.transfer",
}


def map_audit_event_to_webhook(event: AuditEvent) -> dict[str, Any]:
    """Translate an AuditEvent into a webhook envelope."""
    event_type = _ACTION_MAP.get(event.action, f"audit.{event.action.lower()}")
    return {
        "event_id": event.event_id,
        "event_type": event_type,
        "entity_id": event.entity_id,
        "actor": event.actor,
        "tenant_id": "default",
        "timestamp": event.timestamp,
        "payload": dict(event.metadata),
    }


def collect_tenant_webhook_events(
    service: LedgerFlowService,
    tenant_id: str,
) -> list[dict[str, Any]]:
    """Collect webhook events scoped to ``tenant_id``.

    Legacy single-tenant implementation: returns all events tagged as default.
    """
    _ = tenant_id
    return [map_audit_event_to_webhook(evt) for evt in service.audit.list_events()]

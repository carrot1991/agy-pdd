"""Audit digest rollups."""

from __future__ import annotations

from ledgerflow.service import LedgerFlowService


def count_audit_actions(service: LedgerFlowService, *, entity_id: str | None = None) -> dict[str, int]:
    """Return sorted counts of audit events grouped by action."""
    counts: dict[str, int] = {}
    for evt in service.audit.list_events(entity_id=entity_id):
        counts[evt.action] = counts.get(evt.action, 0) + 1
    return dict(sorted(counts.items()))

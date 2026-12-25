"""Structured audit logging and export interface for LedgerFlow."""

from __future__ import annotations

import json
import uuid
from typing import Any

from ledgerflow.config import LedgerFlowConfig
from ledgerflow.models import AuditEvent, require_non_empty_str
from ledgerflow.storage import StorageBackend


class AuditLogger:
    """Records immutable structured audit events and exports snapshots.

    Evolution seam (M-02): ``_sanitize_metadata`` provides a single hook for
    redacting sensitive fields before persistence and export.
    """

    def __init__(self, storage: StorageBackend, config: LedgerFlowConfig) -> None:
        self._storage = storage
        self._config = config

    def _sanitize_metadata(self, metadata: dict[str, Any] | None) -> dict[str, Any]:
        """Prepare event metadata for storage/export.

        The base implementation preserves a shallow copy of the mapping.
        """
        if not metadata:
            return {}
        return dict(metadata)

    def record(
        self,
        *,
        action: str,
        actor: str,
        entity_type: str,
        entity_id: str,
        outcome: str = "SUCCESS",
        metadata: dict[str, Any] | None = None,
    ) -> AuditEvent:
        """Create and persist a structured audit event."""
        event = AuditEvent(
            event_id=f"evt_{uuid.uuid4().hex[:16]}",
            action=require_non_empty_str(action, "action"),
            actor=require_non_empty_str(actor, "actor"),
            entity_type=require_non_empty_str(entity_type, "entity_type"),
            entity_id=require_non_empty_str(entity_id, "entity_id"),
            outcome=require_non_empty_str(outcome, "outcome"),
            timestamp=self._config.now(),
            metadata=self._sanitize_metadata(metadata),
        )
        self._storage.append_audit_event(event, self._config.max_audit_events)
        return event

    def list_events(self, entity_id: str | None = None) -> list[AuditEvent]:
        """Return audit events, optionally filtered by target entity ID."""
        return self._storage.list_audit_events(entity_id=entity_id)

    def export_events(
        self,
        *,
        entity_id: str | None = None,
        action: str | None = None,
    ) -> list[dict[str, Any]]:
        """Export filtered audit events as JSON-serializable dictionaries."""
        events = self._storage.list_audit_events(entity_id=entity_id)
        exported: list[dict[str, Any]] = []
        for event in events:
            if action is not None and event.action != action:
                continue
            item = event.to_dict()
            item["metadata"] = self._sanitize_metadata(item.get("metadata"))
            exported.append(item)
        return exported

    def export_json(
        self,
        *,
        entity_id: str | None = None,
        action: str | None = None,
        indent: int = 2,
    ) -> str:
        """Export filtered audit events as a formatted JSON array string."""
        payload = self.export_events(entity_id=entity_id, action=action)
        return json.dumps(payload, indent=indent, sort_keys=True, ensure_ascii=False)

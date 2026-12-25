"""Large-amount transfer approval workflow with atomic state transitions."""

from __future__ import annotations

import threading
import uuid
from typing import Any

from ledgerflow.audit import AuditLogger
from ledgerflow.config import LedgerFlowConfig
from ledgerflow.errors import ConcurrencyError, ValidationError, WorkflowStateError
from ledgerflow.ledger import LedgerEngine
from ledgerflow.models import (
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_CANCELLED,
    APPROVAL_STATUS_EXECUTED,
    APPROVAL_STATUS_PENDING,
    APPROVAL_STATUS_REJECTED,
    ApprovalRequest,
    Transaction,
    require_int_amount,
    require_non_empty_str,
)
from ledgerflow.storage import StorageBackend

_ALLOWED_TRANSITIONS: dict[str, tuple[str, ...]] = {
    APPROVAL_STATUS_PENDING: (
        APPROVAL_STATUS_APPROVED,
        APPROVAL_STATUS_REJECTED,
        APPROVAL_STATUS_CANCELLED,
    ),
    APPROVAL_STATUS_APPROVED: (APPROVAL_STATUS_EXECUTED,),
    APPROVAL_STATUS_REJECTED: (),
    APPROVAL_STATUS_CANCELLED: (),
    APPROVAL_STATUS_EXECUTED: (),
}


class ApprovalWorkflow:
    """State machine managing approval and execution of large transfers."""

    def __init__(
        self,
        storage: StorageBackend,
        config: LedgerFlowConfig,
        audit: AuditLogger,
        ledger: LedgerEngine,
    ) -> None:
        self._storage = storage
        self._config = config
        self._audit = audit
        self._ledger = ledger
        self._lock = threading.RLock()

    def _require_request(self, request_id: str) -> ApprovalRequest:
        req = self._storage.get_approval(request_id)
        if req is None:
            raise WorkflowStateError(
                f"Approval request '{request_id}' not found",
                details={"request_id": request_id},
            )
        return req

    def _check_transition(
        self,
        request: ApprovalRequest,
        target_status: str,
        expected_version: int | None,
    ) -> None:
        if expected_version is not None:
            if isinstance(expected_version, bool) or not isinstance(expected_version, int):
                raise ValidationError(
                    "expected_version must be an integer",
                    details={"request_id": request.request_id},
                )
            if request.version != expected_version:
                raise ConcurrencyError(
                    f"Version mismatch for approval '{request.request_id}': "
                    f"expected {expected_version}, actual {request.version}",
                    details={
                        "request_id": request.request_id,
                        "expected_version": expected_version,
                        "actual_version": request.version,
                    },
                )
        allowed = _ALLOWED_TRANSITIONS.get(request.status, ())
        if target_status not in allowed:
            raise WorkflowStateError(
                f"Cannot transition approval '{request.request_id}' from {request.status} to {target_status}",
                details={
                    "request_id": request.request_id,
                    "current_status": request.status,
                    "target_status": target_status,
                },
            )

    def create_request(
        self,
        source_account_id: str,
        target_account_id: str,
        amount: int,
        *,
        requested_by: str,
        reason: str = "",
        idempotency_key: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> ApprovalRequest:
        """Create a PENDING approval request for a transfer."""
        src_id = require_non_empty_str(source_account_id, "source_account_id")
        dst_id = require_non_empty_str(target_account_id, "target_account_id")
        clean_amount = require_int_amount(amount, "amount")
        clean_requester = require_non_empty_str(requested_by, "requested_by")
        if src_id == dst_id:
            raise ValidationError(
                "Source and target accounts must differ",
                details={"account_id": src_id},
            )

        with self._lock:
            src = self._ledger.get_account(src_id)
            dst = self._ledger.get_account(dst_id)
            if src.currency != dst.currency:
                raise ValidationError(
                    f"Currency mismatch between '{src_id}' ({src.currency}) and '{dst_id}' ({dst.currency})",
                    details={
                        "source_account_id": src_id,
                        "target_account_id": dst_id,
                    },
                )
            now = self._config.now()
            request = ApprovalRequest(
                request_id=f"apr_{uuid.uuid4().hex[:14]}",
                source_account_id=src_id,
                target_account_id=dst_id,
                amount=clean_amount,
                currency=src.currency,
                requested_by=clean_requester,
                reason=str(reason or ""),
                status=APPROVAL_STATUS_PENDING,
                version=1,
                created_at=now,
                updated_at=now,
                idempotency_key=idempotency_key,
                metadata=dict(metadata) if metadata else {},
            )
            self._storage.put_approval(request)
            self._audit.record(
                action="APPROVAL_REQUESTED",
                actor=clean_requester,
                entity_type="approval",
                entity_id=request.request_id,
                metadata={
                    "source_account_id": src_id,
                    "target_account_id": dst_id,
                    "amount": clean_amount,
                    "currency": src.currency,
                },
            )
            return request.clone()

    def get_request(self, request_id: str) -> ApprovalRequest:
        clean_id = require_non_empty_str(request_id, "request_id")
        with self._lock:
            return self._require_request(clean_id)

    def list_requests(self, status: str | None = None) -> list[ApprovalRequest]:
        with self._lock:
            return self._storage.list_approvals(status=status)

    def _decide(
        self,
        request_id: str,
        target_status: str,
        *,
        actor: str,
        note: str = "",
        expected_version: int | None = None,
        action: str,
    ) -> ApprovalRequest:
        clean_id = require_non_empty_str(request_id, "request_id")
        clean_actor = require_non_empty_str(actor, "actor")
        with self._lock:
            request = self._require_request(clean_id)
            self._check_transition(request, target_status, expected_version)
            request.status = target_status
            request.version += 1
            request.updated_at = self._config.now()
            request.decided_by = clean_actor
            request.decision_note = str(note or "")
            self._storage.put_approval(request)
            self._audit.record(
                action=action,
                actor=clean_actor,
                entity_type="approval",
                entity_id=clean_id,
                metadata={
                    "status": target_status,
                    "version": request.version,
                    "note": request.decision_note,
                },
            )
            return request.clone()

    def approve(
        self,
        request_id: str,
        *,
        actor: str,
        note: str = "",
        expected_version: int | None = None,
    ) -> ApprovalRequest:
        return self._decide(
            request_id,
            APPROVAL_STATUS_APPROVED,
            actor=actor,
            note=note,
            expected_version=expected_version,
            action="APPROVAL_APPROVED",
        )

    def reject(
        self,
        request_id: str,
        *,
        actor: str,
        note: str = "",
        expected_version: int | None = None,
    ) -> ApprovalRequest:
        return self._decide(
            request_id,
            APPROVAL_STATUS_REJECTED,
            actor=actor,
            note=note,
            expected_version=expected_version,
            action="APPROVAL_REJECTED",
        )

    def cancel(
        self,
        request_id: str,
        *,
        actor: str,
        note: str = "",
        expected_version: int | None = None,
    ) -> ApprovalRequest:
        return self._decide(
            request_id,
            APPROVAL_STATUS_CANCELLED,
            actor=actor,
            note=note,
            expected_version=expected_version,
            action="APPROVAL_CANCELLED",
        )

    def execute(
        self,
        request_id: str,
        *,
        actor: str = "system",
        expected_version: int | None = None,
    ) -> tuple[ApprovalRequest, Transaction]:
        """Execute an APPROVED transfer exactly once and mark it EXECUTED."""
        clean_id = require_non_empty_str(request_id, "request_id")
        clean_actor = require_non_empty_str(actor, "actor")
        with self._lock:
            request = self._require_request(clean_id)
            self._check_transition(request, APPROVAL_STATUS_EXECUTED, expected_version)
            tx = self._ledger.transfer(
                request.source_account_id,
                request.target_account_id,
                request.amount,
                actor=clean_actor,
                idempotency_key=request.idempotency_key,
                reference=f"approval:{request.request_id}",
                metadata={"approval_request_id": request.request_id},
            )
            request.status = APPROVAL_STATUS_EXECUTED
            request.version += 1
            request.updated_at = self._config.now()
            request.executed_tx_id = tx.tx_id
            self._storage.put_approval(request)
            self._audit.record(
                action="APPROVAL_EXECUTED",
                actor=clean_actor,
                entity_type="approval",
                entity_id=clean_id,
                metadata={
                    "tx_id": tx.tx_id,
                    "version": request.version,
                },
            )
            return request.clone(), tx

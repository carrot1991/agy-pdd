"""High-level LedgerFlowService facade orchestrating all domain modules."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from ledgerflow.audit import AuditLogger
from ledgerflow.config import LedgerFlowConfig
from ledgerflow.idempotency import IdempotencyStore
from ledgerflow.ledger import LedgerEngine
from ledgerflow.models import ACCOUNT_TIER_STANDARD, Account, ApprovalRequest, Transaction, require_int_amount
from ledgerflow.quota import QuotaManager
from ledgerflow.storage import InMemoryStorage, JsonFileStorage, StorageBackend
from ledgerflow.workflow import ApprovalWorkflow


class LedgerFlowService:
    """Unified service facade combining ledger, idempotency, quota, workflow, and audit."""

    def __init__(
        self,
        *,
        storage: StorageBackend | None = None,
        config: LedgerFlowConfig | None = None,
    ) -> None:
        self.config = config if config is not None else LedgerFlowConfig()
        self.storage: StorageBackend = storage if storage is not None else InMemoryStorage()
        self.audit = AuditLogger(self.storage, self.config)
        self.idempotency = IdempotencyStore(self.storage, self.config)
        self.quota = QuotaManager(self.storage, self.config)
        self.ledger = LedgerEngine(self.storage, self.config, self.audit, self.quota)
        self.workflow = ApprovalWorkflow(self.storage, self.config, self.audit, self.ledger)

    @classmethod
    def with_json_storage(
        cls,
        path: Path | str,
        *,
        config: LedgerFlowConfig | None = None,
        auto_flush: bool = True,
    ) -> LedgerFlowService:
        """Create a service backed by an atomic JSON snapshot file."""
        return cls(storage=JsonFileStorage(path, auto_flush=auto_flush), config=config)

    def _run_idempotent(
        self,
        key: str | None,
        payload: dict[str, Any],
        action: Callable[[], dict[str, Any]],
    ) -> dict[str, Any]:
        if key is not None:
            cached = self.idempotency.check_and_reserve(key, payload)
            if cached is not None:
                return dict(cached)
        try:
            result = action()
            if key is not None:
                self.idempotency.complete(key, result)
            return result
        except Exception:
            if key is not None:
                self.idempotency.release(key)
            raise

    def create_account(
        self,
        owner_id: str,
        *,
        account_id: str | None = None,
        currency: str | None = None,
        initial_balance: int = 0,
        tier: str = ACCOUNT_TIER_STANDARD,
        actor: str = "system",
        metadata: dict[str, Any] | None = None,
    ) -> Account:
        return self.ledger.create_account(
            owner_id, account_id=account_id, currency=currency,
            initial_balance=initial_balance, tier=tier, actor=actor, metadata=metadata,
        )

    def get_account(self, account_id: str) -> Account:
        return self.ledger.get_account(account_id)

    def list_accounts(self) -> list[Account]:
        return self.ledger.list_accounts()

    def freeze_account(self, account_id: str, *, actor: str = "system", reason: str = "", expected_version: int | None = None) -> Account:
        return self.ledger.freeze_account(account_id, actor=actor, reason=reason, expected_version=expected_version)

    def unfreeze_account(self, account_id: str, *, actor: str = "system", reason: str = "", expected_version: int | None = None) -> Account:
        return self.ledger.unfreeze_account(account_id, actor=actor, reason=reason, expected_version=expected_version)

    def close_account(self, account_id: str, *, actor: str = "system", reason: str = "", expected_version: int | None = None) -> Account:
        return self.ledger.close_account(account_id, actor=actor, reason=reason, expected_version=expected_version)

    def deposit(
        self,
        account_id: str,
        amount: int,
        *,
        actor: str = "system",
        idempotency_key: str | None = None,
        reference: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        payload = {"op": "deposit", "account_id": account_id, "amount": amount, "reference": reference}
        return self._run_idempotent(
            idempotency_key,
            payload,
            lambda: {
                "status": "COMPLETED",
                "transaction": self.ledger.deposit(
                    account_id, amount, actor=actor, idempotency_key=idempotency_key,
                    reference=reference, expected_version=expected_version,
                ).to_dict(),
            },
        )

    def withdraw(
        self,
        account_id: str,
        amount: int,
        *,
        actor: str = "system",
        idempotency_key: str | None = None,
        reference: str | None = None,
        expected_version: int | None = None,
    ) -> dict[str, Any]:
        payload = {"op": "withdraw", "account_id": account_id, "amount": amount, "reference": reference}
        return self._run_idempotent(
            idempotency_key,
            payload,
            lambda: {
                "status": "COMPLETED",
                "transaction": self.ledger.withdraw(
                    account_id, amount, actor=actor, idempotency_key=idempotency_key,
                    reference=reference, expected_version=expected_version,
                ).to_dict(),
            },
        )

    def transfer(
        self,
        source_account_id: str,
        target_account_id: str,
        amount: int,
        *,
        actor: str = "system",
        idempotency_key: str | None = None,
        reference: str | None = None,
        reason: str = "",
        expected_source_version: int | None = None,
        expected_target_version: int | None = None,
        bypass_approval: bool = False,
    ) -> dict[str, Any]:
        """Execute a transfer or route amounts above threshold to approval."""
        clean_amount = require_int_amount(amount, "amount")
        payload = {
            "op": "transfer", "source_account_id": source_account_id,
            "target_account_id": target_account_id, "amount": clean_amount,
            "reference": reference, "reason": reason,
            "bypass_approval": bool(bypass_approval),
        }

        def _execute() -> dict[str, Any]:
            if not bypass_approval and clean_amount > self.config.approval_threshold:
                req = self.workflow.create_request(
                    source_account_id, target_account_id, clean_amount,
                    requested_by=actor, reason=reason,
                    idempotency_key=idempotency_key,
                )
                return {"status": "PENDING_APPROVAL", "approval": req.to_dict()}
            tx = self.ledger.transfer(
                source_account_id, target_account_id, clean_amount,
                actor=actor, idempotency_key=idempotency_key, reference=reference,
                expected_source_version=expected_source_version,
                expected_target_version=expected_target_version,
            )
            return {"status": "COMPLETED", "transaction": tx.to_dict()}

        return self._run_idempotent(idempotency_key, payload, _execute)

    def approve_and_execute(
        self,
        request_id: str,
        *,
        approver: str,
        note: str = "",
        expected_version: int | None = None,
    ) -> tuple[ApprovalRequest, Transaction]:
        approved = self.workflow.approve(request_id, actor=approver, note=note, expected_version=expected_version)
        return self.workflow.execute(approved.request_id, actor=approver, expected_version=approved.version)

    def purge_expired_idempotency(self, *, now: float | None = None) -> int:
        return self.idempotency.purge_expired(now=now)

    def export_audit_json(self, *, entity_id: str | None = None, action: str | None = None) -> str:
        return self.audit.export_json(entity_id=entity_id, action=action)

    def flush(self) -> None:
        self.storage.flush()

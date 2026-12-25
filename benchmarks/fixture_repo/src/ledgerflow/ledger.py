"""Core ledger operations with sorted multi-account locking and optimistic versioning."""

from __future__ import annotations

import uuid
from typing import Any

from ledgerflow.audit import AuditLogger
from ledgerflow.config import LedgerFlowConfig
from ledgerflow.errors import (
    AccountNotFoundError,
    ConcurrencyError,
    InsufficientFundsError,
    ValidationError,
)
from ledgerflow.models import (
    ACCOUNT_STATUS_ACTIVE,
    ACCOUNT_STATUS_CLOSED,
    ACCOUNT_STATUS_FROZEN,
    ACCOUNT_TIER_STANDARD,
    TX_TYPE_DEPOSIT,
    TX_TYPE_TRANSFER,
    TX_TYPE_WITHDRAW,
    VALID_ACCOUNT_TIERS,
    Account,
    Transaction,
    require_currency,
    require_int_amount,
    require_non_empty_str,
)
from ledgerflow.quota import QuotaManager
from ledgerflow.storage import StorageBackend


class LedgerEngine:
    """Manages accounts, balances, status transitions, and atomic transfers."""

    def __init__(
        self,
        storage: StorageBackend,
        config: LedgerFlowConfig,
        audit: AuditLogger,
        quota: QuotaManager,
    ) -> None:
        self._storage = storage
        self._config = config
        self._audit = audit
        self._quota = quota

    def _require_account(self, account_id: str) -> Account:
        acct = self._storage.get_account(account_id)
        if acct is None:
            raise AccountNotFoundError(f"Account '{account_id}' not found", details={"account_id": account_id})
        return acct

    def _check_expected_version(self, account: Account, expected_version: int | None) -> None:
        if expected_version is None:
            return
        if isinstance(expected_version, bool) or not isinstance(expected_version, int):
            raise ValidationError("expected_version must be an integer", details={"account_id": account.account_id})
        if account.version != expected_version:
            raise ConcurrencyError(
                f"Version mismatch for account '{account.account_id}': expected {expected_version}, actual {account.version}",
                details={"account_id": account.account_id, "expected_version": expected_version, "actual_version": account.version},
            )

    def _require_active(self, account: Account) -> None:
        if account.status != ACCOUNT_STATUS_ACTIVE:
            raise ValidationError(
                f"Account '{account.account_id}' is not ACTIVE (current status: {account.status})",
                details={"account_id": account.account_id, "status": account.status},
            )

    def _require_funds(self, account: Account, amount: int) -> None:
        if account.balance < amount:
            raise InsufficientFundsError(
                f"Account '{account.account_id}' has insufficient funds",
                details={"account_id": account.account_id, "balance": account.balance, "requested_amount": amount},
            )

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
        """Create a new ACTIVE ledger account with optional integer initial balance."""
        clean_owner = require_non_empty_str(owner_id, "owner_id")
        clean_currency = self._config.default_currency if currency is None else require_currency(currency)
        clean_balance = require_int_amount(initial_balance, "initial_balance", allow_zero=True)
        clean_tier = require_non_empty_str(tier, "tier").upper()
        if clean_tier not in VALID_ACCOUNT_TIERS:
            raise ValidationError(f"Unsupported account tier '{clean_tier}'", details={"tier": clean_tier})
        clean_id = f"acct_{uuid.uuid4().hex[:12]}" if account_id is None else require_non_empty_str(account_id, "account_id")

        with self._storage.lock_account(clean_id):
            if self._storage.get_account(clean_id) is not None:
                raise ValidationError(f"Account '{clean_id}' already exists", details={"account_id": clean_id})
            now = self._config.now()
            account = Account(
                account_id=clean_id, owner_id=clean_owner, currency=clean_currency,
                balance=clean_balance, status=ACCOUNT_STATUS_ACTIVE, tier=clean_tier,
                version=1, created_at=now, updated_at=now, metadata=dict(metadata) if metadata else {},
            )
            self._storage.put_account(account)
            if clean_balance > 0:
                self._storage.append_transaction(Transaction(
                    tx_id=f"tx_{uuid.uuid4().hex[:16]}", tx_type=TX_TYPE_DEPOSIT, amount=clean_balance,
                    currency=clean_currency, created_at=now, target_account_id=clean_id,
                    target_balance_after=clean_balance, reference="opening_balance",
                ))
            self._audit.record(
                action="ACCOUNT_CREATED", actor=actor, entity_type="account", entity_id=clean_id,
                metadata={"owner_id": clean_owner, "currency": clean_currency, "tier": clean_tier, "initial_balance": clean_balance},
            )
            return account.clone()

    def get_account(self, account_id: str) -> Account:
        return self._require_account(require_non_empty_str(account_id, "account_id"))

    def list_accounts(self) -> list[Account]:
        return self._storage.list_accounts()

    def _transition_status(
        self,
        account_id: str,
        target_status: str,
        *,
        allowed_from: tuple[str, ...],
        action: str,
        actor: str,
        expected_version: int | None = None,
        reason: str = "",
    ) -> Account:
        clean_id = require_non_empty_str(account_id, "account_id")
        with self._storage.lock_account(clean_id):
            account = self._require_account(clean_id)
            self._check_expected_version(account, expected_version)
            if account.status not in allowed_from:
                raise ValidationError(
                    f"Cannot transition account '{clean_id}' from {account.status} to {target_status}",
                    details={"account_id": clean_id, "current_status": account.status, "target_status": target_status},
                )
            if target_status == ACCOUNT_STATUS_CLOSED and account.balance != 0:
                raise ValidationError(
                    f"Account '{clean_id}' must have zero balance before closing",
                    details={"account_id": clean_id, "balance": account.balance},
                )
            account.status = target_status
            account.version += 1
            account.updated_at = self._config.now()
            self._storage.put_account(account)
            self._audit.record(
                action=action, actor=actor, entity_type="account", entity_id=clean_id,
                metadata={"status": target_status, "version": account.version, "reason": reason},
            )
            return account.clone()

    def freeze_account(self, account_id: str, *, actor: str = "system", reason: str = "", expected_version: int | None = None) -> Account:
        return self._transition_status(
            account_id, ACCOUNT_STATUS_FROZEN, allowed_from=(ACCOUNT_STATUS_ACTIVE,),
            action="ACCOUNT_FROZEN", actor=actor, expected_version=expected_version, reason=reason,
        )

    def unfreeze_account(self, account_id: str, *, actor: str = "system", reason: str = "", expected_version: int | None = None) -> Account:
        return self._transition_status(
            account_id, ACCOUNT_STATUS_ACTIVE, allowed_from=(ACCOUNT_STATUS_FROZEN,),
            action="ACCOUNT_UNFROZEN", actor=actor, expected_version=expected_version, reason=reason,
        )

    def close_account(self, account_id: str, *, actor: str = "system", reason: str = "", expected_version: int | None = None) -> Account:
        return self._transition_status(
            account_id, ACCOUNT_STATUS_CLOSED, allowed_from=(ACCOUNT_STATUS_ACTIVE, ACCOUNT_STATUS_FROZEN),
            action="ACCOUNT_CLOSED", actor=actor, expected_version=expected_version, reason=reason,
        )

    def deposit(
        self,
        account_id: str,
        amount: int,
        *,
        actor: str = "system",
        idempotency_key: str | None = None,
        reference: str | None = None,
        expected_version: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Transaction:
        clean_id = require_non_empty_str(account_id, "account_id")
        clean_amount = require_int_amount(amount, "amount")
        with self._storage.lock_account(clean_id):
            account = self._require_account(clean_id)
            self._check_expected_version(account, expected_version)
            self._require_active(account)
            now = self._config.now()
            account.balance += clean_amount
            account.version += 1
            account.updated_at = now
            tx = Transaction(
                tx_id=f"tx_{uuid.uuid4().hex[:16]}", tx_type=TX_TYPE_DEPOSIT, amount=clean_amount,
                currency=account.currency, created_at=now, target_account_id=clean_id,
                target_balance_after=account.balance, idempotency_key=idempotency_key,
                reference=reference, metadata=dict(metadata) if metadata else {},
            )
            self._storage.put_account(account)
            self._storage.append_transaction(tx)
            self._audit.record(
                action="DEPOSIT", actor=actor, entity_type="account", entity_id=clean_id,
                metadata={"tx_id": tx.tx_id, "amount": clean_amount, "balance_after": account.balance, "version": account.version},
            )
            return tx

    def withdraw(
        self,
        account_id: str,
        amount: int,
        *,
        actor: str = "system",
        idempotency_key: str | None = None,
        reference: str | None = None,
        expected_version: int | None = None,
        check_quota: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> Transaction:
        clean_id = require_non_empty_str(account_id, "account_id")
        clean_amount = require_int_amount(amount, "amount")
        with self._storage.lock_account(clean_id):
            account = self._require_account(clean_id)
            self._check_expected_version(account, expected_version)
            self._require_active(account)
            self._require_funds(account, clean_amount)
            now = self._config.now()
            if check_quota:
                self._quota.consume(account, clean_amount, now=now)
            account.balance -= clean_amount
            account.version += 1
            account.updated_at = now
            tx = Transaction(
                tx_id=f"tx_{uuid.uuid4().hex[:16]}", tx_type=TX_TYPE_WITHDRAW, amount=clean_amount,
                currency=account.currency, created_at=now, source_account_id=clean_id,
                source_balance_after=account.balance, idempotency_key=idempotency_key,
                reference=reference, metadata=dict(metadata) if metadata else {},
            )
            self._storage.put_account(account)
            self._storage.append_transaction(tx)
            self._audit.record(
                action="WITHDRAW", actor=actor, entity_type="account", entity_id=clean_id,
                metadata={"tx_id": tx.tx_id, "amount": clean_amount, "balance_after": account.balance, "version": account.version},
            )
            return tx

    def transfer(
        self,
        source_account_id: str,
        target_account_id: str,
        amount: int,
        *,
        actor: str = "system",
        idempotency_key: str | None = None,
        reference: str | None = None,
        expected_source_version: int | None = None,
        expected_target_version: int | None = None,
        check_quota: bool = True,
        metadata: dict[str, Any] | None = None,
    ) -> Transaction:
        """Atomically transfer funds using deterministic sorted account locks."""
        src_id = require_non_empty_str(source_account_id, "source_account_id")
        dst_id = require_non_empty_str(target_account_id, "target_account_id")
        clean_amount = require_int_amount(amount, "amount")
        if src_id == dst_id:
            raise ValidationError("Source and target accounts must differ", details={"account_id": src_id})

        with self._storage.lock_accounts((src_id, dst_id)):
            src = self._require_account(src_id)
            dst = self._require_account(dst_id)
            self._check_expected_version(src, expected_source_version)
            self._check_expected_version(dst, expected_target_version)
            self._require_active(src)
            self._require_active(dst)
            if src.currency != dst.currency:
                raise ValidationError(
                    f"Currency mismatch between '{src_id}' ({src.currency}) and '{dst_id}' ({dst.currency})",
                    details={"source_account_id": src_id, "target_account_id": dst_id},
                )
            self._require_funds(src, clean_amount)
            now = self._config.now()
            if check_quota:
                self._quota.consume(src, clean_amount, now=now)

            src.balance -= clean_amount
            dst.balance += clean_amount
            src.version += 1
            dst.version += 1
            src.updated_at = now
            dst.updated_at = now
            tx = Transaction(
                tx_id=f"tx_{uuid.uuid4().hex[:16]}", tx_type=TX_TYPE_TRANSFER, amount=clean_amount,
                currency=src.currency, created_at=now, source_account_id=src_id, target_account_id=dst_id,
                source_balance_after=src.balance, target_balance_after=dst.balance,
                idempotency_key=idempotency_key, reference=reference,
                metadata=dict(metadata) if metadata else {},
            )
            self._storage.commit_transfer(src, dst, tx)
            self._audit.record(
                action="TRANSFER", actor=actor, entity_type="transaction", entity_id=tx.tx_id,
                metadata={
                    "source_account_id": src_id, "target_account_id": dst_id,
                    "amount": clean_amount, "currency": src.currency,
                    "source_balance_after": src.balance, "target_balance_after": dst.balance,
                },
            )
            return tx

    def list_transactions(self, account_id: str | None = None) -> list[Transaction]:
        return self._storage.list_transactions(account_id=account_id)

    def reconcile_total_balance(self, currency: str | None = None) -> int:
        target = self._config.default_currency if currency is None else require_currency(currency)
        return sum(a.balance for a in self._storage.list_accounts() if a.currency == target)

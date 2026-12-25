"""Storage backends for LedgerFlow with thread safety and atomic persistence."""

from __future__ import annotations

import json
import os
import tempfile
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from ledgerflow.errors import StorageError
from ledgerflow.models import Account, ApprovalRequest, AuditEvent, IdempotencyRecord, Transaction

SNAPSHOT_VERSION = 1


class StorageBackend(ABC):
    """Abstract persistence and locking contract for LedgerFlow state."""

    @abstractmethod
    def lock_account(self, account_id: str) -> Iterator[None]: ...
    @abstractmethod
    def lock_accounts(self, account_ids: tuple[str, ...]) -> Iterator[None]: ...
    @abstractmethod
    def get_account(self, account_id: str) -> Account | None: ...
    @abstractmethod
    def put_account(self, account: Account) -> None: ...
    @abstractmethod
    def list_accounts(self) -> list[Account]: ...
    @abstractmethod
    def append_transaction(self, tx: Transaction) -> None: ...
    @abstractmethod
    def commit_transfer(self, source: Account, target: Account, tx: Transaction) -> None: ...
    @abstractmethod
    def list_transactions(self, account_id: str | None = None) -> list[Transaction]: ...
    @abstractmethod
    def get_idempotency(self, key: str) -> IdempotencyRecord | None: ...
    @abstractmethod
    def put_idempotency(self, record: IdempotencyRecord) -> None: ...
    @abstractmethod
    def delete_idempotency(self, key: str) -> bool: ...
    @abstractmethod
    def list_idempotency(self) -> list[IdempotencyRecord]: ...
    @abstractmethod
    def get_quota_usage(self, account_id: str, window_start: int) -> tuple[int, int]: ...
    @abstractmethod
    def set_quota_usage(self, account_id: str, window_start: int, count: int, amount: int) -> None: ...
    @abstractmethod
    def get_approval(self, request_id: str) -> ApprovalRequest | None: ...
    @abstractmethod
    def put_approval(self, request: ApprovalRequest) -> None: ...
    @abstractmethod
    def list_approvals(self, status: str | None = None) -> list[ApprovalRequest]: ...
    @abstractmethod
    def append_audit_event(self, event: AuditEvent, max_events: int) -> None: ...
    @abstractmethod
    def list_audit_events(self, entity_id: str | None = None) -> list[AuditEvent]: ...
    @abstractmethod
    def flush(self) -> None: ...


class InMemoryStorage(StorageBackend):
    """Thread-safe in-memory storage with deterministic lock ordering."""

    def __init__(self) -> None:
        self._meta_lock = threading.RLock()
        self._account_locks: dict[str, threading.RLock] = {}
        self._accounts: dict[str, Account] = {}
        self._transactions: list[Transaction] = []
        self._idempotency: dict[str, IdempotencyRecord] = {}
        self._quota_usage: dict[str, dict[str, list[int]]] = {}
        self._approvals: dict[str, ApprovalRequest] = {}
        self._audit_events: list[AuditEvent] = []

    def _get_account_lock(self, account_id: str) -> threading.RLock:
        with self._meta_lock:
            lock = self._account_locks.get(account_id)
            if lock is None:
                lock = threading.RLock()
                self._account_locks[account_id] = lock
            return lock

    @contextmanager
    def lock_account(self, account_id: str) -> Iterator[None]:
        lock = self._get_account_lock(account_id)
        lock.acquire()
        try:
            yield
        finally:
            lock.release()

    @contextmanager
    def lock_accounts(self, account_ids: tuple[str, ...]) -> Iterator[None]:
        acquired: list[threading.RLock] = []
        try:
            for account_id in sorted(set(account_ids)):
                lock = self._get_account_lock(account_id)
                lock.acquire()
                acquired.append(lock)
            yield
        finally:
            for lock in reversed(acquired):
                lock.release()

    def get_account(self, account_id: str) -> Account | None:
        with self._meta_lock:
            acct = self._accounts.get(account_id)
            return acct.clone() if acct is not None else None

    def put_account(self, account: Account) -> None:
        with self._meta_lock:
            self._accounts[account.account_id] = account.clone()

    def list_accounts(self) -> list[Account]:
        with self._meta_lock:
            return [self._accounts[k].clone() for k in sorted(self._accounts)]

    def append_transaction(self, tx: Transaction) -> None:
        with self._meta_lock:
            self._transactions.append(Transaction.from_dict(tx.to_dict()))

    def commit_transfer(self, source: Account, target: Account, tx: Transaction) -> None:
        """Atomically persist both transfer accounts and the transaction record."""
        with self._meta_lock:
            self._accounts[source.account_id] = source.clone()
            self._accounts[target.account_id] = target.clone()
            self._transactions.append(Transaction.from_dict(tx.to_dict()))

    def list_transactions(self, account_id: str | None = None) -> list[Transaction]:
        with self._meta_lock:
            return [
                Transaction.from_dict(tx.to_dict())
                for tx in self._transactions
                if account_id is None or tx.source_account_id == account_id or tx.target_account_id == account_id
            ]

    def get_idempotency(self, key: str) -> IdempotencyRecord | None:
        with self._meta_lock:
            rec = self._idempotency.get(key)
            return rec.clone() if rec is not None else None

    def put_idempotency(self, record: IdempotencyRecord) -> None:
        with self._meta_lock:
            self._idempotency[record.key] = record.clone()

    def delete_idempotency(self, key: str) -> bool:
        with self._meta_lock:
            return self._idempotency.pop(key, None) is not None

    def list_idempotency(self) -> list[IdempotencyRecord]:
        with self._meta_lock:
            return [self._idempotency[k].clone() for k in sorted(self._idempotency)]

    def get_quota_usage(self, account_id: str, window_start: int) -> tuple[int, int]:
        with self._meta_lock:
            pair = self._quota_usage.get(account_id, {}).get(str(window_start))
            return (0, 0) if pair is None else (int(pair[0]), int(pair[1]))

    def set_quota_usage(self, account_id: str, window_start: int, count: int, amount: int) -> None:
        with self._meta_lock:
            self._quota_usage.setdefault(account_id, {})[str(window_start)] = [int(count), int(amount)]

    def get_approval(self, request_id: str) -> ApprovalRequest | None:
        with self._meta_lock:
            req = self._approvals.get(request_id)
            return req.clone() if req is not None else None

    def put_approval(self, request: ApprovalRequest) -> None:
        with self._meta_lock:
            self._approvals[request.request_id] = request.clone()

    def list_approvals(self, status: str | None = None) -> list[ApprovalRequest]:
        with self._meta_lock:
            return [
                self._approvals[k].clone()
                for k in sorted(self._approvals)
                if status is None or self._approvals[k].status == status
            ]

    def append_audit_event(self, event: AuditEvent, max_events: int) -> None:
        with self._meta_lock:
            self._audit_events.append(AuditEvent.from_dict(event.to_dict()))
            overflow = len(self._audit_events) - max_events
            if overflow > 0:
                del self._audit_events[:overflow]

    def list_audit_events(self, entity_id: str | None = None) -> list[AuditEvent]:
        with self._meta_lock:
            return [
                AuditEvent.from_dict(evt.to_dict())
                for evt in self._audit_events
                if entity_id is None or evt.entity_id == entity_id
            ]

    def snapshot_dict(self) -> dict[str, Any]:
        """Serialize full storage state into a JSON-compatible dictionary."""
        with self._meta_lock:
            return {
                "snapshot_version": SNAPSHOT_VERSION,
                "accounts": [a.to_dict() for a in self.list_accounts()],
                "transactions": [t.to_dict() for t in self._transactions],
                "idempotency": [r.to_dict() for r in self.list_idempotency()],
                "quota_usage": {
                    aid: {w: list(v) for w, v in buckets.items()}
                    for aid, buckets in sorted(self._quota_usage.items())
                },
                "approvals": [r.to_dict() for r in self.list_approvals()],
                "audit_events": [e.to_dict() for e in self._audit_events],
            }

    def restore_dict(self, data: dict[str, Any]) -> None:
        """Replace in-memory state from a serialized snapshot dictionary."""
        with self._meta_lock:
            self._accounts = {e["account_id"]: Account.from_dict(e) for e in data.get("accounts", [])}
            self._transactions = [Transaction.from_dict(e) for e in data.get("transactions", [])]
            self._idempotency = {e["key"]: IdempotencyRecord.from_dict(e) for e in data.get("idempotency", [])}
            self._quota_usage = {
                str(aid): {str(w): [int(p[0]), int(p[1])] for w, p in buckets.items()}
                for aid, buckets in data.get("quota_usage", {}).items()
            }
            self._approvals = {e["request_id"]: ApprovalRequest.from_dict(e) for e in data.get("approvals", [])}
            self._audit_events = [AuditEvent.from_dict(e) for e in data.get("audit_events", [])]

    def flush(self) -> None:
        return None


class JsonFileStorage(InMemoryStorage):
    """Durable storage backed by an atomically replaced JSON snapshot file."""

    def __init__(self, path: Path | str, *, auto_flush: bool = True) -> None:
        super().__init__()
        self.path = Path(path)
        self.auto_flush = auto_flush
        self._file_lock = threading.RLock()
        if self.path.exists():
            self.load()

    def load(self) -> None:
        """Load snapshot data from disk, raising StorageError on corruption."""
        with self._file_lock:
            try:
                raw_text = self.path.read_text(encoding="utf-8")
            except OSError as exc:
                raise StorageError(f"Failed to read snapshot: {self.path}", details={"path": str(self.path)}) from exc
            try:
                payload = json.loads(raw_text)
            except json.JSONDecodeError as exc:
                raise StorageError(f"Corrupted JSON snapshot: {self.path}", details={"path": str(self.path)}) from exc
            if not isinstance(payload, dict):
                raise StorageError("Snapshot root must be a JSON object", details={"path": str(self.path)})
            try:
                self.restore_dict(payload)
            except (KeyError, TypeError, ValueError) as exc:
                raise StorageError(f"Invalid snapshot schema: {self.path}", details={"path": str(self.path)}) from exc

    def flush(self) -> None:
        """Atomically persist the snapshot via temp file + fsync + os.replace."""
        with self._file_lock:
            encoded = json.dumps(self.snapshot_dict(), indent=2, sort_keys=True, ensure_ascii=False)
            tmp_path: Path | None = None
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                fd, raw_tmp = tempfile.mkstemp(prefix=f".{self.path.name}.", suffix=".tmp", dir=str(self.path.parent))
                tmp_path = Path(raw_tmp)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(encoded)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(str(tmp_path), str(self.path))
            except OSError as exc:
                if tmp_path is not None and tmp_path.exists():
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass
                raise StorageError(f"Failed to write snapshot: {self.path}", details={"path": str(self.path)}) from exc

    def _maybe_flush(self) -> None:
        if self.auto_flush:
            self.flush()

    def put_account(self, account: Account) -> None:
        super().put_account(account)
        self._maybe_flush()

    def append_transaction(self, tx: Transaction) -> None:
        super().append_transaction(tx)
        self._maybe_flush()

    def commit_transfer(self, source: Account, target: Account, tx: Transaction) -> None:
        super().commit_transfer(source, target, tx)
        self._maybe_flush()

    def put_idempotency(self, record: IdempotencyRecord) -> None:
        super().put_idempotency(record)
        self._maybe_flush()

    def delete_idempotency(self, key: str) -> bool:
        deleted = super().delete_idempotency(key)
        if deleted:
            self._maybe_flush()
        return deleted

    def set_quota_usage(self, account_id: str, window_start: int, count: int, amount: int) -> None:
        super().set_quota_usage(account_id, window_start, count, amount)
        self._maybe_flush()

    def put_approval(self, request: ApprovalRequest) -> None:
        super().put_approval(request)
        self._maybe_flush()

    def append_audit_event(self, event: AuditEvent, max_events: int) -> None:
        super().append_audit_event(event, max_events)
        self._maybe_flush()

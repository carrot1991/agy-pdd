"""Idempotency key reservation, replay, and expiration management."""

from __future__ import annotations

import hashlib
import json
import threading
from typing import Any

from ledgerflow.config import LedgerFlowConfig
from ledgerflow.errors import IdempotencyConflictError, ValidationError
from ledgerflow.models import (
    IDEMPOTENCY_STATUS_COMPLETED,
    IDEMPOTENCY_STATUS_IN_PROGRESS,
    IdempotencyRecord,
)
from ledgerflow.storage import StorageBackend


def compute_request_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 fingerprint for a request payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class IdempotencyStore:
    """Tracks idempotency keys to guarantee safe replay of retried mutations.

    Evolution seam (S-01): ``normalize_key`` currently preserves exact casing
    and whitespace, leaving normalization rules isolated in one method.
    """

    def __init__(self, storage: StorageBackend, config: LedgerFlowConfig) -> None:
        self._storage = storage
        self._config = config
        self._lock = threading.RLock()

    def normalize_key(self, key: str) -> str:
        """Validate an idempotency key before lookup or reservation.

        The base implementation preserves the caller's exact key text.
        """
        if not isinstance(key, str) or not key:
            raise ValidationError(
                "idempotency_key must be a non-empty string",
                details={"field": "idempotency_key"},
            )
        return key

    def is_expired(self, record: IdempotencyRecord, now: float) -> bool:
        """Return True when the record TTL has elapsed at timestamp ``now``."""
        return now >= record.expires_at

    def check_and_reserve(
        self,
        key: str,
        request_payload: dict[str, Any],
        *,
        ttl_seconds: float | None = None,
    ) -> dict[str, Any] | None:
        """Return a cached response on replay, or reserve ``key`` for execution.

        Raises:
            IdempotencyConflictError: When ``key`` exists with a different
                payload fingerprint or is currently in progress.
        """
        norm_key = self.normalize_key(key)
        request_hash = compute_request_hash(request_payload)
        effective_ttl = (
            self._config.idempotency_ttl_seconds
            if ttl_seconds is None
            else float(ttl_seconds)
        )
        if effective_ttl <= 0:
            raise ValidationError(
                "ttl_seconds must be positive",
                details={"ttl_seconds": effective_ttl},
            )

        with self._lock:
            now = self._config.now()
            existing = self._storage.get_idempotency(norm_key)
            if existing is not None:
                if self.is_expired(existing, now):
                    self._storage.delete_idempotency(norm_key)
                elif existing.request_hash != request_hash:
                    raise IdempotencyConflictError(
                        f"Idempotency key '{norm_key}' was already used with a different request payload",
                        details={"idempotency_key": norm_key, "reason": "payload_mismatch"},
                    )
                elif existing.status == IDEMPOTENCY_STATUS_COMPLETED:
                    return dict(existing.response) if existing.response is not None else {}
                else:
                    raise IdempotencyConflictError(
                        f"Idempotency key '{norm_key}' is currently in progress",
                        details={"idempotency_key": norm_key, "reason": "in_progress"},
                    )

            record = IdempotencyRecord(
                key=norm_key,
                request_hash=request_hash,
                status=IDEMPOTENCY_STATUS_IN_PROGRESS,
                created_at=now,
                expires_at=now + effective_ttl,
                response=None,
            )
            self._storage.put_idempotency(record)
            return None

    def complete(self, key: str, response: dict[str, Any]) -> IdempotencyRecord:
        """Mark a reserved idempotency key as completed with its response payload."""
        norm_key = self.normalize_key(key)
        with self._lock:
            existing = self._storage.get_idempotency(norm_key)
            if existing is None:
                raise IdempotencyConflictError(
                    f"Cannot complete unknown idempotency key '{norm_key}'",
                    details={"idempotency_key": norm_key, "reason": "not_reserved"},
                )
            existing.status = IDEMPOTENCY_STATUS_COMPLETED
            existing.response = dict(response)
            self._storage.put_idempotency(existing)
            return existing.clone()

    def release(self, key: str) -> bool:
        """Release an in-progress reservation when an operation fails before commit."""
        norm_key = self.normalize_key(key)
        with self._lock:
            existing = self._storage.get_idempotency(norm_key)
            if existing is None or existing.status == IDEMPOTENCY_STATUS_COMPLETED:
                return False
            return self._storage.delete_idempotency(norm_key)

    def purge_expired(self, *, now: float | None = None) -> int:
        """Delete all expired idempotency records and return the removed count."""
        effective_now = self._config.now() if now is None else float(now)
        removed = 0
        with self._lock:
            for record in self._storage.list_idempotency():
                if self.is_expired(record, effective_now):
                    if self._storage.delete_idempotency(record.key):
                        removed += 1
        return removed

    def get(self, key: str) -> IdempotencyRecord | None:
        """Look up an idempotency record by key without modifying state."""
        norm_key = self.normalize_key(key)
        with self._lock:
            return self._storage.get_idempotency(norm_key)

"""Domain exception hierarchy for LedgerFlow.

All domain error codes strictly start with the ``LF_`` prefix.
"""

from __future__ import annotations

from typing import Any


class LedgerFlowError(Exception):
    """Base class for all LedgerFlow domain exceptions."""

    default_code: str = "LF_ERROR"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        resolved_code = code if code is not None else self.default_code
        if not resolved_code.startswith("LF_"):
            raise ValueError(f"Error code must start with 'LF_': {resolved_code!r}")
        self.code: str = resolved_code
        self.message: str = message
        self.details: dict[str, Any] = dict(details) if details is not None else {}
        super().__init__(f"[{self.code}] {self.message}")

    def to_dict(self) -> dict[str, Any]:
        """Serialize error into a structured, secret-free dictionary."""
        return {
            "code": self.code,
            "message": self.message,
            "details": dict(self.details),
        }


class ValidationError(LedgerFlowError):
    """Raised when input arguments violate domain validation rules."""

    default_code = "LF_VALIDATION"


class AccountNotFoundError(LedgerFlowError):
    """Raised when a referenced account ID does not exist."""

    default_code = "LF_ACCOUNT_NOT_FOUND"


class InsufficientFundsError(LedgerFlowError):
    """Raised when an account balance cannot cover a withdrawal or transfer."""

    default_code = "LF_INSUFFICIENT_FUNDS"


class IdempotencyConflictError(LedgerFlowError):
    """Raised when an idempotency key is reused with a different payload."""

    default_code = "LF_IDEMPOTENCY_CONFLICT"


class QuotaExceededError(LedgerFlowError):
    """Raised when an outbound operation exceeds configured quota limits."""

    default_code = "LF_QUOTA_EXCEEDED"


class WorkflowStateError(LedgerFlowError):
    """Raised when an approval workflow transition is invalid."""

    default_code = "LF_WORKFLOW_STATE"


class StorageError(LedgerFlowError):
    """Raised when snapshot persistence or loading fails."""

    default_code = "LF_STORAGE"


class ConcurrencyError(LedgerFlowError):
    """Raised on optimistic version mismatch or concurrent state conflict."""

    default_code = "LF_CONCURRENCY"

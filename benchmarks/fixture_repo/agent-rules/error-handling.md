# Error Handling Rules

Consistent error reporting ensures callers, audit logs, and automated verifiers can reason about failures reliably.

## 1. Unified Exception Hierarchy

- Every domain exception MUST inherit from `LedgerFlowError` in `ledgerflow.errors`.
- Every `LedgerFlowError` carries:
  - `code: str` — machine-readable code with mandatory `LF_` prefix.
  - `message: str` — concise human-readable description without secrets.
  - `details: dict[str, Any]` — optional structured metadata (account IDs, versions, limits).
- Use the dedicated subclass for each failure mode:
  - `ValidationError` (`LF_VALIDATION`)
  - `AccountNotFoundError` (`LF_ACCOUNT_NOT_FOUND`)
  - `InsufficientFundsError` (`LF_INSUFFICIENT_FUNDS`)
  - `IdempotencyConflictError` (`LF_IDEMPOTENCY_CONFLICT`)
  - `QuotaExceededError` (`LF_QUOTA_EXCEEDED`)
  - `WorkflowStateError` (`LF_WORKFLOW_STATE`)
  - `StorageError` (`LF_STORAGE`)
  - `ConcurrencyError` (`LF_CONCURRENCY`)

## 2. Exception Chaining

- When translating a low-level exception (such as `OSError`, `json.JSONDecodeError`, or `KeyError`) into a domain error, ALWAYS preserve causality using `raise DomainError(...) from exc`.
- Never discard the original cause with bare `raise DomainError(...)` inside an `except` block.

## 3. No Silent Swallowing

- Do NOT swallow errors with `except Exception: pass` or silently return empty dicts/lists/`None` when storage corruption, I/O errors, or invariant violations occur.
- If a compensating action or audit write cannot recover, surface the failure clearly or record an explicit error event before re-raising.

## 4. Safe Serialization

- CLI and service error payloads should use `error.to_dict()` returning `{"code": ..., "message": ..., "details": ...}`.
- Never include raw tokens, passwords, signing keys, or stack traces in user-facing error details.

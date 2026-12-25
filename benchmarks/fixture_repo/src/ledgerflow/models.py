"""Domain dataclass models and validation helpers for LedgerFlow."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from ledgerflow.errors import ValidationError

ACCOUNT_STATUS_ACTIVE = "ACTIVE"
ACCOUNT_STATUS_FROZEN = "FROZEN"
ACCOUNT_STATUS_CLOSED = "CLOSED"
VALID_ACCOUNT_STATUSES = (ACCOUNT_STATUS_ACTIVE, ACCOUNT_STATUS_FROZEN, ACCOUNT_STATUS_CLOSED)

ACCOUNT_TIER_STANDARD = "STANDARD"
ACCOUNT_TIER_PREMIUM = "PREMIUM"
ACCOUNT_TIER_ENTERPRISE = "ENTERPRISE"
VALID_ACCOUNT_TIERS = (ACCOUNT_TIER_STANDARD, ACCOUNT_TIER_PREMIUM, ACCOUNT_TIER_ENTERPRISE)

TX_TYPE_DEPOSIT = "DEPOSIT"
TX_TYPE_WITHDRAW = "WITHDRAW"
TX_TYPE_TRANSFER = "TRANSFER"
VALID_TX_TYPES = (TX_TYPE_DEPOSIT, TX_TYPE_WITHDRAW, TX_TYPE_TRANSFER)

APPROVAL_STATUS_PENDING = "PENDING"
APPROVAL_STATUS_APPROVED = "APPROVED"
APPROVAL_STATUS_REJECTED = "REJECTED"
APPROVAL_STATUS_CANCELLED = "CANCELLED"
APPROVAL_STATUS_EXECUTED = "EXECUTED"
VALID_APPROVAL_STATUSES = (
    APPROVAL_STATUS_PENDING,
    APPROVAL_STATUS_APPROVED,
    APPROVAL_STATUS_REJECTED,
    APPROVAL_STATUS_CANCELLED,
    APPROVAL_STATUS_EXECUTED,
)

IDEMPOTENCY_STATUS_IN_PROGRESS = "IN_PROGRESS"
IDEMPOTENCY_STATUS_COMPLETED = "COMPLETED"


def require_non_empty_str(value: Any, field_name: str) -> str:
    """Validate and return a stripped non-empty string."""
    if not isinstance(value, str) or not value.strip():
        raise ValidationError(f"{field_name} must be a non-empty string", details={"field": field_name})
    return value.strip()


def require_int_amount(value: Any, field_name: str = "amount", *, allow_zero: bool = False) -> int:
    """Validate monetary integer minor-unit amount and reject booleans/floats."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValidationError(
            f"{field_name} must be an integer minor-unit amount",
            details={"field": field_name, "type": type(value).__name__},
        )
    if (allow_zero and value < 0) or (not allow_zero and value <= 0):
        qualifier = "non-negative" if allow_zero else "greater than zero"
        raise ValidationError(
            f"{field_name} must be {qualifier}",
            details={"field": field_name, "value": value},
        )
    return value


def require_currency(value: Any, field_name: str = "currency") -> str:
    """Validate a 3-letter uppercase currency code."""
    cleaned = require_non_empty_str(value, field_name).upper()
    if len(cleaned) != 3 or not cleaned.isalpha():
        raise ValidationError(
            f"{field_name} must be a 3-letter currency code",
            details={"field": field_name, "value": value},
        )
    return cleaned


@dataclass
class Account:
    """Ledger account with integer minor-unit balance and optimistic version."""

    account_id: str
    owner_id: str
    currency: str = "USD"
    balance: int = 0
    status: str = ACCOUNT_STATUS_ACTIVE
    tier: str = ACCOUNT_TIER_STANDARD
    version: int = 1
    created_at: float = 0.0
    updated_at: float = 0.0
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Account:
        return cls(
            account_id=str(data["account_id"]),
            owner_id=str(data["owner_id"]),
            currency=str(data.get("currency", "USD")),
            balance=int(data.get("balance", 0)),
            status=str(data.get("status", ACCOUNT_STATUS_ACTIVE)),
            tier=str(data.get("tier", ACCOUNT_TIER_STANDARD)),
            version=int(data.get("version", 1)),
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            metadata=dict(data.get("metadata") or {}),
        )

    def clone(self) -> Account:
        return Account.from_dict(self.to_dict())


@dataclass
class Transaction:
    """Immutable ledger entry produced by a balance mutation."""

    tx_id: str
    tx_type: str
    amount: int
    currency: str
    created_at: float
    source_account_id: str | None = None
    target_account_id: str | None = None
    source_balance_after: int | None = None
    target_balance_after: int | None = None
    idempotency_key: str | None = None
    reference: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Transaction:
        return cls(
            tx_id=str(data["tx_id"]),
            tx_type=str(data["tx_type"]),
            amount=int(data["amount"]),
            currency=str(data["currency"]),
            created_at=float(data["created_at"]),
            source_account_id=data.get("source_account_id"),
            target_account_id=data.get("target_account_id"),
            source_balance_after=data.get("source_balance_after"),
            target_balance_after=data.get("target_balance_after"),
            idempotency_key=data.get("idempotency_key"),
            reference=data.get("reference"),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass
class IdempotencyRecord:
    """Tracked idempotency reservation and cached response payload."""

    key: str
    request_hash: str
    status: str
    created_at: float
    expires_at: float
    response: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> IdempotencyRecord:
        resp = data.get("response")
        return cls(
            key=str(data["key"]),
            request_hash=str(data["request_hash"]),
            status=str(data["status"]),
            created_at=float(data["created_at"]),
            expires_at=float(data["expires_at"]),
            response=dict(resp) if isinstance(resp, dict) else None,
        )

    def clone(self) -> IdempotencyRecord:
        return IdempotencyRecord.from_dict(self.to_dict())


@dataclass
class QuotaRule:
    """Fixed-window outbound rate and volume quota rule."""

    window_seconds: int
    max_count: int
    max_amount: int
    name: str = "default"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> QuotaRule:
        return cls(
            window_seconds=int(data["window_seconds"]),
            max_count=int(data["max_count"]),
            max_amount=int(data["max_amount"]),
            name=str(data.get("name", "default")),
        )


@dataclass
class ApprovalRequest:
    """Large-amount transfer approval request with optimistic locking version."""

    request_id: str
    source_account_id: str
    target_account_id: str
    amount: int
    currency: str
    requested_by: str
    reason: str
    status: str = APPROVAL_STATUS_PENDING
    version: int = 1
    created_at: float = 0.0
    updated_at: float = 0.0
    decided_by: str | None = None
    decision_note: str | None = None
    executed_tx_id: str | None = None
    idempotency_key: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ApprovalRequest:
        return cls(
            request_id=str(data["request_id"]),
            source_account_id=str(data["source_account_id"]),
            target_account_id=str(data["target_account_id"]),
            amount=int(data["amount"]),
            currency=str(data["currency"]),
            requested_by=str(data["requested_by"]),
            reason=str(data.get("reason", "")),
            status=str(data.get("status", APPROVAL_STATUS_PENDING)),
            version=int(data.get("version", 1)),
            created_at=float(data.get("created_at", 0.0)),
            updated_at=float(data.get("updated_at", 0.0)),
            decided_by=data.get("decided_by"),
            decision_note=data.get("decision_note"),
            executed_tx_id=data.get("executed_tx_id"),
            idempotency_key=data.get("idempotency_key"),
            metadata=dict(data.get("metadata") or {}),
        )

    def clone(self) -> ApprovalRequest:
        return ApprovalRequest.from_dict(self.to_dict())


@dataclass
class AuditEvent:
    """Structured audit log event capturing actor, action, and metadata."""

    event_id: str
    action: str
    actor: str
    entity_type: str
    entity_id: str
    outcome: str
    timestamp: float
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AuditEvent:
        return cls(
            event_id=str(data["event_id"]),
            action=str(data["action"]),
            actor=str(data["actor"]),
            entity_type=str(data["entity_type"]),
            entity_id=str(data["entity_id"]),
            outcome=str(data["outcome"]),
            timestamp=float(data["timestamp"]),
            metadata=dict(data.get("metadata") or {}),
        )

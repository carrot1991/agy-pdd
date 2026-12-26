"""Account freeze reason validation policy."""

from __future__ import annotations

from ledgerflow.errors import ValidationError


def validate_freeze_note(reason: str, *, min_len: int = 3) -> str:
    """Ensure a freeze reason meets minimum length requirements."""
    cleaned = str(reason or "").strip()
    if len(cleaned) < min_len:
        raise ValidationError("freeze reason is too short", details={"min_len": min_len})
    return cleaned

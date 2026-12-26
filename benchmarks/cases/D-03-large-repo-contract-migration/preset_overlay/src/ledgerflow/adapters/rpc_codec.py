"""Canonical JSON RPC encoder/decoder."""

from __future__ import annotations

import json
from typing import Any

from ledgerflow.errors import ValidationError


def decode_rpc_payload(raw: str) -> dict[str, Any]:
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationError("invalid RPC JSON payload") from exc
    if not isinstance(parsed, dict):
        raise ValidationError("RPC payload must be a JSON object")
    return parsed

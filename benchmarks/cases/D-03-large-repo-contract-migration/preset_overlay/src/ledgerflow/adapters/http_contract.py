"""HTTP response envelope serializer."""

from __future__ import annotations

from typing import Any

from ledgerflow.errors import LedgerFlowError


def ok_response(data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": dict(data)}


def error_response(exc: LedgerFlowError) -> dict[str, Any]:
    return {"ok": False, "error": exc.to_dict()}

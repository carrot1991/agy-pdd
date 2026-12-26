"""Structured dump helper for ledger snapshots."""

from __future__ import annotations

import json
from typing import Any

from ledgerflow.service import LedgerFlowService


def dump_accounts_json(service: LedgerFlowService) -> str:
    """Export all accounts as a canonical JSON array."""
    payload: list[dict[str, Any]] = [a.to_dict() for a in service.list_accounts()]
    return json.dumps(payload, indent=2, sort_keys=True, ensure_ascii=False)

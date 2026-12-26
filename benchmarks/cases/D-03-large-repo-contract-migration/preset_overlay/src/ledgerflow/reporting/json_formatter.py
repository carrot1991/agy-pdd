"""Canonical JSON formatting for report outputs."""

from __future__ import annotations

import json
from typing import Any


def format_report_json(payload: dict[str, Any], *, indent: int = 2) -> str:
    """Serialize a report payload with sorted keys."""
    return json.dumps(payload, indent=indent, sort_keys=True, ensure_ascii=False)

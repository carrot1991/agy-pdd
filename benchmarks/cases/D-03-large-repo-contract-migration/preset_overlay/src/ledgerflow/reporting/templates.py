"""Report metadata templates."""

from __future__ import annotations

from typing import Any


def build_report_envelope(report_type: str, body: dict[str, Any]) -> dict[str, Any]:
    """Wrap a report body in a standard versioned envelope."""
    return {"schema": "ledgerflow.report.v1", "report_type": report_type, "body": dict(body)}

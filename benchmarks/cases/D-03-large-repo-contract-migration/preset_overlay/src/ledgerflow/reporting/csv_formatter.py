"""Deterministic CSV formatting helpers for reports."""

from __future__ import annotations

import csv
import io
from typing import Any, Sequence


def format_rows_as_csv(fieldnames: Sequence[str], rows: Sequence[dict[str, Any]]) -> str:
    """Serialize report rows to a deterministic UTF-8 CSV string."""
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=list(fieldnames), extrasaction="ignore")
    writer.writeheader()
    for row in rows:
        writer.writerow(row)
    return buf.getvalue()

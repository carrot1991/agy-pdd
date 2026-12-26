"""Atomic text archive writer."""

from __future__ import annotations

import os
import tempfile
from pathlib import Path

from ledgerflow.errors import StorageError


def write_text_atomic(target: Path, content: str) -> None:
    """Persist UTF-8 text atomically using temp file and os.replace."""
    tmp_path: Path | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, raw_tmp = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent))
        tmp_path = Path(raw_tmp)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(tmp_path), str(target))
    except OSError as exc:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise StorageError(f"Failed to write archive {target}") from exc

"""Helpers for protecting locally generated personal-data files."""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

PRIVATE_FILE_MODE = 0o600


def restrict_file_permissions(path: str | Path) -> None:
    """Make a generated file readable and writable only by its owner."""
    os.chmod(path, PRIVATE_FILE_MODE)


def write_private_json(path: str | Path, value: Any) -> None:
    """Write JSON with owner-only permissions from the moment it is created."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.", dir=target.parent
    )
    try:
        os.chmod(temporary_name, PRIVATE_FILE_MODE)
        handle = os.fdopen(descriptor, "w", encoding="utf-8")
        descriptor = -1
        with handle:
            json.dump(value, handle, indent=2)
        os.replace(temporary_name, target)
        restrict_file_permissions(target)
    except Exception:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass
        raise

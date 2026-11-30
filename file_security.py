"""Helpers for protecting locally generated personal-data files."""

from __future__ import annotations

import json
import os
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
    descriptor = os.open(
        target,
        os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
        PRIVATE_FILE_MODE,
    )
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2)
    restrict_file_permissions(target)

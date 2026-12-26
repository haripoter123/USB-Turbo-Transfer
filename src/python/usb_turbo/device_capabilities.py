from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .app_paths import app_data_dir


def _path(device_id: str) -> Path:
    root = app_data_dir() / "devices"
    return root / (hashlib.sha256(device_id.encode("utf-8")).hexdigest() + ".json")


def get_rename_support(device_id: str) -> bool | None:
    try:
        return bool(json.loads(_path(device_id).read_text(encoding="utf-8"))["rename_supported"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def save_rename_support(device_id: str, supported: bool) -> None:
    # This is only a performance/compatibility hint. A read-only profile or
    # locked AppData directory must not fail a transfer or device diagnostic.
    try:
        path = _path(device_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps({"rename_supported": supported}), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass

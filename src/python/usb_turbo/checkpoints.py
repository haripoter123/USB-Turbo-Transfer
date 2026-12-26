from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .app_paths import app_data_dir


class CheckpointStore:
    """Per-job atomic checkpoint for resuming completed files after a disconnect."""

    def __init__(self, *identity_parts: str):
        identity = json.dumps(identity_parts, ensure_ascii=False, separators=(",", ":"))
        key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        self.path = app_data_dir() / "jobs" / f"{key}.json"
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
            self.completed = payload.get("completed", {})
        except (OSError, ValueError, TypeError):
            self.completed = {}
        self.had_completed = bool(self.completed)

    @staticmethod
    def fingerprint(size: int, mtime_ns: int) -> dict[str, int]:
        return {"size": int(size), "mtime_ns": int(mtime_ns)}

    def matches(self, relative_path: str, fingerprint: dict, remote_size: int,
                remote_id: str | None = None) -> bool:
        record = self.completed.get(relative_path)
        if not record or record.get("source") != fingerprint or int(record.get("remote_size", -1)) != remote_size:
            return False
        return remote_id is None or record.get("remote_id") == remote_id

    def mark(self, relative_path: str, fingerprint: dict, remote_size: int,
             remote_id: str | None = None, sha256: str | None = None) -> None:
        self.completed[relative_path] = {"source": fingerprint, "remote_size": int(remote_size),
                                         "remote_id": remote_id, "sha256": sha256}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".tmp")
        temp.write_text(json.dumps({"completed": self.completed}, ensure_ascii=False), encoding="utf-8")
        os.replace(temp, self.path)

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)

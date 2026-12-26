from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path


class ObjectKind(str, Enum):
    FILE = "file"
    DIRECTORY = "directory"


@dataclass(frozen=True)
class DeviceInfo:
    device_id: str
    friendly_name: str


@dataclass(frozen=True)
class RemoteObject:
    object_id: str
    parent_id: str
    name: str
    kind: ObjectKind
    size: int = 0


@dataclass
class TransferSummary:
    succeeded: int = 0
    overwritten: int = 0
    skipped: int = 0
    resumed: int = 0
    file_count: int = 0
    directory_count: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    bytes_transferred: int = 0
    elapsed_seconds: float = 0.0
    peak_rate_mib_s: float = 0.0
    directory_creation_seconds: float = 0.0
    integrity_seconds: float = 0.0


@dataclass(frozen=True)
class LocalFile:
    path: Path
    relative_path: Path
    size: int

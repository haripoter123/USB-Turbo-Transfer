from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Callable


CHUNK_SIZE = 1024 * 1024


def copy_stream_atomic(
    reader,
    destination: Path,
    expected_size: int,
    progress: Callable[[int], None] | None = None,
    verify_sha256: bool = False,
) -> tuple[int, str | None]:
    """Write to a sibling temporary file, validate, then atomically replace locally."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256() if verify_sha256 else None
    total = 0
    fd, temp_name = tempfile.mkstemp(prefix=f".{destination.name}.", suffix=".part", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                block = reader.read(CHUNK_SIZE)
                if not block:
                    break
                out.write(block)
                total += len(block)
                if digest:
                    digest.update(block)
                if progress:
                    progress(total)
            out.flush()
            os.fsync(out.fileno())
        if total != expected_size:
            raise IOError(f"Size mismatch: expected {expected_size}, received {total}")
        os.replace(temp_name, destination)
        return total, digest.hexdigest() if digest else None
    except BaseException:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise

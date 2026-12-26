from __future__ import annotations

import hashlib
import tempfile
import uuid
from pathlib import Path
from typing import Callable

from .native import read_children, require_backend
from .transfer import ROOT_OBJECT_ID, _stage_and_replace
from .device_capabilities import save_rename_support


def diagnose_device(device_id: str, progress: Callable[[str], None] = lambda _text: None) -> dict:
    """Run a bounded create/write/read/rename/delete check in a unique test folder."""
    progress("Opening the WPD device…")
    session = require_backend().Session(device_id)
    root_items = read_children(session, ROOT_OBJECT_ID)
    progress(f"Found {len(root_items)} root storage object(s).")
    storages = [item for item in root_items if item["kind"] == "directory"]
    if not storages:
        raise RuntimeError("WPD device exposed no browsable storage object")
    storage = storages[0]
    folder_name = f"USB-Turbo-Diagnostic-{uuid.uuid4().hex[:12]}"
    folder_id = session.create_folder(storage["object_id"], folder_name)
    progress(f"Created temporary test folder {folder_name}.")
    test_id = None
    rename_supported = False
    overwrite_supported = False
    payload = b"USB Turbo Transfer WPD diagnostic\x00\xd0\x90\xd1\x80\xd0\xb8\n"
    try:
        with tempfile.TemporaryDirectory(prefix="usb-turbo-diag-") as temp:
            source = Path(temp) / "diagnostic.txt"
            readback = Path(temp) / "readback.txt"
            source.write_bytes(payload)
            test_id = session.upload(folder_id, source.name, str(source), len(payload), 64 * 1024)
            progress("Created the diagnostic file; verifying its size and reading it back…")
            items = read_children(session, folder_id)
            item = next((entry for entry in items if entry["object_id"] == test_id), None)
            if item is None or int(item.get("size", -1)) != len(payload):
                raise IOError("Test object did not appear with the expected size")
            count = session.download(test_id, str(readback), 64 * 1024)
            if count != len(payload) or _sha256(source) != _sha256(readback):
                raise IOError("Test read-back content did not match")
            progress("Write/read content check passed; probing rename support…")
            try:
                renamed = "diagnostic-renamed.txt"
                session.rename(test_id, renamed)
                rename_supported = True
            except Exception:
                rename_supported = False
            save_rename_support(device_id, rename_supported)
            progress(f"Rename support: {'yes' if rename_supported else 'no'}; testing overwrite path…")
            replacement = Path(temp) / "replacement.txt"
            replacement_payload = b"USB Turbo overwrite verification\x00new-data\n"
            replacement.write_bytes(replacement_payload)
            current = next(entry for entry in read_children(session, folder_id)
                           if entry["object_id"] == test_id)
            overwrite_supported, replacement_id = _stage_and_replace(
                session, folder_id, renamed if rename_supported else source.name,
                replacement, len(replacement_payload), 64 * 1024,
                lambda: False, lambda _count: None, True, rename_supported,
                status=progress,
            )
            current = next(entry for entry in read_children(session, folder_id)
                           if entry["name"] == (renamed if rename_supported else source.name))
            test_id = current["object_id"]
            second_readback = Path(temp) / "overwrite-readback.txt"
            session.download(test_id, str(second_readback), 64 * 1024)
            if _sha256(second_readback) != _sha256(replacement):
                raise IOError("Overwrite fallback read-back did not match")
            progress("Overwrite read-back passed; cleaning up test objects…")
        return {"root_objects": len(root_items), "storage": storage["name"], "test_folder": folder_name,
                "write_read_verified": True, "rename_supported": rename_supported,
                "overwrite_supported": overwrite_supported,
                "cleanup_complete": True}
    finally:
        if test_id:
            try:
                session.remove(test_id)
            except Exception as exc:
                raise RuntimeError(f"Could not clean test file in {folder_name}: {exc}")
        try:
            session.remove(folder_id)
        except Exception as exc:
            raise RuntimeError(f"Could not clean diagnostic folder {folder_name}: {exc}")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(65536):
            digest.update(block)
    return digest.hexdigest()

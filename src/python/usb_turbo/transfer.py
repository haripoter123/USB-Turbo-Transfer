from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
import time
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Callable

from .manifest import scan_tree
from .models import TransferSummary
from .native import operation_aborted, read_children, require_backend
from .device_capabilities import get_rename_support
from .app_paths import app_data_dir
from .checkpoints import CheckpointStore

ROOT_OBJECT_ID = "DEVICE"
_UNSET = object()
BUFFER_SIZES = (64 * 1024, 256 * 1024, 512 * 1024, 1024 * 1024, 2 * 1024 * 1024,
                4 * 1024 * 1024, 8 * 1024 * 1024)


class Cancelled(Exception):
    pass


class ManualRecoveryRequired(RuntimeError):
    """State on the device may be partially changed; retry only after inspection."""


def _write_recovery_journal(path: Path, *, state: str, backup_path: Path,
                            parent_id: str, existing: dict, final_name: str,
                            old_size: int, stage_id: str | None) -> None:
    record = {
        "schema_version": 1,
        "updated_utc": datetime.now(timezone.utc).isoformat(),
        "state": state,
        "recovery_file": str(backup_path),
        "remote_name": final_name,
        "remote_parent_id": parent_id,
        "remote_object_id": str(existing["object_id"]),
        "old_size": old_size,
        "staged_object_id": stage_id,
    }
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _cleanup_recovery_files(backup_path: Path, journal_path: Path) -> list[str]:
    """Remove local recovery artifacts without letting cleanup alter remote outcome."""
    try:
        backup_path.unlink(missing_ok=True)
    except OSError as exc:
        # Keep the journal whenever the backup remains, so the file stays discoverable.
        return [f"Could not remove recovery copy {backup_path}: {exc}"]
    try:
        journal_path.unlink(missing_ok=True)
    except OSError as exc:
        return [f"Could not remove recovery journal {journal_path}: {exc}"]
    return []


def _check_cancel(cancel: Callable[[], bool]) -> None:
    if cancel():
        raise Cancelled("Cancelled by user")


def _children_index(session, parent_id: str) -> dict[str, dict]:
    return {str(obj["name"]): obj for obj in read_children(session, parent_id)}


def _verify_remote(session, object_id: str, parent_id: str, expected_size: int,
                   source: Path, chunk_size: int, measured=lambda _seconds: None) -> None:
    started = time.perf_counter()
    try:
        if int(session.object_size(object_id)) != expected_size:
            raise IOError(f"Committed object size did not verify: {source.name}")
        with tempfile.TemporaryDirectory(prefix="usb-turbo-verify-") as temp_dir:
            readback = Path(temp_dir) / "readback.bin"
            received = session.download(object_id, str(readback), chunk_size, lambda _count: None)
            if received != expected_size or _sha256(source) != _sha256(readback):
                raise IOError(f"SHA-256 read-back verification failed: {source.name}")
    finally:
        measured(time.perf_counter() - started)


def _verify_size(session, object_id: str, expected_size: int, name: str, measured) -> None:
    started = time.perf_counter()
    try:
        if int(session.object_size(object_id)) != expected_size:
            raise IOError(f"Committed object size did not verify: {name}")
    finally:
        measured(time.perf_counter() - started)


def _replace_without_remote_rename(session, parent_id: str, existing: dict, stage_id: str | None,
                                  final_name: str, source: Path, size: int, chunk_size: int,
                                  progress, verify_sha256: bool, status: Callable[[str], None],
                                  measured=lambda _seconds: None) -> str:
    recovery_dir = app_data_dir() / "recovery"
    recovery_dir.mkdir(parents=True, exist_ok=True)
    backup_path = recovery_dir / f"{uuid.uuid4().hex}.bak"
    journal_path = backup_path.with_suffix(".json")
    old_size = int(existing.get("size", 0))
    old_deleted = False
    new_object_id = None
    try:
        status("Backing up the old phone file to local recovery storage…")
        _write_recovery_journal(journal_path, state="backup_in_progress", backup_path=backup_path,
                                parent_id=parent_id, existing=existing, final_name=final_name,
                                old_size=old_size, stage_id=stage_id)
        recovered = session.download(existing["object_id"], str(backup_path), chunk_size, lambda _count: None)
        if recovered != old_size:
            raise IOError(f"Could not stage a verified local backup of the existing file: {final_name}")
        _write_recovery_journal(journal_path, state="backup_verified", backup_path=backup_path,
                                parent_id=parent_id, existing=existing, final_name=final_name,
                                old_size=old_size, stage_id=stage_id)
        if stage_id:
            status("Removing the staged upload to free phone storage…")
            session.remove(stage_id)
        old_deleted = True
        status("Replacing the old phone file…")
        session.remove(existing["object_id"])
        _write_recovery_journal(journal_path, state="old_remote_removed", backup_path=backup_path,
                                parent_id=parent_id, existing=existing, final_name=final_name,
                                old_size=old_size, stage_id=stage_id)
        status("Uploading the replacement under its final name…")
        new_object_id = session.upload(parent_id, final_name, str(source), size, chunk_size, progress)
        if verify_sha256:
            _verify_remote(session, new_object_id, parent_id, size, source, chunk_size, measured)
        else:
            _verify_size(session, new_object_id, size, final_name, measured)
        cleanup_warnings = []
        try:
            _write_recovery_journal(journal_path, state="replacement_verified", backup_path=backup_path,
                                    parent_id=parent_id, existing=existing, final_name=final_name,
                                    old_size=old_size, stage_id=stage_id)
        except OSError as exc:
            cleanup_warnings.append(f"Could not update recovery journal {journal_path}: {exc}")
        else:
            cleanup_warnings = _cleanup_recovery_files(backup_path, journal_path)
        if cleanup_warnings:
            status("WARNING: Replacement was verified on the phone, but recovery cleanup is incomplete. "
                   f"Inspect {backup_path} and {journal_path}. " + "; ".join(cleanup_warnings))
        return new_object_id
    except Exception as transfer_error:
        if new_object_id:
            try:
                session.remove(new_object_id)
            except Exception:
                pass
        if old_deleted:
            try:
                status("Replacement failed; attempting to restore the original…")
                if any(x["object_id"] == existing["object_id"] for x in read_children(session, parent_id)):
                    cleanup_warnings = []
                    try:
                        _write_recovery_journal(journal_path, state="original_preserved", backup_path=backup_path,
                                                parent_id=parent_id, existing=existing, final_name=final_name,
                                                old_size=old_size, stage_id=stage_id)
                    except OSError as exc:
                        cleanup_warnings.append(f"Could not update recovery journal {journal_path}: {exc}")
                    else:
                        cleanup_warnings = _cleanup_recovery_files(backup_path, journal_path)
                    cleanup_note = (f" Recovery cleanup is incomplete; inspect {backup_path} and {journal_path}. "
                                    + "; ".join(cleanup_warnings)) if cleanup_warnings else ""
                    if cleanup_warnings:
                        status("WARNING: Original file is still present; recovery cleanup is incomplete. "
                               + cleanup_note)
                    raise ManualRecoveryRequired(
                        f"Overwrite failed; original file is still present. {transfer_error}.{cleanup_note}")
                restored_id = session.upload(parent_id, final_name, str(backup_path), old_size,
                                             chunk_size, lambda _count: None)
                if int(session.object_size(restored_id)) != old_size:
                    raise IOError("Restored file size did not verify")
                cleanup_warnings = []
                try:
                    _write_recovery_journal(journal_path, state="original_restored", backup_path=backup_path,
                                            parent_id=parent_id, existing=existing, final_name=final_name,
                                            old_size=old_size, stage_id=stage_id)
                except OSError as exc:
                    cleanup_warnings.append(f"Could not update recovery journal {journal_path}: {exc}")
                else:
                    cleanup_warnings = _cleanup_recovery_files(backup_path, journal_path)
                cleanup_note = ""
                if cleanup_warnings:
                    cleanup_note = (f" Local recovery cleanup is incomplete; inspect {backup_path} and "
                                    f"{journal_path}. " + "; ".join(cleanup_warnings))
                    status("WARNING: Original file was restored; local recovery cleanup is incomplete. "
                           + cleanup_note)
                if isinstance(transfer_error, Cancelled):
                    raise Cancelled(f"{transfer_error}; original file was restored.{cleanup_note}")
                raise ManualRecoveryRequired(
                    f"Overwrite failed; original file was restored. {transfer_error}.{cleanup_note}")
            except Cancelled:
                raise
            except ManualRecoveryRequired:
                raise
            except Exception as restore_error:
                try:
                    _write_recovery_journal(journal_path, state="restore_failed", backup_path=backup_path,
                                            parent_id=parent_id, existing=existing, final_name=final_name,
                                            old_size=old_size, stage_id=stage_id)
                except OSError:
                    pass
                raise ManualRecoveryRequired(
                    f"Overwrite failed and the original could not be restored to the phone. "
                    f"A local recovery copy remains at {backup_path}. "
                    f"Transfer error: {transfer_error}; restore error: {restore_error}. "
                    f"Recovery journal: {journal_path}"
                )
        cleanup_warnings = _cleanup_recovery_files(backup_path, journal_path)
        if cleanup_warnings:
            status("WARNING: The original file was not removed; recovery cleanup is incomplete. "
                   f"Inspect {backup_path} and {journal_path}. " + "; ".join(cleanup_warnings))
        raise


def validate_component(name: str) -> str:
    """Reject device-controlled names that could escape a local destination or be ambiguous."""
    if not name or name in {".", ".."} or name != PureWindowsPath(name).name:
        raise ValueError(f"Unsupported path component: {name!r}")
    if any(char in name for char in '<>:"/\\|?*') or "\x00" in name or name.endswith((".", " ")):
        raise ValueError(f"Unsupported Windows filename: {name!r}")
    if PureWindowsPath(name).is_reserved():
        raise ValueError(f"Reserved Windows filename: {name!r}")
    return name


def _ensure_remote_folder(session, parent_id: str, name: str,
                          cache: dict[str, dict[str, dict]]) -> str:
    validate_component(name)
    if parent_id not in cache:
        cache[parent_id] = _children_index(session, parent_id)
    existing = cache[parent_id].get(name)
    if existing:
        if existing["kind"] != "directory":
            raise FileExistsError(f"A non-folder object already exists at {name}")
        return existing["object_id"]
    object_id = session.create_folder(parent_id, name)
    cache[parent_id][name] = {"object_id": object_id, "parent_id": parent_id,
                              "name": name, "kind": "directory", "size": 0}
    return object_id


def _stage_and_replace(session, parent_id: str, final_name: str, source: Path, size: int,
                       chunk_size: int, cancel, progress, verify_sha256: bool = False,
                       allow_rename: bool | None = None, existing=_UNSET,
                       status: Callable[[str], None] = lambda _text: None,
                       measured=lambda _seconds: None) -> tuple[bool, str]:
    _check_cancel(cancel)
    validate_component(final_name)
    if existing is _UNSET:
        existing = _children_index(session, parent_id).get(final_name)
    if existing and existing["kind"] == "directory":
        raise IsADirectoryError(final_name)
    if existing is None:
        # WPD creates the object only when the data stream commits, so a new file
        # can safely use its final name without relying on provider rename support.
        object_id = session.upload(parent_id, final_name, str(source), size, chunk_size,
                                   lambda n: progress(n))
        try:
            if verify_sha256:
                _verify_remote(session, object_id, parent_id, size, source, chunk_size, measured)
            else:
                _verify_size(session, object_id, size, final_name, measured)
        except Exception:
            try:
                session.remove(object_id)
            except Exception:
                pass
            raise
        return False, object_id
    if allow_rename is False:
        status("Remote rename is unavailable; saving the old file locally before replacement…")
        object_id = _replace_without_remote_rename(session, parent_id, existing, None, final_name,
                                                   source, size, chunk_size, progress, verify_sha256, status, measured)
        return True, object_id
    status("Staging the new file before overwrite…")
    stage_name = f".usb-turbo-{uuid.uuid4().hex}.part"
    stage_id = session.upload(parent_id, stage_name, str(source), size, chunk_size,
                              lambda n: progress(n))
    try:
        _check_cancel(cancel)
    except Cancelled:
        try:
            session.remove(stage_id)
        finally:
            raise
    try:
        if verify_sha256:
            _verify_remote(session, stage_id, parent_id, size, source, chunk_size, measured)
        else:
            _verify_size(session, stage_id, size, final_name, measured)
    except Exception:
        try:
            session.remove(stage_id)
        except Exception:
            pass
        raise

    # Renaming is provider-dependent. Preserve an existing target unless all rename steps work.
    backup_name = f".usb-turbo-backup-{uuid.uuid4().hex}.bak"
    moved_old = False
    if allow_rename is not False:
        try:
            session.rename(existing["object_id"], backup_name)
            moved_old = True
            session.rename(stage_id, final_name)
        except Exception:
            if moved_old:
                try:
                    session.rename(existing["object_id"], final_name)
                except Exception as rollback_error:
                    raise ManualRecoveryRequired(
                        f"Replacement failed and rollback could not restore the old file. "
                        f"The old copy remains under {backup_name}; rollback: {rollback_error}"
                    )
            object_id = _replace_without_remote_rename(session, parent_id, existing, stage_id, final_name,
                                                       source, size, chunk_size, progress, verify_sha256,
                                                       status, measured)
            return True, object_id
        try:
            session.remove(existing["object_id"])
        except Exception as exc:
            raise ManualRecoveryRequired(
                f"New file is in place, but backup {backup_name} could not be removed: {exc}")
    else:
        status("Remote rename is unavailable; using verified local recovery fallback…")
        object_id = _replace_without_remote_rename(session, parent_id, existing, stage_id, final_name,
                                                   source, size, chunk_size, progress, verify_sha256, status,
                                                   measured)
        return True, object_id
    return True, stage_id


def format_size(size: int) -> str:
    if size == 0:
        return "0 МБ"
    if 0 < size < 0.01 * 1024**2:
        return "< 0,01 МБ"
    unit, divisor = ("ГБ", 1024**3) if size > 1024**3 else ("МБ", 1024**2)
    return f"{size / divisor:.2f} {unit}".replace(".", ",")


def _can_resume(session, item, existing, state, fingerprint, verify_sha256, buffer_size):
    key = item.relative_path.as_posix()
    if not existing or existing["kind"] != "file" or not state.matches(
            key, fingerprint, int(existing.get("size", -1)), str(existing["object_id"])):
        return False
    if not verify_sha256:
        return True
    saved_hash = state.completed.get(key, {}).get("sha256")
    return bool(saved_hash) and _verify_remote_hash(
        session, existing["object_id"], item.path, item.size, buffer_size, saved_hash
    )


def _check_upload_space(session, parent, name, directories, files, cache, state,
                        rename_support, verify_sha256, buffer_size, checkpoint, status):
    status("Проверяем свободное место на выбранном накопителе…")
    try:
        free = session.free_space(parent)
    except RuntimeError as exc:
        raise RuntimeError("Не удалось проверить свободное место на телефоне. "
                           "Обновите список накопителей и выберите папку повторно.\n" + str(exc)) from exc
    required = sum(item.size for item in files)
    if required > free:
        # For an existing tree, compute peak additional bytes in upload order.
        # Reuse the listings when copying. No remote folders are created here.
        def existing_item(folder, child):
            if folder not in cache:
                cache[folder] = _children_index(session, folder)
            return cache[folder].get(child)

        root = existing_item(parent, name)
        if root and root["kind"] == "directory":
            folders = {Path("."): root["object_id"]}
            for relative in directories:
                checkpoint()
                if relative.parent in folders:
                    child = existing_item(folders[relative.parent], relative.name)
                    if child and child["kind"] == "directory":
                        folders[relative] = child["object_id"]
            used = required = 0
            for item in files:
                checkpoint()
                folder = folders.get(Path(item.relative_path).parent)
                old = existing_item(folder, item.path.name) if folder else None
                old_size = 0
                if old and old["kind"] == "file":
                    stat = item.path.stat()
                    fingerprint = state.fingerprint(stat.st_size, stat.st_mtime_ns)
                    if _can_resume(session, item, old, state, fingerprint, verify_sha256, buffer_size):
                        continue
                    old_size = int(old.get("size", 0))
                if rename_support is not False:
                    required = max(required, used + item.size)
                used += item.size - old_size
                required = max(required, used)
    if required > free:
        raise OSError(
            "На выбранном накопителе телефона недостаточно места.\n"
            f"Требуется: {format_size(required)}\nСвободно: {format_size(free)}\n"
            f"Нужно освободить ещё: {format_size(required - free)}"
        )
    status(f"Свободно на телефоне: {format_size(free)}. Подготовка папок…")


def upload_tree(device_id: str, source_root: Path, remote_parent: str, *, cancel,
                progress, log, buffer_size: int = 1024 * 1024, verify_sha256: bool = False,
                checkpoint: Callable[[], None] = lambda: None,
                remote_root_name: str | None = None, session=None, manifest=None,
                status: Callable[[str], None] = lambda _message: None) -> TransferSummary:
    backend = require_backend()
    directories, files = manifest if manifest is not None else scan_tree(source_root)
    _check_cancel(cancel)
    summary = TransferSummary()
    summary.file_count = len(files)
    summary.directory_count = len(directories) + 1
    started = time.perf_counter()
    if session is None:
        session = backend.Session(device_id)
    identity = ["upload", device_id, str(Path(source_root).resolve()), remote_parent]
    if remote_root_name is not None:
        identity.append(remote_root_name)
    state = CheckpointStore(*identity)
    rename_support = get_rename_support(device_id)
    root_name = remote_root_name or Path(source_root).resolve().name
    folder_cache: dict[str, dict[str, dict]] = {}
    _check_upload_space(session, remote_parent, root_name, directories, files, folder_cache, state,
                        rename_support, verify_sha256, buffer_size, checkpoint, status)
    checkpoint()
    _check_cancel(cancel)
    folder_started = time.perf_counter()
    transfer_root = _ensure_remote_folder(session, remote_parent, root_name, folder_cache)
    summary.directory_creation_seconds += time.perf_counter() - folder_started
    folder_ids = {Path("."): transfer_root}
    directory_failures: dict[Path, str] = {}
    for relative in directories:
        checkpoint()
        _check_cancel(cancel)
        parent_rel = relative.parent if str(relative.parent) != "." else Path(".")
        if parent_rel in directory_failures:
            directory_failures[relative] = directory_failures[parent_rel]
            continue
        parent_id = folder_ids[parent_rel]
        folder_started = time.perf_counter()
        try:
            folder_ids[relative] = _ensure_remote_folder(session, parent_id, relative.name, folder_cache)
        except Exception as exc:
            directory_failures[relative] = str(exc)
            summary.errors.append(f"Directory {relative}: {exc}")
            log(relative.as_posix(), 0, "create directory", f"error: {exc}")
        finally:
            summary.directory_creation_seconds += time.perf_counter() - folder_started
    for item in files:
        checkpoint()
        _check_cancel(cancel)
        parts = PurePosixPath(item.relative_path.as_posix()).parts
        parent_rel = Path(*parts[:-1]) if len(parts) > 1 else Path(".")
        if parent_rel in directory_failures or parent_rel not in folder_ids:
            reason = directory_failures.get(parent_rel, "parent directory was not created")
            summary.errors.append(f"{item.relative_path}: parent directory unavailable: {reason}")
            log(item.relative_path.as_posix(), item.size, "copy", f"error: parent directory unavailable: {reason}")
            continue
        parent_id = folder_ids[parent_rel]
        source_stat = item.path.stat()
        source_fingerprint = state.fingerprint(source_stat.st_size, source_stat.st_mtime_ns)
        if parent_id not in folder_cache:
            folder_cache[parent_id] = _children_index(session, parent_id)
        remote_existing = folder_cache[parent_id].get(item.path.name)
        if _can_resume(session, item, remote_existing, state, source_fingerprint, verify_sha256, buffer_size):
            summary.skipped += 1
            summary.resumed += 1
            continue
        def on_progress(value):
            progress(item.relative_path.as_posix(), value, item.size)
        def on_integrity_time(seconds):
            summary.integrity_seconds += seconds

        def on_status(message):
            if message.startswith("WARNING:"):
                summary.warnings.append(message)
            status(message)

        try:
            last_error = None
            for attempt in range(3):
                try:
                    overwritten, final_object_id = _stage_and_replace(
                        session, parent_id, item.path.name, item.path, item.size,
                        buffer_size, cancel, on_progress, verify_sha256,
                        rename_support, remote_existing, status=on_status, measured=on_integrity_time
                    )
                    last_error = None
                    break
                except Cancelled:
                    raise
                except Exception as exc:
                    last_error = exc
                    if attempt == 2 or isinstance(exc, ManualRecoveryRequired) or operation_aborted(exc):
                        raise
                    time.sleep(0.25 * (attempt + 1))
                    _check_cancel(cancel)
            if last_error is not None:
                raise last_error
            latest_stat = item.path.stat()
            if latest_stat.st_size != source_stat.st_size or latest_stat.st_mtime_ns != source_stat.st_mtime_ns:
                raise IOError("Local source changed during transfer; it will be retried on the next run")
            folder_cache[parent_id][item.path.name] = {"object_id": final_object_id,
                "parent_id": parent_id, "name": item.path.name, "kind": "file", "size": item.size}
            state.mark(item.relative_path.as_posix(), source_fingerprint, item.size,
                       str(final_object_id), _sha256(item.path) if verify_sha256 else None)
            summary.succeeded += 1
            summary.overwritten += int(overwritten)
            summary.bytes_transferred += item.size
            log(item.relative_path.as_posix(), item.size, "overwrite" if overwritten else "copy", "success")
        except Cancelled:
            raise
        except Exception as exc:
            summary.errors.append(f"{item.relative_path}: {exc}")
            log(item.relative_path.as_posix(), item.size, "copy", f"error: {exc}")
    summary.elapsed_seconds = time.perf_counter() - started
    if not summary.errors:
        state.clear()
    return summary


def _download_plan(session, objects, destination, *, state, cancel, checkpoint, status, log, summary):
    """Enumerate each selected folder once. Keep only metadata until space is checked."""
    pending = [(obj, None) for obj in reversed(objects)]
    folders = set()
    targets = set()
    plan = []
    total = required = growth = 0
    while pending:
        checkpoint()
        _check_cancel(cancel)
        obj, parent = pending.pop()
        name = str(obj.get("name") or "?")
        relative = name if parent is None else (parent / name).as_posix()
        try:
            kind = obj.get("kind")
            if obj.get("error") or kind not in ("file", "directory"):
                raise IOError(obj.get("error") or "Объект недоступен для чтения")
            oid = str(obj["object_id"])
            if not oid or oid == ROOT_OBJECT_ID:
                raise ValueError("Невозможно скопировать корень устройства")
            validate_component(name)
            if parent is None:
                parts = str(obj.get("destination_relative", name)).split("/")
                if parts[-1] != name:
                    raise ValueError("Имя назначения не совпадает с именем объекта")
                remote_path = Path(*(validate_component(part) for part in parts))
            else:
                remote_path = parent / name
            relative = remote_path.as_posix()
            target = destination / remote_path
            key = relative.casefold()
            if key in targets:
                raise ValueError("На ПК уже выбран одноимённый объект. Скопируйте его в другую папку.")
            targets.add(key)
            if not target.resolve().is_relative_to(destination):
                raise ValueError("Путь ведёт за пределы выбранной папки на ПК")
            if kind == "directory":
                if oid in folders:
                    raise ValueError("Повторная ссылка на папку телефона")
                folders.add(oid)
                if target.exists() and not target.is_dir():
                    raise ValueError("На ПК на месте папки находится файл")
                children = read_children(session, oid)
                plan.append((obj, remote_path))
                pending.extend((child, remote_path) for child in reversed(children))
                if len(folders) % 32 == 0:
                    status(f"Просмотрено папок на телефоне: {len(folders)}")
                continue
            expected = int(obj.get("size", 0))
            if expected < 0:
                raise ValueError("Неизвестный размер файла на телефоне")
            summary.file_count += 1
            old_size = 0
            if target.exists():
                if not target.is_file():
                    raise ValueError("На ПК на месте файла находится папка")
                info = target.stat()
                old_size = info.st_size
                fingerprint = state.fingerprint(old_size, info.st_mtime_ns)
                if old_size == expected and state.matches(relative, fingerprint, expected, oid):
                    summary.skipped += 1
                    summary.resumed += 1
                    continue
            # An existing file remains intact until its replacement has been checked.
            required = max(required, growth + expected)
            growth += max(0, expected - old_size)
            total += expected
            plan.append((obj, remote_path))
        except Cancelled:
            raise
        except Exception as exc:
            summary.errors.append(f"{relative}: {exc}")
            log(relative, int(obj.get("size", 0)), "download", f"error: {exc}")
    free = shutil.disk_usage(destination).free
    if required > free:
        raise OSError(f"Недостаточно места на ПК. Требуется {format_size(required)}, "
                      f"свободно {format_size(free)}. Освободите ещё {format_size(required - free)}.")
    return plan, total


def download_selection(device_id: str, objects: list[dict], destination: Path, *, cancel,
                       progress, log, buffer_size: int = 1024 * 1024,
                       checkpoint: Callable[[], None] = lambda: None,
                       session=None, total_ready=lambda _size: None,
                       status=lambda _message: None) -> TransferSummary:
    destination = destination.resolve()
    destination.mkdir(parents=True, exist_ok=True)
    if session is None:
        session = require_backend().Session(device_id, read_only=True)
    state = CheckpointStore("download", device_id, str(destination),
                            *(str(obj["object_id"]) for obj in objects))
    summary = TransferSummary()
    plan, total = _download_plan(session, objects, destination, state=state, cancel=cancel,
                                 checkpoint=checkpoint, status=status, log=log, summary=summary)
    total_ready(total)
    started = time.perf_counter()
    for obj, remote_path in plan:
        checkpoint()
        _check_cancel(cancel)
        target = destination / remote_path
        relative = remote_path.as_posix()
        expected = int(obj.get("size", 0))
        try:
            if not target.resolve().is_relative_to(destination):
                raise ValueError("Путь ведёт за пределы выбранной папки на ПК")
            if obj["kind"] == "directory":
                target.mkdir(parents=True, exist_ok=True)
                summary.directory_count += 1
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            temp = target.with_name(f".usb-turbo-{uuid.uuid4().hex}.part")
            try:
                count = session.download(obj["object_id"], str(temp), buffer_size,
                                         lambda n: progress(relative, n, expected))
                actual = temp.stat().st_size
                if count != expected or actual != expected:
                    raise IOError(f"Размер не совпал. Ожидалось {format_size(expected)}, "
                                  f"получено {format_size(actual)}")
                _check_cancel(cancel)
                overwritten = target.exists()
                os.replace(temp, target)
            except Exception:
                temp.unlink(missing_ok=True)
                raise
            summary.succeeded += 1
            summary.overwritten += int(overwritten)
            summary.bytes_transferred += count
            progress(relative, count, expected)
            log(relative, count, "overwrite" if overwritten else "download", "success")
            try:
                fingerprint = state.fingerprint(expected, target.stat().st_mtime_ns)
                state.mark(relative, fingerprint, expected, str(obj["object_id"]))
            except OSError as exc:
                summary.warnings.append(f"{relative}: файл сохранён, но не удалось запомнить прогресс. {exc}")
        except Cancelled:
            raise
        except Exception as exc:
            summary.errors.append(f"{relative}: {exc}")
            log(relative, expected, "download", f"error: {exc}")
    summary.elapsed_seconds = time.perf_counter() - started
    if not summary.errors:
        try:
            state.clear()
        except OSError as exc:
            summary.warnings.append(f"Не удалось удалить запись о завершённой передаче. {exc}")
    return summary


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(4 * 1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def _verify_remote_hash(session, object_id: str, source: Path, size: int,
                        buffer_size: int, expected_hash: str) -> bool:
    if int(session.object_size(object_id)) != size:
        return False
    with tempfile.TemporaryDirectory(prefix="usb-turbo-resume-") as temp_dir:
        readback = Path(temp_dir) / "readback.bin"
        return (session.download(object_id, str(readback), buffer_size, lambda _count: None) == size and
                _sha256(readback) == expected_hash == _sha256(source))

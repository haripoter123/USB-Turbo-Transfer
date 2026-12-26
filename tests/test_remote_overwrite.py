import tempfile
import unittest
import os
import json
from unittest.mock import patch
from pathlib import Path

from usb_turbo.transfer import Cancelled, ManualRecoveryRequired, _stage_and_replace, validate_component


class FakeSession:
    def __init__(self, fail_promotion=False):
        self.objects = [{"object_id": "old", "name": "file.txt", "kind": "file", "size": 3}]
        self.names = {"old": "file.txt"}
        self.data = {"old": b"old"}
        self.fail_promotion = fail_promotion
        self.fail_new_final = False
        self.cancel_new_final = False
        self.fail_restore = False
        self.removed = []
        self.counter = 0

    def children(self, parent):
        return [dict(item, name=self.names[item["object_id"]]) for item in self.objects]

    def object_size(self, object_id):
        return len(self.data[object_id])

    def upload(self, parent, name, local_path, size, chunk_size, progress):
        self.counter += 1
        object_id = f"new-{self.counter}"
        content = Path(local_path).read_bytes()
        if self.cancel_new_final and name == "file.txt" and content == b"new-data":
            progress(size)
        if self.fail_new_final and name == "file.txt" and content == b"new-data":
            raise RuntimeError("simulated new upload failure")
        if self.fail_restore and name == "file.txt" and content == b"old":
            raise RuntimeError("simulated restore failure")
        self.objects.append({"object_id": object_id, "name": name, "kind": "file", "size": len(content)})
        self.names[object_id] = name
        self.data[object_id] = content
        progress(size)
        return object_id

    def download(self, object_id, local_path, chunk_size, progress):
        Path(local_path).write_bytes(self.data[object_id])
        progress(len(self.data[object_id]))
        return len(self.data[object_id])

    def rename(self, object_id, name):
        if self.fail_promotion and name == "file.txt" and object_id != "old":
            raise RuntimeError("rename unsupported")
        self.names[object_id] = name

    def remove(self, object_id):
        self.removed.append(object_id)
        self.objects = [obj for obj in self.objects if obj["object_id"] != object_id]
        self.names.pop(object_id, None)
        self.data.pop(object_id, None)


class RemoteOverwriteTests(unittest.TestCase):
    def test_rejects_device_names_that_escape_windows_destination(self):
        for name in ("..", "../outside", r"..\outside", "C:escape", "bad?.txt"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                validate_component(name)
        self.assertEqual(validate_component("кириллица.txt"), "кириллица.txt")

    def test_verified_stage_replaces_only_after_promotion(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            replaced, object_id = _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                                      lambda: False, lambda count: None)
            self.assertTrue(replaced)
            self.assertEqual(session.names, {object_id: "file.txt"})
            self.assertEqual(session.removed, ["old"])

    def test_no_rename_uses_verified_local_recovery_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                replaced, object_id = _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                                          lambda: False, lambda count: None,
                                                          allow_rename=False)
            self.assertTrue(replaced)
            self.assertEqual(session.names, {object_id: "file.txt"})
            self.assertEqual(session.data[object_id], b"new-data")
            self.assertEqual(session.removed, ["old"])
            recovery_dir = Path(temp) / "USB-Turbo-Transfer" / "recovery"
            self.assertEqual(list(recovery_dir.iterdir()), [])

    def test_recovery_journal_cleanup_failure_does_not_undo_verified_replacement(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            status = []
            unlink = Path.unlink

            def fail_journal_unlink(path, *args, **kwargs):
                if path.suffix == ".json":
                    raise PermissionError("journal is busy")
                return unlink(path, *args, **kwargs)

            with patch.dict(os.environ, {"LOCALAPPDATA": temp}), patch.object(Path, "unlink", fail_journal_unlink):
                replaced, object_id = _stage_and_replace(
                    session, "parent", "file.txt", source, 8, 65536,
                    lambda: False, lambda _count: None, allow_rename=False, status=status.append)

            self.assertTrue(replaced)
            self.assertEqual(session.names, {object_id: "file.txt"})
            self.assertEqual(session.data[object_id], b"new-data")
            recovery_dir = Path(temp) / "USB-Turbo-Transfer" / "recovery"
            journal = next(recovery_dir.glob("*.json"))
            self.assertEqual(json.loads(journal.read_text(encoding="utf-8"))["state"], "replacement_verified")
            self.assertTrue(any(message.startswith("WARNING:") for message in status))

    def test_overwrite_does_not_delete_unrelated_sibling(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            session.objects.append({"object_id": "sibling", "name": "keep.txt", "kind": "file", "size": 6})
            session.names["sibling"] = "keep.txt"
            session.data["sibling"] = b"keep me"
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                   lambda: False, lambda _count: None, allow_rename=False)
            self.assertEqual(session.names["sibling"], "keep.txt")
            self.assertEqual(session.data["sibling"], b"keep me")

    def test_fallback_restores_original_if_new_final_upload_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            session.fail_new_final = True
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                with self.assertRaisesRegex(RuntimeError, "original file was restored"):
                    _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                       lambda: False, lambda count: None, allow_rename=False)
            restored = next(item for item in session.objects if item["name"] == "file.txt")
            self.assertEqual(session.data[restored["object_id"]], b"old")

    def test_cancelled_fallback_restores_original_and_remains_cancelled(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            session.cancel_new_final = True
            def cancel_during_write(_count):
                raise Cancelled("user cancelled")
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                with self.assertRaisesRegex(Cancelled, "original file was restored"):
                    _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                       lambda: False, cancel_during_write, allow_rename=False)
            restored = next(item for item in session.objects if item["name"] == "file.txt")
            self.assertEqual(session.data[restored["object_id"]], b"old")
            self.assertEqual(len(session.objects), 1)

    def test_failed_restoration_preserves_local_recovery_copy(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            session = FakeSession()
            session.fail_new_final = True
            session.fail_restore = True
            with patch.dict(os.environ, {"LOCALAPPDATA": temp}):
                with self.assertRaises(ManualRecoveryRequired) as raised:
                    _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                       lambda: False, lambda count: None, allow_rename=False)
            recovery_path = Path(str(raised.exception).split("remains at ", 1)[1].split(". Transfer error:", 1)[0])
            self.assertTrue(recovery_path.exists())
            self.assertEqual(recovery_path.read_bytes(), b"old")
            journal_path = recovery_path.with_suffix(".json")
            self.assertTrue(journal_path.exists())
            journal = json.loads(journal_path.read_text(encoding="utf-8"))
            self.assertEqual(journal["state"], "restore_failed")
            self.assertEqual(Path(journal["recovery_file"]), recovery_path)

    def test_unavailable_local_recovery_storage_preserves_remote_original(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "source.txt"
            source.write_bytes(b"new-data")
            blocked_root = Path(temp) / "blocked-appdata"
            blocked_root.write_text("not a directory", encoding="utf-8")
            session = FakeSession()
            with patch("usb_turbo.transfer.app_data_dir", return_value=blocked_root):
                with self.assertRaises(OSError):
                    _stage_and_replace(session, "parent", "file.txt", source, 8, 65536,
                                       lambda: False, lambda _count: None, allow_rename=False)
            self.assertEqual(session.names, {"old": "file.txt"})
            self.assertEqual(session.data, {"old": b"old"})


if __name__ == "__main__":
    unittest.main()

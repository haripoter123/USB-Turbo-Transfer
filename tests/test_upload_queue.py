import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from usb_turbo.models import TransferSummary
from usb_turbo.transfer import Cancelled, ManualRecoveryRequired, upload_tree


class FakeSession:
    def __init__(self):
        self.objects = {"DEVICE": []}
        self.content = {}
        self.counter = 0
        self.failed_attempts = 0

    def free_space(self, parent):
        return 100 * 1024**3

    def children(self, parent):
        return [dict(item) for item in self.objects.get(parent, [])]

    def create_folder(self, parent, name):
        self.counter += 1
        object_id = f"folder-{self.counter}"
        item = {"object_id": object_id, "parent_id": parent, "name": name,
                "kind": "directory", "size": 0}
        self.objects.setdefault(parent, []).append(item)
        self.objects[object_id] = []
        return object_id

    def upload(self, parent, name, local_path, size, chunk_size, progress):
        if name == "a.txt":
            self.failed_attempts += 1
            raise IOError("temporary WPD failure")
        data = Path(local_path).read_bytes()
        self.counter += 1
        object_id = f"file-{self.counter}"
        self.content[object_id] = data
        self.objects.setdefault(parent, []).append({"object_id": object_id, "parent_id": parent,
            "name": name, "kind": "file", "size": size})
        progress(size)
        return object_id

    def object_size(self, object_id):
        return len(self.content[object_id])

    def remove(self, object_id):
        for children in self.objects.values():
            children[:] = [item for item in children if item["object_id"] != object_id]


class FakeBackend:
    def __init__(self):
        self.session = FakeSession()

    def Session(self, device_id):
        return self.session


class OneFolderFailureSession(FakeSession):
    def create_folder(self, parent, name):
        if name == "bad":
            raise IOError("remote folder creation failed")
        return super().create_folder(parent, name)


class UploadQueueTests(unittest.TestCase):
    def test_no_space_stops_before_creating_anything(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            (root / "file.txt").write_bytes(b"x" * 1048576)
            session = FakeSession()
            with patch.object(session, "free_space", return_value=0) as space:
                with self.assertRaisesRegex(OSError, "недостаточно места") as caught:
                    upload_tree("phone", root, "nested", session=session,
                                cancel=lambda: False, progress=lambda *_: None, log=lambda *_: None)
            space.assert_called_once_with("nested")
            self.assertIn("1,00 МБ", str(caught.exception))
            self.assertEqual(session.counter, 0)

    def test_cancel_before_start_does_not_open_device_or_create_remote_folder(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            (root / "a.txt").write_text("do not upload")
            backend = FakeBackend()
            with patch("usb_turbo.transfer.require_backend", return_value=backend):
                with self.assertRaises(Cancelled):
                    upload_tree("device", root, "DEVICE", cancel=lambda: True,
                                progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(backend.session.objects["DEVICE"], [])

    def test_folder_failure_is_reported_and_other_branches_continue(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            (root / "bad" / "nested").mkdir(parents=True)
            (root / "good").mkdir()
            (root / "bad" / "nested" / "a.txt").write_text("blocked")
            (root / "good" / "b.txt").write_text("copied")
            backend = FakeBackend()
            backend.session = OneFolderFailureSession()
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                summary = upload_tree("device", root, "DEVICE", cancel=lambda: False,
                    progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(summary.succeeded, 1)
            self.assertGreaterEqual(len(summary.errors), 2)
            self.assertIn(b"copied", backend.session.content.values())

    def test_manual_recovery_error_is_not_retried(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            (root / "file.txt").write_text("data")
            backend = FakeBackend()
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend), \
                 patch("usb_turbo.transfer._stage_and_replace",
                       side_effect=ManualRecoveryRequired("inspect recovery copy")) as replace:
                summary = upload_tree("device", root, "DEVICE", cancel=lambda: False,
                    progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(replace.call_count, 1)
            self.assertEqual(len(summary.errors), 1)

    def test_empty_nested_directories_are_created(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            (root / "empty" / "nested").mkdir(parents=True)
            backend = FakeBackend()
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                summary = upload_tree("device", root, "DEVICE", cancel=lambda: False,
                    progress=lambda *_: None, log=lambda *_: None)
            root_obj = backend.session.objects["DEVICE"][0]
            empty_obj = backend.session.objects[root_obj["object_id"]][0]
            nested_obj = backend.session.objects[empty_obj["object_id"]][0]
            self.assertEqual((root_obj["name"], empty_obj["name"], nested_obj["name"]),
                             ("source", "empty", "nested"))
            self.assertEqual(summary.file_count, 0)
            self.assertEqual(summary.directory_count, 3)

    def test_benchmark_remote_root_name_is_used(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            (root / "file.txt").write_text("data")
            backend = FakeBackend()
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                upload_tree("device", root, "DEVICE", cancel=lambda: False,
                    progress=lambda *_: None, log=lambda *_: None, remote_root_name="source-bench-case")
            self.assertEqual(backend.session.objects["DEVICE"][0]["name"], "source-bench-case")

    def test_retries_failed_file_and_continues_to_next(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "source"
            root.mkdir()
            (root / "a.txt").write_text("retry me")
            (root / "b.txt").write_text("copy me")
            backend = FakeBackend()
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                summary = upload_tree("device", root, "DEVICE", cancel=lambda: False,
                    progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(backend.session.failed_attempts, 3)
            self.assertEqual(summary.succeeded, 1)
            self.assertEqual(len(summary.errors), 1)
            self.assertEqual(summary.bytes_transferred, len("copy me"))
            self.assertGreaterEqual(summary.directory_creation_seconds, 0.0)
            self.assertGreaterEqual(summary.integrity_seconds, 0.0)


if __name__ == "__main__":
    unittest.main()

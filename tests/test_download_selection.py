import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from usb_turbo.transfer import download_selection


class FakeDownloadSession:
    def __init__(self):
        self.payloads = {"a": b"from dcim", "b": b"from pictures"}

    def download(self, object_id, local_path, chunk_size, progress):
        payload = self.payloads[object_id]
        Path(local_path).write_bytes(payload)
        progress(len(payload))
        return len(payload)


class FakeBackend:
    def __init__(self):
        self.session = FakeDownloadSession()

    def Session(self, _device_id, *, read_only):
        assert read_only is True
        return self.session


class DownloadSelectionTests(unittest.TestCase):
    def test_duplicate_basenames_keep_selected_remote_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "out"
            state = Path(temp) / "state"
            backend = FakeBackend()
            objects = [
                {"object_id": "a", "name": "photo.jpg", "kind": "file", "size": 9,
                 "destination_relative": "DCIM/Camera/photo.jpg"},
                {"object_id": "b", "name": "photo.jpg", "kind": "file", "size": 13,
                 "destination_relative": "Pictures/photo.jpg"},
            ]
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(state)}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                result = download_selection("phone", objects, destination,
                    cancel=lambda: False, progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(result.succeeded, 2)
            self.assertEqual((destination / "DCIM" / "Camera" / "photo.jpg").read_bytes(), b"from dcim")
            self.assertEqual((destination / "Pictures" / "photo.jpg").read_bytes(), b"from pictures")

    def test_rejects_parent_escape_in_selected_relative_path(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "out"
            backend = FakeBackend()
            obj = {"object_id": "a", "name": "photo.jpg", "kind": "file", "size": 9,
                   "destination_relative": "../photo.jpg"}
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                result = download_selection("phone", [obj], destination,
                    cancel=lambda: False, progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(len(result.errors), 1)
            self.assertFalse((Path(temp) / "photo.jpg").exists())

    def test_size_mismatch_keeps_existing_local_target(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "out"
            target = destination / "DCIM" / "photo.jpg"
            target.parent.mkdir(parents=True)
            target.write_bytes(b"previous local file")
            backend = FakeBackend()
            obj = {"object_id": "a", "name": "photo.jpg", "kind": "file", "size": 100,
                   "destination_relative": "DCIM/photo.jpg"}
            with patch.dict(os.environ, {"USB_TURBO_DATA_DIR": str(Path(temp) / "state")}), \
                 patch("usb_turbo.transfer.require_backend", return_value=backend):
                result = download_selection("phone", [obj], destination,
                    cancel=lambda: False, progress=lambda *_: None, log=lambda *_: None)
            self.assertEqual(len(result.errors), 1)
            self.assertEqual(target.read_bytes(), b"previous local file")


if __name__ == "__main__":
    unittest.main()

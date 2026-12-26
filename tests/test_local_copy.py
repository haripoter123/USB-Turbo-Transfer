import io
import tempfile
import unittest
from pathlib import Path

from usb_turbo.local_copy import copy_stream_atomic


class LocalCopyTests(unittest.TestCase):
    def test_atomic_copy_and_hash(self):
        data = b"USB\x00transfer" * 100
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "final.bin"
            destination.write_bytes(b"old")
            count, digest = copy_stream_atomic(io.BytesIO(data), destination, len(data), verify_sha256=True)
            self.assertEqual(count, len(data))
            self.assertEqual(destination.read_bytes(), data)
            self.assertEqual(len(digest), 64)

    def test_size_mismatch_keeps_existing_target(self):
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "final.bin"
            destination.write_bytes(b"old")
            with self.assertRaises(IOError):
                copy_stream_atomic(io.BytesIO(b"new bytes"), destination, 99)
            self.assertEqual(destination.read_bytes(), b"old")
            self.assertEqual(list(Path(temp).glob("*.part")), [])


if __name__ == "__main__":
    unittest.main()

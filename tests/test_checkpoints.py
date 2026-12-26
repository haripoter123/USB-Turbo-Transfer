import os
import tempfile
import unittest
from unittest.mock import patch

from usb_turbo.checkpoints import CheckpointStore


class CheckpointTests(unittest.TestCase):
    def test_checkpoint_persists_and_clears_completed_file(self):
        with tempfile.TemporaryDirectory() as temp, patch.dict(os.environ, {"USB_TURBO_DATA_DIR": temp}):
            first = CheckpointStore("upload", "device", "source", "parent")
            fingerprint = first.fingerprint(12, 34)
            first.mark("folder/file.txt", fingerprint, 12, "object-1", "abc123")
            resumed = CheckpointStore("upload", "device", "source", "parent")
            self.assertTrue(resumed.had_completed)
            self.assertTrue(resumed.matches("folder/file.txt", fingerprint, 12, "object-1"))
            self.assertFalse(resumed.matches("folder/file.txt", fingerprint, 12, "object-2"))
            resumed.clear()
            self.assertFalse(CheckpointStore("upload", "device", "source", "parent").had_completed)


if __name__ == "__main__":
    unittest.main()

import threading
import unittest
from unittest.mock import patch

from usb_turbo.workers import DiagnosticsWorker


class BlockingStdout:
    def __init__(self, released, messages=None):
        self.released = released
        self.messages = messages or ["PROGRESS:Opening the WPD device…"]

    def __iter__(self):
        yield from self.messages
        self.released.wait(2)


class BlockingProcess:
    def __init__(self, messages=None):
        self.released = threading.Event()
        self.stdout = BlockingStdout(self.released, messages)
        self.returncode = None
        self.killed = False

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.released.set()

    def wait(self):
        return self.returncode

    def poll(self):
        return self.returncode


class DiagnosticWorkerTests(unittest.TestCase):
    def test_stalled_open_is_killed_and_reported(self):
        process = BlockingProcess()
        failures = []
        with patch("usb_turbo.workers.subprocess.Popen", return_value=process), \
             patch("usb_turbo.workers.WPD_OPEN_TIMEOUT_SECONDS", 0.01):
            worker = DiagnosticsWorker("fake-device")
            worker.failed.connect(failures.append)
            worker.run()
        self.assertTrue(process.killed)
        self.assertEqual(len(failures), 1)
        self.assertIn("before it created a test folder or file", failures[0])

    def test_stalled_diagnostic_after_folder_creation_is_killed_and_reported(self):
        process = BlockingProcess([
            "PROGRESS:Opening the WPD device…",
            "PROGRESS:Found 2 root storage object(s).",
            "PROGRESS:Created temporary test folder USB-Turbo-Diagnostic-test.",
        ])
        failures = []
        with patch("usb_turbo.workers.subprocess.Popen", return_value=process), \
             patch("usb_turbo.workers.WPD_OPEN_TIMEOUT_SECONDS", 0.01), \
             patch("usb_turbo.workers.WPD_DIAGNOSTIC_STALL_TIMEOUT_SECONDS", 0.01):
            worker = DiagnosticsWorker("fake-device")
            worker.failed.connect(failures.append)
            worker.run()
        self.assertTrue(process.killed)
        self.assertEqual(len(failures), 1)
        self.assertIn("USB-Turbo-Diagnostic-test", failures[0])
        self.assertIn("local recovery files", failures[0])


if __name__ == "__main__":
    unittest.main()

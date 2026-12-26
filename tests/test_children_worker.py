import json
import subprocess
import threading
from io import StringIO
import unittest
from unittest.mock import patch

from usb_turbo.workers import ChildrenWorker


class FakeProcess:
    def __init__(self, output="", returncode=0, timeout=False):
        self.stdin = StringIO()
        self.stdout = self
        self.output = output
        self.timeout = timeout
        self.killed = False
        self.released = threading.Event()
        self.returncode = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def __iter__(self):
        if self.timeout:
            self.released.wait(3)
        else:
            yield self.output

    def wait(self, timeout=None):
        if self.timeout and not self.killed:
            raise subprocess.TimeoutExpired("run_children.py", timeout)
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9
        self.released.set()

    def poll(self):
        return self.returncode


class ChildrenWorkerTests(unittest.TestCase):
    def test_stalled_wpd_listing_is_killed_and_reported(self):
        process = FakeProcess(timeout=True)
        failures = []
        with patch("usb_turbo.workers.subprocess.Popen", return_value=process), \
             patch("usb_turbo.workers.WPD_OPEN_TIMEOUT_SECONDS", 0.01):
            worker = ChildrenWorker("fake-device", "DEVICE")
            worker.failed.connect(failures.append)
            worker.run()
        self.assertTrue(process.killed)
        self.assertEqual(len(failures), 1)
        self.assertIn("Телефон не открыл папку", failures[0])

    def test_aborted_listing_reopens_once_and_never_returns_partial_data(self):
        aborted = "ERROR:Enumerate WPD objects failed with HRESULT 0x800703E3"
        items = [{"object_id": "storage", "name": "SD-карта", "kind": "directory"}]
        for second in ("RESULT:" + json.dumps(items), aborted):
            completed, errors = [], []
            with self.subTest(second=second), patch("usb_turbo.workers.subprocess.Popen",
                    side_effect=[FakeProcess(aborted), FakeProcess(second)]) as spawn:
                worker = ChildrenWorker("device", "DEVICE")
                worker.completed.connect(lambda _, objects: completed.append(objects))
                worker.failed.connect(errors.append)
                worker.run()
                self.assertEqual(spawn.call_count, 2)
                self.assertEqual(completed, [] if second == aborted else [items])
                if second == aborted:
                    self.assertEqual(len(errors), 1)
                    self.assertIn("0x800703E3", errors[0])
                else:
                    self.assertFalse(errors)

    def test_listing_result_is_decoded_as_json(self):
        objects = [{"object_id": "1", "name": "Фото", "kind": "file", "size": 8}]
        process = FakeProcess("RESULT:" + json.dumps(objects, ensure_ascii=False))
        completed = []
        with patch("usb_turbo.workers.subprocess.Popen", return_value=process):
            worker = ChildrenWorker("fake-device", "parent-id")
            worker.completed.connect(lambda parent, result: completed.append((parent, result)))
            worker.run()
        self.assertEqual(completed, [("parent-id", objects)])


if __name__ == "__main__":
    unittest.main()

import json
import threading
import time
import unittest
from dataclasses import asdict
from io import StringIO
from unittest.mock import patch

from usb_turbo.models import TransferSummary
from usb_turbo.workers import TransferWorker


class FakeStdin:
    def write(self, _value):
        return 1

    def flush(self):
        pass


class FakeProcess:
    def __init__(self, output="", block_after_open=False):
        self.stdin = FakeStdin()
        self.returncode = None if block_after_open else 0
        self.released = threading.Event()
        self.block_after_open = block_after_open
        self.stdout = self._output(output)

    def _output(self, output):
        if self.block_after_open:
            yield json.dumps({"type": "status", "message": "Opening the WPD device"})
            self.released.wait(2)
            return
        yield from StringIO(output)

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.released.set()

    def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class CommandAwareProcess:
    def __init__(self):
        self.returncode = None
        self.cancel_received = threading.Event()
        self.commands = []
        self.stdin = self

    def write(self, value):
        try:
            command = json.loads(value).get("command")
        except (json.JSONDecodeError, AttributeError):
            command = None
        if command:
            self.commands.append(command)
            if command == "CANCEL":
                self.returncode = 0
                self.cancel_received.set()
        return len(value)

    def flush(self):
        pass

    def _output(self):
        yield json.dumps({"type": "status", "message": "Opening the WPD device"})
        yield json.dumps({"type": "opened"})
        self.cancel_received.wait(2)
        yield json.dumps({"type": "cancelled", "message": "Cancelled by user."})

    @property
    def stdout(self):
        return self._output()

    def poll(self):
        return self.returncode

    def kill(self):
        self.returncode = -9
        self.cancel_received.set()

    def wait(self):
        if self.returncode is None:
            self.returncode = 0
        return self.returncode


class TransferWorkerTests(unittest.TestCase):
    def make_worker(self):
        return TransferWorker("download", "device", None, "DEVICE", [], None,
                              64 * 1024, lambda *_: None)

    def test_transfer_result_and_progress_are_forwarded(self):
        summary = asdict(TransferSummary(succeeded=1, bytes_transferred=3))
        lines = [
            {"type": "status", "message": "Opening the WPD device"},
            {"type": "opened"},
            {"type": "total", "bytes": 3},
            {"type": "progress", "filename": "file.txt", "current": 3, "file_size": 3},
            {"type": "completed", "summary": summary},
        ]
        process = FakeProcess("\n".join(json.dumps(line) for line in lines) + "\n")
        completed, progress, failures = [], [], []
        with patch("usb_turbo.workers.subprocess.Popen", return_value=process):
            worker = self.make_worker()
            worker.completed.connect(completed.append)
            worker.progress.connect(lambda *args: progress.append(args))
            worker.failed.connect(failures.append)
            worker.run()
        self.assertEqual(len(completed), 1)
        self.assertEqual(completed[0].succeeded, 1)
        self.assertEqual(len(progress), 1)
        self.assertEqual(failures, [])

    def test_stalled_open_is_killed_and_reported(self):
        process = FakeProcess(block_after_open=True)
        failures = []
        with patch("usb_turbo.workers.subprocess.Popen", return_value=process), \
             patch("usb_turbo.workers.WPD_OPEN_TIMEOUT_SECONDS", 0.01):
            worker = self.make_worker()
            worker.failed.connect(failures.append)
            worker.run()
        self.assertEqual(process.returncode, -9)
        self.assertEqual(len(failures), 1)
        self.assertIn("before the transfer began", failures[0])

    def test_pause_resume_cancel_commands_reach_helper(self):
        process = CommandAwareProcess()
        created = threading.Event()
        cancelled = []
        def create_process(*_args, **_kwargs):
            created.set()
            return process
        with patch("usb_turbo.workers.subprocess.Popen", side_effect=create_process):
            worker = self.make_worker()
            worker.cancelled.connect(cancelled.append)
            def control():
                if not created.wait(1):
                    return
                worker.pause()
                self.wait_for(lambda: "PAUSE" in process.commands)
                worker.resume()
                self.wait_for(lambda: "RESUME" in process.commands)
                worker.cancel()
            controller = threading.Thread(target=control)
            controller.start()
            worker.run()
            controller.join(2)
        self.assertFalse(controller.is_alive())
        self.assertIn("CANCEL", process.commands)
        self.assertEqual(cancelled, ["Cancelled by user."])

    @staticmethod
    def wait_for(predicate, timeout=1):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            threading.Event().wait(0.01)
        return predicate()


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

import threading
import time
import json
import queue
import subprocess
import sys
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from .app_paths import app_data_dir
from .native import operation_aborted, require_backend
from .models import TransferSummary

WPD_OPEN_TIMEOUT_SECONDS = 45.0
WPD_DIAGNOSTIC_STALL_TIMEOUT_SECONDS = 120.0
WPD_TRANSFER_STALL_TIMEOUT_SECONDS = 300.0
WPD_CANCEL_GRACE_SECONDS = 15.0


def _helper_command(script_name: str, *arguments: str) -> list[str]:
    """Launch an isolated helper from source or re-enter the frozen executable."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--usb-turbo-helper", script_name, *arguments]
    script = Path(__file__).resolve().parents[3] / "scripts" / script_name
    return [sys.executable, str(script), *arguments]


def _helper_creation_flags() -> int:
    if getattr(sys, "frozen", False) and sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW
    return 0


class DeviceScanWorker(QThread):
    completed = Signal(object)
    failed = Signal(str)

    def run(self):
        try:
            self.completed.emit(require_backend().enumerate_devices())
        except Exception as exc:
            self.failed.emit(str(exc))


class BrowseConnection:
    """One isolated, sequential read session shared by the tree and picker."""

    def __init__(self):
        self.lock = threading.Lock()
        self.process = None
        self.device_id = None

    def _open(self, device_id):
        self.close()
        process = subprocess.Popen(
            _helper_command("run_children.py", device_id, "--browse"),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
            creationflags=_helper_creation_flags(),
        )
        self.process = process
        self.device_id = device_id
        # Keep late output from a stopped process out of the next session.
        responses = self.responses = queue.Queue()

        def read_output():
            try:
                with process.stdout:
                    for line in process.stdout:
                        responses.put(line.rstrip("\r\n"))
            finally:
                responses.put(None)

        threading.Thread(target=read_output, name="WPD folder results", daemon=True).start()

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        try:
            process.stdin.close()
        except OSError:
            pass
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()

    def _request(self, device_id, parent_id, deadline):
        if self.device_id != device_id or self.process is None or self.process.poll() is not None:
            self._open(device_id)
        self.process.stdin.write(json.dumps(parent_id) + "\n")
        self.process.stdin.flush()
        try:
            line = self.responses.get(timeout=max(0, deadline - time.monotonic()))
        except queue.Empty:
            raise TimeoutError(f"Телефон не открыл папку за {WPD_OPEN_TIMEOUT_SECONDS:g} с. "
                               "Проверьте USB-подключение и повторите попытку.") from None
        if not line or not line.startswith("RESULT:"):
            raise RuntimeError((line or "Нет ответа от процесса чтения WPD.").removeprefix("ERROR:"))
        return json.loads(line.removeprefix("RESULT:"))

    def children(self, device_id, parent_id):
        with self.lock:
            deadline = time.monotonic() + WPD_OPEN_TIMEOUT_SECONDS
            for attempt in range(2):
                try:
                    return self._request(device_id, parent_id, deadline)
                except Exception as exc:
                    self.close()
                    if not operation_aborted(exc):
                        raise
                    if attempt or time.monotonic() + 0.5 >= deadline:
                        raise RuntimeError("Windows прервала чтение папки (0x800703E3). "
                                           "Разблокируйте телефон и обновите список.") from exc
                    time.sleep(0.5)


class ChildrenWorker(QThread):
    completed = Signal(str, object)
    failed = Signal(str)

    def __init__(self, device_id: str, parent_id: str, browser=None):
        super().__init__()
        self.device_id = device_id
        self.parent_id = parent_id
        self.browser = browser

    def run(self):
        browser = self.browser or BrowseConnection()
        try:
            objects = browser.children(self.device_id, self.parent_id)
            self.completed.emit(self.parent_id, objects)
        except Exception as exc:
            self.failed.emit(str(exc))
        finally:
            if self.browser is None:
                browser.close()


class DiagnosticsWorker(QThread):
    status = Signal(str)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, device_id: str):
        super().__init__()
        self.device_id = device_id

    def run(self):
        process = None
        try:
            process = subprocess.Popen(
                _helper_command("run_diagnostic.py", self.device_id),
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=_helper_creation_flags(),
            )
            lines = queue.Queue()

            def read_output():
                try:
                    for line in process.stdout:
                        lines.put(line.rstrip("\r\n"))
                finally:
                    lines.put(None)

            threading.Thread(target=read_output, name="WPD diagnostic output", daemon=True).start()
            open_deadline = None
            operation_deadline = None
            last_status = ""
            output_done = False
            result = None
            errors = []
            while not output_done:
                try:
                    line = lines.get(timeout=0.2)
                except queue.Empty:
                    line = ""
                if line is None:
                    output_done = True
                elif line.startswith("PROGRESS:"):
                    message = line.removeprefix("PROGRESS:")
                    last_status = message
                    self.status.emit(message)
                    if message.startswith("Opening the WPD device"):
                        open_deadline = time.monotonic() + WPD_OPEN_TIMEOUT_SECONDS
                    elif message.startswith("Found "):
                        open_deadline = None
                        operation_deadline = time.monotonic() + WPD_DIAGNOSTIC_STALL_TIMEOUT_SECONDS
                    elif operation_deadline is not None:
                        operation_deadline = time.monotonic() + WPD_DIAGNOSTIC_STALL_TIMEOUT_SECONDS
                elif line.startswith("RESULT:"):
                    result = json.loads(line.removeprefix("RESULT:"))
                elif line.startswith("ERROR:"):
                    errors.append(line.removeprefix("ERROR:"))
                elif line:
                    errors.append(line)

                if open_deadline is not None and time.monotonic() >= open_deadline:
                    process.kill()
                    process.wait()
                    self.failed.emit(
                        f"WPD did not finish opening/listing storage within {WPD_OPEN_TIMEOUT_SECONDS:g} seconds. "
                        "The isolated diagnostic was stopped before it created a test folder or file."
                    )
                    return
                if operation_deadline is not None and time.monotonic() >= operation_deadline:
                    process.kill()
                    process.wait()
                    self.failed.emit(
                        f"WPD diagnostic made no progress for "
                        f"{WPD_DIAGNOSTIC_STALL_TIMEOUT_SECONDS:g} seconds after storage enumeration. "
                        f"Last status: {last_status}. The helper was stopped. Inspect that uniquely named test folder "
                        f"and local recovery files under {app_data_dir() / 'recovery'} before retrying."
                    )
                    return
            return_code = process.wait()
            if return_code != 0:
                self.failed.emit("\n".join(errors) or f"WPD diagnostic process failed (exit {return_code}).")
            elif result is None:
                self.failed.emit("WPD diagnostic ended without a result record.")
            else:
                self.completed.emit(result)
        except Exception as exc:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            self.failed.emit(str(exc))


class TransferWorker(QThread):
    total_ready = Signal("qint64")
    progress = Signal(str, "qint64", "qint64", "qint64", "qint64", float, float)
    status = Signal(str)
    log_entry = Signal(str, "qint64", str, str)
    completed = Signal(object)
    failed = Signal(str)
    cancelled = Signal(str)

    def __init__(self, direction: str, device_id: str, source: Path | None,
                 remote_parent: str, objects: list[dict], destination: Path | None,
                 buffer_size: int, log_callback, verify_sha256: bool = False):
        super().__init__()
        self.direction = direction
        self.device_id = device_id
        self.source = source
        self.remote_parent = remote_parent
        self.objects = objects
        self.destination = destination
        self.buffer_size = buffer_size
        self.verify_sha256 = verify_sha256
        self._cancel = threading.Event()
        self._resume_gate = threading.Event()
        self._resume_gate.set()
        self._bytes = 0
        self._total = 0
        self._per_file = {}
        self._rate_time = time.perf_counter()
        self._rate_bytes = 0
        self._peak_rate = 0.0
        self.log_callback = log_callback

    def cancel(self):
        self._cancel.set()
        self._resume_gate.set()

    def pause(self):
        self._resume_gate.clear()

    def resume(self):
        self._resume_gate.set()

    def run(self):
        process = None
        command_lock = threading.Lock()
        lines = queue.Queue()
        result_seen = False
        cancel_sent = False
        cancel_deadline = None
        pause_sent = None
        open_deadline = None
        last_activity = time.monotonic()
        try:
            helper_command = _helper_command("run_transfer.py")
            process = subprocess.Popen(
                helper_command, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, encoding="utf-8", errors="replace", bufsize=1,
                creationflags=_helper_creation_flags(),
            )
            config = {
                "direction": self.direction,
                "device_id": self.device_id,
                "source": str(self.source) if self.source is not None else None,
                "remote_parent": self.remote_parent,
                "objects": self.objects,
                "destination": str(self.destination) if self.destination is not None else None,
                "buffer_size": self.buffer_size,
                "verify_sha256": self.verify_sha256,
            }
            with command_lock:
                process.stdin.write(json.dumps(config, ensure_ascii=False) + "\n")
                process.stdin.flush()

            def read_output():
                try:
                    for line in process.stdout:
                        lines.put(line.rstrip("\r\n"))
                finally:
                    lines.put(None)

            threading.Thread(target=read_output, name="USB Turbo transfer output", daemon=True).start()

            def send_command(command):
                if process.poll() is not None:
                    return
                try:
                    with command_lock:
                        process.stdin.write(json.dumps({"command": command}) + "\n")
                        process.stdin.flush()
                except (OSError, ValueError):
                    pass

            output_done = False
            while not output_done:
                paused = not self._resume_gate.is_set()
                if paused != pause_sent:
                    send_command("PAUSE" if paused else "RESUME")
                    pause_sent = paused
                if self._cancel.is_set() and not cancel_sent:
                    send_command("CANCEL")
                    cancel_sent = True
                    cancel_deadline = time.monotonic() + WPD_CANCEL_GRACE_SECONDS

                try:
                    line = lines.get(timeout=0.1)
                except queue.Empty:
                    line = ""
                if line is None:
                    output_done = True
                elif line:
                    last_activity = time.monotonic()
                    try:
                        message = json.loads(line)
                    except json.JSONDecodeError:
                        self.failed.emit("Transfer helper returned invalid output: " + line[:500])
                        if process.poll() is None:
                            process.kill()
                        process.wait()
                        return
                    kind = message.get("type")
                    if kind == "status":
                        status_text = str(message.get("message", ""))
                        if status_text == "Opening the WPD device":
                            open_deadline = time.monotonic() + WPD_OPEN_TIMEOUT_SECONDS
                        if status_text:
                            self.status.emit(status_text)
                    elif kind == "opened":
                        open_deadline = None
                    elif kind == "total":
                        self._total = int(message.get("bytes", 0))
                        self.total_ready.emit(self._total)
                    elif kind == "progress":
                        filename = str(message.get("filename", ""))
                        current = int(message.get("current", 0))
                        file_size = int(message.get("file_size", 0))
                        previous = self._per_file.get(filename, 0)
                        self._bytes += max(current - previous, 0)
                        self._per_file[filename] = max(current, previous)
                        now = time.perf_counter()
                        elapsed = now - self._rate_time
                        rate = max(self._bytes - self._rate_bytes, 0) / max(elapsed, 1e-6) / (1024 * 1024)
                        if elapsed >= 0.5:
                            self._peak_rate = max(self._peak_rate, rate)
                            self._rate_time = now
                            self._rate_bytes = self._bytes
                        self.progress.emit(filename, self._bytes, current, self._total, file_size,
                                           rate, self._peak_rate)
                    elif kind == "log":
                        entry = (str(message.get("filename", "")), int(message.get("size", 0)),
                                 str(message.get("action", "transfer")), str(message.get("result", "")))
                        self.log_entry.emit(*entry)
                        self.log_callback(*entry)
                    elif kind == "completed":
                        summary = TransferSummary(**message["summary"])
                        average = summary.bytes_transferred / max(summary.elapsed_seconds, 0.001) / 1024**2
                        summary.peak_rate_mib_s = max(self._peak_rate, average)
                        self.completed.emit(summary)
                        result_seen = True
                    elif kind == "cancelled":
                        self.cancelled.emit(str(message.get("message", "Cancelled by user.")))
                        result_seen = True
                    elif kind == "failed":
                        self.failed.emit(str(message.get("message", "Transfer failed.")))
                        result_seen = True
                    if result_seen and hasattr(process.stdin, "close"):
                        # Let the command reader leave its blocking readline before Python shuts down.
                        try:
                            process.stdin.close()
                        except OSError:
                            pass

                now = time.monotonic()
                if open_deadline is not None and now >= open_deadline:
                    process.kill()
                    process.wait()
                    self.failed.emit(
                        f"WPD did not finish opening the device within {WPD_OPEN_TIMEOUT_SECONDS:g} seconds. "
                        "The isolated transfer process was stopped before the transfer began."
                    )
                    return
                if cancel_deadline is not None and now >= cancel_deadline and process.poll() is None:
                    process.kill()
                    process.wait()
                    if self.direction == "download":
                        self.cancelled.emit("Телефон не ответил. Готовые файлы сохранены на ПК. "
                                            "Рядом с ними может остаться временный файл .part.")
                        return
                    self.cancelled.emit(
                        "Cancellation requested; the WPD call did not respond, so its helper process was stopped. "
                        "Completed files remain. Inspect the selected phone folder for an incomplete staged object "
                        f"and local recovery records under {app_data_dir() / 'recovery'}."
                    )
                    return
                if (not result_seen and not cancel_sent and not self._resume_gate.is_set()):
                    last_activity = now
                elif (not result_seen and not cancel_sent and now - last_activity >= WPD_TRANSFER_STALL_TIMEOUT_SECONDS):
                    process.kill()
                    process.wait()
                    if self.direction == "download":
                        self.failed.emit("Телефон не отвечает. Полученные файлы сохранены на ПК. "
                                         "Проверьте USB-подключение и повторите копирование.")
                        return
                    self.failed.emit(
                        f"No transfer response arrived for {WPD_TRANSFER_STALL_TIMEOUT_SECONDS:g} seconds. "
                        "The isolated helper was stopped. Inspect the selected phone folder for staged objects "
                        f"and local recovery records under {app_data_dir() / 'recovery'}."
                    )
                    return

            return_code = process.wait()
            if not result_seen and return_code != 0:
                self.failed.emit(f"Transfer helper exited with code {return_code} without a final result.")
            elif not result_seen:
                self.failed.emit("Transfer helper ended without a final result record.")
        except Exception as exc:
            if process is not None and process.poll() is None:
                process.kill()
                process.wait()
            self.failed.emit(str(exc))


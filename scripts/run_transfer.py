from __future__ import annotations

import json
import sys
import threading
import time
from dataclasses import asdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "python"))
sys.stdin.reconfigure(encoding="utf-8", errors="replace")
sys.stdout.reconfigure(encoding="utf-8", errors="replace")

from usb_turbo.manifest import scan_tree
from usb_turbo.native import require_backend
from usb_turbo.transfer import Cancelled, download_selection, upload_tree


def main() -> int:
    try:
        config = json.loads(sys.stdin.readline())
        direction = config["direction"]
        device_id = config["device_id"]
        buffer_size = int(config["buffer_size"])
        cancelled = threading.Event()
        resume_gate = threading.Event()
        resume_gate.set()

        def read_commands():
            for line in sys.stdin:
                try:
                    command = json.loads(line).get("command")
                except (json.JSONDecodeError, AttributeError):
                    continue
                if command == "CANCEL":
                    cancelled.set()
                    resume_gate.set()
                elif command == "PAUSE":
                    resume_gate.clear()
                elif command == "RESUME":
                    resume_gate.set()

        threading.Thread(target=read_commands, name="USB Turbo transfer commands", daemon=True).start()

        def emit(kind: str, **values) -> None:
            print(json.dumps({"type": kind, **values}, ensure_ascii=False), flush=True)

        def is_cancelled() -> bool:
            return cancelled.is_set()

        def checkpoint() -> None:
            while not resume_gate.wait(0.1):
                if is_cancelled():
                    raise Cancelled("Cancelled by user")
            if is_cancelled():
                raise Cancelled("Cancelled by user")

        def progress(filename: str, current: int, file_size: int) -> None:
            if is_cancelled():
                raise Cancelled("Cancelled by user")
            state = progress_state.get(filename)
            clock = time.monotonic()
            if (state is None or current >= file_size or current - state[0] >= 1024 * 1024
                    or clock - state[1] >= 0.2):
                progress_state[filename] = (current, clock)
                emit("progress", filename=filename, current=current, file_size=file_size)

        def log(filename: str, size: int, action: str, result: str) -> None:
            emit("log", filename=filename, size=size, action=action, result=result)

        progress_state = {}
        if direction == "upload":
            source = Path(config["source"])
            emit("status", message="Scanning local files")
            manifest = scan_tree(source)
            total = sum(item.size for item in manifest[1])
            emit("total", bytes=total)
        elif direction != "download":
            raise ValueError(f"Unknown transfer direction: {direction}")

        checkpoint()
        emit("status", message="Opening the WPD device")
        session = require_backend().Session(device_id, read_only=direction == "download")
        emit("opened")
        if direction == "upload":
            summary = upload_tree(
                device_id, source, config["remote_parent"], cancel=is_cancelled,
                progress=progress, log=log, buffer_size=buffer_size,
                verify_sha256=bool(config["verify_sha256"]), checkpoint=checkpoint,
                session=session, manifest=manifest,
                status=lambda message: emit("status", message=message),
            )
        elif direction == "download":
            objects = config["objects"]
            emit("status", message="Calculating download size")
            summary = download_selection(
                device_id, objects, Path(config["destination"]), cancel=is_cancelled,
                progress=progress, log=log, buffer_size=buffer_size,
                checkpoint=checkpoint, session=session,
                total_ready=lambda size: emit("total", bytes=size),
                status=lambda message: emit("status", message=message),
            )
        if is_cancelled():
            emit("cancelled", message="Cancelled by user; completed files remain.")
        else:
            emit("completed", summary=asdict(summary))
        return 0
    except Cancelled as exc:
        print(json.dumps({"type": "cancelled", "message": str(exc)}, ensure_ascii=False), flush=True)
        return 0
    except Exception as exc:
        print(json.dumps({"type": "failed", "message": str(exc)}, ensure_ascii=False), flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

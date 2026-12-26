from __future__ import annotations

import argparse
import csv
import json
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "python"))

from usb_turbo.manifest import scan_tree
from usb_turbo.transfer import BUFFER_SIZES, upload_tree


def new_run_id() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]


def main():
    parser = argparse.ArgumentParser(description="Benchmark WPD upload using fresh destination folders")
    parser.add_argument("--device", required=True, help="WPD PnP device ID from the GUI/diagnostics")
    parser.add_argument("--source", required=True, type=Path, help="Local dataset folder")
    parser.add_argument("--remote-parent", default="DEVICE", help="WPD parent object ID; default is device root")
    parser.add_argument("--output", type=Path, default=Path("benchmark-results"))
    parser.add_argument("--buffer-size", type=int, choices=BUFFER_SIZES,
                        help="Run one buffer size; omit to run all seven (writes seven dataset copies)")
    parser.add_argument("--verify-sha256", action="store_true",
                        help="Read each uploaded file back and include SHA-256 validation time")
    args = parser.parse_args()
    run_id = new_run_id()
    dirs, files = scan_tree(args.source)
    byte_count = sum(item.size for item in files)
    buffer_sizes = [args.buffer_size] if args.buffer_size else list(BUFFER_SIZES)
    estimated_bytes = byte_count * len(buffer_sizes)
    if len(buffer_sizes) > 1:
        gib = estimated_bytes / (1024 ** 3)
        print(f"This run writes up to {gib:.2f} GiB across {len(buffer_sizes)} fresh remote folders.")
        if input("Type RUN to continue: ") != "RUN":
            raise SystemExit("Cancelled before writing to the phone.")
    runs = []
    for buffer_size in buffer_sizes:
        remote_root_name = f"{args.source.resolve().name}-bench-{run_id[-8:]}-{buffer_size // 1024}k"
        began = time.perf_counter()
        peak_rate = 0.0
        last = {"bytes": 0, "time": began}
        per_file_bytes = {}

        def observe_progress(filename, current, _size):
            nonlocal peak_rate
            now = time.perf_counter()
            previous = per_file_bytes.get(filename, 0)
            per_file_bytes[filename] = current
            last["bytes"] += max(current - previous, 0)
            elapsed = now - last["time"]
            if elapsed >= 0.25:
                peak_rate = max(peak_rate, last["bytes"] / elapsed / (1024 * 1024))
                last.update(bytes=0, time=now)

        result = upload_tree(args.device, args.source, args.remote_parent,
                             cancel=lambda: False, progress=observe_progress, log=lambda *_: None,
                             buffer_size=buffer_size, verify_sha256=args.verify_sha256,
                             remote_root_name=remote_root_name)
        elapsed = max(time.perf_counter() - began, 0.001)
        runs.append({
            "run_id": run_id,
            "time_utc": datetime.now(timezone.utc).isoformat(),
            "dataset": str(args.source.resolve()),
            "remote_folder": remote_root_name,
            "files": len(files), "directories": len(dirs), "bytes": byte_count,
            "buffer_bytes": buffer_size, "parallelism": 1,
            "elapsed_seconds": elapsed,
            "average_MiB_s": result.bytes_transferred / elapsed / (1024 * 1024),
            "peak_sampled_MiB_s": peak_rate,
            "file_seconds_average": elapsed / max(len(files), 1),
            "directory_creation_seconds": result.directory_creation_seconds,
            "integrity_validation_seconds": result.integrity_seconds,
            "integrity_validation": "read-back SHA-256" if args.verify_sha256 else "committed size only",
            "bytes_transferred": result.bytes_transferred,
            "errors": len(result.errors), "error_details": result.errors,
            "validation": "committed object size and read-back SHA-256" if args.verify_sha256
                          else "committed object size only",
            "device": args.device,
            "notes": "Record cable, port, Windows/Android build, power state, and Explorer comparison separately.",
        })
        print(f"{buffer_size // 1024:>5} KiB  {runs[-1]['average_MiB_s']:.2f} MiB/s  "
              f"errors={len(result.errors)}  folder={remote_root_name}")
    args.output.mkdir(parents=True, exist_ok=True)
    json_path = args.output / f"results-{run_id}.json"
    csv_path = args.output / f"results-{run_id}.csv"
    json_path.write_text(json.dumps(runs, ensure_ascii=False, indent=2), encoding="utf-8")
    columns = [key for key in runs[0] if key != "error_details"] if runs else []
    with csv_path.open("w", newline="", encoding="utf-8-sig") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        for row in runs:
            writer.writerow({key: json.dumps(value, ensure_ascii=False) if isinstance(value, list) else value
                             for key, value in row.items() if key in columns})
    print(f"Saved {csv_path} and {json_path}")


if __name__ == "__main__":
    main()

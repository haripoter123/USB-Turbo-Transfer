from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "python"))

from usb_turbo.native import require_backend


def main() -> int:
    if len(sys.argv) != 3:
        print("Usage: run_children.py <WPD-device-id> <parent-object-id|--browse>", file=sys.stderr)
        return 2
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    streaming = sys.argv[2] == "--browse"
    if streaming:
        sys.stdin.reconfigure(encoding="utf-8")
    try:
        session = require_backend().Session(sys.argv[1], read_only=True)
        parents = (json.loads(line) for line in sys.stdin) if streaming else [sys.argv[2]]
        for parent in parents:
            objects = session.children(parent)
            print("RESULT:" + json.dumps(objects, ensure_ascii=False), flush=True)
    except Exception as exc:
        print("ERROR:" + " ".join(str(exc).splitlines()), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

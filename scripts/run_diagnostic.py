from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src" / "python"))
sys.stdout.reconfigure(encoding="utf-8", errors="replace")
sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from usb_turbo.diagnostics import diagnose_device


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: run_diagnostic.py <WPD-device-id>", file=sys.stderr)
        return 2
    try:
        result = diagnose_device(sys.argv[1], lambda message: print("PROGRESS:" + message, flush=True))
    except Exception as exc:
        print("ERROR:" + str(exc), flush=True)
        return 1
    print("RESULT:" + json.dumps(result, ensure_ascii=False), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

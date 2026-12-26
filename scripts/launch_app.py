from __future__ import annotations

import ctypes
import runpy
import sys
from pathlib import Path


def _bundle_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parents[1]


def main() -> int:
    root = _bundle_root()
    source_root = root / "src" / "python"
    if source_root.is_dir():
        sys.path.insert(0, str(source_root))

    if len(sys.argv) >= 3 and sys.argv[1] == "--usb-turbo-helper":
        helper_name = sys.argv[2]
        helper_scripts = {
            "run_children.py",
            "run_diagnostic.py",
            "run_transfer.py",
        }
        if helper_name not in helper_scripts:
            print(f"Unknown USB Turbo helper: {helper_name}", file=sys.stderr)
            return 2
        helper_path = root / "scripts" / helper_name
        if not helper_path.is_file():
            print(f"USB Turbo helper is missing: {helper_path}", file=sys.stderr)
            return 2
        sys.argv = [str(helper_path), *sys.argv[3:]]
        runpy.run_path(str(helper_path), run_name="__main__")
        return 0

    if getattr(sys, "frozen", False) and sys.platform == "win32":
        # The console subsystem is used so isolated helpers can communicate over pipes.
        # Detach it for the normal GUI launch; helper subprocesses stay hidden.
        ctypes.windll.kernel32.FreeConsole()

    from usb_turbo.main import main as gui_main

    return gui_main()


if __name__ == "__main__":
    raise SystemExit(main())


from __future__ import annotations

import time

try:
    from . import _wpd_backend
except ImportError as exc:  # surfaced in the GUI as an actionable diagnostic
    _wpd_backend = None
    _IMPORT_ERROR = exc
else:
    _IMPORT_ERROR = None


def require_backend():
    if _wpd_backend is None:
        raise RuntimeError(
            "The native WPD backend is not built. Run setup.ps1 and build.bat from an "
            "x64 Visual Studio 2022 developer prompt. Details: " + str(_IMPORT_ERROR)
        )
    return _wpd_backend

def operation_aborted(exc: Exception) -> bool:
    return "0x800703e3" in str(exc).lower()


def read_children(session, parent_id):
    """Retry only the interrupted listing, keeping the active transfer session."""
    try:
        return session.children(parent_id)
    except RuntimeError as exc:
        if not operation_aborted(exc):
            raise
    time.sleep(0.5)
    try:
        return session.children(parent_id)
    except RuntimeError as exc:
        if not operation_aborted(exc):
            raise
        raise RuntimeError("Windows дважды прервала чтение папки (0x800703E3). "
                           "Проверьте подключение телефона.") from exc

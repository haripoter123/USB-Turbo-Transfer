from __future__ import annotations

from pathlib import Path

from .models import LocalFile


def scan_tree(root: Path) -> tuple[list[Path], list[LocalFile]]:
    """Return sorted relative directories and files; preserve empty folders."""
    root = root.resolve(strict=True)
    if not root.is_dir():
        raise NotADirectoryError(root)
    directories: list[Path] = []
    files: list[LocalFile] = []
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if path.is_symlink():
            continue
        if path.is_dir():
            directories.append(relative)
        elif path.is_file():
            files.append(LocalFile(path, relative, path.stat().st_size))
    return sorted(directories, key=lambda p: p.as_posix().casefold()), sorted(
        files, key=lambda item: item.relative_path.as_posix().casefold()
    )

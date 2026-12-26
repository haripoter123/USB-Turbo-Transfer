from __future__ import annotations

import argparse
import random
from pathlib import Path


def write_payload(path: Path, size: int, rng: random.Random) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as stream:
        remaining = size
        while remaining:
            amount = min(remaining, 1024 * 1024)
            stream.write(rng.randbytes(amount))
            remaining -= amount


def generate(root: Path, seed: int = 20261219, include_large: bool = False) -> list[Path]:
    root.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    created = []
    for dataset, count, low, high, prefix in [
        ("A-small", 10_000, 4 * 1024, 32 * 1024, "small"),
        ("B-medium", 10_000, 100 * 1024, 500 * 1024, "medium"),
        ("C-many-mib", 1_000, 1 * 1024 * 1024, 10 * 1024 * 1024, "mib"),
    ]:
        base = root / dataset
        for index in range(count):
            folder = base / f"dir-{index % 100:03d}"
            size = rng.randint(low, high)
            path = folder / f"{prefix}-{index:05d}.bin"
            write_payload(path, size, rng)
            created.append(path)
        (base / "empty-folder-a" / "empty-folder-b").mkdir(parents=True, exist_ok=True)
    mixed = root / "E-mixed"
    (mixed / "empty" / "nested").mkdir(parents=True, exist_ok=True)
    for index in range(500):
        path = mixed / f"branch-{index % 20:02d}" / f"small-{index:04d}.bin"
        write_payload(path, rng.randint(4 * 1024, 32 * 1024), rng)
        created.append(path)
    for index, size in enumerate((512 * 1024, 3 * 1024 * 1024, 24 * 1024 * 1024)):
        path = mixed / "large" / f"mixed-{index}.bin"
        write_payload(path, size, rng)
        created.append(path)
    if include_large:
        large = root / "D-large"
        for index, size in enumerate((1, 2, 5)):
            path = large / f"large-{index}.bin"
            write_payload(path, size * 1024 * 1024 * 1024, rng)
            created.append(path)
    return created


def main():
    parser = argparse.ArgumentParser(description="Generate USB transfer benchmark datasets")
    parser.add_argument("destination", type=Path)
    parser.add_argument("--seed", type=int, default=20261219)
    parser.add_argument("--include-large", action="store_true", help="Create 1, 2 and 5 GiB files")
    args = parser.parse_args()
    if args.include_large:
        answer = input("This will write 8 GiB of large test files. Type CREATE to continue: ")
        if answer != "CREATE":
            raise SystemExit("Cancelled")
    created = generate(args.destination, args.seed, args.include_large)
    print(f"Created {len(created):,} files under {args.destination.resolve()}")


if __name__ == "__main__":
    main()

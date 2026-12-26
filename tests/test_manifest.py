import tempfile
import unittest
from pathlib import Path

from usb_turbo.manifest import scan_tree


class ManifestTests(unittest.TestCase):
    def test_tree_preserves_empty_dirs_and_unicode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "источник"
            (root / "пустая" / "вложенная").mkdir(parents=True)
            (root / "каталог").mkdir()
            (root / "каталог" / "файл.txt").write_text("данные", encoding="utf-8")
            directories, files = scan_tree(root)
            self.assertEqual({p.as_posix() for p in directories}, {"каталог", "пустая", "пустая/вложенная"})
            self.assertEqual(files[0].relative_path.as_posix(), "каталог/файл.txt")
            self.assertEqual(files[0].size, len("данные".encode("utf-8")))

    def test_symlinks_are_not_followed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "src"
            root.mkdir()
            outside = Path(temp) / "outside.txt"
            outside.write_text("secret")
            try:
                (root / "link.txt").symlink_to(outside)
            except (OSError, NotImplementedError):
                self.skipTest("Symlink creation is unavailable")
            _, files = scan_tree(root)
            self.assertEqual(files, [])

    def test_manifest_keeps_64_bit_file_size(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "large"
            root.mkdir()
            large = root / "sparse-3gib.bin"
            with large.open("wb") as stream:
                stream.truncate(3 * 1024 * 1024 * 1024)
            _, files = scan_tree(root)
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].size, 3 * 1024 * 1024 * 1024)

    def test_manifest_scans_ten_thousand_small_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "many-files"
            payload = b"x" * 4096
            for index in range(10_000):
                folder = root / f"dir-{index % 100:03d}"
                folder.mkdir(parents=True, exist_ok=True)
                (folder / f"small-{index:05d}.bin").write_bytes(payload)

            directories, files = scan_tree(root)

            self.assertEqual(len(directories), 100)
            self.assertEqual(len(files), 10_000)
            self.assertEqual(sum(item.size for item in files), 10_000 * len(payload))
            self.assertEqual(files[-1].relative_path.as_posix(), "dir-099/small-09999.bin")


if __name__ == "__main__":
    unittest.main()

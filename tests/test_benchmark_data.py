import random
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from generate_benchmark import write_payload
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from benchmark_transfer import new_run_id


class BenchmarkDataTests(unittest.TestCase):
    def test_benchmark_run_ids_are_unique(self):
        self.assertNotEqual(new_run_id(), new_run_id())

    def test_payload_is_deterministic_for_seed_and_streams_full_size(self):
        with tempfile.TemporaryDirectory() as temp:
            first = Path(temp) / "first.bin"
            second = Path(temp) / "second.bin"
            write_payload(first, 2 * 1024 * 1024 + 17, random.Random(41))
            write_payload(second, 2 * 1024 * 1024 + 17, random.Random(41))
            self.assertEqual(first.stat().st_size, 2 * 1024 * 1024 + 17)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            data = first.read_bytes()
            self.assertNotEqual(data[:1024 * 1024], data[1024 * 1024:2 * 1024 * 1024])


if __name__ == "__main__":
    unittest.main()

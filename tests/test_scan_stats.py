import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from card_desk import scan
from scan_stats import ScanStats


class ScanStatsTests(unittest.TestCase):
    def test_cold_and_warm_scan_on_shared_volume(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, dest = root / "card", root / "library"
            size = 256 * 1024
            for path in (source / "DCIM" / "test.jpg", dest / "Photos" / "test.jpg"):
                path.parent.mkdir(parents=True)
                path.write_bytes(b"x" * size)
            with patch("comparison_cache.cache_file", return_value=root / "cache.sqlite3"), \
                 patch("scan_stats.volume_name", return_value="E:"), \
                 patch("scan_stats.volume_read_bytes", side_effect=[100, 164, None, None]):
                for warm in (False, True):
                    stats = ScanStats(source, dest)
                    items, _ = scan(source, dest, lambda *args: None, stats=stats)
                    self.assertTrue(items[0].match)
                    for side, row in enumerate(stats.rows):
                        self.assertEqual(row["hit"], int(warm))
                        self.assertEqual(row["fresh"], int(not warm))
                        self.assertEqual(row["hashed"], 0 if warm else size)
                        self.assertEqual(row["bytes"], 3 * 4096 + (128 * 1024 if side == 0 else 0))
                    self.assertEqual(stats.disk, {} if warm else {"E:": 64})
                    self.assertIsNotNone(stats.ended)
                    self.assertIn("Comparisons", stats.text())

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from card_desk import ingest, scan
from intake_settings import Layout
from scan_stats import FileActivity, ScanStats


class ScanStatsTests(unittest.TestCase):
    def test_rolling_file_rates_include_verification_and_decay_at_idle(self):
        activity = FileActivity()
        start = activity.started
        activity.add(0,"bytes",1000)
        activity.add(1,"written",1000)
        self.assertEqual(activity.rates(start+1),(1000,1000))
        activity.add(1,"hashed",600)
        activity.add(0,"hit",300)
        self.assertEqual(activity.rates(start+2),(800,500))
        self.assertEqual(activity.rates(start+3),(300,0))
        self.assertEqual(activity.rates(start+4),(0,0))

    def test_scan_and_copy_rates_without_volume_diagnostics(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            source, dest = root/"card", root/"library"
            (source/"DCIM").mkdir(parents=True)
            dest.mkdir()
            for name,size in (("a.jpg",1000),("b.jpg",3000)):
                (source/"DCIM"/name).write_bytes(bytes(size))
            stats = ScanStats(source,dest,monitor_volumes=False)
            activity = FileActivity()
            events = []
            with patch("comparison_cache.cache_file",return_value=root/"cache.db"), \
                 patch("scan_stats.volume_name",side_effect=AssertionError("diagnostics disabled")):
                items,_ = scan(source,dest,lambda *_:None,stats=stats)
                self.assertEqual(stats.rates(stats.started+1),(4000,0))
                items.sort(key=lambda item:item.size)
                ingest(dest,items,[("Shoot",items)],lambda *event:events.append(event),
                       layout=Layout(reserve_gib=0),activity=activity)
            read,written = activity.rates(activity.started+1)
            self.assertGreaterEqual(read,8000)
            self.assertEqual(written,4000)
            self.assertIn(("Copying and verifying 25% · File 2 of 2 · b.jpg",2000,8000),events)
            self.assertTrue(all("100%" not in label for label,_,_ in events[:-1]))
            self.assertEqual(events[-1][1:],(8000,8000))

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

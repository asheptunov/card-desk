import os
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch

from card_desk import sample, scan
from scan_stats import ScanStats


class ParallelComparisonTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("comparison_cache.cache_file", return_value=root / "cache.db"))
        self.card, self.library = root / "card", root / "library"
        self.photos = self.library / "Photos"
        self.photos.mkdir(parents=True)
        (self.card / "DCIM").mkdir(parents=True)
        self.data = b"x" * 8192 + b"original"
        for i in range(12):
            (self.card / "DCIM" / f"{i}.jpg").write_bytes(self.data)

    def preview(self, **kwargs):
        return scan(self.card, self.library, lambda *_: None, **kwargs)[0]

    def test_shared_parallel_samples_and_staging_preference(self):
        staged = self.library / "Photos to cull" / "Shoot" / "renamed.jpg"
        staged.parent.mkdir(parents=True)
        staged.write_bytes(self.data)
        (self.photos / "other.jpg").write_bytes(self.data)
        barrier = threading.Barrier(2, timeout=10)

        def overlap(path, stats, side=0):
            if side:
                barrier.wait()
            return sample(path, stats, side)

        stats = ScanStats(self.card, self.library, monitor_volumes=False)
        with patch("card_desk.sample", overlap):
            items = self.preview(stats=stats)
        self.assertEqual(len(items), 12)
        self.assertTrue(all(item.match == str(staged.relative_to(self.library)) for item in items))
        self.assertEqual(stats.rows[1]["prefix_reads"], 2)
        self.assertEqual(stats.rows[1]["fresh"], 1)
        self.assertEqual(stats.rows[1]["reuse"], 11)

    def test_equal_prefix_different_tail_and_replacement(self):
        target = self.photos / "renamed.jpg"
        target.write_bytes(b"x" * 8192 + b"changed!")
        self.assertFalse(any(item.match for item in self.preview()))
        target.write_bytes(b"y" * len(self.data))
        stamp = target.stat().st_mtime_ns
        self.assertFalse(any(item.match for item in self.preview()))
        target.write_bytes(self.data)
        os.utime(target, ns=(stamp, stamp))
        self.assertTrue(all(item.match for item in self.preview()))

    def test_cancel_shared_sample_and_retry(self):
        (self.photos / "other.jpg").write_bytes(self.data)
        with patch("card_desk.sample", side_effect=CancelledError()):
            with self.assertRaises(CancelledError):
                self.preview()
        self.assertTrue(all(item.match for item in self.preview()))

    def test_no_extra_sampling_after_named_mismatch(self):
        for i, path in enumerate((self.card / "DCIM").glob("*.jpg")):
            path.write_bytes(b"x" * (i + 1))
            (self.photos / path.name).write_bytes(bytes(i + 1))
        with patch("card_desk.sample", side_effect=AssertionError("redundant read")):
            self.assertFalse(any(item.match for item in self.preview()))

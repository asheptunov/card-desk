import json
import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch

import card_desk as desk
from intake_settings import Layout
from scan_stats import ImportStats
from prototypes.import_profile import summarize


class PipelineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.library = root / "library"
        self.library.mkdir()
        self.items = []
        for name in ("first.jpg", "second.jpg", "third.jpg"):
            path = root / name
            path.write_bytes(name.encode() * 11)
            stat = path.stat()
            self.items.append(desk.Item(path, stat.st_size, stat.st_mtime_ns, None, ""))
        self.files = []
        self.enterContext(patch("comparison_cache.cache_file", return_value=root / "cache.db"))
        self.enterContext(patch("card_desk.BLOCK", 17))

    def run_import(self):
        return desk.ingest(self.library, self.items, [("Shoot", self.items)], lambda *_: None,
                           layout=Layout(reserve_gib=0), patterned=True,
                           verified=lambda item,*_: self.files.append(item.path.name))

    def overlap(self, action):
        stage = desk.stage_copy
        finish = desk.finish_copy
        third_ready = threading.Event()

        def staging(item, *args):
            staged = stage(item, *args)
            if item is self.items[2]:
                third_ready.set()
            return staged

        def finishing(staged, *args):
            if staged.item is self.items[0]:
                self.assertTrue(third_ready.wait(5))
                self.assertEqual(len(list(self.library.rglob("*.partial"))), 3)
                action(staged)
            return finish(staged, *args)

        with patch("card_desk.stage_copy", staging), patch("card_desk.finish_copy", finishing):
            return self.run_import()

    def test_overlap_preserves_order_and_bytes(self):
        self.assertEqual(self.overlap(lambda _: None), (3, 0))
        self.assertEqual(self.files, [item.path.name for item in self.items])
        for item in self.items:
            self.assertEqual((self.library / "Shoot" / item.path.name).read_bytes(), item.path.read_bytes())
        self.assertFalse(list(self.library.rglob("*.partial")))

    def test_corruption_discards_all_temporary_files(self):
        with self.assertRaisesRegex(OSError, "Verification failed"):
            self.overlap(lambda staged: staged.pending.write_bytes(b"bad"))
        self.assertEqual(self.files, [])
        self.assertEqual(list((self.library / "Shoot").iterdir()), [])

    def test_cancel_discards_all_temporary_files(self):
        def cancel(_):
            raise CancelledError()
        with self.assertRaises(CancelledError):
            self.overlap(cancel)
        self.assertEqual(self.files, [])
        self.assertEqual(list((self.library / "Shoot").iterdir()), [])

    def test_worker_error_keeps_only_prior_verified_file(self):
        self.items[1].path.unlink()
        with self.assertRaises(FileNotFoundError):
            self.run_import()
        self.assertEqual(self.files, ["first.jpg"])
        self.assertEqual([p.name for p in (self.library / "Shoot").iterdir()], self.files)

    def test_space_reserved_for_unfinished_jobs(self):
        # No room for the next family after the first. The worker may
        # already have allocated the file when free space is measured.
        def available(*_):
            return self.items[0].size if not list(self.library.rglob("*.jpg")) and not list(self.library.rglob("*.partial")) else 0

        with patch("card_desk.available", available):
            result = desk.ingest(self.library, self.items, [("Shoot", self.items)], lambda *_: None,
                                 layout=Layout(reserve_gib=0), partial=True, patterned=True)
        self.assertEqual(result, (1, 2))
        self.assertEqual(list((self.library / "Shoot").iterdir()), [self.library / "Shoot/first.jpg"])

    def test_timing_log_tracks_completed_work_without_names(self):
        profile = ImportStats(self.library.parent / "reports")
        profile.start()
        try:
            desk.ingest(self.library, self.items, [("Shoot", self.items)], lambda *_: None,
                        layout=Layout(reserve_gib=0), activity=profile)
        finally:
            profile.finish()
        text = (profile.folder / "last-import.jsonl").read_text()
        self.assertNotIn("first.jpg", text)
        rows = [json.loads(line) for line in text.splitlines()]
        self.assertTrue(rows[-1]["final"])
        self.assertEqual(rows[-1]["written_bytes"], sum(i.size for i in self.items))
        for stage in ("copy", "flush", "verify", "publish", "commit"):
            self.assertEqual(sum(row.get(stage+"_count", 0) for row in rows), 3)
        self.assertTrue(profile.chart()["samples"])
        summary = summarize(profile.folder / "last-import.jsonl")
        self.assertIn("3 commits", summary)
        self.assertIn("read_wait", summary)
        self.assertIn("hash_wait", summary)
        self.assertIn("verify", summary)

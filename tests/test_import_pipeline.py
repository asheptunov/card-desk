import tempfile
import threading
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch

import card_desk as desk
from intake_settings import Layout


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
        second_ready = threading.Event()

        def staging(item, *args):
            staged = stage(item, *args)
            if item is self.items[1]:
                second_ready.set()
            return staged

        def finishing(staged, *args):
            if staged.item is self.items[0]:
                self.assertTrue(second_ready.wait(5))
                self.assertEqual(len(list(self.library.rglob("*.partial"))), 2)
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

    def test_corruption_discards_both_temporary_files(self):
        with self.assertRaisesRegex(OSError, "Verification failed"):
            self.overlap(lambda staged: staged.pending.write_bytes(b"bad"))
        self.assertEqual(self.files, [])
        self.assertEqual(list((self.library / "Shoot").iterdir()), [])

    def test_cancel_discards_both_temporary_files(self):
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

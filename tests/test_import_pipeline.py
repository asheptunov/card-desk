import json
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import closing
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import patch, Mock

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
        ready = [threading.Event() for _ in self.items]

        def staging(item, *args):
            staged = stage(item, *args)
            ready[self.items.index(item)].set()
            return staged

        def finishing(staged, *args):
            if staged.item is self.items[0]:
                self.assertTrue(all(event.wait(10) for event in ready))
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
        for stage in ("copy", "flush", "verify", "publish"):
            self.assertEqual(sum(row.get(stage+"_count", 0) for row in rows), 3)
        self.assertTrue(profile.chart()["samples"])
        summary = summarize(profile.folder / "last-import.jsonl")
        self.assertIn("3 confirmed files", summary)
        self.assertIn("read_wait", summary)
        self.assertIn("hash_wait", summary)
        self.assertIn("verify", summary)

    def test_dual_verifiers_and_coordinator_publish_in_order(self):
        original = desk.verify_pending
        first_pair = threading.Barrier(2, timeout=10)
        def verify(staged, *args):
            if staged.item is not self.items[2]:
                first_pair.wait()
            return original(staged, *args)
        with patch("card_desk.verify_pending", verify):
            self.run_import()
        self.assertEqual(self.files, [item.path.name for item in self.items])

    def test_durable_callbacks_and_batch_size(self):
        transactions = []
        def committed(item, *_):
            with closing(sqlite3.connect(self.library / desk.DB)) as db:
                transactions.append(db.execute("SELECT count(*) FROM seen").fetchone()[0])
        with patch("card_desk.time.monotonic", return_value=1):
            desk.ingest(self.library, self.items, [("Shoot", self.items)], lambda *_: None,
                        layout=Layout(reserve_gib=0), verified=committed)
        self.assertEqual(transactions, [1, 3, 3])

    def test_cancel_flushes_only_confirmed_prefix(self):
        def cancel(label, *_):
            if "third.jpg" in label:
                raise CancelledError()
        with self.assertRaises(CancelledError):
            desk.ingest(self.library, self.items, [("Shoot", self.items)], cancel,
                        layout=Layout(reserve_gib=0), verified=lambda item,*_: self.files.append(item.path.name))
        self.assertEqual(self.files, ["first.jpg", "second.jpg"])
        with closing(sqlite3.connect(self.library / desk.DB)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM seen").fetchone()[0], 2)
        self.assertFalse(list(self.library.rglob("*.partial")))

    def test_replaced_publication_with_matching_metadata_is_rejected(self):
        publish = desk.publish
        def replace(*args):
            result = publish(*args)
            target = result[0]
            stamp = target.stat().st_mtime_ns
            other = target.with_suffix(".replacement")
            other.write_bytes(b"z" * target.stat().st_size)
            desk.os.utime(other, ns=(stamp, stamp))
            other.replace(target)
            return result
        with patch("card_desk.publish", replace):
            with self.assertRaisesRegex(OSError, "Published file changed"):
                self.run_import()
        self.assertFalse(self.files)
        self.assertFalse(list(self.library.rglob("*.partial")))

    def test_exact_comparison_rejects_short_long_and_changed_tail(self):
        path = self.items[0].path
        payload = path.read_bytes()
        blocks = [payload[i:i+17] for i in range(0, len(payload), 17)]
        for data in (payload, payload[:-1], payload+b"!", payload[:-1]+b"!"):
            path.write_bytes(data)
            self.assertEqual(desk.identical_bytes(path, blocks, lambda n: None), data == payload)

    def test_streaming_fallback_for_large_files(self):
        with patch("card_desk.COMPARE_LIMIT", 10), patch("card_desk.identical_bytes", side_effect=AssertionError):
            self.assertEqual(self.run_import(), (3, 0))

    def test_shutdown_between_history_commits_rescans_published_files(self):
        root = self.library.parent
        card = root / "card"
        (card / "DCIM").mkdir(parents=True)
        for item in self.items:
            (card / "DCIM" / item.path.name).write_bytes(item.path.read_bytes())
        # Only the child exits abruptly. First file committed, second published,
        # third still temporary. No cleanup or final transaction can run.
        child = '''
import os, sys
from pathlib import Path
from unittest.mock import patch, Mock
from card_desk import scan, ingest
from intake_settings import Layout
root = Path(sys.argv[1])
layout = Layout(reserve_gib=0)
with patch("comparison_cache.cache_file", return_value=root/"child.db"):
    items, _ = scan(root/"card", root/"library", lambda *_: None, layout)
    items.sort(key=lambda item: item.path.name)
    def progress(label, *_):
        if "third.jpg" in label:
            os._exit(41)
    with patch("card_desk.time.monotonic", return_value=1):
        ingest(root/"library", items, [(layout.staging+"/Shoot", items)], progress, layout=layout, patterned=True)
'''
        result = subprocess.run([sys.executable, "-c", child, str(root)], cwd=Path(desk.__file__).parent, timeout=45)
        self.assertEqual(result.returncode, 41)
        with closing(sqlite3.connect(self.library / desk.DB)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM seen").fetchone()[0], 1)
        items, _ = desk.scan(card, self.library, lambda *_: None, Layout(reserve_gib=0))
        self.assertEqual([i.path.name for i in items if not i.match], ["third.jpg"])

    @patch("card_desk.WRITE_WORKERS", 2)
    def test_queued_writes_overlap_but_publish_in_order(self):
        rendezvous = threading.Barrier(2, timeout=10)
        second_written = threading.Event()
        original = desk.hash_stream
        profile = ImportStats(self.library.parent / "reports")

        def stream(src, advance=None, destination=None, *args, **kwargs):
            if destination is None or src.name == str(self.items[2].path):
                return original(src, advance, destination, *args, **kwargs)
            first = src.name == str(self.items[0].path)
            def write(block):
                if destination.tell() == 0:
                    rendezvous.wait()
                    if first:
                        self.assertTrue(second_written.wait(10))
                n = destination.write(block)
                if not first:
                    second_written.set()
                return n
            return original(src, advance, Mock(write=write), *args, **kwargs)

        profile.start()
        try:
            with patch("card_desk.hash_stream", stream):
                desk.ingest(self.library, self.items, [("Shoot", self.items)], lambda *_: None,
                            layout=Layout(reserve_gib=0), patterned=True, activity=profile,
                            verified=lambda item,*_: self.files.append(item.path.name))
        finally:
            profile.finish()
        self.assertEqual(self.files, [item.path.name for item in self.items])
        log = profile.folder / "last-import.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertGreater(sum(r["write_overlap_s"] for r in rows), 0)
        self.assertIn("concurrent", summarize(log))
        for item in self.items:
            self.assertEqual((self.library/"Shoot"/item.path.name).read_bytes(), item.path.read_bytes())

    def test_short_write_never_publishes_or_counts_as_written(self):
        original = desk.hash_stream
        def stream(src, advance=None, destination=None, *args, **kwargs):
            if destination and src.name == str(self.items[0].path):
                destination = Mock(write=lambda block: len(block)-1)
            return original(src, advance, destination, *args, **kwargs)
        with patch("card_desk.hash_stream", stream), self.assertRaisesRegex(OSError, "Incomplete write"):
            self.run_import()
        self.assertEqual(self.files, [])
        self.assertEqual(list((self.library / "Shoot").iterdir()), [])

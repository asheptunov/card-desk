import hashlib
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from card_desk import scan
from comparison_cache import ComparisonCache, clear_cache


class CacheTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root / "cache.sqlite3"

    def test_completed_hash_survives_interrupted_scan(self):
        photo = self.root / "photo.arw"
        photo.write_bytes(b"file" * 10000)
        with self.assertRaises(InterruptedError), ComparisonCache(self.db) as cache:
            original = cache.digest(photo)
            raise InterruptedError()
        with ComparisonCache(self.db) as cache:
            with patch("hashlib.file_digest", side_effect=AssertionError("unexpected full read")):
                self.assertEqual(cache.digest(photo), original)
            self.assertEqual(cache.hits, 1)
        # Even if filesystem metadata is identical, changed sampled bytes invalidate the entry.
        with patch("comparison_cache.signature", return_value="same metadata"), ComparisonCache(self.db) as cache:
            cache.digest(photo)
            photo.write_bytes(b"else" * 10000)
            self.assertNotEqual(cache.digest(photo), original)
            self.assertEqual(cache.hits, 0)

    def test_scan_restart_deletion_clear_and_history(self):
        card = self.root / "card"
        brick = self.root / "brick"
        photo = card / "DCIM/one/A.ARW"
        saved = brick / "Photos/A.ARW"
        for p in (photo, saved):
            p.parent.mkdir(parents=True)
            p.write_bytes(b"A" * 15000)
        def preview():
            with patch("comparison_cache.cache_file", return_value=self.db):
                return scan(card, brick, lambda *args: None)[0][0]
        self.assertTrue(preview().match)
        with patch("hashlib.file_digest", side_effect=AssertionError("unexpected full read")):
            self.assertTrue(preview().match)
        saved.unlink()
        self.assertFalse(preview().match)
        with closing(sqlite3.connect(brick/".card-desk.sqlite3")) as db, db:
            db.execute("CREATE TABLE seen (size INTEGER, sha TEXT)")
            db.execute("INSERT INTO seen VALUES (?,?)",
                       (photo.stat().st_size, hashlib.sha256(photo.read_bytes()).hexdigest()))
        clear_cache(self.db)
        with patch("hashlib.file_digest", wraps=hashlib.file_digest) as read:
            self.assertEqual(preview().match, "import history")
            read.assert_called_once()

    def test_history_links_only_verified_staged_files(self):
        card, brick = self.root / "card", self.root / "library"
        photo = card / "DCIM/A.jpg"
        location = Path("Photos to cull/Shoot/renamed.jpg")
        saved = brick / location
        for path in (photo, saved):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"original")
        with closing(sqlite3.connect(brick/".card-desk.sqlite3")) as db, db:
            db.execute("CREATE TABLE seen (size INTEGER, sha TEXT, path TEXT)")
            db.execute("INSERT INTO seen VALUES (?,?,?)",
                       (8, hashlib.sha256(b"original").hexdigest(), str(location)))
        with patch("comparison_cache.cache_file", return_value=self.db):
            self.assertEqual(scan(card, brick, lambda *args: None)[0][0].match, str(location))
            saved.write_bytes(b"replaced")
            self.assertEqual(scan(card, brick, lambda *args: None)[0][0].match, "import history")

    def test_archive_and_staging_copies_link_to_verified_staged_shoot(self):
        card, brick = self.root / "card", self.root / "library"
        photo = card / "DCIM/A.ARW"
        archive = brick / "Photos/Archive/A.ARW"
        staged = brick / "Photos to cull/Shoot/A.ARW"
        for p in (photo, archive, staged):
            p.parent.mkdir(parents=True)
            p.write_bytes(b"original")
        with patch("comparison_cache.cache_file", return_value=self.db):
            self.assertEqual(scan(card,brick,lambda *args: None)[0][0].match,str(staged.relative_to(brick)))
            staged.write_bytes(b"distinct")
            self.assertEqual(scan(card,brick,lambda *args: None)[0][0].match,str(archive.relative_to(brick)))

    def test_corrupt_cache_can_be_cleared(self):
        self.db.write_bytes(b"broken file")
        photo = self.root / "a.jpg"
        photo.write_bytes(b"new")
        with ComparisonCache(self.db) as cache:
            self.assertEqual(cache.digest(photo), hashlib.sha256(b"new").hexdigest())
        clear_cache(self.db)
        with ComparisonCache(self.db) as cache:
            cache.digest(photo)
            cache.digest(photo)
            self.assertEqual(cache.hits, 1)

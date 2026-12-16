from concurrent.futures import CancelledError
from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from card_desk import DB, rename_exclusive
from comparison_cache import ComparisonCache
from intake_settings import FolderSearch, Preferences
from prototypes.web_desktop import ReviewAPI


class MoveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.library = Path(temp.name).resolve()/"Pictures"
        self.source = self.library/"Unsorted"
        self.source.mkdir(parents=True)
        self.cache = Path(temp.name)/"cache.db"
        self.enterContext(patch("comparison_cache.cache_file", return_value=self.cache))
        self.api = ReviewAPI(Preferences(str(self.source), str(self.library)))
        self.api.set_move(True)

    def scan(self):
        self.api.start_scan()
        self.api._scan_worker.join(5)
        self.assertIsNotNone(self.api._review, self.api.state(-1)["message"])

    def move(self):
        self.api.start_import(self.api._version)
        self.api._import_worker.join(5)
        return self.api.state(-1)

    def test_move_skips_content_reads_even_when_file_ids_change(self):
        for name in ("a.jpg", "a.xmp", "b.jpg"):
            (self.source/name).write_bytes(b"original")
        self.scan()
        with (patch("card_desk.os.path.samestat", return_value=False),
              patch.object(ComparisonCache, "digest", side_effect=AssertionError("source hash")),
              patch.object(ComparisonCache, "remember_verified", side_effect=AssertionError("probe")),
              patch("card_desk.digest", side_effect=AssertionError("target hash"))):
            self.assertEqual(self.move()["message"], "3 files moved.")
        with closing(sqlite3.connect(self.library/DB)) as db:
            self.assertEqual(db.execute("select count(*) from move_family").fetchone()[0], 0)

    def test_changed_size_after_rename_is_rejected(self):
        (self.source/"a.jpg").write_bytes(b"original")
        self.scan()

        def truncate(source, target):
            rename_exclusive(source, target)
            target.write_bytes(b"short")

        with patch("card_desk.rename_exclusive", truncate):
            self.assertIn("Moved file changed", self.move()["message"])

    def test_batch_reserves_duplicate_names(self):
        for folder in ("one", "two"):
            (self.source/folder).mkdir()
            (self.source/folder/"a.jpg").write_bytes(folder.encode())
        self.scan()
        self.api._groups = [("Together", self.api._review.items)]
        self.assertEqual(self.move()["message"], "2 files moved.")
        self.assertEqual({p.read_bytes() for p in (self.library/"Together").rglob("a.jpg")}, {b"one", b"two"})

    def test_parent_move_matches_and_mode_reset(self):
        (self.source/"a.jpg").write_bytes(b"new photo")
        (self.source/"keep.jpg").write_bytes(b"existing")
        (self.library/"Archived").mkdir()
        (self.library/"Archived/keep.jpg").write_bytes(b"existing")
        (self.source/"notes.txt").write_text("unsupported")
        self.scan()
        name = self.api._groups[0][0]
        target = self.library/name/"a.jpg"
        self.assertEqual(self.api.state(-1)["planned"], 1)
        with patch("card_desk.available", side_effect=AssertionError("copy space check")):
            self.assertEqual(self.move()["message"], "1 file moved.")
        self.assertEqual(target.read_bytes(), b"new photo")
        self.assertEqual({p.name for p in self.source.iterdir()}, {"keep.jpg", "notes.txt"})
        with closing(sqlite3.connect(self.library/DB)) as db:
            self.assertIsNone(db.execute("select 1 from sqlite_master where name='seen'").fetchone())
        self.api.set_move(False)
        self.assertFalse(self.api.state(-1)["can_import"])
        self.assertIsNone(self.api._review)

    def test_interrupted_companions_resume_in_reviewed_collision_folder(self):
        for name in ("a.jpg","a.xmp"):
            (self.source/name).write_bytes(name.encode())
        self.scan()
        self.api._groups = [("Edited shoot", self.api._review.items)]
        shoot = self.library/"Edited shoot"
        shoot.mkdir()
        (shoot/"a.jpg").write_bytes(b"keep this")
        # Simulate process death after the first rename, before ordinary rollback.
        class PowerLoss(BaseException):
            pass
        def stop_on_second(source, target):
            if source.suffix == ".xmp":
                raise PowerLoss()
            rename_exclusive(source, target)
        from card_desk import move_groups
        with patch("card_desk.rename_exclusive", side_effect=stop_on_second), self.assertRaises(PowerLoss):
            move_groups(self.source, self.library, self.api._groups,
                        lambda *_: None, self.api._layout, lambda: None, lambda *_: None)
        self.scan()
        self.assertEqual(self.api._groups[0][0], "Edited shoot")
        self.assertEqual(self.move()["message"], "1 file moved.")
        self.assertEqual((shoot/"a.jpg").read_bytes(), b"keep this")
        self.assertEqual({p.name for p in (shoot/"a-set-2").iterdir()}, {"a.jpg","a.xmp"})

    def test_cancel_after_completed_family_and_resume(self):
        for name in ("a.jpg","a.xmp","b.jpg","b.xmp"):
            (self.source/name).write_bytes(name.encode())
        self.scan()
        progress = self.api._progress
        def cancel(message, done, total):
            if message.startswith("Moving ") and done:
                self.assertEqual(message,"Moving 50% (2 of 4 files)")
                read,written = self.api.state(-1)["rates"]
                self.assertEqual(read,0)
                self.assertEqual(written,0)
                raise CancelledError()
            progress(message, done, total)
        with patch.object(self.api, "_progress", cancel):
            self.assertTrue(self.move()["needs_rescan"])
        self.assertIsNone(self.api.state(-1)["rates"])
        self.assertEqual({p.name for p in self.source.iterdir()}, {"b.jpg","b.xmp"})
        self.scan()
        self.assertFalse(any(i.resume_folder for i in self.api._review.items))
        self.assertEqual(self.move()["message"], "2 files moved.")

    def test_changed_file_stays_in_source_and_history_alone_does_not_skip_it(self):
        path = self.source/"a.jpg"
        path.write_bytes(b"original")
        self.scan()
        path.write_bytes(b"changed since preview")
        result = self.move()
        self.assertTrue(result["needs_rescan"])
        self.assertIn("Source changed", result["message"])
        self.assertEqual(path.read_bytes(), b"changed since preview")
        self.scan()
        self.assertEqual(self.move()["message"], "1 file moved.")
        target = next(self.library.glob("*/a.jpg"))
        target.rename(path)
        self.scan()
        self.assertEqual(self.api.state(-1)["planned"], 1)

    def test_organize_in_place_from_current_folders(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                root = self.library/str(nested)
                output = root/"Organized" if nested else root
                mixed = root/"DCIM"/"100"
                kept = root/"Beach"
                for folder in (mixed, kept, output):
                    folder.mkdir(parents=True, exist_ok=True)
                for name in ("a.jpg", "b.jpg", "c.jpg"):
                    (mixed/name).write_bytes(name.encode())
                (kept/"other.jpg").write_bytes(b"other")
                archive = self.library/("Archive "+str(nested))
                archive.mkdir()
                duplicate = archive/"archived.jpg"
                duplicate.write_bytes(b"a.jpg")
                search = FolderSearch(destinations=(str(archive),))
                self.api = ReviewAPI(Preferences(str(root),str(output),search=search))
                self.api.set_move(True)
                self.scan()
                state = self.api.state(-1)
                self.assertEqual(state["planned"],0)
                self.assertFalse(state["can_import"])
                self.assertIn(str(duplicate), self.api.scan_details(self.api._version))
                self.assertTrue(all(r["stationary"] for r in state["scene"]["routes"]))
                def shoot(path):
                    return self.api._review.shoot_by_path[path]
                self.api.edit(self.api._version,shoot(mixed/"a.jpg"),0,"split","New shoot",1)
                self.assertEqual(self.api.state(-1)["planned"],2)
                self.api.restore(self.api._version,False)
                self.assertEqual(self.api.state(-1)["planned"],0)
                self.api.restore(self.api._version,True)
                existing_name=self.api._review.model.target[kept/"other.jpg"]
                self.api.edit(self.api._version,shoot(mixed/"b.jpg"),0,"shoot_name",existing_name,0)
                self.assertEqual(self.api.state(-1)["planned"],2)
                self.api.restore(self.api._version,False)
                self.api.merge(self.api._version,[shoot(mixed/"b.jpg"),shoot(kept/"other.jpg")],shoot(kept/"other.jpg"))
                self.api.edit(self.api._version,shoot(mixed/"a.jpg"),0,"shoot_name","Renamed",0)
                self.assertEqual(self.move()["message"],"3 files moved.")
                self.assertTrue((output/"Renamed/a.jpg").is_file())
                self.assertEqual(duplicate.read_bytes(), b"a.jpg")
                self.assertEqual({p.name for p in kept.iterdir()},{"other.jpg","b.jpg","c.jpg"})
                self.scan()
                self.assertEqual(self.api.state(-1)["planned"],0)

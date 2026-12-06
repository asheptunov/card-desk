import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from card_desk import ingest, scan
from intake_settings import Layout, Preferences, device


class IntakeTests(unittest.TestCase):
    def test_preferences_and_disconnected_destination(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with patch("intake_settings.settings_file", return_value=root / "prefs.json"):
                self.assertEqual(Preferences.load().available_path("source"), "")
                dest = root / "destination"
                dest.mkdir()
                prefs = Preferences(str(root), str(dest), device(dest), Layout(staging="Inbox"))
                prefs.save()
                loaded = Preferences.load()
                self.assertEqual(loaded.available_path("destination"), str(dest))
                self.assertEqual(loaded.layout.staging, "Inbox")
                dest.rmdir()
                self.assertEqual(loaded.available_path("destination"), "")
                self.assertEqual(loaded.destination, str(dest))

    def test_custom_layout_preview_import_and_repreview(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            card, library = root / "source", root / "library"
            library.mkdir()
            photos = card / "Camera" / "Roll"
            photos.mkdir(parents=True)
            photo = photos / "sample.raw"
            photo.write_bytes(b"custom format")
            layout = Layout(("CAMERA", "camera/roll"), "Processed", "Inbox/Pending",
                            ("raw",), (), 0)
            with patch("comparison_cache.cache_file", return_value=root / "cache.db"):
                progress = lambda *args: None
                items, _ = scan(card, library, progress, layout)
                self.assertEqual([item.path for item in items], [photo.resolve()])
                ingest(library, items, [("Shoot", items)], progress, layout=layout)
                copy = library / "Inbox/Pending/Shoot/sample.raw"
                self.assertEqual(copy.read_bytes(), photo.read_bytes())
                (library / "Processed").mkdir()
                copy.rename(library / "Processed" / photo.name)
                self.assertTrue(scan(card, library, progress, layout)[0][0].match)

    def test_reject_paths_outside_roots(self):
        for field, value in (("staging", "../outside"), ("archive", "/external"),
                             ("source_dirs", ("D:/external",))):
            with self.assertRaises(ValueError):
                Layout(**{field: value})

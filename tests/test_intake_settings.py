import json
import tempfile
import tkinter as tk
import unittest
from concurrent.futures import CancelledError
from pathlib import Path
from unittest.mock import Mock, patch

from card_desk import Desk, ingest, scan
from intake_settings import Layout, Preferences, device


class IntakeTests(unittest.TestCase):
    def test_cancel_import_during_verification_then_resume(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            card, library = root / "card", root / "library"
            (card / "DCIM").mkdir(parents=True)
            library.mkdir()
            for name in ("first.jpg", "second.jpg"):
                (card / "DCIM" / name).write_bytes(name.encode())
            progress = lambda *args: None
            layout = Layout(reserve_gib=0)
            with patch("comparison_cache.cache_file", return_value=root / "cache.db"):
                items, _ = scan(card, library, progress, layout)
                items.sort(key=lambda item: item.path.name)
                def cancel(label, done, total):
                    if "second.jpg" in label and done == total:
                        raise CancelledError()
                with self.assertRaises(CancelledError):
                    ingest(library, items, [("Shoot", items)], cancel, layout=layout)
                shoot = library / layout.staging / "Shoot"
                self.assertEqual(list(shoot.iterdir()), [shoot / "first.jpg"])
                self.assertEqual((shoot / "first.jpg").read_bytes(), b"first.jpg")
                items, _ = scan(card, library, progress, layout)
                remaining = [item for item in items if not item.match]
                self.assertEqual([item.path.name for item in remaining], ["second.jpg"])
                self.assertEqual(ingest(library, items, [("Shoot", remaining)], progress, layout=layout), (1, 0))

    def test_legacy_archive_preferences(self):
        with tempfile.TemporaryDirectory() as temp:
            settings = Path(temp) / "prefs.json"
            with patch("intake_settings.settings_file", return_value=settings):
                for legacy, expected in [("Old library", ("Old library",)), ("", ())]:
                    settings.write_text(json.dumps({"layout": {"archive": legacy, "staging": "Inbox"},
                                                    "smooth_scrolling": False}), encoding="utf-8")
                    prefs = Preferences.load()
                    self.assertEqual(prefs.layout.archive, expected)
                    self.assertEqual(prefs.layout.staging, "Inbox")
                    self.assertFalse(prefs.smooth_scrolling)
                    prefs.save()
                    self.assertEqual(json.loads(settings.read_text(encoding="utf-8"))["layout"]["archive"],
                                     list(expected))
                    self.assertEqual(Preferences.load().layout.archive, expected)

    def test_multiple_archives_match_without_import_history(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source, library = root / "card", root / "destination"
            source.mkdir()
            layout = Layout(source_dirs=(".",), archive=("Old", "Recent/2025"))
            expected = {}
            for folder in layout.archive:
                archive = library / folder
                archive.mkdir(parents=True)
                filename = archive.name + ".jpg"
                (archive / filename).write_bytes(folder.encode())
                (source / filename).write_bytes(folder.encode())
                expected[filename] = str(Path(folder) / filename)
            with patch("comparison_cache.cache_file", return_value=root / "cache.db"):
                items, _ = scan(source, library, lambda *args: None, layout)
            self.assertEqual({item.path.name: item.match for item in items}, expected)

    def test_settings_folder_controls(self):
        try:
            window = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        self.addCleanup(window.destroy)
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            card, library = root / "card", root / "library"
            card.mkdir()
            inbox = library / "Shoots" / "Inbox"
            inbox.mkdir(parents=True)
            desk = Mock(root=window, busy=False, prefs=Preferences(str(card), str(library)))
            Desk.edit_settings(desk)
            dialog = window.winfo_children()[0]
            form = dialog.winfo_children()[0]
            source, staging, archives = [form.grid_slaves(row=row, column=1)[0] for row in (0, 2, 4)]
            source.delete("1.0", "end")
            archives.delete("1.0", "end")
            archives.insert("1.0", "First")
            with patch("card_desk.filedialog.askdirectory", side_effect=[
                    str(card), str(inbox), str(inbox.parent), str(inbox.parent), "", str(card)]) as picker:
                source.focus_force()
                window.update()
                modifier = "Command" if window.tk.call("tk", "windowingsystem") == "aqua" else "Control"
                source.event_generate(f"<{modifier}-o>")
                self.assertEqual(source.get("1.0", "end-1c"), ".")
                self.assertEqual(Path(picker.call_args.kwargs["initialdir"]), card)
                form.grid_slaves(row=2, column=2)[0].invoke()
                self.assertEqual(staging.get(), "Shoots/Inbox")
                add = form.grid_slaves(row=4, column=2)[0]
                for _ in range(3):
                    add.invoke()
                with patch("card_desk.messagebox.showerror") as error:
                    add.invoke()
                    error.assert_called_once()
                self.assertEqual(archives.focus_get(), archives)
                self.assertEqual(Path(picker.call_args.kwargs["initialdir"]), library)
                self.assertEqual(archives.get("1.0", "end-1c"), "First\nShoots")
            buttons = [b for frame in form.winfo_children() if frame.winfo_class() == "TFrame"
                       for b in frame.winfo_children()]
            with patch("intake_settings.settings_file", return_value=root / "prefs.json"):
                next(b for b in buttons if b["text"] == "Save settings").invoke()
                layout = Preferences.load().layout
                self.assertEqual(layout.source_dirs, (".",))
                self.assertEqual(layout.staging, "Shoots/Inbox")
                self.assertEqual(layout.archive, ("First", "Shoots"))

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

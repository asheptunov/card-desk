import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread

from card_desk import Item
from folder_map import FolderMap
from file_browser import thumbnail
from prototypes.web_review import WebReview
from prototypes.web_desktop import ReviewAPI
from intake_settings import Preferences


class WebReviewTests(unittest.TestCase):
    def test_progress_and_verification_do_not_wait_for_preview(self):
        api = ReviewAPI(Preferences())
        api._busy = api._importing = True
        item = Item(Path("source.jpg"), 20, 0, datetime.now(), "")
        def import_step():
            api._progress("Copying", 1, 2)
            api._file_verified(item, "digest", Path("Shoot/source.jpg"), True)

        with api._lock:
            worker = Thread(target=import_step)
            worker.start()
            worker.join(2)
            self.assertFalse(worker.is_alive())
            self.assertEqual(api._percent, 50)
            self.assertEqual(len(api._verified), 1)

    def test_batch_matches_full_rebuild_and_preserves_previous_scene(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            api = ReviewAPI(Preferences(str(root), str(root)))
            items = [Item(root/"DCIM"/f"{i}.jpg", 20, 0, datetime.now(), "") for i in range(5)]
            api._groups = [("Day", items[:2]), ("Night", items[2:])]
            api._review = WebReview(FolderMap(root, items, api._groups, [], [], {}, ""))
            old = api._review.scene
            for item in items[:2]:
                api._file_verified(item, "digest", Path("Day")/item.path.name, True)
            api._show_verified()
            full = FolderMap(root, items, api._groups, [], [], {"Day":2}, "")
            full.colors.update(api._review.model.colors)
            self.assertEqual(api._review.scene, WebReview(full).scene)
            self.assertEqual(old["matches"], [""]*5)
            self.assertIs(api._review.scene["paths"], old["paths"])

    def test_close_during_web_import_keeps_verified_files_for_retry(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            card, library = root/"card", root/"library"
            (card/"DCIM").mkdir(parents=True)
            library.mkdir()
            for name in ("a.jpg","b.jpg"):
                (card/"DCIM"/name).write_bytes(name.encode())
            api = ReviewAPI(Preferences(str(card),str(library)))
            reached = Event()
            progress = api._progress
            def pause(label,done,total):
                if "File 2 of 2" in label:
                    reached.set()
                    api._cancel.wait(5)
                progress(label,done,total)
            with patch("comparison_cache.cache_file",return_value=root/"cache.db"):
                api._scan(card,library)
                with patch.object(api,"_progress",pause):
                    api.start_import(api._version)
                    self.assertTrue(reached.wait(5))
                    live = api.state(-1)
                    self.assertTrue(live["importing"])
                    self.assertEqual({r["kind"]: r["files"] for r in live["scene"]["routes"]},
                                     {"copy": 1, "found": 1})
                    self.assertEqual(sum(len(s["incoming"]) for s in live["scene"]["shoots"]), 1)
                    api._window = Mock()
                    api._window.create_confirmation_dialog.side_effect = [False, True]
                    self.assertFalse(api._confirm_close())
                    self.assertTrue(api._confirm_close())
                self.assertIn("cancelled",api.state(-1)["message"])
                api=ReviewAPI(Preferences(str(card),str(library)))
                api._scan(card,library)
                self.assertEqual(sum(bool(i.match) for i in api._review.items),1)
                api.start_import(api._version)
                api._import_worker.join(5)
                self.assertEqual(api.state(-1)["message"],"1 file verified.")
                scene = api.state(-1)["scene"]
                self.assertTrue(all(scene["matches"]))
                self.assertTrue(all(s["found"] and not s["incoming"] for s in scene["shoots"]))
                with patch("comparison_cache.full_digest", side_effect=AssertionError("unexpected full read")):
                    api._scan(card,library)
                self.assertEqual(api.state(-1)["scene"], dict(scene, version=api._version))

    def test_partial_import_capacity_and_companion_family(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            card, library = root/"card", root/"library"
            (card/"DCIM").mkdir(parents=True)
            library.mkdir()
            for name in ("photo.jpg","photo.xmp"):
                (card/"DCIM"/name).write_bytes(b"1234")
            api = ReviewAPI(Preferences(str(card),str(library)))
            with patch("comparison_cache.cache_file",return_value=root/"cache.db"):
                api._scan(card, library)
            with patch("card_desk.shutil.disk_usage",return_value=SimpleNamespace(free=2**30+6)):
                self.assertFalse(api.state(-1)["can_import"])
                api._preferences.import_what_fits = True
                self.assertTrue(api.state(-1)["can_import"])
                api.start_import(api._version)
                api._import_worker.join(5)
                self.assertIn("2 skipped",api.state(-1)["message"])
                self.assertFalse(list(library.rglob("photo.*")))

    def test_raw_thumbnail_uses_a_complete_preview_of_sufficient_size(self):
        from PIL import Image

        def jpeg(size, color):
            with BytesIO() as out:
                Image.new("RGB", size, color).save(out, "JPEG")
                return out.getvalue()

        small = jpeg((80, 64), "blue")
        medium = jpeg((400, 300), "green")
        large = jpeg((800, 600), "red")
        with TemporaryDirectory() as temp:
            raw = Path(temp) / "capture.arw"
            raw.write_bytes(small + medium + large)
            with thumbnail(raw, preview_size=(256, 160)) as preview:
                self.assertEqual(preview.size, (213, 160))
                self.assertGreater(preview.getpixel((0, 0))[1], 100)
            with thumbnail(raw) as preview:
                self.assertGreater(preview.getpixel((0, 0))[0], 200)
            # The medium JPEG crosses the initial read boundary. Decode the complete
            # file preview on the fallback pass, including the prefix already read.
            raw.write_bytes(small.ljust(512 * 1024 - 100, b"\0") + medium)
            with thumbnail(raw, preview_size=(256, 160)) as preview:
                self.assertGreater(preview.getpixel((0, 0))[1], 100)

    def test_chosen_locations_survive_relaunch_and_reject_a_reassigned_drive(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            source, destination = root/"card", root/"library"
            source.mkdir()
            destination.mkdir()
            with patch("intake_settings.settings_file", return_value=root/"prefs.json"), \
                    patch.dict("sys.modules", webview=SimpleNamespace(FileDialog=SimpleNamespace(FOLDER=1))):
                api = ReviewAPI(Preferences())
                api._window = Mock()
                api._window.create_file_dialog.side_effect = [[str(source)], [str(destination)]]
                api.choose("source")
                api.choose("destination")
                relaunched = ReviewAPI(Preferences.load())
                self.assertTrue(relaunched._locations_ready())
                source.rmdir()
                self.assertFalse(relaunched._locations_ready())
                source.mkdir()
                self.assertTrue(relaunched._locations_ready())
                if Preferences.load().destination_device:
                    with patch("intake_settings.device", return_value="different"):
                        relaunched.start_scan()
                    self.assertFalse(relaunched.state(-1)["busy"])
                    self.assertEqual(relaunched._locations["destination"], "")

    def test_progress_estimate_phase_eta_stall_and_cleanup(self):
        api = ReviewAPI(Preferences())
        api._busy = True
        with patch("prototypes.web_desktop.time") as clock:
            def scan_phases(source, destination, progress, *args, **kwargs):
                for phase, total, percent, eta in [
                    ("Searching Photos", None, None, ""),
                    ("Searching Photos", 100, 30, ""),
                    ("Scanning", 100, 30, "About 14s left"),
                ]:
                    for now, done in [(2, 10), (4, 20), (6, 30)]:
                        clock.monotonic.return_value = now
                        progress(phase, done, total)
                    state = api.state(0)
                    self.assertEqual((state["percent"], state["eta"]), (percent, eta))
                clock.monotonic.return_value = 22
                self.assertEqual(api.state(0)["eta"], "Estimating time left…")
                progress("Scanning complete", 100, 100)
                self.assertEqual(api.state(0)["eta"], "")
                return [], []

            with patch("prototypes.web_desktop.scan", side_effect=scan_phases):
                api._scan(Path("card"), Path("library"))
            state = api.state(0)
            self.assertTrue(state["message"].startswith("No supported captures"), state["message"])
            self.assertEqual((state["busy"], state["percent"], state["eta"]), (False, None, ""))

    def test_browser_distinguishes_duplicate_names_and_unlinked_sections(self):
        root = Path("card")
        when = datetime(2026,1,1)
        files = [Item(root/folder/"same.jpg",1,0,when,"test") for folder in ("A","B")]
        history = Item(root/"B"/"old.jpg",1,0,when,"test",match="import history")
        api = ReviewAPI(Preferences())
        api._groups = [("Shoot",files)]
        api._review = WebReview(FolderMap(root,files+[history],api._groups,["B/notes.txt"],[],{},"stage"))
        key = api._review.shoot_by_path[files[1].path]
        data = api.dialog(0,key,1,"source")
        self.assertEqual(data["selected"],1)
        self.assertEqual([Path(row["name"]) for row in data["rows"]],[f.path.relative_to(root) for f in files])
        self.assertIsNone(api.dialog_photo(0,data["token"],1))
        for kind,filename in (("unlinked","old.jpg"),("unsupported","notes.txt")):
            key = api._review.keys[Path("B"),None,kind]
            self.assertFalse(api.actions(0,key,None)["rename"])
            self.assertEqual(api.files(0,key,0)["rows"][0]["name"],filename)

    def test_route_edits_validate_boundary_merge_and_reject_stale_keys(self):
        api = ReviewAPI(Preferences())
        root = Path("card")
        items = [Item(root/folder/f"{i}.jpg",1,0,datetime(2026,1,1,i),"test")
                 for i,folder in enumerate(("A","B","A","B"))]
        groups = [("First",items[:3]),("Second",items[3:])]
        api._groups = groups
        api._review = WebReview(FolderMap(root,items,groups,[],[],{},"stage"))
        route = api._review.keys[Path("A"),"First","copy"]
        key = api.edit(0,route,0,"rename","Second",0)
        self.assertEqual(api._review.members[key],[0,2,3])
        with self.assertRaises(ValueError):
            api.edit(0,route,0,"rename","Old selection",0)
        for name,boundary in (("First",0),("Second",1),("../First",1)):
            with self.assertRaises(ValueError):
                api.edit(1,key,0,"split",name,boundary)
        result = api.edit(1,key,0,"split","First",1)
        self.assertEqual(api._review.members[result],[1,2,3])
        self.assertEqual([x.path for x in dict(api._groups)["First"]],[x.path for x in items[1:]])

    def test_rename_from_a_copy_ribbon_changes_the_whole_shoot_and_supports_undo(self):
        api = ReviewAPI(Preferences())
        root = Path("card")
        items = [Item(root/source/f"{i}.jpg",1,0,datetime(2026,12,5,i),"test")
                 for i,source in enumerate(("A","B","A"))]
        groups = [("morning",items[:2]),("Night",items[2:])]
        existing = {"Evening":1}
        api._groups = groups
        api._review = WebReview(FolderMap(root,items,groups,[],[],existing,"stage"))
        ribbon = api._review.keys[Path("A"),"morning","copy"]
        with self.assertRaises(ValueError):
            api.edit(0,ribbon,0,"shoot_name","../Morning",0)
        api.edit(0,ribbon,0,"shoot_name","night",0)
        self.assertEqual(set(dict(api._groups)),{"Night"})
        api.restore(1,False)
        key = api.edit(2,ribbon,0,"shoot_name","Morning",0)
        self.assertEqual(api._review.members[key],[0,1])
        self.assertEqual(dict(api._groups)["Night"],items[2:])
        api.restore(3,False)
        self.assertEqual(api._groups,groups)
        api.edit(4,ribbon,0,"shoot_name","Evening",0)
        self.assertEqual(dict(api._groups)["Evening"],items[:2])

    def test_only_incoming_shoot_can_join_an_already_copied_shoot(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            card, library = root/"card", root/"library"
            (card/"DCIM").mkdir(parents=True)
            existing = library/"Photos to cull"/"Home"
            existing.mkdir(parents=True)
            (card/"DCIM"/"first.jpg").write_bytes(b"verified")
            (existing/"first.jpg").write_bytes(b"verified")
            (card/"DCIM"/"next.jpg").write_bytes(b"incoming")
            (existing/"next.jpg").write_bytes(b"unrelated")
            api = ReviewAPI(Preferences(str(card),str(library)))
            with patch("comparison_cache.cache_file",return_value=root/"cache.db"):
                api._scan(card,library)
                self.assertEqual(len(api._groups),1)
                keys = {item.path.name:api._review.shoot_by_path[item.path] for item in api._review.items}
                source, target = keys["next.jpg"], keys["first.jpg"]
                version = api._version
                self.assertTrue(api.actions(version,source,0)["merge"])
                self.assertFalse(api.actions(version,target,0)["merge"])
                with self.assertRaises(ValueError):
                    api.merge(version,[source,target],source)
                name = existing.relative_to(library).as_posix()
                api.edit(version,source,0,"shoot_name",name,0)
                self.assertEqual(api._groups[0][0],name)
                api.restore(api._version,False)
                api.apply_edit(api._version,"merge",target,0,[source,target])
                self.assertEqual(len(api._review.scene["shoots"]),1)
                self.assertEqual([i.path.name for i in dict(api._groups)[name]],["next.jpg"])
                api.start_import(api._version)
                api._import_worker.join(10)
                self.assertEqual({p.name:p.read_bytes() for p in existing.glob("*.jpg")},
                                 {"first.jpg":b"verified","next.jpg":b"unrelated","next-2.jpg":b"incoming"})

    def test_mixed_shoot_edits_use_incoming_members_and_reset_history(self):
        api = ReviewAPI(Preferences())
        root = Path("card")
        files = [Item(root/f"{i}.jpg",1,0,datetime(2026,12,5,i),"test") for i in range(5)]
        files[0].match = "stage/Morning/old.jpg"
        groups = [("Morning",files[1:3]),("Noon",files[3:4]),("Night",files[4:])]
        existing = {"Morning":1,"Morning-2":1}
        api._groups = groups
        api._review = WebReview(FolderMap(root,files,groups,[],[],existing,"stage"))
        k = api._review.shoot_by_path[files[0].path]
        self.assertTrue(api.actions(0,k,0)["merge"])
        self.assertTrue(api.actions(0,k,0)["split"])
        api.edit(0,k,0,"split",None,1)
        self.assertEqual(dict(api._groups)["Morning-3"],files[2:3])
        api.restore(1,False)
        self.assertEqual(api._groups,groups)
        keys = [api._review.shoot_by_path[files[i].path] for i in (0,4)]
        api.merge(2,keys,keys[1])
        self.assertEqual(dict(api._groups),{"Noon":files[3:4],"Night":files[1:3]+files[4:]})
        self.assertNotIn(files[0].path,api._review.model.target)
        self.assertFalse(api.state(3)["redo"])
        with self.assertRaises(ValueError):
            api.merge(2,keys,keys[1])
        api._reset()
        self.assertFalse(api.state(3)["undo"])

    def test_edit_response_keeps_scan_metadata_and_splits_ties_in_display_order(self):
        root = Path("card")
        stamp = datetime(2026,12,5)
        items = [Item(root/name,1,0,stamp,"test") for name in ("B/1.jpg","A/2.jpg","B/3.jpg")]
        api = ReviewAPI(Preferences())
        api._groups = [("First",items[:1]),("Other",items[1:])]
        before = WebReview(FolderMap(root,items,api._groups,[],[],{},"stage"))
        api._review = before
        keys = [before.shoot_by_path[items[i].path] for i in (0,1)]
        merged = api.apply_edit(0,"merge",keys[0],0,keys)
        self.assertEqual(merged["scene"]["shoots"][0]["files"],[0,1,2])
        self.assertTrue(merged["scene"]["assignmentsOnly"])
        self.assertNotIn("names",merged["scene"]["shoots"][0])
        self.assertEqual(api.state(-1)["scene"]["shoots"][0]["names"],["1.jpg","2.jpg","3.jpg"])
        self.assertIs(api._review.model.item_sources,before.model.item_sources)
        self.assertIs(api._review.times,before.times)
        self.assertIs(api._review.model.matched_target,before.model.matched_target)
        self.assertEqual(api._review.model.rows[Path("A")][0][1],"To First")
        self.assertEqual(before.model.rows[Path("A")][0][1],"To Other")
        split = api.apply_edit(merged["version"],"split",merged["selection"],0,None,1)
        self.assertEqual(dict(api._groups)["First"],items[:1])
        self.assertEqual(dict(api._groups)["First-2"],items[1:])
        self.assertEqual(split["selection"],api._review.keys["destination","First-2"])
        with self.assertRaises(ValueError):
            api.apply_edit(merged["version"],"undo")
        api.apply_edit(split["version"],"undo")
        self.assertEqual(len(api._groups),1)

    def test_partial_selection_tracks_real_files_when_shoots_and_routes_reorder(self):
        root = Path("card")
        start = datetime(2026, 1, 1)

        def photo(folder, name, minutes, match=""):
            return Item(root / folder / name, 1, 0, start + timedelta(minutes=minutes), "test", match=match)

        first = photo("B", "first.jpg", 1)
        earlier = photo("A", "earlier.jpg", 0)
        found = photo("A", "duplicate.jpg", 2, "stage/Known/duplicate.jpg")
        unknown = photo("B", "history.jpg", 3, "import history")

        def review(items, groups):
            return WebReview(FolderMap(root, items, groups, ["A/notes.txt"], [], {"Known": 2}, "stage"))

        partial = review([first], [("Later", [first])])
        final = review([earlier, first, found, unknown], [("Earlier", [earlier]), ("Later", [first])])
        mapped = final.remap(partial)
        for key in ["shoot-0", partial.keys[Path("B"), "Later", "copy"], partial.keys["destination", "Later"]]:
            self.assertEqual(final.members[mapped[key]], [1])
        self.assertEqual(final.members[final.keys[Path("A"), "Known", "found"]], [2])
        self.assertEqual(final.members[mapped[partial.keys["source", Path("B")]]], [1, 3])
        self.assertEqual(len(final.scene["ends"]), 3)
        self.assertEqual(final.scene["captures"], 4)

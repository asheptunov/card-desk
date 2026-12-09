import unittest
from datetime import datetime, timedelta
from pathlib import Path

from card_desk import Item
from folder_map import FolderMap
from prototypes.web_review import WebReview
from prototypes.web_desktop import ReviewAPI
from intake_settings import Preferences


class WebReviewTests(unittest.TestCase):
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
        api._inventory = root,items,[],[],{},"stage"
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

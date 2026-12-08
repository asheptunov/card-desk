import unittest
from datetime import datetime, timedelta
from pathlib import Path

from card_desk import Item
from folder_map import FolderMap
from prototypes.web_review import WebReview


class WebReviewTests(unittest.TestCase):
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

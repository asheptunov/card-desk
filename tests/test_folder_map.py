import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from card_desk import scan
from folder_map import FolderMap, HoverSurface, Image
from intake_settings import Layout


class FolderMapTests(unittest.TestCase):
    def test_existing_file_can_match_multiple_sources(self):
        root = Path("card")
        stage = Path("Library/Inbox")
        a, b = Path("A"), Path("B")
        match = str(stage / "Shoot" / "one.jpg")
        files = [SimpleNamespace(path=root / folder / name, match=status)
                 for folder, name, status in ((a, "one.jpg", match), (b, "copy.jpg", match),
                                              (a, "new.jpg", ""), (b, "gone.jpg", "import history"))]
        m = FolderMap(root, files, [("Shoot", [files[2]])], [], [], {"Shoot": 3}, stage)
        self.assertEqual(m.linked_existing["Shoot"], 1)
        self.assertEqual(m.matched_weights[a]["Shoot"], .5)
        self.assertEqual(m.matched_weights[b]["Shoot"], .5)
        self.assertEqual(m.found[b], 2)
        m.choose("destination", "Shoot")
        m.choose("source", a)
        self.assertEqual(m.paths(), {files[0].path, files[2].path})
        m.band = "found"
        self.assertEqual(m.paths(), {files[0].path})
        m.band = "copy"
        self.assertEqual(m.paths(), {files[2].path})

    def test_connections_in_both_directions(self):
        root=Path("card")
        a,b=Path("DCIM/102MSDCF"),Path("DCIM/101MSDCF")
        items=[SimpleNamespace(path=root/folder/f"{i}.jpg",match="")
               for folder,n in ((a,1590),(b,4)) for i in range(n)]
        groups=[("December",items[:1557]),("November",items[1557:])]
        found=SimpleNamespace(path=root/a/"done.jpg",match="import history")
        m=FolderMap(root,items+[found],groups,[str(a/"notes.txt")],[],{"November":400})
        self.assertIsNone(m.paths())
        m.choose("source",a)
        self.assertEqual(m.flows[a],{"December":1557,"November":33})
        self.assertEqual((m.found[a],m.unsupported[a]),(1,1))
        m.choose("destination","November")
        self.assertEqual(m.paths(),{x.path for x in items[1557:1590]})
        m.choose("source",a)
        self.assertEqual(len(m.paths()),37)
        self.assertEqual(m.existing["November"],400)
        m.choose("source",b)
        self.assertEqual(len(m.paths()),4)
        m.choose("destination","December")
        self.assertIsNone(m.source)
        self.assertEqual(len(m.paths()),1557)

    def test_existing_counts_with_nested_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            card,library=root/"card",root/"library"
            (card/"DCIM").mkdir(parents=True)
            dest=library/"Photos/Inbox/Shoot"
            (dest/"nested").mkdir(parents=True)
            for p in (dest/"one.jpg",dest/"nested/two.txt",library/"Photos/archive.jpg",dest/".hidden"):
                p.write_bytes(b"test")
            counts={}
            with patch("comparison_cache.cache_file",return_value=root/"cache.db"):
                scan(card,library,lambda *args:None,Layout(archive="Photos",staging="Photos/Inbox"),counts)
            self.assertEqual(counts,{"Shoot":2})

    def test_search_progress_across_archive_and_staging(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            card, library = root / "card", root / "library"
            (card / "DCIM").mkdir(parents=True)
            archive, staging = library / "Photos", library / "Photos to cull"
            archive.mkdir(parents=True)
            staging.mkdir()
            (archive / "one.jpg").write_bytes(bytes(20))
            (archive / "notes.txt").write_bytes(bytes(60))
            for i in range(98):
                (staging / f"{i}.xmp").write_bytes(bytes(1))

            for used, expected in [(200, 59), (1, 99), (0, None), (OSError(), None)]:
                with self.subTest(used=used):
                    events = []
                    with patch("comparison_cache.cache_file", return_value=root / "cache.db"), \
                         patch("card_desk.shutil.disk_usage", return_value=SimpleNamespace(used=used),
                               side_effect=used if isinstance(used, OSError) else None) as usage:
                        scan(card, library, lambda *event: events.append(event))
                    self.assertCountEqual([args.args[0] for args in usage.call_args_list], [card, library])
                    label = "Searching Photos to cull · 100 files found"
                    if expected is None:
                        self.assertIn((label, 100, None), events)
                    else:
                        self.assertIn((f"Searching Photos to cull · estimated {expected}% (100 files found)", expected, 100), events)
                    self.assertIn(("Search complete · 100 files found", 100, 100), events)


@unittest.skipIf(Image is None,"Pillow is optional")
class HoverSurfaceTests(unittest.TestCase):
    def test_partial_paint_matches_full_paint_across_crossings_and_tile_edges(self):
        cache = HoverSurface((150,290),["down","up"],(40,110))
        for route,a,b in (("down",-15,230),("up",220,15)):
            upper = [(0,a),(40,a),(75,(a+b)/2),(110,b),(150,b)]
            lower = [(x,y+38) for x,y in reversed(upper)]
            cache.add(route,upper,lower)
        cache.finish(Image.new("RGB",cache.owners.size,"#186774"),set())
        shown = cache.normal.copy()
        for filtering,hot,affected in ((True,{"down"},cache.ids),(True,{"up"},cache.ids),
                                       (True,set(),{"up"}),(False,set(),cache.ids)):
            for _,box in cache.tiles(affected):
                shown.paste(cache.patch(filtering,hot,box),box)
            self.assertEqual(shown.tobytes(),cache.paint(filtering,hot).tobytes())

    def test_route_ids_beyond_255(self):
        cache = HoverSurface((12,10),range(300),(3,9))
        cache.add(299,[(0,2),(12,2)],[(12,7),(0,7)])
        cache.finish(Image.new("RGB",cache.owners.size,"#366677"),set())
        mask = cache.route_mask({299})
        self.assertEqual(mask.getpixel((5,4)),255)
        box = (3,1,9,9)
        self.assertEqual(cache.patch(True,{299},box,mask).tobytes(),cache.paint(True,{299}).crop(box).tobytes())

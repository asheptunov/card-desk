import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from card_desk import scan
from folder_map import FolderMap, HoverSurface, Image, advance_flow_clocks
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
                    self.assertCountEqual([args.args[0] for args in usage.call_args_list],
                                          [card.resolve(), library.resolve()])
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

    def test_particles_follow_visible_copy_pixels_and_dim_with_the_ribbon(self):
        copy = ("card","new","copy")
        found = ("card","existing","found")
        cache = HoverSurface((240,50),[copy,found],(50,190))
        cache.add(copy,[(0,4),(240,4)],[(240,45),(0,45)])
        cache.add(found,[(85,2),(120,2)],[(120,48),(85,48)])
        cache.seed_particles(copy,4,4,41,41)
        def changes(color, now):
            frame = Image.new("RGB",cache.owners.size,color)
            cache.draw_particles(frame,0,{copy:(now,.16)})
            pixels = frame.load()
            return {(x,y):pixels[x,y][0]-color[0] for x in range(frame.width)
                    for y in range(frame.height) if pixels[x,y]!=color}
        bright = changes((23,117,104),2)
        dim = changes((174,205,200),2)
        self.assertTrue(bright)
        self.assertTrue(all(cache.owners.getpixel(p)==cache.ids[copy] for p in bright))
        self.assertEqual(bright.keys(),dim.keys())
        self.assertLess(sum(dim.values()),sum(bright.values())*.4)
        self.assertNotEqual(bright.keys(),changes((23,117,104),2.25).keys())

    def test_focused_ribbon_fades_in_a_second_particle_population(self):
        route = ("card","shoot","copy")
        size = (8192,48)
        cache = HoverSurface(size,[route],(2000,6000))
        cache.add(route,[(0,8),(size[0],8)],[(size[0],40),(0,40)])
        cache.seed_particles(route,8,8,32,32)
        self.assertEqual(len(cache.grains[route]),364)
        frame = Image.new("RGB",size)
        def dots(speed):
            with patch("folder_map.ImageDraw.Draw") as draw:
                cache.draw_particles(frame,0,{route:(2,speed)})
                return draw.return_value.ellipse.call_args_list
        idle, halfway, focused = dots(.16), dots(.88), dots(1.6)
        self.assertAlmostEqual(len(idle),182,delta=1)
        self.assertAlmostEqual(len(focused),364,delta=2)
        self.assertEqual(idle,focused[:len(idle)])
        self.assertEqual(idle,halfway[:len(idle)])
        self.assertEqual(len(halfway),len(focused))
        for partial,full in zip(halfway[len(idle):],focused[len(idle):]):
            self.assertEqual(partial.args,full.args)
            self.assertAlmostEqual(partial.kwargs["fill"][3],full.kwargs["fill"][3]/2,delta=1)

    def test_focus_changes_speed_without_resetting_particle_positions(self):
        clocks = {}
        routes = ("left","right")
        def advance(focused, frames):
            for _ in range(frames):
                advance_flow_clocks(clocks,routes,focused,1/60)
        advance({"left"},120)
        left,right = (clocks[route][0] for route in routes)
        advance({"left"},60)
        self.assertAlmostEqual((clocks["left"][0]-left)/(clocks["right"][0]-right),10,places=4)
        before = clocks.copy()
        advance_flow_clocks(clocks,routes,{"right"},0)
        self.assertEqual(clocks,before)
        advance({"right"},1)
        for route in routes:
            self.assertGreater(clocks[route][0],before[route][0])
            self.assertLessEqual(clocks[route][0]-before[route][0],1.6/60)
        advance({"right"},120)
        self.assertAlmostEqual(clocks["right"][1]/clocks["left"][1],10,places=4)
        advance(set(),120)
        self.assertAlmostEqual(clocks["right"][1],clocks["left"][1],places=6)

    def test_route_ids_beyond_255(self):
        cache = HoverSurface((12,10),range(300),(3,9))
        cache.add(299,[(0,2),(12,2)],[(12,7),(0,7)])
        cache.finish(Image.new("RGB",cache.owners.size,"#366677"),set())
        mask = cache.route_mask({299})
        self.assertEqual(mask.getpixel((5,4)),255)
        box = (3,1,9,9)
        self.assertEqual(cache.patch(True,{299},box,mask).tobytes(),cache.paint(True,{299}).crop(box).tobytes())

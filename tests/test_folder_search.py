from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from card_desk import scan
from intake_settings import FolderSearch, Layout, Preferences
from prototypes.web_desktop import ReviewAPI


class FolderSearchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.card, self.other, self.library, self.archive = [
            self.root/name for name in ("First card","Second card","Library","Archive")]
        for folder in (self.card,self.other,self.library,self.archive):
            folder.mkdir()
        self.enterContext(patch("comparison_cache.cache_file",return_value=self.root/"cache.db"))

    def plan(self, **kwargs):
        return FolderSearch(sources=(str(self.other),),destinations=(str(self.archive),),**kwargs)

    def test_multiple_roots_nested_output_and_external_match(self):
        for move in (False,True):
            with self.subTest(move=move):
                (self.card/"first.jpg").write_bytes(b"primary")
                (self.other/"second.jpg").write_bytes(b"secondary")
                (self.other/"duplicate.jpg").write_bytes(b"archived")
                (self.archive/"existing.jpg").write_bytes(b"archived")
                api = ReviewAPI(Preferences(str(self.card),str(self.library),layout=Layout(reserve_gib=0),
                                            search=self.plan(pattern="Photos/{year}/{date}")))
                api.set_move(move)
                api.start_scan()
                api._scan_worker.join(5)
                self.assertEqual(api.state(-1)["planned"],2,api.state(-1)["message"])
                name = api._groups[0][0]
                self.assertRegex(name,r"^Photos/\d{4}/\d{4}-\d{2}-\d{2}$")
                self.assertIn(str((self.archive/"existing.jpg").resolve()),api.scan_details(api._version))
                api.start_import(api._version)
                api._import_worker.join(5)
                self.assertTrue(api.state(-1)["import_complete"],api.state(-1)["message"])
                for filename,parent in (("first.jpg",self.card),("second.jpg",self.other)):
                    target = self.library/name/filename
                    self.assertTrue(target.is_file())
                    self.assertEqual((parent/filename).is_file(),not move)
                    target.unlink()
                self.assertTrue((self.other/"duplicate.jpg").is_file())
                self.assertEqual(list(self.archive.iterdir()),[self.archive/"existing.jpg"])

    def test_independent_recursion_and_overlapping_roots(self):
        nested = self.card/"nested"
        nested.mkdir()
        (nested/"a.jpg").write_bytes(b"found")
        (self.card/"b.jpg").write_bytes(b"other")
        deep = self.archive/"deep"
        deep.mkdir()
        (deep/"renamed.jpg").write_bytes(b"found")
        for source_recursive,destination_recursive in ((True,False),(False,True),(True,True)):
            search=FolderSearch(sources=(str(nested),),destinations=(str(self.archive),),
                                source_recursive=source_recursive,destination_recursive=destination_recursive)
            items,_=scan(self.card,self.library,lambda *_:None,search=search)
            self.assertEqual(len(items),2)
            self.assertEqual(sum(bool(i.match) for i in items),int(destination_recursive))
        items,_=scan(self.card,self.library,lambda *_:None,search=FolderSearch(source_recursive=False))
        self.assertEqual([i.path.name for i in items],["b.jpg"])

    def test_patterns_stay_inside_destination(self):
        for invalid in ("", "../{date}", "/{year}", "C:/out", "{unknown}", "Shots//{date}"):
            with self.subTest(invalid=invalid),self.assertRaises(ValueError):
                FolderSearch(pattern=invalid)

    def test_row_depth_with_nested_source_and_separate_output(self):
        nested = self.card/"selected"
        (nested/"deep").mkdir(parents=True)
        (self.card/"ignored").mkdir()
        (self.card/"ignored"/"skip.jpg").write_bytes(b"skip")
        (nested/"deep"/"import.jpg").write_bytes(b"new")
        (self.card/"already.jpg").write_bytes(b"duplicate")
        (self.archive/"subfolder").mkdir()
        (self.archive/"subfolder"/"already.jpg").write_bytes(b"duplicate")
        output = self.root/"Output"
        output.mkdir()
        search = FolderSearch((str(nested),),(str(self.archive),),False,False,
                              output_base=str(output),source_options={str(nested):True},
                              destination_options={str(self.archive):True})
        api=ReviewAPI(Preferences(str(self.card),str(self.library),layout=Layout(reserve_gib=0),search=search))
        api.start_scan()
        api._scan_worker.join(5)
        state=api.state(-1)
        self.assertTrue(state["scanned"],state["message"])
        self.assertEqual(len(api._review.items),2)
        self.assertEqual(state["planned"],1)
        api.start_import(api._version)
        api._import_worker.join(5)
        self.assertTrue(api.state(-1)["import_complete"])
        self.assertEqual(next(output.rglob("import.jpg")).read_bytes(),b"new")
        self.assertEqual(list(self.library.iterdir()),[])

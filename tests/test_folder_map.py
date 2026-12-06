import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from card_desk import scan
from folder_map import FolderMap
from intake_settings import Layout


class FolderMapTests(unittest.TestCase):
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

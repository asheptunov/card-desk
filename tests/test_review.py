import struct
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from review import exif_labels, folder_list, merge_groups, outside_scan


class ReviewTests(unittest.TestCase):
    def test_merge_is_chronological_without_dropping_files(self):
        def item(i):
            return SimpleNamespace(when=i,path=Path(str(i)))
        groups=[("Morning",[item(2)]),("Evening",[item(1),item(3)])]
        merge_groups(groups,0,"Evening")
        self.assertEqual([(name,[x.when for x in files]) for name,files in groups],
                         [("Evening",[1,2,3])])

    def test_scan_boundary_and_destination_choices(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            for name in ("Video/Clips","Video/Indexes","Photos","Misc/Subfolder",".hidden"):
                (root/name).mkdir(parents=True)
            self.assertEqual(set(outside_scan(root,[root/"Video/Clips",root/"Photos"])),
                             {Path("Video/Indexes"),Path("Misc"),Path(".hidden")})
            self.assertEqual(folder_list(root),["Misc","Photos","Video"])
            self.assertEqual(outside_scan(root,[root]),[])

    def test_inline_camera_label_and_truncated_header(self):
        data=b"II"+struct.pack("<HIH",42,8,1)+struct.pack("<HHI4s",272,2,4,b"Cam\0")
        self.assertEqual(exif_labels(data,0,"<"),{"Camera":"Cam"})
        self.assertEqual(exif_labels(data[:9],0,"<"),{})

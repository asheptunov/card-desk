import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updates


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.data = b"test release fixture"
        self.name = "CardDesk-Windows-x64.exe"
        self.asset = {
            "name": self.name,
            "size": len(self.data),
            "browser_download_url": f"https://github.com/{updates.REPO}/releases/download/v99.0.0/{self.name}",
            "digest": "sha256:" + hashlib.sha256(self.data).hexdigest(),
        }
        self.release = {"tag_name": "v99.0.0", "assets": [self.asset]}

    def test_release_selection(self):
        self.assertIsNone(updates.select_release(dict(self.release, prerelease=True), self.name))
        self.assertIsNone(updates.select_release(dict(self.release, tag_name="v0.1.0"), self.name))
        self.assertIsNone(updates.select_release(dict(self.release, tag_name="v"+updates.VERSION), self.name))
        self.asset["browser_download_url"] = "https://example.org/installer"
        with self.assertRaises(ValueError):
            updates.select_release(self.release, self.name)

    def test_stage_and_corruption(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(updates, "asset_name", return_value=self.name):
            folder = Path(temp)
            def stage(payload):
                responses = [io.BytesIO(json.dumps(self.release).encode()), io.BytesIO(payload)]
                with patch.object(updates, "fetch", side_effect=responses):
                    return updates.stage(folder)
            with self.assertRaises(ValueError):
                stage(b"x" * len(self.data))
            self.assertEqual(list(folder.iterdir()), [])
            tag, path, expected = stage(self.data)
            self.assertEqual(tag, "v99.0.0")
            self.assertEqual(updates.checksum(path), expected)
            self.assertEqual(stage(b"cached")[1], path)

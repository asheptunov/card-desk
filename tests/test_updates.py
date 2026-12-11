import hashlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import updates


class UpdateTests(unittest.TestCase):
    def test_update_waits_for_other_renderer_and_rechecks_at_install(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(updates,"state_dir",return_value=Path(tmp)):
            session=updates.UpdateSession()
            self.addCleanup(session.lease.handle.close)
            command="from updates import WindowLease; from pathlib import Path; import sys; lease=WindowLease(Path(sys.argv[1])); print('ready',flush=True); input()"
            with subprocess.Popen([sys.executable,"-c",command,tmp],stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,text=True) as peer:
                try:
                    self.assertEqual(peer.stdout.readline().strip(),"ready")
                    self.assertFalse(session.lease.alone())
                finally:
                    peer.communicate("\n",timeout=10)
            self.assertTrue(session.lease.alone())
            session.ready=("v99",Path(tmp)/"fixture","test digest")
            with patch.object(session,"_install") as install:
                session.install_on_quit(restart=True)
                install.assert_called_once_with(True)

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

    def test_installer_relaunch_is_opt_in(self):
        with tempfile.TemporaryDirectory() as temp:
            updater = updates.Updates.__new__(updates.Updates)
            updater.folder = Path(temp)
            updater.renderer = "classic"
            path = updater.folder / "installer with spaces"
            path.write_bytes(self.data)
            updater.ready = ("v99.0.0", path, updates.checksum(path))
            for platform, marker in (("win32", "/RELAUNCH=1"), ("darwin", "/bin/sh")):
                with patch.object(updates.sys, "platform", platform), patch.object(updates.subprocess, "Popen") as launch:
                    updater._install()
                    self.assertNotIn(marker, launch.call_args.args[0])
                    updater._install(restart=True)
                    self.assertIn(marker, launch.call_args.args[0])
                    self.assertIn(str(path), launch.call_args.args[0])
                    updater.renderer = "webgl"
                    updater._install(restart=True)
                    self.assertIn("/RENDERER=webgl" if platform == "win32" else "--args --webgl",
                                  " ".join(launch.call_args.args[0]))
                    updater.renderer = "classic"
            path.write_bytes(b"changed")
            with patch.object(updates.subprocess, "Popen") as launch, self.assertRaises(ValueError):
                updater._install(restart=True)
            launch.assert_not_called()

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

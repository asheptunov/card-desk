import plistlib
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import safe_eject


class SafeEjectTests(unittest.TestCase):
    def test_shared_reader_routes_to_media_only(self):
        root = Path("F:/")
        with patch.object(safe_eject,"windows_target",return_value=root), \
             patch.object(safe_eject,"windows_eject_media") as media, \
             patch.object(safe_eject.ctypes,"windll",Mock(),create=True) as dll:
            self.assertIn("card",safe_eject.windows_eject(root/"DCIM"))
            media.assert_called_once_with(root)
            dll.cfgmgr32.CM_Request_Device_EjectW.assert_not_called()

    def test_media_removal_requires_confirmation(self):
        kernel = Mock()
        with patch.object(safe_eject,"windows_shell",return_value=SimpleNamespace(returncode=0)) as shell, \
             patch.object(safe_eject.ctypes,"WinDLL",return_value=kernel,create=True), \
             patch.object(safe_eject.ctypes,"get_last_error",return_value=21,create=True) as error, \
             patch.object(safe_eject.time,"sleep"):
            root=PureWindowsPath("F:/")
            kernel.GetVolumeInformationW.side_effect=[1,0]
            safe_eject.windows_eject_media(root)
            self.assertEqual(shell.call_args.args[1],"F")
            kernel.GetVolumeInformationW.side_effect=None
            for mounted,code in ((1,21),(0,5)):
                kernel.GetVolumeInformationW.return_value=mounted
                error.return_value=code
                with self.assertRaisesRegex(safe_eject.EjectError,"File Explorer"):
                    safe_eject.windows_eject_media(root)

    @unittest.skipUnless(safe_eject.sys.platform == "win32", "Windows system volume")
    def test_system_folder_never_runs_device_query_or_eject(self):
        with patch.object(safe_eject.subprocess, "run") as run:
            self.assertFalse(safe_eject.eject_available(safe_eject.os.environ["SystemRoot"]))
            run.assert_not_called()

    def test_eligibility_queries_device_without_requesting_removal(self):
        for platform, lookup in (("darwin", "mac_target"), ("win32", "windows_target")):
            with self.subTest(platform=platform), patch.object(safe_eject.sys, "platform", platform), \
                 patch.object(safe_eject, lookup) as target, patch.object(safe_eject, "eject_drive") as eject:
                self.assertTrue(safe_eject.eject_available(__file__))
                target.side_effect = safe_eject.EjectError("unsupported")
                self.assertFalse(safe_eject.eject_available(__file__))
                eject.assert_not_called()

    def windows_request(self, results):
        cfg = Mock()
        cfg.CM_Locate_DevNodeW.return_value = 0

        def request(node, veto, *args):
            status, reason = next(results)
            veto._obj.value = reason
            return status

        cfg.CM_Request_Device_EjectW.side_effect = request
        with patch.object(safe_eject, "windows_target", return_value="reader"), \
             patch.object(safe_eject.ctypes, "windll", SimpleNamespace(cfgmgr32=cfg), create=True), \
             patch.object(safe_eject.time, "sleep"):
            safe_eject.windows_eject(Path("card"))
        return cfg

    def test_transient_busy_retries_same_device(self):
        cfg = self.windows_request(iter([(0x17, 6), (0, 0)]))
        cfg.CM_Locate_DevNodeW.assert_called_once()
        self.assertEqual(cfg.CM_Request_Device_EjectW.call_count, 2)

    def test_persistent_busy_stops(self):
        with self.assertRaisesRegex(safe_eject.EjectError, "Close files"):
            self.windows_request(iter([(0x17, 4), (0x17, 4)]))

    def test_other_veto_stops_immediately(self):
        with self.assertRaisesRegex(safe_eject.EjectError, "declined"):
            self.windows_request(iter([(0x17, 10)]))

    def test_mac_eject_checks_mount_and_internal_flag(self):
        mount = Path("/Volumes/Brick")
        for internal in (True, False):
            info = plistlib.dumps({"Internal": internal, "MountPoint": str(mount)})
            with patch.object(Path, "is_mount", return_value=True), \
                 patch.object(safe_eject.subprocess, "run") as run:
                run.return_value = SimpleNamespace(returncode=0, stdout=info)
                if internal:
                    with self.assertRaises(safe_eject.EjectError):
                        safe_eject.mac_eject(mount)
                    self.assertEqual(run.call_count, 1)
                else:
                    safe_eject.mac_eject(mount)
                    self.assertEqual(run.call_args.args[0], ["/usr/sbin/diskutil", "eject", str(mount)])

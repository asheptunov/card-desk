import subprocess
import sys
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

import run_card_desk as launcher


class LauncherTests(unittest.TestCase):
    def commands(self, *args, platform="win32"):
        with patch.object(sys, "argv", ["run_card_desk.py", *args]), \
             patch.object(sys, "platform", platform), \
             patch("importlib.util.find_spec", return_value=True), \
             patch("subprocess.run") as run:
            launcher.main()
        return [call.args[0] for call in run.call_args_list]

    def test_only_windows_smoke_tests_are_wrapped(self):
        app = (sys.executable, launcher.ROOT / "card_desk.py")
        wrapper = (sys.executable, "-m", "prototypes.run_browser_check", "--")
        self.assertEqual(self.commands(), [app])
        self.assertEqual(self.commands("--check", platform="darwin"), [(*app, "--smoke-test")])
        self.assertEqual(self.commands("--check"), [(*wrapper, *app, "--smoke-test")])
        with tempfile.TemporaryDirectory() as root, patch.object(launcher, "ROOT", Path(root)):
            package, smoke = self.commands("--build")
            self.assertEqual(package[:3], (sys.executable, "-m", "PyInstaller"))
            output = package[package.index("--distpath") + 1]
            binary = output / "Card Desk" / "Card Desk.exe"
            self.assertEqual(smoke, (*wrapper, binary, "--smoke-test"))


@unittest.skipUnless(sys.platform == "win32", "Windows Job Objects")
class BrowserCleanupTests(unittest.TestCase):
    def test_descendant_pipe_closes_on_exit_failure_and_timeout(self):
        # The helper inherits stdout. Capturing it cannot finish until the
        # helper exits, even when both the wrapper and driver have exited.
        driver = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"], stdout=sys.stdout)
print(child.poll() is None, flush=True)
if sys.argv[1] == "hang":
    time.sleep(20)
sys.exit(int(sys.argv[1]))
"""
        for mode, expected in (("0", 0), ("7", 7), ("hang", 124)):
            with self.subTest(mode=mode):
                result = subprocess.run(
                    [sys.executable, "-m", "prototypes.run_browser_check", "--timeout", "4",
                     "--", sys.executable, "-c", driver, mode],
                    cwd=launcher.ROOT, capture_output=True, text=True, timeout=12,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual(result.stdout.strip(), "True")

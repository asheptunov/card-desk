"""Bring the other Windows view forward, opening it on the same folders once."""
import ctypes
import json
import os
import subprocess
import sys
from ctypes import wintypes
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path

from intake_settings import Preferences


_SESSION = "CARD_DESK_VIEW_SESSION"
_TITLES = {"classic": "Card Desk", "webgl": "Card Desk · WebGL trial"}


def _activate(pid, title):
    if not pid:
        return False
    if sys.platform=="darwin":
        from AppKit import NSApplicationActivateIgnoringOtherApps, NSRunningApplication
        app=NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is None or app.isTerminated():
            return False
        app.unhide()
        app.activateWithOptions_(NSApplicationActivateIgnoringOtherApps)
        return True
    user = ctypes.windll.user32
    matches = []
    proc_id = wintypes.DWORD()

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        handle = wintypes.HWND(hwnd)
        user.GetWindowThreadProcessId(handle, ctypes.byref(proc_id))
        if proc_id.value == pid and user.IsWindowVisible(handle):
            caption = ctypes.create_unicode_buffer(len(title) + 2)
            user.GetWindowTextW(handle, caption, len(caption))
            if caption.value == title:
                matches.append(handle)
                return False
        return True

    user.EnumWindows(visit, 0)
    if not matches:
        return False
    handle = matches[0]
    if user.IsIconic(handle):
        user.ShowWindowAsync(handle, 9)  # SW_RESTORE preserves the previous placement.
    user.GetLastActivePopup.restype = wintypes.HWND
    popup = wintypes.HWND(user.GetLastActivePopup(handle))
    target = popup if popup and user.IsWindowVisible(popup) else handle
    if not user.SetForegroundWindow(target):
        user.FlashWindow(target, True)
    return True


class ViewSwitch:
    def __init__(self, other):
        self.other = other
        self.child = None
        session = json.loads(os.environ.pop(_SESSION, "{}"))
        self.peer = session.get("pid")
        self.locations = session.get("locations")

    @staticmethod
    def available():
        return (sys.platform in ("win32","darwin") and find_spec("webview") is not None and
                (Path(__file__).parent / "prototypes" / "web_desktop.html").is_file())

    def preferences(self):
        prefs = Preferences.load()
        return replace(prefs, **self.locations) if self.locations else prefs

    def open(self, source, destination, destination_device):
        if self.child is not None and self.child.poll() is None:
            # A second click during startup belongs to the same pending window.
            _activate(self.child.pid, _TITLES[self.other])
            return
        if _activate(self.peer, _TITLES[self.other]):
            return
        command = [sys.executable]
        if not getattr(sys, "frozen", False):
            command.append(str(Path(__file__).with_name("card_desk.py")))
        locations = dict(source=source, destination=destination, destination_device=destination_device)
        env = {**os.environ, _SESSION: json.dumps(dict(pid=os.getpid(), locations=locations)),
               "PYINSTALLER_RESET_ENVIRONMENT": "1"}
        self.child = subprocess.Popen([*command, "--" + self.other], env=env,
                                      creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        if sys.platform=="win32":
            ctypes.windll.user32.AllowSetForegroundWindow(self.child.pid)

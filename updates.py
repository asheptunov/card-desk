"""Check stable releases and stage the native installer for the next quit."""
import hashlib
import json
import os
import platform
import queue
import re
import ssl
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.request import Request, urlopen

VERSION = "1.4.0"
REPO = "asheptunov/card-desk"
DAY = 86400


def asset_name():
    if sys.platform == "win32":
        return "CardDesk-Windows-x64.exe"
    if sys.platform == "darwin":
        return {"arm64": "CardDesk-macOS-arm64.pkg",
                "x86_64": "CardDesk-macOS-x64.pkg"}[platform.machine()]
    raise ValueError("No installer is available for this platform.")


def state_dir():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "CardDesk" / "Updates"
    return Path.home() / "Library/Application Support/CardDesk/Updates"


def fetch(url):
    context = ssl.create_default_context()
    if getattr(sys, "frozen", False):
        import certifi
        context.load_verify_locations(certifi.where())
    return urlopen(Request(url, headers={"User-Agent": f"CardDesk/{VERSION}"}),
                   timeout=20, context=context)


def select_release(release, name):
    tag = release["tag_name"]
    if release.get("draft") or release.get("prerelease") or not re.fullmatch(r"v\d+\.\d+\.\d+", tag):
        return None
    if tuple(map(int, tag[1:].split("."))) <= tuple(map(int, VERSION.split("."))):
        return None
    url = f"https://github.com/{REPO}/releases/download/{tag}/{name}"
    for asset in release["assets"]:
        if asset["name"] == name and asset.get("browser_download_url") == url:
            digest = asset.get("digest") or ""
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", digest) or asset["size"] <= 0:
                raise ValueError("GitHub has not supplied a verifiable installer.")
            return tag, url, digest[7:], asset["size"]
    raise ValueError(f"{tag} has no published {name} installer yet.")


def checksum(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def stage(folder):
    with fetch(f"https://api.github.com/repos/{REPO}/releases/latest") as response:
        release = json.load(response)
    name = asset_name()
    selection = select_release(release, name)
    if not selection:
        return None
    tag, url, digest, size = selection
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{tag}-{name}"
    if target.exists() and target.stat().st_size == size and checksum(target) == digest:
        return tag, target, digest
    fd, temp = tempfile.mkstemp(dir=folder, suffix=".part")
    temp = Path(temp)
    try:
        with os.fdopen(fd, "wb") as out, fetch(url) as response:
            for block in iter(lambda: response.read(1024**2), b""):
                out.write(block)
                if out.tell() > size:
                    raise ValueError("Installer exceeded its published size.")
            out.flush()
            os.fsync(out.fileno())
        if temp.stat().st_size != size or checksum(temp) != digest:
            raise ValueError("Installer verification failed.")
        os.replace(temp, target)
        return tag, target, digest
    finally:
        temp.unlink(missing_ok=True)


class WindowLease:
    """Hold one byte per installed window. The OS releases it on process exit."""
    def __init__(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        self.handle = (folder / "windows.lock").open("a+b")
        for slot in range(128):
            try:
                self._lock(slot, 1)
            except BlockingIOError:
                continue
            self.slot = slot
            break
        else:
            self.handle.close()
            raise OSError("Too many Card Desk windows are open.")

    def _lock(self, start, length, release=False):
        self.handle.seek(start)
        if sys.platform == "win32":
            import msvcrt
            try:
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK if release else msvcrt.LK_NBLCK, length)
            except PermissionError as error:
                raise BlockingIOError() from error
        else:
            import fcntl
            try:
                fcntl.lockf(self.handle, fcntl.LOCK_UN if release else fcntl.LOCK_EX | fcntl.LOCK_NB, length, start)
            except PermissionError as error:
                raise BlockingIOError() from error

    def alone(self, hold=False):
        locked = []
        try:
            for start, length in ((0, self.slot), (self.slot+1, 127-self.slot)):
                if length:
                    self._lock(start, length)
                    locked.append((start, length))
            if hold:
                locked.clear()  # The handle retains these locks until close.
            return True
        except BlockingIOError:
            return False
        finally:
            for start, length in locked:
                self._lock(start, length, release=True)


class UpdateSession:
    def __init__(self):
        self.folder = state_dir()
        self.ready = None
        self.running = False
        self.results = queue.SimpleQueue()
        self.off = self.folder / "automatic-updates-off"
        self.checked = self.folder / "last-check"
        self.message = f"v{VERSION}"
        self.lease = WindowLease(self.folder)

    def set_automatic(self, enabled):
        if enabled:
            self.off.unlink(missing_ok=True)
            self.check(False)
        else:
            self.off.touch()
            self.ready = None
            self.message = f"v{VERSION} · automatic updates off"

    def check_due(self):
        if not self.off.exists() and (not self.checked.exists() or time.time()-self.checked.stat().st_mtime >= DAY):
            self.check(False)

    def check(self, manual):
        if self.running:
            return
        self.running = True
        self.ready = None
        self.message = "Checking for updates…"
        def work():
            try:
                result = stage(self.folder)
                if not result:
                    self.checked.touch()
                self.results.put((manual, result, None))
            except Exception as error:
                self.results.put((manual, None, str(error)))
        threading.Thread(target=work, daemon=True).start()

    def refresh(self):
        if not self.results.empty():
            manual, result, error = self.results.get()
            self.running = False
            if error:
                self.message = f"Update check failed · {error}" if manual else "Update check unavailable"
            elif result and (manual or not self.off.exists()):
                self.ready = result
                self.message = f"{result[0]} ready"
            else:
                self.message = "Up to date" if not result else f"v{VERSION}"

    def install_on_quit(self, restart=False):
        try:
            if self.ready and self.lease.alone(hold=True):
                self._install(restart)
        finally:
            self.lease.handle.close()

    def _install(self, restart=False):
        if not self.ready:
            return
        _, path, expected = self.ready
        if checksum(path) != expected:
            raise ValueError("The staged installer changed. Check for updates again.")
        if sys.platform == "win32":
            command = [str(path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/SP-", "/NORESTART",
                       "/NOCLOSEAPPLICATIONS", f"/LOG={self.folder / 'installer.log'}"]
            if restart:
                command.append("/RELAUNCH=1")
        else:
            command = ["/usr/sbin/installer", "-pkg", str(path), "-target", "CurrentUserHomeDirectory"]
            if restart:
                launch='"$@" && exec /usr/bin/open "$HOME/Applications/Card Desk.app"'
                command = ["/bin/sh", "-c", launch,
                           "card-desk-update", *command]
        with (self.folder / "update.log").open("ab") as log:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             cwd=self.folder, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})

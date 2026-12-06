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
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk
from urllib.request import Request, urlopen

VERSION = "1.1.0"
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


class Updates:
    def __init__(self, root, bar, restart, is_busy):
        self.root = root
        self.folder = state_dir()
        self.ready = None
        self.is_busy = is_busy
        self.restart_button = ttk.Button(bar, text="Restart to apply update", command=restart)
        self.running = False
        self.results = queue.SimpleQueue()
        self.off = self.folder / "automatic-updates-off"
        self.checked = self.folder / "last-check"
        self.auto = tk.BooleanVar(value=not self.off.exists())
        self.label = tk.StringVar(value=f"v{VERSION}")
        menu_button = ttk.Menubutton(bar, text="Updates")
        menu = tk.Menu(menu_button, tearoff=False)
        menu.add_command(label="Check for Updates Now", command=lambda: self.check(True))
        menu.add_checkbutton(label="Update automatically",
                             variable=self.auto, command=self.configure)
        menu.add_command(label="Update privacy…", command=lambda: messagebox.showinfo("Update privacy",
            "Update checks send your IP address and Card Desk version to GitHub. Downloads also identify the installer for your computer.", parent=root))
        menu_button.configure(menu=menu)
        menu_button.pack(side="right")
        ttk.Label(bar, textvariable=self.label).pack(side="right", padx=8)
        root.after(2000, self.periodic)
        root.after(300, self.poll)

    def configure(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        if self.auto.get():
            self.off.unlink(missing_ok=True)
            self.check(False)
        else:
            self.off.touch()
            self.ready = None
            self.restart_button.pack_forget()
            self.label.set(f"v{VERSION} · automatic updates off")

    def periodic(self):
        if self.auto.get() and (not self.checked.exists() or
                                time.time() - self.checked.stat().st_mtime >= DAY):
            self.check(False)
        self.root.after(3600000, self.periodic)

    def check(self, manual):
        if self.running:
            return
        self.running = True
        self.ready = None
        self.restart_button.pack_forget()
        self.label.set("Checking for updates…")
        def work():
            try:
                result = stage(self.folder)
                self.folder.mkdir(parents=True, exist_ok=True)
                if not result:
                    self.checked.touch()
                self.results.put((manual, result, None))
            except Exception as error:
                self.results.put((manual, None, str(error)))
        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        if not self.results.empty():
            manual, result, error = self.results.get()
            self.running = False
            if error:
                self.label.set(f"Update check failed · {error}" if manual else "Update check unavailable")
            elif result and (manual or self.auto.get()):
                self.ready = result
                self.label.set(f"{result[0]} ready")
                self.restart_button.pack(side="right")
            else:
                self.label.set("Up to date" if not result else f"v{VERSION}")
        if self.ready:
            self.restart_button.state(["disabled" if self.is_busy() else "!disabled"])
        self.root.after(300, self.poll)

    def install_on_quit(self, restart=False):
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
                command = ["/bin/sh", "-c", '"$@" && exec /usr/bin/open "$HOME/Applications/Card Desk.app"',
                           "card-desk-update", *command]
        with (self.folder / "update.log").open("ab") as log:
            subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                             cwd=self.folder, env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})

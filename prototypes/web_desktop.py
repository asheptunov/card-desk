"""Standalone, local WebGL review trial. Run with python -m prototypes.web_desktop."""
import base64
import io
import sys
import threading
from functools import lru_cache
from pathlib import Path

from card_desk import roots, scan, shoot_groups
from file_browser import IMAGE_TYPES, RAW_TYPES, thumbnail
from folder_map import FolderMap
from intake_settings import device, inside
from renderer_switch import ViewSwitch
from prototypes.web_review import WebReview
from review import folder_list, outside_scan


def _jpeg(path, size, stamp):
    try:
        image = thumbnail(path)
        if image is not None:
            with image, io.BytesIO() as out:
                image.thumbnail((256, 160))
                image.save(out, "JPEG", quality=80)
                return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    except Exception:
        # Missing, damaged or unsupported images still have a file card.
        pass
    return None


class ReviewAPI:
    def __init__(self, preferences, switch=None):
        self._locations = {k: preferences.available_path(k) for k in ("source", "destination")}
        self._destination_device = preferences.destination_device
        self._switch = switch
        self._layout = preferences.layout
        self._lock = threading.Lock()
        self._decoders = threading.BoundedSemaphore(2)
        self._closed = threading.Event()
        self._window = None
        self._review = None
        self._version = 0
        self._thumbnails = lru_cache(maxsize=128)(_jpeg)
        self._remap = {}
        self._busy = False
        self._message = "Ready to scan." if all(self._locations.values()) else "Choose your folders to scan a card."

    def _reset(self):
        self._version += 1
        self._review = None
        self._remap = {}

    def choose(self, side):
        import webview
        with self._lock:
            if side not in self._locations or self._busy:
                return
            directory = self._locations[side]
        choice = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=directory)
        if choice:
            with self._lock:
                if not self._busy and choice[0] != self._locations[side]:
                    if side == "destination":
                        self._destination_device = device(choice[0])
                    self._locations[side] = choice[0]
                    self._reset()
                    self._message = "Ready to scan." if all(self._locations.values()) else "Choose both folders to scan."

    def state(self, seen):
        with self._lock:
            result = dict(locations=self._locations.copy(), busy=self._busy, message=self._message,
                          version=self._version, switchable=self._switch is not None)
            if seen != self._version:
                result.update(scene=self._review.scene if self._review else None, remap=self._remap)
            return result

    def open_classic(self):
        if self._switch:
            with self._lock:
                paths = self._locations.copy()
                destination_device = self._destination_device
            self._switch.open(**paths, destination_device=destination_device)

    def start_scan(self):
        with self._lock:
            if self._busy or not all(self._locations.values()):
                return
            self._busy = True
            self._message = "Finding files…"
            source, destination = (Path(self._locations[k]) for k in ("source", "destination"))
            self._reset()
            self._thumbnails = lru_cache(maxsize=128)(_jpeg)
        threading.Thread(target=self._scan, args=(source, destination), daemon=True).start()

    def _scan(self, source, destination):
        def progress(message, done, total):
            if self._closed.is_set():
                raise InterruptedError()
            with self._lock:
                self._message = message

        counts = {}

        def publish(items, ignored, excluded, names):
            existing = {name: counts.get(name, 0) for name in names}
            model = FolderMap(source, items, shoot_groups(items, existing), ignored, excluded,
                              existing, self._layout.staging)
            review = WebReview(model)
            with self._lock:
                self._remap = review.remap(self._review) if self._review else {}
                self._review = review
                self._version += 1

        message = "Scan stopped."
        try:
            source, destination = source.resolve(), destination.resolve()
            # The scanner inventories the destination before delivering its first captures.
            def first(items):
                publish(items, [], [], counts)
            items, ignored = scan(source, destination, progress, self._layout, counts, first)
            excluded = outside_scan(source, roots(source, self._layout))
            names = folder_list(inside(destination, self._layout.staging))
            publish(items, ignored, excluded, names)
            found = sum(bool(i.match) for i in items)
            message = (f"Scan complete · {len(items)-found:,} to copy · {found:,} already found"
                       if items else "No supported captures found in the configured source folders.")
            if ignored:
                message += f" · {len(ignored):,} unsupported"
        except Exception as error:
            with self._lock:
                self._reset()
            message = f"Scan stopped. {error}"
        finally:
            with self._lock:
                self._busy = False
                self._message = message

    def files(self, version, key, page):
        with self._lock:
            review = self._review if version == self._version else None
        if review is None or not isinstance(key, str) or type(page) is not int or page < 0:
            return None
        members = review.members.get(key, ())
        page_size = 12
        rows = []
        for i in members[page * page_size:(page + 1) * page_size]:
            path = review.items[i].path
            rows.append(dict(id=i, name=path.name, image=path.suffix.lower() in IMAGE_TYPES | RAW_TYPES))
        return dict(rows=rows, total=len(members), pages=(len(members)+page_size-1)//page_size)

    def photo(self, version, index):
        with self._decoders:
            with self._lock:
                if (version != self._version or self._review is None or type(index) is not int
                        or not 0 <= index < len(self._review.items)):
                    return None
                item = self._review.items[index]
                decode = self._thumbnails
            return decode(item.path, item.size, item.stamp)


def desktop_page():
    # Use the package location in both the classic and trial executable entry points.
    from prototypes import web_review
    folder = Path(web_review.__file__).parent
    chart = (folder / "gpu_preview.html").read_text(encoding="utf-8")
    shell = (folder / "web_desktop.html").read_text(encoding="utf-8")
    controls, gallery = shell.split("<!-- gallery -->")
    chart = chart.replace("<h1>Import preview</h1>", "<h2>Import preview</h2>")
    return chart.replace("<!-- desktop controls -->", controls).replace("<!-- desktop gallery -->", gallery)


def create_window(api):
    import webview
    webview.settings["ALLOW_FILE_URLS"] = False
    window = webview.create_window("Card Desk · WebGL trial", html=desktop_page(),
                                   width=1280, height=880, min_size=(640, 480),
                                   background_color="#f6f8f8", text_select=True)
    window.expose(api.choose, api.state, api.start_scan, api.files, api.photo, api.open_classic)
    api._window = window
    window.events.closed += api._closed.set
    if sys.platform == "win32":
        def require_webview2(renderer):
            if renderer != "edgechromium":
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, "Install the Microsoft Edge WebView2 Runtime, then reopen the trial.",
                                                 "Card Desk", 0x10)
                return False

        window.events.initialized += require_webview2
        def stay_in_app():
            view = window.native.webview
            view.AllowExternalDrop = False
            initial_page = True

            def local_page(sender, event):
                # NavigateToString can report a data URI for its first navigation.
                nonlocal initial_page
                event.Cancel = not (initial_page and not event.IsUserInitiated)
                initial_page = False

            view.NavigationStarting += local_page
        window.events.before_show += stay_in_app
    return window


def run_web():
    import webview
    engine = "edgechromium" if sys.platform == "win32" else None
    if "--smoke-test" in sys.argv:
        from prototypes.web_desktop_smoke import run_smoke
        run_smoke(ReviewAPI, create_window, engine)
    else:
        switch = ViewSwitch("classic")
        create_window(ReviewAPI(switch.preferences(), switch if switch.available() else None))
        webview.start(gui=engine)


if __name__ == "__main__":
    if "--classic" in sys.argv:
        from card_desk import run_classic
        run_classic(trial=True)
    else:
        run_web()

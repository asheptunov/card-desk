"""Per-computer intake preferences. All layout paths are relative to a chosen root."""
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from updates import state_dir


@dataclass(frozen=True)
class Layout:
    source_dirs: tuple = ("DCIM", "M4ROOT/CLIP", "PRIVATE/M4ROOT/CLIP",
                          "PRIVATE/AVCHD/BDMV/STREAM", "AVCHD/BDMV/STREAM")
    archive: tuple = ("Photos",)
    staging: str = "Photos to cull"
    media: tuple = tuple("arw sr2 srf nef nrw cr2 cr3 crw dng raf rw2 orf pef jpg jpeg hif heic tif tiff png mp4 mov mts m2ts mxf avi wav".split())
    sidecars: tuple = ("xml", "xmp", "thm", "srt")
    reserve_gib: int = 1

    def __post_init__(self):
        # Older preferences stored one archive as a string, or "" for none.
        archives = self.archive
        if isinstance(archives, str):
            archives = (archives,) if archives else ()
        for key, paths in (("archive", archives), ("source_dirs", self.source_dirs)):
            if not isinstance(paths, (list, tuple)) or not all(isinstance(p, str) for p in paths):
                raise ValueError("Enter one folder per line.")
            object.__setattr__(self, key, tuple(paths))
        if not self.source_dirs or not self.staging:
            raise ValueError("Enter at least one source folder and a staging folder.")
        folders = [name for name in self.source_dirs if name != "."]
        folders.append(self.staging)
        folders.extend(self.archive)
        for name in folders:
            for part in name.split("/"):
                if (not part or part.startswith(".") or part.endswith((" ", ".")) or
                        re.search(r'[<>:"\\|?*\x00-\x1f]', part) or
                        re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", part, re.I)):
                    raise ValueError("Use relative folder names separated by /. Use . to scan the entire source.")
        if not self.media or any(not re.fullmatch("[a-z0-9]+", e) for e in (*self.media, *self.sidecars)):
            raise ValueError("Use space-separated file extensions, such as jpg nef mp4.")
        if set(self.media).intersection(self.sidecars):
            raise ValueError("Each extension must belong to only one file type.")
        for key in ("media", "sidecars"):
            object.__setattr__(self, key, tuple(getattr(self, key)))
        if type(self.reserve_gib) is not int or not 0 <= self.reserve_gib <= 100000:
            raise ValueError("Choose a free-space reserve between 0 and 100000 GiB.")


def inside(root, relative):
    path = root / relative
    if path.resolve() != root.resolve() / relative:
        raise ValueError(f"Configured folder redirects outside its expected location: {path}")
    return path


@dataclass
class Preferences:
    source: str = ""
    destination: str = ""
    destination_device: str = ""
    layout: Layout = field(default_factory=Layout)
    import_what_fits: bool = False
    shoot_thumbnails: bool = False
    smooth_scrolling: bool = True
    scan_statistics: bool = False
    hover_timing: bool = False

    def __post_init__(self):
        if type(self.import_what_fits) is not bool:
            raise ValueError("Import what fits must be on or off.")
        if type(self.shoot_thumbnails) is not bool:
            raise ValueError("Shoot thumbnails must be on or off.")
        if type(self.scan_statistics) is not bool:
            raise ValueError("Scan statistics must be on or off.")
        if type(self.hover_timing) is not bool:
            raise ValueError("Hover timing must be on or off.")
        if type(self.smooth_scrolling) is not bool:
            raise ValueError("Smooth scrolling must be on or off.")

    def available_path(self, key):
        path = getattr(self, key)
        try:
            if not path or not Path(path).is_dir():
                return ""
            if key == "destination" and self.destination_device and device(path) != self.destination_device:
                return ""
        except OSError:
            return ""
        return path

    @classmethod
    def load(cls):
        try:
            data = json.loads(settings_file().read_text(encoding="utf-8"))
            return cls(**{**data, "layout": Layout(**data["layout"])})
        except (OSError, ValueError, TypeError, KeyError):
            return cls()

    def save(self):
        path = settings_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
        try:
            with temp:
                temp.write(json.dumps(asdict(self), indent=2).encode("utf-8"))
                temp.flush()
                os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def settings_file():
    return state_dir().parent / "intake.json"


def device(path):
    # Windows drive letters can be reassigned. Source cards may share a reader.
    return str(Path(path).stat().st_dev) if os.name == "nt" else ""

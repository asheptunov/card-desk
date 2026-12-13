"""Per-computer intake preferences. All layout paths are relative to a chosen root."""
import json
import os
import re
import tempfile
from dataclasses import asdict, dataclass, field
from datetime import date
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


def display_path(path, root):
    return path.relative_to(root) if path.is_relative_to(root) else path


def output_path(value):
    value = value.replace("\\", "/")
    for part in value.split("/"):
        if (not part or len(part)>160 or part.startswith(".") or part.endswith((" ", "."))
                or re.search(r'[<>:"|?*\x00-\x1f]', part)
                or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)", part, re.I)):
            raise ValueError("Use folder names separated by / inside the destination.")
    return value


def expand_pattern(pattern, day):
    tokens = {"{date}":day.isoformat(), "{year}":f"{day.year:04}", "{month}":f"{day.month:02}", "{day}":f"{day.day:02}"}
    for token, value in tokens.items():
        pattern = pattern.replace(token, value)
    if "{" in pattern or "}" in pattern:
        raise ValueError("Choose a date token from the list.")
    return output_path(pattern)


@dataclass(frozen=True)
class FolderSearch:
    sources: tuple = ()
    destinations: tuple = ()
    source_recursive: bool = True
    destination_recursive: bool = True
    pattern: str = "{date}"
    output_base: str = ""
    output_device: str = ""
    source_options: dict = field(default_factory=dict)
    destination_options: dict = field(default_factory=dict)

    def __post_init__(self):
        for key in ("sources","destinations"):
            paths = getattr(self,key)
            if not isinstance(paths,(list,tuple)) or any(not isinstance(p,str) or not Path(p).is_absolute() for p in paths):
                raise ValueError("Choose a folder on a connected drive.")
            object.__setattr__(self,key,tuple(paths))
        if type(self.source_recursive) is not bool or type(self.destination_recursive) is not bool:
            raise ValueError("Choose whether to include subfolders.")
        for side in ("source","destination"):
            options = getattr(self,side+"_options")
            flags = {p:options.get(p,getattr(self,side+"_recursive")) for p in getattr(self,side+"s")}
            if any(type(deep) is not bool for deep in flags.values()):
                raise ValueError("Choose whether to include subfolders.")
            object.__setattr__(self,side+"_options",flags)
        if self.output_base and not Path(self.output_base).is_absolute():
            raise ValueError("Choose an output folder.")
        expand_pattern(self.pattern,date.today())


@dataclass
class Preferences:
    source: str = ""
    destination: str = ""
    destination_device: str = ""
    layout: Layout = field(default_factory=Layout)
    import_what_fits: bool = False
    smooth_scrolling: bool = True
    scan_statistics: bool = False
    hover_timing: bool = False
    search: FolderSearch = field(default_factory=FolderSearch)

    def __post_init__(self):
        if type(self.import_what_fits) is not bool:
            raise ValueError("Import what fits must be on or off.")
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
            if not isinstance(data, dict):
                return cls()
            data.pop("shoot_thumbnails", None)  # Older preference files.
            layout = Layout(**data["layout"])
            search = data.pop("search", None)
            if search is None:
                search = {}
                base = data.get("source")
                if base and layout.source_dirs != Layout().source_dirs and "." not in layout.source_dirs:
                    folders = [str(Path(base)/name) for name in layout.source_dirs]
                    data["source"], search["sources"] = folders[0], folders[1:]
                if layout.staging != Layout().staging:
                    search["pattern"] = layout.staging + "/{date}"
            return cls(**{**data, "layout":layout, "search":FolderSearch(**search)})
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

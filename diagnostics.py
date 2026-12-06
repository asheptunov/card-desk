"""Local diagnostic reports for failed Card Desk operations."""
import os
import platform
import subprocess
import sys
import tempfile
import traceback
from datetime import datetime
from pathlib import Path

from updates import VERSION


def report_folder():
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "CardDesk" / "Logs"
    return Path.home() / "Library/Logs/CardDesk"


def file_context(error):
    """Find path arguments in the innermost application frame without dumping locals."""
    frames = [frame for frame, _ in traceback.walk_tb(error.__traceback__)]
    for frame in reversed(frames):
        if Path(frame.f_code.co_filename).name not in {"card_desk.py", "comparison_cache.py"}:
            continue
        local = frame.f_locals
        paths = []
        for name in ("path", "source", "target", "pending", "other", "p", "folder"):
            value = local.get(name)
            if isinstance(value, Path) and str(value) not in paths:
                paths.append(str(value))
        entry = local.get("entry")
        if isinstance(entry, os.DirEntry) and entry.path not in paths:
            paths.append(entry.path)
        if paths:
            return paths
    return []


def record_error(error, operation, *, card="", library="", progress="", folder=None):
    now = datetime.now().astimezone()
    paths = file_context(error)
    summary = f"{operation} failed: {type(error).__name__}: {error}"
    if progress:
        summary += f"\nLast progress: {progress}"
    if paths:
        summary += "\nFile context: " + "\n".join(paths)
    contents = (f"Card Desk {VERSION}\n{now.isoformat(timespec='seconds')}\n"
                f"{platform.system()} {platform.release()} · Python {platform.python_version()}\n"
                f"Card: {card}\nLibrary: {library}\n{summary}\n\n"
                + "".join(traceback.format_exception(error)))
    try:
        folder = report_folder() if folder is None else folder
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder,
                 prefix=now.strftime("card-desk-error-%Y%m%d-%H%M%S-"), suffix=".txt",
                 delete=False) as out:
            out.write(contents)
            path = Path(out.name)
    except OSError as save_error:
        return summary + f"\nCould not save a report: {save_error}", None
    try:
        reports = sorted(folder.glob("card-desk-error-*.txt"), key=lambda p: p.stat().st_mtime_ns)
        for old in reports[:-10]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return summary, path


def open_local(path):
    if sys.platform == "win32":
        os.startfile(path)
    else:
        subprocess.Popen(["/usr/bin/open", str(path)])

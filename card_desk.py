"""Portable, copy-only camera card intake. Python 3.9+ and Tk."""
import ctypes
import errno
import hashlib
import os
import queue
import re
import shutil
import sqlite3
import struct
import sys
import threading
import tempfile
import time
import tkinter as tk
from collections import defaultdict, deque
from concurrent.futures import CancelledError, Future, wait
from itertools import islice
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, font, messagebox, simpledialog, ttk
from filmstrip import CaptureTimeline, FilmstripFlow, bind_context_menu
from timeline_navigation import TimelinePanes
from updates import Updates
from intake_settings import Layout, Preferences, device, inside
from shoot_editor import ShootEditor
from review import attach_hint, Timeline, PlanHistory, folder_list, merge_groups, exif_labels, outside_scan
from folder_map import FolderFlowView, FolderMap
from file_browser import FileBrowser
from dataclasses import replace
from scan_stats import ScanStats
from comparison_cache import ComparisonCache, clear_cache
from diagnostics import open_local, record_error, report_folder
from safe_eject import eject_drive
from renderer_switch import ViewSwitch


BLOCK = 4 * 1024 * 1024
DB = ".card-desk.sqlite3"
DEFAULT_LAYOUT = Layout()


def hash_stream(stream, advance=None, destination=None, submit=None):
    h = hashlib.sha256()
    hashing = None
    for block in iter(lambda: stream.read(BLOCK), b""):
        if submit is None:
            h.update(block)
        else:
            # Only one SHA update may be outstanding. The immutable block is
            # safe to write while it is hashed, and the next read can overlap.
            if hashing is not None:
                hashing.result()
            hashing = submit(h.update, block)
        if destination is not None:
            destination.write(block)
        if advance:
            advance(len(block))
    if hashing is not None:
        hashing.result()
    return h.hexdigest()


def digest(path, advance=None, submit=None):
    with path.open("rb") as f:
        return hash_stream(f, advance, submit=submit)


def sample(path, stats=None, side=0):
    with path.open("rb") as f:
        data = f.read(8192)
        if stats:
            stats.add(side, "bytes", len(data))
        return hashlib.sha256(data).digest()


def date_taken(path, labels=None, stats=None):
    # Sony ARW and DNG are TIFF containers. JPEG stores TIFF in EXIF APP1.
    ext = path.suffix.lower()
    if ext in {".arw", ".dng", ".nef", ".tif", ".tiff", ".jpg", ".jpeg", ".cr2"}:
        with path.open("rb") as f:
            data = f.read(128 * 1024)
            if stats:
                stats.add(0, "bytes", len(data))
        base = 0
        if data.startswith(b"\xff\xd8"):
            marker = data.find(b"Exif\0\0")
            base = marker + 6 if marker >= 0 else len(data)
        order = {b"II": "<", b"MM": ">"}.get(data[base:base+2])
        if order:
            if labels is not None:
                labels.update(exif_labels(data, base, order))
            def num(fmt, offset):
                return struct.unpack_from(order + fmt, data, base + offset)[0]
            def tags(offset):
                return {num("H", i): num("I", i+8) for i in
                        range(offset+2, offset+2+12*num("H", offset), 12)}
            try:
                root = tags(num("I", 4))
                exif = tags(root[34665])
                p = base + exif[36867]
                return datetime.strptime(data[p:p+19].decode("ascii"), "%Y:%m:%d %H:%M:%S"), "EXIF"
            except (KeyError, ValueError, struct.error, UnicodeError):
                pass
    if ext in {".mp4", ".mov"}:
        for side in path.parent.glob(path.stem + "*.[xX][mM][lL]"):
            if side.stem.casefold() not in {path.stem.casefold(), (path.stem+"M01").casefold()}:
                continue
            with side.open("rb") as f:
                data = f.read(65536)
                if stats:
                    stats.add(0, "bytes", len(data))
                m = re.search(rb'<CreationDate\b[^>]*\bvalue="(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)', data)
            if m:
                try:
                    return datetime.fromisoformat(m[1].decode()), "Sony XML"
                except ValueError:
                    pass
    return datetime.fromtimestamp(path.stat().st_mtime), "file time"


def entries(folder, check=lambda:None):
    pending=[folder]
    while pending:
        with os.scandir(pending.pop()) as listing:
            for entry in listing:
                check()
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    yield entry


@contextmanager
def background_reader(workers=1):
    # Executor pools join at interpreter exit, including on a stalled USB read.
    jobs=queue.SimpleQueue()
    stopped=threading.Event()
    def work():
        while True:
            job=jobs.get()
            if job is None or stopped.is_set():
                return
            result,fn,args=job
            try:
                result.set_result(fn(*args))
            except BaseException as error:
                result.set_exception(error)
    def submit(fn,*args):
        result=Future()
        jobs.put((result,fn,args))
        return result
    threads=[threading.Thread(target=work,daemon=True) for _ in range(workers)]
    for thread in threads:
        thread.start()
    try:
        yield submit
    finally:
        stopped.set()
        for _ in range(workers):
            jobs.put(None)
        for thread in threads:
            thread.join()


def read_ahead(fn, paths):
    """Keep a small window of reads in flight and consume results in input order."""
    workers = min(8, os.cpu_count() or 1, len(paths))
    if not workers:
        return
    remaining = iter(paths)
    with background_reader(workers) as submit:
        pending = deque(submit(fn, p) for p in islice(remaining, workers))
        for path in paths:
            result = pending.popleft().result()
            following = next(remaining, None)
            if following is not None:
                pending.append(submit(fn, following))
            yield path, result


def roots(card, layout=DEFAULT_LAYOUT):
    result = []
    for rel in layout.source_dirs:
        if rel == '.':
            return [card]
        p = card
        for part in rel.split("/"):
            p = next((d for d in p.iterdir() if d.name.casefold()==part.casefold() and d.is_dir() and not d.is_symlink()), None)
            if p is None:
                break
        if p is not None:
            result.append(p)
    if not result:
        raise ValueError("No configured source folders found. Choose another source or change the source folders in Card Desk settings.")
    return [p for p in dict.fromkeys(result) if not any(q in p.parents for q in result)]


@dataclass
class Item:
    path: Path
    size: int
    stamp: int
    when: datetime
    clock: str
    sha: str = ""
    match: str = ""
    labels: dict = None


def scan(card, brick, progress, layout=DEFAULT_LAYOUT, existing_counts=None, first_captures=None, check=lambda:None, search_times=None, stats=None):
    card, brick = card.resolve(), brick.resolve()
    if card == brick or card in brick.parents or brick in card.parents:
        raise ValueError("Choose separate source and destination folders that do not contain one another.")
    if not card.is_dir() or not brick.is_dir():
        raise ValueError("Reconnect or choose both source and destination folders.")
    measurements = stats.measuring() if stats else nullcontext()
    with measurements, ComparisonCache(check=check, stats=stats) as cache, background_reader() as submit:
        return scan_drives(card,brick,progress,submit,cache,layout,existing_counts,first_captures,check,search_times)


def drive_used(path):
    try:
        return shutil.disk_usage(path).used
    except OSError:
        return 0


def search_status(name, count, size, used):
    files = f"{count:,} {'file' if count == 1 else 'files'} found"
    if not used:
        return f"Searching {name} · {files}", count, None
    percent = min(99, 100 * size // used)
    estimate = "<1" if size and percent == 0 else str(percent)
    return f"Searching {name} · estimated {estimate}% ({files})", percent, 100


def scan_drives(card,brick,progress,submit,cache,layout,existing_counts=None,first_captures=None,check=lambda:None,search_times=None):
    stats = cache.stats
    card_status=("Finding files",0,None)
    def prepare_card():
        nonlocal card_status
        used = drive_used(card)
        card_status = search_status("source", 0, 0, used)
        size = 0
        files = []
        last = time.monotonic()
        if search_times:
            search_times.observe("Source", 0, used, last)
        for root in roots(card, layout):
            for entry in entries(root,check):
                files.append(Path(entry.path))
                if used:
                    try:
                        size += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        used = 0
                now = time.monotonic()
                if len(files) % 100 == 0 or now - last >= 0.2:
                    card_status = search_status("source", len(files), size, used)
                    if search_times:
                        search_times.observe("Source", size, used, now)
                    last = now
        if search_times:
            search_times.finish("Source")
        if stats:
            stats.mark("dates")
        files.sort()
        media_times={}
        def read_date(p):
            check()
            if p.suffix.lower()[1:] in layout.media:
                labels={}
                return (*date_taken(p,labels,stats),labels)
        for i,(p,metadata) in enumerate(read_ahead(read_date,files),1):
            card_status=(f"Reading dates · {(i-1)*100//len(files)}% ({i-1:,} of {len(files):,} files)",i-1,len(files))
            if metadata is not None:
                media_times[p]=media_times[(p.parent,p.stem.lower())]=metadata
        card_status=("File dates read",len(files),len(files))
        if stats:
            stats.mark("prepared")
        return files,media_times
    metadata=submit(prepare_card)
    sizes = defaultdict(list)
    history = defaultdict(set)
    remembered_paths = {}
    staged_sizes = {}
    ignored = []
    stage = inside(brick, layout.staging)
    index_roots = [inside(brick, name) for name in layout.archive] + [stage]
    used_bytes = drive_used(brick)
    found_bytes = files_found = 0

    def report_search(name):
        now = time.monotonic()
        if search_times:
            search_times.observe("Destination", found_bytes, used_bytes, now)
        progress(*search_status(name, files_found, found_bytes, used_bytes))
        return now

    for root in dict.fromkeys(index_roots):
        if any(parent in root.parents for parent in index_roots):
            continue
        name = root.relative_to(brick)
        last_report = report_search(name)
        if root.is_dir():
            for entry in entries(root,check):
                files_found += 1
                p=Path(entry.path)
                if existing_counts is not None and p.is_relative_to(stage):
                    relative=p.relative_to(stage)
                    if len(relative.parts)>1:
                        shoot=relative.parts[0]
                        existing_counts[shoot]=existing_counts.get(shoot,0)+1
                if p.suffix.lower()[1:] in (*layout.media, *layout.sidecars):
                    size = entry.stat(follow_symlinks=False).st_size
                    found_bytes += size
                    sizes[size].append(p)
                    if p.is_relative_to(stage):
                        staged_sizes[p] = size
                if files_found % 100 == 0 or time.monotonic() - last_report >= 0.2:
                    last_report = report_search(name)
    if search_times:
        search_times.finish("Destination")
    if stats:
        stats.mark("indexed")
    noun = "file" if files_found == 1 else "files"
    progress(f"Search complete · {files_found:,} {noun} found", 100, 100)
    if (brick/DB).exists():
        # A hot journal may need SQLite's normal rollback recovery after a crash.
        mode = "rw" if (brick/(DB+"-journal")).exists() else "ro"
        with closing(sqlite3.connect((brick/DB).as_uri()+"?mode="+mode, uri=True)) as db:
            if db.execute("select 1 from sqlite_master where type='table' and name='seen'").fetchone():
                columns = {row[1] for row in db.execute("pragma table_info(seen)")}
                location = "path" if "path" in columns else "NULL"
                for size, sha, path in db.execute(f"select size,sha,{location} from seen"):
                    check()
                    history[size].add(sha)
                    if path and staged_sizes.get(brick/path) == size:
                        remembered_paths[sha] = brick/path
    while not metadata.done():
        progress(*card_status)
        wait([metadata],timeout=0.12)
    files,media_times=metadata.result()
    if stats:
        stats.mark("compare")
    items, hashes = [], {}
    samples = {}
    named = defaultdict(list)
    for size, paths in sizes.items():
        # Prefer a verified staging match so the preview can link its shoot.
        paths.sort(key=lambda candidate: candidate not in staged_sizes)
        for other in paths:
            check()
            named[size, other.name.casefold()].append(other)
    def matches(item, other):
        check()
        if stats and other in hashes:
            stats.add(1, "reuse")
        if not item.sha and other not in hashes:
            brick_hash=submit(cache.digest,other,1)
            item.sha=cache.digest(item.path)
            hashes[other]=brick_hash.result()
        if other not in hashes:
            hashes[other] = cache.digest(other,1)
        if not item.sha:
            item.sha = cache.digest(item.path)
        return hashes[other] == item.sha
    def prepare_item(p):
        check()
        ext = p.suffix.lower()[1:]
        if ext not in (*layout.media, *layout.sidecars):
            return None
        key = p.stem.lower()
        time = media_times.get(p) or media_times.get((p.parent,key))
        if time is None and ext in layout.sidecars:
            time = media_times.get((p.parent,re.sub(r"m\d\d$", "", key)))
        when,clock,labels = time or (*date_taken(p,stats=stats),{})
        stat = p.stat()
        item = Item(p,stat.st_size,stat.st_mtime_ns,when,clock,labels=labels)
        if item.size in history or named.get((item.size,p.name.casefold())):
            item.sha = cache.digest(p)
        return item
    early = []
    preview_time = time.monotonic() + 0.25
    for i,(p,item) in enumerate(read_ahead(prepare_item,files),1):
        scan_status=f"Scanning · {(i-1)*100//len(files)}% ({i-1:,} of {len(files):,} files)"
        progress(scan_status,i-1,len(files))
        if item is None:
            ignored.append(str(p.relative_to(card)))
            continue
        candidates = sizes.get(item.size, [])
        # Size narrows candidates. Only a full content digest establishes a match.
        if candidates or item.size in history:
            if item.sha and item.sha in history.get(item.size, ()):
                if stats:
                    stats.add(0, "history")
                item.match = "import history"
                known = remembered_paths.get(item.sha)
                nearby = (p for p in named[item.size,item.path.name.casefold()] if p in staged_sizes)
                for other in dict.fromkeys(([known] if known else []) + list(nearby)):
                    if matches(item, other):
                        item.match = str(other.relative_to(brick))
                        break
            else:
                for other in named[item.size,p.name.casefold()]:
                    if matches(item,other):
                        item.match = str(other.relative_to(brick))
                        break
                if not item.match and candidates:
                    if item.size not in samples:
                        by_prefix = defaultdict(list)
                        for j,other in enumerate(candidates,1):
                            check()
                            if j % 100 == 0:
                                progress(scan_status,i-1,len(files))
                            by_prefix[sample(other,stats,1)].append(other)
                        samples[item.size] = by_prefix
                    for other in samples[item.size].get(sample(p,stats), ()):
                        if matches(item,other):
                            item.match = str(other.relative_to(brick))
                            break
        items.append(item)
        # Sidecar decisions can still change during the final family pass.
        if first_captures and p.suffix.lower()[1:] in layout.media:
            early.append(item)
            if i < len(files) and (len(early) == 48 or time.monotonic() >= preview_time):
                first_captures(sorted(early, key=lambda x: (x.when, x.path.name)))
                first_captures = None
    if stats:
        stats.mark("done")
    progress(f"Scanning complete ({len(files):,} files)",len(files),len(files))
    for unit in families(items,layout):
        if any(not i.match and i.path.suffix.lower()[1:] in layout.media for i in unit):
            for i in unit:
                if i.path.suffix.lower()[1:] in layout.sidecars:
                    i.match=""
    return sorted(items,key=lambda x:(x.when,x.path.name)), ignored


def shoot_groups(items, destinations):
    days = defaultdict(list)
    for item in items:
        if not item.match:
            days[item.when.date().isoformat()].append(item)
    groups = []
    for day, group in days.items():
        existing = [name for name in destinations if name == day or name.startswith(day + "-")]
        groups.append((existing[0] if len(existing) == 1 else day, group))
    return groups


def folder_name(name):
    name = name.strip()
    if (not name or len(name)>160 or re.search(r'[<>:"/\\|?*\x00-\x1f]',name)
            or name.endswith((".", " ")) or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)",name,re.I)
            or name.startswith(".")):
        raise ValueError("Enter a single folder name usable on Windows and Mac.")
    return name


def copy_verified(item, folder, advance=lambda n:None, submit=None, check=lambda:None):
    source = item.path
    current = source.stat()
    if (current.st_size,current.st_mtime_ns)!=(item.size,item.stamp):
        raise ValueError(f"Source changed. Preview the card again: {source}")
    # Publish a complete, verified temporary file without replacing an existing name.
    fd, temporary = tempfile.mkstemp(prefix=".card-desk-", suffix=".partial",dir=folder)
    pending = Path(temporary)
    try:
        hash_worker = submit if item.size >= BLOCK else None
        with os.fdopen(fd,"wb") as dest, source.open("rb") as src:
            expected = hash_stream(src, advance, dest, hash_worker)
            dest.flush()
            os.fsync(dest.fileno())
        after = source.stat()
        if ((after.st_size,after.st_mtime_ns)!=(item.size,item.stamp)
                or (item.sha and item.sha != expected) or digest(pending,advance,hash_worker)!=expected):
            raise IOError(f"Verification failed: {source}")
        os.utime(pending, ns=(current.st_atime_ns,item.stamp))
        return publish(pending,folder,source,expected,item.size,check)
    finally:
        pending.unlink(missing_ok=True)


def publish(pending,folder,source,expected,size,check=lambda:None):
    n = 1
    while True:
        check()
        name = source.name if n==1 else f"{source.stem}-{n}{source.suffix}"
        target = folder/name
        try:
            if os.name=="nt":
                # WRITE_THROUGH, without REPLACE_EXISTING.
                kernel=ctypes.WinDLL("kernel32",use_last_error=True)
                if not kernel.MoveFileExW(str(pending),str(target),8):
                    raise ctypes.WinError(ctypes.get_last_error())
            elif sys.platform=="darwin":
                native=ctypes.CDLL(None,use_errno=True)
                if native.renamex_np(os.fsencode(pending),os.fsencode(target),4):
                    code=ctypes.get_errno()
                    raise OSError(code,os.strerror(code),str(target))
            else:
                os.link(pending,target)
            if os.name!="nt":
                fd=os.open(folder,os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            return expected,target
        except FileExistsError:
            if target.is_file() and target.stat().st_size==size and digest(target,lambda _:check())==expected:
                return expected,target
            n += 1


def import_capacity(brick, groups, prefs):
    needed = sum(item.size for _, group in groups for item in group)
    try:
        free = shutil.disk_usage(brick).free
    except OSError as error:
        return str(error), False
    reserve = prefs.layout.reserve_gib
    deficit = max(0, needed - max(0, free - reserve * 2**30))
    text = f"{needed/2**30:.2f} GiB planned · {free/2**30:.2f} GiB free · {reserve} GiB reserve"
    if deficit:
        text += f" · Short by {deficit/2**30:.2f} GiB"
    return text, not deficit or prefs.import_what_fits


def available(brick, layout=DEFAULT_LAYOUT):
    return max(0,shutil.disk_usage(brick).free-layout.reserve_gib*2**30)


def families(group, layout=DEFAULT_LAYOUT):
    # Keep a RAW/JPEG pair and Sony clip sidecars together for space planning.
    stems={(x.path.parent,x.path.stem.casefold()) for x in group
           if x.path.suffix.lower()[1:] in layout.media}
    result=defaultdict(list)
    for x in group:
        stem=x.path.stem.casefold()
        key=(x.path.parent,stem)
        if key not in stems and x.path.suffix.lower()[1:] in layout.sidecars:
            parent=(x.path.parent,re.sub(r"m\d\d$","",stem))
            if parent in stems:
                key=parent
        result[key].append(x)
    return result.values()


def family_folder(folder,unit,check=lambda:None):
    if len(unit)==1:
        return folder
    # Preserve exact companion filenames when a camera reuses a clip/RAW number.
    candidate=folder
    number=1
    while True:
        check()
        for item in unit:
            existing=candidate/item.path.name
            if existing.exists():
                if not existing.is_file() or existing.stat().st_size!=item.size:
                    break
                item.sha=item.sha or digest(item.path,lambda _:check())
                if digest(existing,lambda _:check())!=item.sha:
                    break
        else:
            candidate.mkdir(exist_ok=True)
            return candidate
        number+=1
        candidate=folder/f"{unit[0].path.stem}-set-{number}"
        if candidate.is_symlink():
            raise ValueError("Conflicting folder is a symbolic link.")


@contextmanager
def import_lock(brick):
    # File locks are released by the OS even when the process is killed.
    with (brick/".card-desk.lock").open("a+b") as f:
        f.seek(0)
        try:
            if os.name=="nt":
                import msvcrt
                msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as error:
            raise IOError("Could not lock the destination for import. Close any other active import and try again.") from error
        yield


def ingest(brick,items,groups,progress,partial=False,layout=DEFAULT_LAYOUT,check=lambda:None):
    stage = inside(brick,layout.staging)
    plan = [(folder_name(name), group) for name,group in groups]
    needed = sum(item.size for _,group in plan for item in group)
    if needed and needed > available(brick,layout) and not partial:
        raise IOError("There isn’t enough space for every file. Free up space or choose “Import what fits”.")
    with import_lock(brick):
        return import_plan(brick,stage,plan,items,needed,partial,progress,layout,check)


def import_plan(brick,stage,plan,items,needed,partial,progress,layout,check=lambda:None):
    stage.mkdir(parents=True,exist_ok=True)
    count = 0
    skipped = 0
    total=sum(len(g) for _,g in plan)
    processed=0
    companions={item.path:unit for unit in families(items,layout) for item in unit}
    progress("Recording existing matches",0,None)
    with closing(sqlite3.connect(brick/DB)) as db, background_reader() as submit:
        db.execute("pragma synchronous=FULL")
        db.execute("create table if not exists seen (sha text primary key,size integer,path text)")
        def remember(sha,item,location):
            db.execute("insert or ignore into seen values (?,?,?)",(sha,item.size,str(location)))
        for item in items:
            check()
            if item.match:
                remember(item.sha,item,item.match)
        db.commit()
        for name,group in plan:
            folder = stage/name
            if folder.resolve().parent!=stage.resolve() or stage.is_symlink():
                raise ValueError("Destination points outside the staging folder.")
            for unit in families(group,layout):
                unit_size=sum(item.size for item in unit)
                if unit_size > available(brick,layout):
                    if not partial:
                        raise IOError(f"Destination free space changed. {count:,} files verified. Cull and preview again.")
                    skipped+=len(unit)
                    needed-=unit_size
                    progress(f"Copying and verifying · {skipped:,} deferred for space",processed,2*needed)
                    continue
                folder.mkdir(exist_ok=True)
                dest=family_folder(folder,companions.get(unit[0].path,unit),check)
                for item in unit:
                    def advance(n):
                        nonlocal processed
                        processed+=n
                        progress(f"Copying and verifying {count+1:,} of up to {total:,} · {item.path.name}",processed,2*needed)
                    advance(0)
                    try:
                        sha,target = copy_verified(item,dest,advance,submit,check)
                    except OSError as error:
                        if error.errno==errno.ENOSPC or getattr(error,"winerror",0) in (39,112):
                            raise IOError(f"Destination ran out of space. {count:,} files verified. Free space and preview again.") from error
                        raise
                    remember(sha,item,target.relative_to(brick))
                    db.commit()
                    count += 1
    return count,skipped


class PhaseETA:
    """Use recent measured progress in the current phase's own units."""
    def __init__(self):
        self.phase=None
        self.samples=deque()
        self.total=None

    def observe(self,phase,done,total,now):
        if phase == "Searching":
            # Inventory ETAs use per-drive byte samples, not rounded percentages.
            total = None
        if phase!=self.phase or (self.samples and done<self.samples[-1][1]):
            self.samples.clear()
        self.phase,self.total=phase,total
        if total is None:
            self.samples.clear()
        elif not self.samples or done!=self.samples[-1][1]:
            self.samples.append((now,done))
            while len(self.samples)>2 and self.samples[1][0]<=now-30:
                self.samples.popleft()

    def remaining_seconds(self,now):
        if len(self.samples)<3 or not self.total:
            return None
        start,baseline=self.samples[0]
        latest,done=self.samples[-1]
        if done>=self.total or latest-start<3 or now-latest>15:
            return None
        return max(1,round((self.total-done)*(now-start)/(done-baseline)))

    def label(self,now):
        if not self.samples or not self.total or self.samples[-1][1]>=self.total:
            return ""
        return self.format_remaining(self.remaining_seconds(now))

    @staticmethod
    def format_remaining(seconds):
        if seconds is None:
            return "Estimating time left…"
        if seconds<60:
            return f"About {seconds}s left"
        minutes=round(seconds/60)
        if minutes<60:
            return f"About {minutes}m left"
        hours,minutes=divmod(minutes,60)
        return f"About {hours}h {minutes}m left"


class SearchTimes:
    """Track concurrent inventories using bytes found on each volume."""
    def __init__(self):
        self.estimates = {}
        self.lock = threading.Lock()

    def observe(self, drive, size, used, now):
        with self.lock:
            if drive not in self.estimates:
                self.estimates[drive] = PhaseETA()
            self.estimates[drive].observe(drive, size, used if used > size else None, now)

    def finish(self, drive):
        with self.lock:
            self.estimates.pop(drive, None)

    def label(self, now):
        with self.lock:
            if not any(eta.total for eta in self.estimates.values()):
                return ""
            remaining = [eta.remaining_seconds(now) for eta in self.estimates.values()]
            return PhaseETA.format_remaining(None if None in remaining else max(remaining))


class Desk:
    workspace_type = ttk.Panedwindow
    timeline_type = Timeline
    flow_type = FolderFlowView
    enable_updates = not Path(__file__).with_name("prototype-build").is_file()
    def __init__(self,root,switch=None,allow_updates=True):
        self.root=root
        self.events=queue.Queue()
        self.history = PlanHistory()
        self.groups=[]
        self.items=[]
        self.busy=False
        self.eject_buttons={}
        self.importing=False
        self.confirming_close=False
        self.stopping=threading.Event()
        root.title("Card Desk")
        scale=1.0
        if sys.platform=="win32":
            dpi=ctypes.windll.user32.GetDpiForWindow(ctypes.c_void_p(root.winfo_id()))
            scale=(dpi or 96)/96
            root.tk.call("tk","scaling",scale*96/72)
            rowheight=max(round(20*scale),font.nametofont("TkDefaultFont").metrics("linespace")+round(4*scale))
            ttk.Style(root).configure("Treeview",rowheight=rowheight)
        def px(value):
            return round(value*scale)
        root.geometry(f"{min(px(1100),root.winfo_screenwidth())}x{min(px(900),root.winfo_screenheight()-px(80))}")
        frame=ttk.Frame(root,padding=px(20))
        frame.pack(fill="both",expand=True)
        self.prefs=switch.preferences() if switch else Preferences.load()
        locations=ttk.Frame(frame)
        locations.pack(fill="x",pady=3)
        locations.columnconfigure((0,1),weight=1,uniform="locations")
        self.card=self.location(locations,"source","Source","Photos and videos are scanned from this card or folder.")
        self.brick=self.location(locations,"destination","Destination","New shoots are copied here. The import and archive folders are checked for duplicates.")
        ttk.Button(locations,text="Settings…",command=self.edit_settings).grid(row=0,column=2,padx=(8,0))
        if switch and switch.available():
            def open_webgl():
                try:
                    switch.open(self.card.get(), self.brick.get(), self.prefs.destination_device)
                except OSError as error:
                    messagebox.showerror("Couldn’t open WebGL view", str(error), parent=root)
            other = ttk.Button(locations, text="Open WebGL view", command=open_webgl)
            other.grid(row=0, column=3, padx=(8, 0))
            attach_hint(other, "Alt + V to open the WebGL view")
            root.bind("<Alt-v>", lambda _: (other.invoke(), "break")[1])
        self.restart_requested = False
        self.updates = None
        self.status=tk.StringVar(value="Choose a source and destination, then preview.")
        self.space=tk.StringVar()
        summary=ttk.Frame(frame)
        summary.pack(fill="x",pady=6)
        capacity_label=ttk.Label(summary,textvariable=self.space,anchor="e",justify="right")
        capacity_label.pack(side="right",padx=(8,0))
        status_label=ttk.Label(summary,textvariable=self.status,width=1)
        status_label.pack(side="left",fill="x",expand=True)
        status_label.bind("<Configure>",lambda e:status_label.configure(wraplength=max(1,e.width-4)))
        self.stats=None
        self.stats_text=tk.StringVar()
        self.stats_panel=ttk.Label(frame,textvariable=self.stats_text,justify="left",padding=(8,4),relief="solid")
        self.stats_anchor=summary
        self.progress_window=None
        self.eta_text=tk.StringVar()
        self.destinations={}
        self.excluded=[]
        self.map=None
        workspace=self.workspace_type(frame,orient="vertical")
        workspace.pack(fill="both",expand=True)
        plan=ttk.Frame(workspace)
        workspace.add(plan,weight=3)
        self.scope=tk.StringVar()
        headings=ttk.Frame(plan)
        headings.pack(fill="x")
        headings.columnconfigure((0,2),weight=1,uniform="folders")
        ttk.Label(headings,text="Source folders").grid(row=0,column=0,sticky="w")
        self.folder_panel=ttk.Label(headings,text="Destination folders",anchor="e")
        self.folder_panel.grid(row=0,column=2,sticky="e")
        self.folder_flow=self.flow_type(plan,self.choose_folder,self.choose_flow,self.reset_selection)
        self.folder_flow.smooth_scrolling = self.prefs.smooth_scrolling
        map_zoom=ttk.Frame(headings)
        map_zoom.grid(row=0,column=1)
        self.map_zoom_buttons=[]
        modifier="⌘" if sys.platform=="darwin" else "Ctrl"
        for label,factor,key,hint in (("Zoom out",.5,"−","zoom out"),("Zoom in",2,"+","zoom in"),
                                      ("Reset zoom",0,"0","reset vertical zoom")):
            button=ttk.Button(map_zoom,text=label,width=len(label)+2,state="disabled",
                              command=lambda f=factor:self.folder_flow.zoom(f))
            button.pack(side="left",padx=1)
            self.folder_flow.bind_zoom_keys(button)
            attach_hint(button,f"{modifier} + {key} to {hint}\nCtrl + wheel to zoom vertically")
            self.map_zoom_buttons.append(button)
        self.folder_flow.pack(fill="both",expand=True)
        self.timeline=self.timeline_type(workspace,self.browse_item,self.split_at,self.show_shoot)
        workspace.add(self.timeline,weight=2)
        if self.timeline.shared_actions:
            footer=self.timeline.action_bar
        else:
            footer=ttk.Frame(plan)
            footer.pack(fill="x")
        actions=ttk.Frame(footer)
        actions.pack(side="left")
        self.browse_source_btn=ttk.Button(actions,text="Browse files…",command=self.browse_source,state="disabled")
        self.browse_source_btn.pack(side="left")
        actions=ttk.Frame(footer)
        actions.pack(side="right")
        self.edit_buttons=[]
        for text,fn in (("Change folder…",self.rename),("Split shoot…",self.split),("View contents…",self.browse_destination)):
            btn=ttk.Button(actions,text=text,command=fn,state="disabled")
            btn.pack(side="left")
            self.edit_buttons.append(btn)
        bar=ttk.Frame(frame)
        bar.pack(fill="x",pady=(10,0))
        style=ttk.Style(root)
        if "Action.border" not in style.element_names():
            style.element_create("Action.border","from","clam","border")
        style.layout("Action.TButton",[("Action.border",{"sticky":"nswe","children":[
            ("Button.focus",{"sticky":"nswe","children":[("Button.padding",{"sticky":"nswe","children":[
                ("Button.label",{"sticky":"nswe"})]})]})]})])
        style.configure("Action.TButton",background="#146b65",foreground="white",padding=(12,5))
        style.map("Action.TButton",background=[("disabled","#e5e9e8"),("pressed","#104c49"),("active","#105c57")],
                  foreground=[("disabled","#586461"),("!disabled","white")])
        self.preview=ttk.Button(bar,text="Preview source",command=self.start_scan,style="Action.TButton")
        self.preview.pack(side="left")
        self.importer=ttk.Button(bar,text="Import to destination",command=self.start_copy,state="disabled",style="Action.TButton")
        self.importer.pack(side="right")
        ttk.Button(bar,text="Scan details…",command=self.details).pack(side="left",padx=6)
        ttk.Button(bar,text="Clear selection",command=self.reset_selection).pack(side="right",padx=6)
        self.bottom_hint=ttk.Label(bar,textvariable=self.scope,width=1,anchor="center")
        self.bottom_hint.pack(side="left",expand=True,fill="x")
        if self.enable_updates and allow_updates and getattr(sys,"frozen",False):
            self.updates=Updates(root,bar,self.restart_to_update,lambda:self.busy)
        self.ignored=[]
        root.after(100,self.poll)
        root.protocol("WM_DELETE_WINDOW",self.close)
        root.report_callback_exception=self.callback_error
        if root.tk.call("tk","windowingsystem")=="aqua":
            root.createcommand("tk::mac::Quit",self.close)

    def restart_to_update(self):
        if self.busy or not self.updates.ready or self.stopping.is_set():
            return
        self.restart_requested = True
        self.close()

    def close(self):
        if self.confirming_close or self.stopping.is_set():
            return
        if self.importing:
            self.confirming_close=True
            try:
                if not messagebox.askyesno("Stop import and close?",
                        "Stop importing and close Card Desk now?\n\nCompleted copies stay on the destination. Preview the card again to resume.",
                        parent=self.root,default="no"):
                    return
            finally:
                self.confirming_close=False
        self.stopping.set()
        if self.progress_window is not None:
            self.cancel_requested.set()
        self.root.withdraw()
        if self.busy:
            # Give the worker a brief chance to unwind its file and database handles.
            # A stalled device must never hold the window open.
            self.worker.join(timeout=0.5)
        self.root.destroy()

    def location(self,frame,key,label,description):
        row=ttk.Frame(frame)
        row.grid(row=0,column=0 if key=="source" else 1,sticky="ew",padx=(0,8) if key=="source" else (8,0))
        value=tk.StringVar(value=self.prefs.available_path(key))
        ttk.Label(row,text=label).pack(side="left",padx=(0,5))
        chooser=ttk.Button(row,text="Choose…",width=8,command=lambda:self.choose_location(key,value))
        field=ttk.Entry(row,textvariable=value,state="readonly",width=1)
        field.pack(side="left",expand=True,fill="x")
        chooser.pack(side="left",padx=(5,0))
        attach_hint(chooser,description)
        if sys.platform in ("win32","darwin"):
            button=ttk.Button(row,text=f"Eject {key}",command=lambda:self.start_eject(key,value,chooser))
            button.pack(side="left",padx=(4,0))
            self.eject_buttons[key]=(button,value)
            value.trace_add("write",lambda *_:self.update_eject_buttons())
            self.update_eject_buttons()
            mac=sys.platform=="darwin"
            for widget in (field,chooser,button):
                widget.bind("<Command-e>" if mac else "<Control-e>",lambda _,b=button:(b.invoke(),"break")[1])
            attach_hint(button,f"{'Command' if mac else 'Ctrl'} + E to eject the entire {key} drive.")
        return value

    def update_eject_buttons(self):
        for button,value in self.eject_buttons.values():
            button.state(["disabled" if self.busy or not value.get() else "!disabled"])

    def start_eject(self,key,value,chooser):
        if self.busy or not value.get():
            return
        folder=value.get()
        if self.prefs.available_path(key)!=folder:
            value.set("")
            self.clear()
            self.status.set(f"Reconnect or choose the {key} drive.")
            return
        self.busy=True
        self.eta=PhaseETA()
        self.update_eject_buttons()
        self.search_times = SearchTimes()
        self.preview.state(["disabled"])
        self.importer.state(["disabled"])
        self.status.set(f"Ejecting {key} drive…")
        def worker():
            try:
                eject_drive(folder)
                error=""
            except Exception as exc:
                error=str(exc) or "The drive could not be ejected."
            self.events.put(("eject",(key,value,chooser,error)))
        self.worker=threading.Thread(target=worker,daemon=True)
        self.worker.start()

    def choose_location(self,key,value):
        if self.busy: return False
        result=filedialog.askdirectory(title=f"Choose {key} folder",initialdir=value.get() or None,mustexist=True,parent=self.root)
        if not result: return False
        options={key:result}
        if key=="destination": options["destination_device"]=device(result)
        candidate=replace(self.prefs,**options)
        candidate.save()
        self.prefs=candidate
        value.set(result)
        self.clear()
        self.status.set("Preview the selected source and destination.")
        return True

    def locations_available(self,choose_missing=False):
        missing=[]
        for key, value in (("source",self.card),("destination",self.brick)):
            path=self.prefs.available_path(key)
            value.set(path)
            if not path and not (choose_missing and self.choose_location(key,value)):
                missing.append(key)
                break
        if missing:
            self.clear()
            self.status.set("Reconnect or choose the " + " and ".join(missing) + " folder.")
            return False
        return True

    def edit_settings(self):
        if self.busy: return
        win=tk.Toplevel(self.root)
        win.title("Settings")
        win.bind("<Escape>",lambda _:win.destroy())
        win.transient(self.root)
        win.grab_set()
        form=ttk.Frame(win,padding=14)
        form.pack(fill="both",expand=True)
        form.columnconfigure(1,weight=1)
        fields=[
            ("source_dirs","Source subfolders","One per line. Use . for the entire source."),
            ("staging","Import folder","New shoots are copied to this folder inside the destination."),
            ("archive","Archive folders","Checked for duplicates inside the destination. One per line. Optional."),
            ("media","Media file types","Separate file types with spaces, such as jpg mp4 wav."),
            ("sidecars","Companion file types","Companion files such as xmp or xml. Optional."),
            ("reserve_gib","Keep free (GiB)","Space to leave available on the destination."),
        ]
        widgets={}
        list_fields=("source_dirs","archive")
        shortcut="Command" if sys.platform=="darwin" else "Control"

        def browse(key,title):
            widget=widgets[key]
            location="source" if key=="source_dirs" else "destination"
            root=self.prefs.available_path(location)
            try:
                if not root:
                    raise ValueError(f"Choose or reconnect the {location} folder before browsing.")
                selected=filedialog.askdirectory(parent=win,title=title,initialdir=root,mustexist=True)
                if not selected:
                    return
                base=Path(root).resolve()
                path=Path(selected).resolve()
                if not path.is_relative_to(base) or (path==base and key!="source_dirs"):
                    raise ValueError(f"Choose a folder inside the {location} folder.")
                relative=path.relative_to(base).as_posix()
                if relative!=relative.strip():
                    raise ValueError("Choose a folder whose name starts and ends without spaces.")
                replace(self.prefs.layout,**{key:(relative,) if key in list_fields else relative})
                if key in list_fields:
                    current=widget.get("1.0","end-1c")
                    if relative not in (p.strip().replace("\\","/") for p in current.splitlines()):
                        separator="\n" if current and not current.endswith("\n") else ""
                        widget.insert("end-1c",separator+relative)
                        widget.see("end-1c")
                else:
                    widget.delete(0,"end")
                    widget.insert(0,relative)
            except (OSError,ValueError) as error:
                messagebox.showerror(title,str(error),parent=win)
            finally:
                widget.focus_set()

        for i,(key,title,hint) in enumerate(fields):
            row=i*2
            ttk.Label(form,text=title).grid(row=row,column=0,sticky="nw",padx=(0,12))
            value=getattr(self.prefs.layout,key)
            if key in list_fields:
                widget=tk.Text(form,width=48,height=5 if key=="source_dirs" else 2,wrap="none",tabstyle="wordprocessor")
                widget.bind("<Tab>",lambda e:(e.widget.tk_focusNext().focus_set(),"break")[1])
                widget.bind("<Shift-Tab>",lambda e:(e.widget.tk_focusPrev().focus_set(),"break")[1])
                widget.insert("1.0","\n".join(value))
            else:
                widget=ttk.Entry(form,width=48)
                widget.insert(0," ".join(value) if key in ("media","sidecars") else str(value))
            widget.grid(row=row,column=1,sticky="ew")
            if key in (*list_fields,"staging"):
                action={"source_dirs":"Add source subfolder","archive":"Add archive folder",
                        "staging":"Choose import folder"}[key]
                command=lambda k=key,t=action:browse(k,t)
                button=ttk.Button(form,text=action+"…",command=command)
                button.grid(row=row,column=2,sticky="nw",padx=(8,0))
                widget.bind(f"<{shortcut}-o>",lambda _,cmd=command:(cmd(),"break")[1])
                hint+=f" {'Cmd' if shortcut=='Command' else 'Ctrl'} + O to browse."
            ttk.Label(form,text=hint,wraplength=360).grid(row=row+1,column=1,sticky="w",pady=(1,8))
            widgets[key]=widget

        partial=tk.BooleanVar(win,value=self.prefs.import_what_fits)
        ttk.Checkbutton(form,text="Import what fits when space is low",variable=partial).grid(
            row=len(fields)*2,column=1,sticky="w",pady=(0,8))
        thumbnails=tk.BooleanVar(win,value=self.prefs.shoot_thumbnails)
        if self.timeline.supports_thumbnails:
            ttk.Checkbutton(form,text="Show photo thumbnails on shoots",variable=thumbnails).grid(
                row=len(fields)*2+1,column=1,sticky="w",pady=(0,8))

        smooth=tk.BooleanVar(win,value=self.prefs.smooth_scrolling)
        smooth_button=ttk.Checkbutton(form,text="Smooth scrolling",variable=smooth,underline=0)
        smooth_button.grid(row=len(fields)*2+2,column=1,sticky="w",pady=(0,8))
        win.bind("<Alt-s>",lambda _:smooth_button.invoke())
        statistics=tk.BooleanVar(win,value=self.prefs.scan_statistics)
        stats_button=ttk.Checkbutton(form,text="Show scan statistics",variable=statistics)
        stats_button.grid(row=len(fields)*2+3,column=1,sticky="w")
        attach_hint(stats_button,"Alt + G to toggle scan statistics")
        def toggle_stats(_):
            stats_button.focus_set()
            stats_button.invoke()
            return "break"
        win.bind("<Alt-g>",toggle_stats)

        def save():
            values={k:w.get().strip() for k,w in widgets.items() if k not in list_fields}
            for key in list_fields:
                lines=widgets[key].get("1.0","end").splitlines()
                values[key]=tuple(s.strip().replace("\\","/") for s in lines if s.strip())
            values["staging"]=values["staging"].replace("\\","/")
            for key in ("media","sidecars"):
                values[key]=tuple(e.lower().lstrip(".") for e in values[key].split())
            try:
                values["reserve_gib"]=int(values["reserve_gib"])
                candidate=replace(self.prefs,layout=Layout(**values),import_what_fits=partial.get(),
                                  shoot_thumbnails=thumbnails.get(),smooth_scrolling=smooth.get(),scan_statistics=statistics.get())
                candidate.save()
            except (OSError,ValueError) as error:
                messagebox.showerror("Settings",str(error),parent=win)
                return
            rescan=candidate.layout != self.prefs.layout
            self.prefs=candidate
            self.show_scan_stats()
            self.folder_flow.smooth_scrolling=candidate.smooth_scrolling
            if rescan:
                self.clear()
                self.status.set("Settings saved. Preview the source to apply them.")
            else:
                self.capacity()
                self.timeline.draw()
            win.destroy()
        buttons=ttk.Frame(form)
        buttons.grid(row=len(fields)*2+4,columnspan=3,sticky="ew")
        ttk.Button(buttons,text="Clear cache",command=self.forget_checksums).pack(side="left")
        ttk.Button(buttons,text="Error reports…",command=self.open_reports).pack(side="left",padx=4)
        ttk.Button(buttons,text="Save settings",command=save).pack(side="right")
        ttk.Button(buttons,text="Cancel",command=win.destroy).pack(side="right",padx=4)
        widgets["source_dirs"].focus_set()

    def open_reports(self):
        try:
            folder=report_folder()
            folder.mkdir(parents=True,exist_ok=True)
            open_local(folder)
        except OSError as error:
            messagebox.showerror("Could not open reports",str(error),parent=self.root)

    def callback_error(self,kind,error,tb):
        if not self.stopping.is_set():
            self.show_report(record_error(error.with_traceback(tb),"Interface",
                             card=self.card.get(),library=self.brick.get()))

    def show_report(self,report):
        summary,path=report
        if path is None:
            messagebox.showerror("Card Desk",summary,parent=self.root)
        elif messagebox.askyesno("Card Desk error",f"{summary}\n\nSaved report: {path}\n\nOpen the report?",
                                 icon="error",parent=self.root,default="no"):
            try:
                open_local(path)
            except OSError as error:
                messagebox.showerror("Could not open report",f"{path}\n{error}",parent=self.root)

    def forget_checksums(self):
        if self.busy: return
        try:
            clear_cache()
        except (OSError, sqlite3.Error) as error:
            messagebox.showerror("Could not clear cache",str(error),parent=self.root)
            return
        self.clear()
        self.status.set("Cache cleared. The next scan may take longer.")

    def show_scan_stats(self):
        if self.stats and self.prefs.scan_statistics:
            self.stats_text.set(self.stats.text())
            self.stats_panel.pack(after=self.stats_anchor,anchor="w")
        else:
            self.stats_panel.pack_forget()

    def clear(self):
        self.stats=None
        self.show_scan_stats()
        self.history = PlanHistory()
        self.groups=[]
        self.items=[]
        self.ignored=[]
        self.destinations={}
        self.excluded=[]
        self.folder_panel.configure(text="Destination folders")
        self.space.set("")
        self.refresh()
        self.importer.config(state="disabled")

    def run(self,fn,done,importing=False):
        self.busy=True
        self.update_eject_buttons()
        card,library=self.card.get(),self.brick.get()
        self.eta=PhaseETA()
        self.search_times = SearchTimes()
        self.importing=importing
        self.preview.config(state="disabled")
        self.importer.config(state="disabled")
        win=self.progress_window=tk.Toplevel(self.root)
        win.title("Import to destination" if importing else "Preview source")
        win.transient(self.root)
        panel=ttk.Frame(win,padding=16)
        panel.pack(fill="both",expand=True)
        self.status.set("Starting import…" if importing else "Scanning source…")
        self.eta_text.set("")
        ttk.Label(panel,textvariable=self.status,wraplength=420).pack(anchor="w")
        self.meter=ttk.Progressbar(panel,maximum=100,length=420,mode="indeterminate")
        self.meter.pack(fill="x",pady=8)
        self.meter.start(24)
        if self.stats and not importing:
            ttk.Label(panel,textvariable=self.stats_text,justify="left").pack(anchor="w",pady=(0,8))
        ttk.Label(panel,textvariable=self.eta_text,justify="left").pack(side="left")
        cancel_requested=self.cancel_requested=threading.Event()
        action="import" if importing else "preview"
        def cancel(*_):
            cancel_requested.set()
            self.status.set(f"Cancelling {action}…")
            cancel_button.state(["disabled"])
            self.background_cancel.state(["disabled"])
            return "break"
        self.background_cancel=ttk.Button(self.preview.master,text=f"Cancel {action}",command=cancel)
        attach_hint(self.background_cancel,f"Esc to cancel {action}")
        self.background_cancel.bind("<Escape>",cancel,add=True)
        def background(*_):
            win.grab_release()
            win.withdraw()
            self.background_cancel.pack(side="left",before=self.preview)
            self.background_cancel.focus_set()
        hide=ttk.Button(panel,text="Run in background",command=background)
        hide.pack(side="right")
        cancel_button=ttk.Button(panel,text=f"Cancel {action}",command=cancel)
        cancel_button.pack(side="right",padx=4)
        attach_hint(cancel_button,f"Esc to cancel {action}")
        win.protocol("WM_DELETE_WINDOW",background)
        win.bind("<Escape>",cancel)
        win.update_idletasks()
        win.geometry(f"+{max(0,self.root.winfo_rootx()+(self.root.winfo_width()-win.winfo_width())//2)}"
                     f"+{max(0,self.root.winfo_rooty()+(self.root.winfo_height()-win.winfo_height())//2)}")
        win.grab_set()
        hide.focus_set()
        def worker():
            last=0
            previous=None
            latest=""
            def check():
                if cancel_requested.is_set():
                    raise CancelledError()
            def report(label,completed,total):
                nonlocal last,previous,latest
                latest=label
                check()
                now=time.monotonic()
                phase=label.split(" · ")[0] if total is None else label.split(" ")[0]
                if phase!=previous or now-last>=0.1:
                    self.events.put(("progress",(label,completed,total,phase,now)))
                    previous,last=phase,now
            try:
                check()
                result=fn(report,check)
                self.events.put(("done",(done,result)))
            except CancelledError:
                self.events.put(("cancelled",action))
            except Exception as error:
                if not self.stopping.is_set():
                    details=record_error(error,"Import" if importing else "Preview",
                                         card=card,library=library,progress=latest)
                    self.events.put(("error",details))
        self.worker=threading.Thread(target=worker,daemon=True)
        self.worker.start()

    def poll(self):
        if self.stopping.is_set():
            return
        if self.confirming_close:
            self.root.after(120,self.poll)
            return
        while not self.events.empty():
            kind,data=self.events.get()
            if kind=="progress":
                if self.cancel_requested.is_set():
                    continue
                label,n,total,phase,observed=data
                self.eta.observe(phase,n,total,observed)
                self.status.set(label)
                if total is None:
                    if str(self.meter["mode"])!="indeterminate":
                        self.meter.config(mode="indeterminate")
                        self.meter.start(24)
                else:
                    self.meter.stop()
                    self.meter.config(mode="determinate",value=100*n/max(1,total))
            elif kind=="eject":
                key,value,chooser,error=data
                self.busy=False
                self.preview.state(["!disabled"])
                if error:
                    self.capacity()
                    self.status.set(f"Couldn’t eject {key}. {error}")
                else:
                    value.set("")
                    for other,(button,location) in self.eject_buttons.items():
                        if location.get() and not self.prefs.available_path(other):
                            location.set("")
                    self.clear()
                    self.status.set(f"{key.capitalize()} drive ejected. Safe to unplug.")
                self.update_eject_buttons()
                chooser.focus_set()
            else:
                self.busy=False
                self.update_eject_buttons()
                self.importing=False
                self.meter.stop()
                self.progress_window.destroy()
                self.progress_window=None
                self.background_cancel.destroy()
                self.preview.config(state="normal")
                if kind=="cancelled":
                    self.clear()
                    self.status.set("Import cancelled. Preview again to resume from verified files."
                                    if data=="import" else "Preview cancelled.")
                    self.preview.focus_set()
                elif kind=="error":
                    self.clear()
                    self.status.set("Stopped. Preview again to resume from verified files.")
                    self.show_report(data)
                else:
                    fn,result=data
                    fn(result)
        if self.stats and self.busy and not self.importing:
            self.stats_text.set(self.stats.text())
        now = time.monotonic()
        self.eta_text.set((self.search_times.label(now) or self.eta.label(now)) if self.busy else "")
        self.root.after(120,self.poll)

    def start_scan(self):
        if self.busy: return
        if not self.locations_available(choose_missing=True):
            return
        self.clear()
        card,brick=Path(self.card.get()),Path(self.brick.get())
        layout=self.prefs.layout
        self.stats=ScanStats(card,brick) if self.prefs.scan_statistics else None
        self.show_scan_stats()
        def preview(update,check):
            counts={}
            items,ignored=scan(card,brick,update,layout,counts,check=check,search_times=self.search_times,stats=self.stats)
            root=card.resolve()
            excluded=outside_scan(root,roots(root,layout))
            destinations={n:counts.get(n,0) for n in folder_list(inside(brick,layout.staging))}
            check()
            return items,ignored,excluded,destinations
        self.run(preview,self.scanned)

    def scanned(self,result):
        self.show_scan_stats()
        self.items,self.ignored,self.excluded,self.destinations=result
        self.history = PlanHistory()
        self.groups = shoot_groups(self.items, self.destinations)
        stage=inside(Path(self.brick.get()),self.prefs.layout.staging)
        self.folder_panel.configure(text=str(stage))
        self.refresh()
        matched=sum(bool(i.match) for i in self.items)
        self.status.set(f"{len(self.items)-matched:,} new  ·  {matched:,} already imported or found  ·  {len(self.ignored)} unsupported")
        self.capacity()

    def capacity(self):
        if self.busy or not self.items:
            return
        text, enabled = import_capacity(self.brick.get(), self.groups, self.prefs)
        self.space.set(text)
        self.importer.config(state="normal" if enabled else "disabled")

    def refresh(self):
        root=Path(self.card.get()).resolve() if self.items or self.ignored else Path(".")
        self.map=FolderMap(root,self.items,self.groups,self.ignored,self.excluded,self.destinations,
                           self.prefs.layout.staging)
        m=self.map
        self.timeline.load(self.items,self.groups,root,reset=self.timeline.items is not self.items)
        self.folder_flow.load(m)
        for button in self.map_zoom_buttons:
            button.configure(state="normal" if self.folder_flow.nodes else "disabled")
        self.update_selection()

    def choose_flow(self,folder,name,kind):
        if self.busy: return
        self.map.source,self.map.destination,self.map.band=folder,name,kind
        self.update_selection()

    def choose_folder(self,side,key):
        if self.busy: return
        self.map.choose(side,key)
        self.update_selection()

    def reset_selection(self):
        if self.map:
            self.map.source=self.map.destination=self.map.band=None
            self.update_selection()

    def update_selection(self):
        m=self.map
        s,d=m.source,m.destination
        self.folder_flow.highlight()
        caption=m.caption()
        if d and s is None:
            group=next((g for n,g in self.groups if n==d),None)
            if group:
                caption+=f" · {group[0].when:%b %d %H:%M} – {group[-1].when:%b %d %H:%M} · {sum(x.size for x in group)/2**30:.2f} GiB"
        self.scope.set(caption if s is not None or d is not None else "")
        self.timeline.highlight(m.paths())
        self.browse_source_btn.configure(state="normal" if s in m.rows else "disabled")
        editable = bool(m.incoming[d]) and m.band in (None,"copy") and (s is None or d in m.flows.get(s, {}))
        for btn,enabled in zip(self.edit_buttons,(editable,editable,d is not None)):
            btn.configure(state="normal" if enabled else "disabled")

    def select_group(self,index):
        self.map.source=self.map.band=None
        self.map.destination=self.groups[index][0]
        self.update_selection()
        self.folder_flow.reveal("destination",self.map.destination)

    def browse_source(self):
        if self.busy or self.map.source is None: return
        m=self.map
        rows=m.rows.get(m.source,[])
        if m.destination or m.band:
            paths=m.paths()
            rows=[(p,status) for p,status in rows if p in paths]
        FileBrowser(self.root,str(m.source),rows)

    def browse_item(self,item):
        if self.busy: return
        name=self.timeline.groups.get(item.path)
        group=next((g for n,g in self.groups if n==name),None)
        rows=group if group is not None else [x for x in self.items if x.match and x.when.date()==item.when.date()]
        FileBrowser(self.root,name or "Already found",[(x.path,str(x.when)) for x in rows],selected=item.path)

    def split_at(self,item):
        if self.busy: return
        for i,(_,group) in enumerate(self.groups):
            if item in group:
                self.select_group(i)
                self.split(group.index(item))
                return
        self.status.set("Select a file marked for import to split a shoot.")

    def show_shoot(self,item):
        if self.busy: return
        for i,(name,_) in enumerate(self.groups):
            if name==self.timeline.groups.get(item.path):
                self.select_group(i)
                self.folder_flow.nodes["destination",name][0].focus_set()
                return
        self.status.set("This file was already found. See Source folders for its details.")

    def browse_destination(self):
        name=self.map.destination if self.map else None
        if self.busy or name is None: return
        if name in self.destinations:
            folder=inside(Path(self.brick.get()),self.prefs.layout.staging)
            FileBrowser(self.root,name,folder=inside(folder,name))
        else:
            rows=[(x.path,"To import") for n,g in self.groups if n==name for x in g]
            FileBrowser(self.root,name,rows)

    def assign(self,i,name):
        merge_groups(self.groups,i,name)
        self.refresh()
        self.select_group(next(j for j,(n,_) in enumerate(self.groups) if n==name))

    def selected(self):
        if self.busy or not self.map: return None
        return next((i for i,(n,_) in enumerate(self.groups) if n==self.map.destination),None)

    def rename(self):
        i=self.selected()
        if i is None: return
        name,g=self.groups[i]
        win=tk.Toplevel(self.root)
        win.title("Change destination folder")
        win.transient(self.root)
        win.grab_set()
        subset=[x for x in g if self.map.source is None or x.path.parent==self.map.root/self.map.source]
        ttk.Label(win,text=f"Choose a folder for {len(subset):,} files from {name}.").pack(padx=18,pady=8)
        choices=self.map.destinations
        field=ttk.Combobox(win,values=choices,width=54)
        field.set(name)
        field.pack(padx=18,pady=6)
        field.focus_set()
        field.icursor("end")
        field.selection_range(0,"end")
        def save(*_):
            try: new=folder_name(field.get())
            except ValueError as error:
                messagebox.showerror("Folder name",str(error),parent=win)
                return
            if new!=name:
                self.history.record(self.groups,name)
                if len(subset)!=len(g):
                    moved={x.path for x in subset}
                    self.groups[i]=(name,[x for x in g if x.path not in moved])
                    self.groups.insert(i+1,(new,subset))
                    self.assign(i+1,new)
                else:
                    self.assign(i,new)
            win.destroy()
            self.folder_flow.nodes["destination",new][0].focus_set()
        win.bind("<Escape>",lambda _:win.destroy())
        field.bind("<Return>",save)
        def browse():
            viewer=FileBrowser(win,name,[(x.path,str(x.when)) for x in subset])
            viewer.win.grab_set()
            win.wait_window(viewer.win)
            win.grab_set()
        ttk.Button(win,text="Browse shoot files…",command=browse).pack(pady=4)
        ttk.Button(win,text="Apply to selected files",command=save).pack(pady=10)

    def split(self,at=None):
        i=self.selected()
        if i is None: return
        name,g=self.groups[i]
        win=tk.Toplevel(self.root)
        win.title(f"Split shoot · {name} ({len(g):,} files)")
        win.transient(self.root)
        win.grab_set()
        box=tk.Listbox(win,width=80,height=24,exportselection=False)
        scroll=ttk.Scrollbar(win,command=box.yview)
        scroll.pack(side="right",fill="y")
        box.config(yscrollcommand=scroll.set)
        box.pack(fill="both",expand=True)
        for x in g:
            box.insert("end",f"{x.when:%H:%M:%S}     {x.path.parent.name} / {x.path.name}     {x.clock}")
        if len(g)>1:
            largest=at if at is not None else max(range(1,len(g)),key=lambda j:g[j].when-g[j-1].when)
            box.selection_set(largest)
            box.see(largest)
        def apply():
            s=box.curselection()
            if not s or s[0]==0:
                messagebox.showinfo("Split shoot","Choose a file after the first file.",parent=win)
                return
            k=s[0]
            new=simpledialog.askstring("Second shoot","Folder for the second shoot",initialvalue=g[k].when.date().isoformat()+"-",parent=win)
            if new is None: return
            try: new=folder_name(new)
            except ValueError as error:
                messagebox.showerror("Folder name",str(error),parent=win)
                return
            if new==name:
                messagebox.showinfo("Second shoot","Choose a different folder for the second shoot.",parent=win)
                return
            self.groups[i:i+1]=[(name,g[:k]),(new,g[k:])]
            self.assign(i+1,new)
            win.destroy()
            self.folder_flow.nodes["destination",new][0].focus_set()
        box.focus_set()
        win.bind("<Escape>",lambda _:win.destroy())
        def preview():
            selection=box.curselection()
            selected=g[selection[0]].path if selection else g[0].path
            viewer=FileBrowser(win,name,[(x.path,str(x.when)) for x in g],selected=selected)
            viewer.win.grab_set()
            win.wait_window(viewer.win)
            win.grab_set()
        ttk.Button(win,text="Preview selected file…",command=preview).pack()
        ttk.Button(win,text="Start second shoot at selected file…",command=apply).pack(pady=8)

    def details(self):
        if self.busy or not (self.items or self.ignored): return
        win=tk.Toplevel(self.root)
        win.title("Scan details")
        view=tk.Text(win,width=110,height=32,wrap="none")
        view.pack(fill="both",expand=True)
        for x in self.items:
            view.insert("end",f"{x.when}  {x.clock}  {x.path.name}  ·  {x.match or 'new'}\n")
        for p in self.ignored: view.insert("end",f"Unhandled  ·  {p}\n")
        view.config(state="disabled")

    def start_copy(self):
        if self.busy or not self.locations_available(): return
        brick=Path(self.brick.get())
        partial=self.prefs.import_what_fits
        self.run(lambda update,check:ingest(brick,self.items,self.groups,update,partial,self.prefs.layout,check),self.finished,importing=True)

    def finished(self,result):
        count,skipped=result
        self.clear()
        if skipped:
            self.status.set(f"{count:,} files checked · {skipped:,} skipped for lack of space. Free space and preview this card again.")
        else:
            self.status.set(f"{count:,} files verified. Insert the next card and choose Preview source.")


class CardDesk(Desk):
    workspace_type = TimelinePanes
    timeline_type = CaptureTimeline
    flow_type = FilmstripFlow

    def __init__(self, root, switch=None, allow_updates=True):
        super().__init__(root, switch, allow_updates)
        self.editor = ShootEditor(self)
        self.rename_key = "Return" if root.tk.call("tk","windowingsystem")=="aqua" else "F2"
        self.timeline.desk = self
        self.timeline.flow = self.folder_flow
        self.folder_flow.timeline = self.timeline
        bind_context_menu(self.timeline.plot,self.timeline_menu)
        bind_context_menu(self.folder_flow.canvas,self.map_menu)
        self.timeline.plan_button.configure(state="disabled")
        self.browse_source_btn.configure(command=self.browse_selection)
        self.edit_buttons[1].configure(text="Split shoot",command=self.split_selection)
        t=self.timeline
        t.plot.bind(f"<{self.rename_key}>",self.timeline_rename)
        self.folder_flow.canvas.bind(f"<{self.rename_key}>",lambda _: self.rename_shoot())
        t.action_bar.pack_forget()
        for button,label in ((t.zoom_buttons["Zoom in"],"+"),(t.zoom_buttons["Zoom out"],"−"),
                             (t.file_steps[0],"‹"),(t.file_steps[1],"›")):
            button.configure(text=label,width=3)
        t.zoom_selection.pack_forget()
        menu_button=ttk.Menubutton(t.toolbar,text="Shoot actions")
        menu_button.pack(side="right",padx=3)
        toggle = "⌘" if sys.platform=="darwin" else "Ctrl"
        attach_hint(menu_button,f"Shift-click to select a range. {toggle}-click to select individual shoots.")
        self.browse_source_btn.configure(text="Browse source files…")
        self.edit_buttons[2].configure(text="Browse destination folder…")
        self.action_menu=self.review_menu(menu_button,"timeline",include_actions=True)
        menu_button.configure(menu=self.action_menu)
        self.merge_button = ttk.Button(t.toolbar,text="Merge shoots",command=lambda:self.editor.start("merge"),state="disabled")
        self.history_buttons = []
        mod = "Command" if sys.platform=="darwin" else "Control"
        mod_label = "⌘" if sys.platform=="darwin" else "Ctrl"
        for redo,icon,label,key in ((False,"↶","undo","z"),(True,"↷","redo","Shift-Z")):
            cmd = lambda r=redo:self.restore_edit(r)
            button = ttk.Button(self.bottom_hint.master,text=icon,width=3,command=cmd,state="disabled")
            button.pack(side="right",before=self.bottom_hint)
            self.history_buttons.append(button)
            attach_hint(button,f"{mod_label} + {'Shift + Z' if redo else 'Z'} to {label}")
            def history_key(event,action=cmd):
                in_review = str(event.widget).startswith(str(t.master)+".")
                if in_review or event.widget in self.history_buttons:
                    action()
                    return "break"
            self.root.bind(f"<{mod}-{key}>",history_key,add="+")
            if redo and sys.platform!="darwin":
                self.root.bind("<Control-y>",history_key,add="+")
        for widget in (t.plot,menu_button,self.folder_flow.canvas):
            widget.bind("<Alt-m>",lambda _:self.merge_button.invoke())
            widget.bind("<Alt-s>",lambda _:self.edit_buttons[1].invoke())
        self.timeline_background=self.review_menu(t.plot,"timeline",include_actions=False)
        self.map_actions=self.review_menu(self.folder_flow,"map",include_actions=True)
        self.map_background=self.review_menu(self.folder_flow,"map",include_actions=False)
        def review_hint(*_):
            value=t.caption if t.selected or t.hot or not self.scope.get() else self.scope
            self.bottom_hint.configure(textvariable=value)
        t.caption.trace_add("write",review_hint)
        self.scope.trace_add("write",review_hint)
        review_hint()
        self.minimum_binding = self.timeline.master.bind("<Configure>",self.set_window_minimum,add=True)

    def review_menu(self,parent,pane,include_actions):
        menu=tk.Menu(parent,tearoff=False)
        def populate():
            menu.delete(0,"end")
            def add_button(button,label=None):
                menu.add_command(label=label or button.cget("text"),command=button.invoke,
                                 accelerator=({self.merge_button:"Alt + M",
                                               self.edit_buttons[1]:"Alt + S"}.get(button,"")),
                                 state="disabled" if self.busy or button.instate(["disabled"]) else "normal")
            t=self.timeline
            if include_actions:
                menu.add_command(label="Rename shoot…",accelerator=self.rename_key,command=self.rename_shoot,
                                 state="normal" if self.can_rename_shoot() else "disabled")
                for button in (self.browse_source_btn,self.edit_buttons[0],self.edit_buttons[1],self.merge_button):
                    add_button(button)
                if self.map and self.map.destination in self.destinations:
                    add_button(self.edit_buttons[2])
                if pane=="timeline":
                    add_button(t.plan_button)
                menu.add_separator()
            if pane=="timeline":
                add_button(t.zoom_selection)
                for label,button in t.zoom_buttons.items():
                    add_button(button,label)
            else:
                flow=self.folder_flow
                menu.add_command(label="Zoom to selection",command=flow.fit_selection,
                                 state="normal" if not self.busy and flow.selection_extents() else "disabled")
                for button in self.map_zoom_buttons:
                    add_button(button)
        menu.configure(postcommand=populate)
        return menu

    def can_rename_shoot(self):
        return (self.map and not self.busy and not self.editor.mode and len(self.editor.selected)<=1
                and not self.edit_buttons[0].instate(["disabled"]))

    def rename_shoot(self):
        if not self.can_rename_shoot():
            return "break"
        i = self.selected()
        name = self.groups[i][0]
        proposed = name
        while True:
            proposed = simpledialog.askstring("Rename shoot","Shoot name",initialvalue=proposed,parent=self.root)
            if proposed is None:
                return "break"
            try:
                new = folder_name(proposed)
                if new==name:
                    return "break"
                self.map.check_rename(name,new)
            except ValueError as error:
                messagebox.showerror("Rename shoot",str(error),parent=self.root)
                continue
            self.history.record(self.groups,name)
            self.assign(i,new)
            self.folder_flow.nodes["destination",new][0].focus_set()
            return "break"

    def timeline_rename(self,event):
        t = self.timeline
        if t.selected and not self.editor.mode and len(self.editor.selected)<=1 and self.map.incoming[self.map.destination]:
            self.rename_shoot()
        elif event.keysym=="Return":
            t.action(t.inspect)
        return "break"

    def timeline_menu(self,event):
        if self.busy:
            return "break"
        t=self.timeline
        if self.editor.mode:
            self.editor.cancel()
            return "break"
        selected=bool(t.selected)
        if event.type != tk.EventType.KeyPress:
            selected=False
            if t.layer.get() in t.shoot_views:
                hit=t.hit(event)
                if hit:
                    if t.routes[hit[2][0]][1] not in self.editor.selected:
                        t.select_file(t.pointed_file(event,hit[1]))
                    selected=True
            elif t.ranges:
                row=int(t.plot.canvasy(event.y)//t.row_height)
                left,right=t.bounds
                points=t.ranges.get(row,())
                if points and left<=event.x<=right:
                    x,i=min(((left+(right-left)*offset/t.width,i) for offset,i in points),
                            key=lambda point:abs(point[0]-event.x))
                    if abs(x-event.x)<=7:
                        t.select_file(i)
                        selected=True
        return self.post_review_menu(event,self.action_menu if selected else self.timeline_background)

    def map_menu(self,event,target=None):
        if self.editor.mode:
            self.editor.cancel()
            return "break"
        if self.busy:
            return "break"
        flow=self.folder_flow
        if target is None and event.type != tk.EventType.KeyPress:
            target=flow.hit_targets.get(flow.hit_item(event))
        if target and not (target[1] in self.editor.selected and (target[0]=="destination" or len(target)==3 and target[2]=="copy")):
            if len(target)==3:
                self.choose_flow(*target)
            else:
                side,key=target
                self.choose_flow(key if side=="source" else None,key if side=="destination" else None,None)
        keyboard_selection = event.type == tk.EventType.KeyPress and flow.selection_extents()
        return self.post_review_menu(event,self.map_actions if target or keyboard_selection else self.map_background)

    def post_review_menu(self,event,menu):
        widget=event.widget
        widget.focus_set()
        if event.type == tk.EventType.KeyPress:
            x,y=widget.winfo_rootx()+8,widget.winfo_rooty()+8
        else:
            x,y=event.x_root,event.y_root
        menu.tk_popup(x,y)
        return "break"

    def set_window_minimum(self,event):
        # Reserve both panes' controls and two rows even at the smallest window size.
        t = self.timeline
        panes = t.master
        plan = self.folder_flow.master
        if event.height < 100 or self.root.winfo_height() < event.height:
            return
        panes.unbind("<Configure>",self.minimum_binding)
        outside = self.root.winfo_height()-event.height
        chrome = t.winfo_reqheight()-t.plot.winfo_reqheight()
        plan_min = plan.winfo_reqheight()-self.folder_flow.winfo_reqheight()+54
        self.root.minsize(min(self.root.winfo_screenwidth(),t.toolbar.winfo_reqwidth()+60),
                          outside+chrome+plan_min+88)

    def refresh(self):
        self.editor.reset()
        super().refresh()

    def update_selection(self):
        self.editor.reset()
        self.timeline.selected = None
        self.folder_flow.timeline_selection.clear()
        super().update_selection()
        self.update_review_actions()
        self.timeline.update_navigation()

    def update_review_actions(self):
        t = self.timeline
        paths = self.map.paths()
        self.merge_button.configure(state="normal" if len(self.groups)>1 and not self.edit_buttons[0].instate(["disabled"]) else "disabled")
        can_browse = bool(t.selected or paths)
        self.browse_source_btn.configure(state="normal" if can_browse else "disabled")
        self.timeline.plan_button.configure(state="normal" if t.selected else "disabled")
        self.edit_buttons[1].configure(state="normal" if not self.edit_buttons[0].instate(["disabled"])
                                       and len(self.editor.selected)<=1 and self.map.incoming[self.map.destination]>1 else "disabled")
        if t.selected:
            t.zoom_selection.configure(state="normal")
        for button,stack in zip(self.history_buttons,(self.history.undo,self.history.redo)):
            button.configure(state="normal" if stack and not self.busy else "disabled")

    def browse_selection(self):
        if self.busy:
            return
        if self.timeline.selected:
            self.browse_item(self.items[self.timeline.current])
        elif self.map.source is not None:
            self.browse_source()
        elif self.map.destination:
            paths = self.map.paths()
            rows = [(x.path,x.match or str(x.when)) for x in self.items if x.path in paths]
            FileBrowser(self.root,self.map.destination,rows)

    def restore_edit(self,redo=False):
        if self.busy:
            return
        snapshot = self.history.restore(self.groups,self.map.destination if self.map else None,redo)
        if snapshot:
            before = self.editor.capture_layout()
            self.groups,name = snapshot
            self.refresh()
            i = next((j for j,(n,_) in enumerate(self.groups) if n==name),None)
            if i is not None:
                self.select_group(i)
            self.editor.settle(before)
            self.timeline.plot.focus_set()

    def split_selection(self):
        self.editor.start("split")

    def browse_item(self, item):
        timeline = self.timeline
        if self.busy:
            return
        i = timeline.current
        group = timeline.membership[i]
        rows = [(self.items[j].path, self.items[j].match or str(self.items[j].when)) for j in group]
        FileBrowser(self.root,f"{timeline.group_name(i)} · {len(rows):,} files",rows,selected=item.path)

    def show_shoot(self, item):
        if self.busy:
            return
        i = self.timeline.current
        src,dest,_ = self.timeline.routes[i]
        self.timeline.select_file(i)
        node = ("destination",dest) if dest is not None else ("source",src)
        self.folder_flow.reveal(*node)
        self.folder_flow.nodes[node][0].focus_set()
        self.scope.set(" · ".join(self.timeline.group_details(self.timeline.selected,i)))


def run_classic(*, trial=False):
    if sys.platform=="win32" and not getattr(sys,"frozen",False):
        # Installed builds receive this context from the executable manifest.
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    root=tk.Tk()
    if "--smoke-test" in sys.argv:
        root.withdraw()
        CardDesk(root, allow_updates=False)
        from PIL import Image, ImageTk
        from file_browser import thumbnail
        with tempfile.TemporaryDirectory() as temp:
            sample_photo=Path(temp)/"sample.jpg"
            Image.new("RGB",(32,24)).save(sample_photo)
            assert ImageTk.PhotoImage(thumbnail(sample_photo),master=root).width()==32
        root.update_idletasks()
        if sys.platform=="win32":
            user32=ctypes.windll.user32
            user32.GetWindowDpiAwarenessContext.restype=ctypes.c_void_p
            context=user32.GetWindowDpiAwarenessContext(ctypes.c_void_p(root.winfo_id()))
            assert user32.AreDpiAwarenessContextsEqual(ctypes.c_void_p(context),ctypes.c_void_p(-4)), "Expected per-monitor DPI awareness V2"
        root.destroy()
    else:
        desk=CardDesk(root, ViewSwitch("webgl"), allow_updates=not trial)
        root.mainloop()
        if desk.updates and not (desk.busy and desk.worker.is_alive()):
            try:
                desk.updates.install_on_quit(restart=desk.restart_requested)
            except (OSError, ValueError) as error:
                messagebox.showerror("Update could not start", str(error))


if __name__ == "__main__":
    if "--webgl" in sys.argv:
        from prototypes.web_desktop import run_web
        run_web(installed=True)
    else:
        run_classic()

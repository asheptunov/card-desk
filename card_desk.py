"""Camera card intake and same-drive shoot organization."""
import ctypes
import errno
import hashlib
import os
import queue
import re
import shutil
import sqlite3
import stat
import struct
import sys
import threading
import tempfile
import time
from collections import defaultdict, deque
from concurrent.futures import Future, wait
from itertools import islice
from contextlib import closing, contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from intake_settings import Layout, display_path, expand_pattern, inside, output_path
from review import exif_labels
from comparison_cache import ComparisonCache, signature


BLOCK = (8 if os.name == "nt" else 4) * 1024 * 1024
WRITE_WORKERS = 2 if os.name == "nt" else 1
COMPARE_LIMIT = 64 * 1024 * 1024
HISTORY_BATCH = 8
DB = ".card-desk.sqlite3"
DEFAULT_LAYOUT = Layout()


def blocks(stream, read_next, activity):
    if read_next is None:
        yield from iter(lambda: stream.read(BLOCK), b"")
        return
    # One ordered reader, at most four blocks ahead per file. Always settle
    # outstanding reads before closing the file, including on cancellation.
    pending = deque()
    try:
        for _ in range(4):
            pending.append(read_next(stream.read, BLOCK))
        while pending:
            with timed(activity, "read_wait"):
                block = pending.popleft().result()
            if not block:
                break
            if len(block) == BLOCK:
                pending.append(read_next(stream.read, BLOCK))
            yield block
    finally:
        if pending:
            wait(pending)


def hash_stream(stream, advance=None, destination=None, submit=None, read_next=None, activity=None, retain=None):
    h = hashlib.sha256()
    hashing = None
    with closing(blocks(stream, read_next, activity)) as chunks:
        for block in chunks:
            if submit is None:
                h.update(block)
            else:
                # Only one SHA update may be outstanding. The immutable block is
                # safe to write while it is hashed, and the next read can overlap.
                if hashing is not None:
                    with timed(activity, "hash_wait"):
                        hashing.result()
                hashing = submit(h.update, block)
            if retain is not None:
                retain(block)
            if destination is not None:
                with activity.writing() if hasattr(activity, "writing") else nullcontext():
                    if destination.write(block) != len(block):
                        raise OSError("Incomplete write to temporary copy")
            if advance:
                advance(len(block))
    if hashing is not None:
        with timed(activity, "hash_wait"):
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


def entries(folder, check=lambda:None, exclude=(), recursive=True):
    pending=[folder]
    while pending:
        with os.scandir(pending.pop()) as listing:
            for entry in listing:
                check()
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if os.name == "nt" and entry.stat(follow_symlinks=False).st_file_attributes & 4:
                        continue  # System folders on drive roots include the recycle bin.
                    if recursive and Path(entry.path) not in exclude and not getattr(os.path, "isjunction", lambda p: False)(entry.path):
                        pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    yield entry


@contextmanager
def background_reader(workers=1, *, io_priority=False):
    # Executor pools join at interpreter exit, including on a stalled USB read.
    jobs=queue.SimpleQueue()
    stopped=threading.Event()
    def work():
        if io_priority and os.name == "nt":
            # Dedicated, short-lived I/O thread only. A denied boost is harmless.
            try:
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.GetCurrentThread.restype = ctypes.c_void_p
                above_normal = 1
                kernel.SetThreadPriority(ctypes.c_void_p(kernel.GetCurrentThread()), above_normal)
            except (AttributeError, OSError):
                pass
        while True:
            job=jobs.get()
            if job is None or stopped.is_set():
                return
            result,fn,args=job
            try:
                result.set_result(fn(*args))
            except BaseException as error:
                result.set_exception(error)
            finally:
                # An idle worker must not retain a completed file buffer.
                del job, args, result, fn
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
    with background_reader(workers) as submit:
        yield from ordered_reads(fn, paths, submit, workers * 3)


def ordered_reads(fn, paths, submit, window):
    """Queue beyond the worker count so one slow read needn't idle the pool."""
    remaining = iter(paths)
    pending = deque(submit(fn, p) for p in islice(remaining, window))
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
    resume_folder: Path = None
    resume_shoot: str = ""
    move_signature: str = ""
    comparison: str = ""


def validate_move_roots(card, brick):
    if card.stat().st_dev != brick.stat().st_dev:
        raise ValueError("Choose a destination on the same drive to move files.")


def search_roots(primary, options, recursive):
    roots = {primary:recursive}
    for path, deep in options.items():
        root = Path(path).resolve()
        roots[root] = roots.get(root,False) or deep
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"Reconnect or remove this folder: {root}")
    return {r:deep for r,deep in roots.items() if not any(roots.get(p,False) for p in r.parents)}


def scan(card, brick, progress, layout=DEFAULT_LAYOUT, existing_counts=None, first_captures=None, check=lambda:None, search_times=None, stats=None, move=False, search=None, comparison_root=None):
    card, brick = card.resolve(), brick.resolve()
    if search:
        for source in (card, *(Path(p).resolve() for p in search.sources)):
            if move:
                validate_move_roots(source, brick)
            elif brick.is_relative_to(source):
                raise ValueError("Choose a primary destination outside every source folder.")
    elif move:
        validate_move_roots(card, brick)
    elif card == brick or card in brick.parents or brick in card.parents:
        raise ValueError("Choose separate source and destination folders that do not contain one another.")
    if not card.is_dir() or not brick.is_dir():
        raise ValueError("Reconnect or choose both source and destination folders.")
    measurements = stats.measuring() if stats else nullcontext()
    with measurements, ComparisonCache(check=check, stats=stats) as cache, background_reader() as submit:
        return scan_drives(card,brick,progress,submit,cache,layout,existing_counts,first_captures,check,search_times,move,search,comparison_root)


def drive_used(path):
    try:
        return shutil.disk_usage(path).used
    except OSError:
        return 0


def file_progress(phase, done, total):
    noun = "file" if total == 1 else "files"
    return f"{phase} {done*100//total}% ({done:,} of {total:,} {noun})"


def search_status(name, count, size, used):
    files = f"{count:,} {'file' if count == 1 else 'files'} found"
    if not used:
        return f"Searching {name} · {files}", count, None
    percent = min(99, 100 * size // used)
    estimate = "<1" if size and percent == 0 else str(percent)
    return f"Searching {name} · estimated {estimate}% ({files})", percent, 100


def scan_drives(card,brick,progress,submit,cache,layout,existing_counts=None,first_captures=None,check=lambda:None,search_times=None,move=False,search=None,comparison_root=None):
    stats = cache.stats
    card_status=("Finding files",0,None)
    sources = search_roots(card, search.source_options, search.source_recursive) if search else dict.fromkeys([card] if move else roots(card, layout),True)
    def prepare_card():
        nonlocal card_status
        used = drive_used(card)
        card_status = search_status("source", 0, 0, used)
        size = 0
        files = []
        last = time.monotonic()
        if search_times:
            search_times.observe("Source", 0, used, last)
        for root, recursive in sources.items():
            for entry in entries(root,check,recursive=recursive):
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
            card_status=(file_progress("Reading dates",i,len(files)),i,len(files))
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
    stage = brick if move or search else inside(brick, layout.staging)
    index_roots = search_roots(comparison_root or brick, search.destination_options, search.destination_recursive) if search else (
        [brick] if move else [inside(brick, name) for name in layout.archive] + [stage])
    deep_sources = {root for root,deep in sources.items() if deep and (move or search)}
    shallow_sources = {root for root,deep in sources.items() if not deep}
    used_bytes = drive_used(brick)
    found_bytes = files_found = 0

    def report_search(name):
        now = time.monotonic()
        if search_times:
            search_times.observe("Destination", found_bytes, used_bytes, now)
        progress(*search_status(name, files_found, found_bytes, used_bytes))
        return now

    for root in dict.fromkeys(index_roots):
        if not search and any(parent in root.parents for parent in index_roots):
            continue
        if any(root.is_relative_to(s) for s in deep_sources):
            continue
        name = display_path(root,brick)
        last_report = report_search(name)
        if root.is_dir():
            for entry in entries(root,check,deep_sources,index_roots[root] if search else True):
                if Path(entry.path).parent in shallow_sources:
                    continue
                files_found += 1
                p=Path(entry.path)
                if existing_counts is not None and p.is_relative_to(stage):
                    relative=p.relative_to(stage)
                    if len(relative.parts)>1:
                        shoot=relative.parent.as_posix() if search else relative.parts[0]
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
    pending_moves = {}
    if (brick/DB).exists():
        # A hot journal may need SQLite's normal rollback recovery after a crash.
        mode = "rw" if (brick/(DB+"-journal")).exists() else "ro"
        with closing(sqlite3.connect((brick/DB).as_uri()+"?mode="+mode, uri=True)) as db:
            if move and db.execute("select 1 from sqlite_master where name='move_family'").fetchone():
                column = "shoot" if "shoot" in {r[1] for r in db.execute("pragma table_info(move_family)")} else "NULL"
                for path,size,stamp,sha,folder,shoot in db.execute(f"select source,size,stamp,sha,folder,{column} from move_family"):
                    pending_moves[Path(path)] = size, stamp, sha, folder, shoot
            if not move and db.execute("select 1 from sqlite_master where type='table' and name='seen'").fetchone():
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
    # Comparison workers can encounter the same destination or size together.
    # Share in-flight work, never wait for I/O while holding the index lock.
    index_lock = threading.Lock()

    def matches(item, other):
        check()
        with index_lock:
            digest = hashes.get(other)
            if digest is None:
                digest = hashes[other] = destination(cache.digest, other, 1)
            elif stats:
                stats.add(1, "reuse")
        if not item.sha:
            item.sha = cache.digest(item.path)
        return digest.result() == item.sha

    def read_prefix(other):
        check()
        start = time.monotonic_ns()
        prefix = sample(other, stats, 1)
        if stats:
            stats.add(1, "prefix_reads")
            stats.add(1, "prefix_ns", time.monotonic_ns() - start)
        return prefix

    def prefix_index(size):
        with index_lock:
            result = samples.get(size)
            if result is None:
                result = samples[size] = Future()
                owner = True
            else:
                owner = False
        if owner:
            try:
                by_prefix = defaultdict(list)
                for other, prefix in ordered_reads(read_prefix, sizes[size], destination, 24):
                    by_prefix[prefix].append(other)
                result.set_result(by_prefix)
            except BaseException as error:
                result.set_exception(error)
                raise
        return result.result()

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
        if move:
            item.move_signature = signature(stat)
        pending = pending_moves.get(p)
        if pending and pending[:2] == (item.size, item.stamp):
            folder = Path(pending[3])
            shoot = pending[4] or (folder.parts[0] if folder.parts else ".")
            in_place = any(brick.is_relative_to(root) for root in sources)
            target = brick/folder
            valid_folder = target.is_relative_to(brick) or (in_place and any(target.is_relative_to(root) for root in sources))
            if (valid_folder and target.resolve() == target and
                    (target == brick/shoot or target.parent == brick/shoot) and pending_move_matches(item, pending[2], cache)):
                item.resume_folder = folder
                item.resume_shoot = shoot if in_place else output_path(shoot)
        if item.size in history or named.get((item.size,p.name.casefold())):
            item.sha = cache.digest(p)
        candidates = sizes.get(item.size, [])
        # Size narrows candidates. Only a full content digest establishes a match.
        if not item.resume_folder and (candidates or item.size in history):
            if item.sha and item.sha in history.get(item.size, ()):
                if stats:
                    stats.add(0, "history")
                item.match = "import history"
                known = remembered_paths.get(item.sha)
                nearby = (p for p in named.get((item.size,item.path.name.casefold()), ()) if p in staged_sizes)
                for other in dict.fromkeys(([known] if known else []) + list(nearby)):
                    if matches(item, other):
                        item.match = str(display_path(other,brick))
                        break
            else:
                same_name = named.get((item.size,p.name.casefold()), ())
                for other in same_name:
                    if matches(item,other):
                        item.match = str(display_path(other,brick))
                        break
                if not item.match and len(candidates) > len(same_name):
                    # A prefix only rules candidates out. Renamed matches still
                    # require full checksums, in the original staging-first order.
                    index = prefix_index(item.size)
                    for other in index.get(sample(p,stats), ()):
                        if other.name.casefold() != p.name.casefold() and matches(item,other):
                            item.match = str(display_path(other,brick))
                            break
        return item

    early = []
    preview_time = time.monotonic() + 0.25
    # Separate pools prevent comparison workers waiting on their own queue.
    # Join them before closing the destination queue, even on cancellation.
    if files:
        progress(file_progress("Scanning",0,len(files)),0,len(files))
    with background_reader(12) as destination, closing(read_ahead(prepare_item,files)) as results:
        for i,(p,item) in enumerate(results,1):
            check()
            if i > 1:
                progress(file_progress("Scanning",i-1,len(files)),i-1,len(files))
            if item is None:
                ignored.append(str(display_path(p,card)))
                continue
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
        if move and any(not i.match for i in unit):
            for i in unit:
                i.match = ""
            continue
        if any(not i.match and i.path.suffix.lower()[1:] in layout.media for i in unit):
            for i in unit:
                if i.path.suffix.lower()[1:] in layout.sidecars:
                    i.match=""
    return sorted(items,key=lambda x:(x.when,x.path.name)), ignored


def shoot_groups(items, destinations, move_layout=None, pattern=None):
    days = defaultdict(list)
    result = defaultdict(list)
    incoming = [item for item in items if not item.match]
    units = families(incoming, move_layout) if move_layout else ([item] for item in incoming)
    for unit in units:
        resumed = next((i.resume_shoot for i in unit if getattr(i, "resume_folder", None)), None)
        if resumed:
            result[resumed].extend(unit)
        else:
            days[expand_pattern(pattern or "{date}",unit[0].when.date())].extend(unit)
    for day, group in days.items():
        existing = [] if pattern else [name for name in destinations if name == day or name.startswith(day + "-")]
        result[existing[0] if len(existing) == 1 else day].extend(group)
    return list(result.items())


def folder_name(name):
    name = name.strip()
    if (not name or len(name)>160 or re.search(r'[<>:"/\\|?*\x00-\x1f]',name)
            or name.endswith((".", " ")) or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)",name,re.I)
            or name.startswith(".")):
        raise ValueError("Enter a single folder name usable on Windows and Mac.")
    return name


def checked_read(check, activity, side=1):
    def advance(n):
        if activity:
            activity.add(side, "bytes", n)
        check()
    return advance


def identical_bytes(path, original, advance):
    """Compare every byte, including length, with the immutable source blocks."""
    with path.open("rb", buffering=0) as stream:
        buffer = bytearray()
        for block in original:
            if len(buffer) != len(block):
                buffer = bytearray(len(block))
            view = memoryview(buffer)
            while view:
                n = stream.readinto(view)
                if not n:
                    return False
                view = view[n:]
            advance(len(block))
            if buffer != block:
                return False
        return not stream.read(1)


def verify_published(target, written, verified, expected, check, activity=None, original=None):
    same_metadata = (written.st_dev == verified.st_dev and written.st_size == verified.st_size
                     and written.st_mtime_ns == verified.st_mtime_ns)
    if same_metadata and written.st_ino == verified.st_ino:
        return

    error = IOError(f"Published file changed: {target}")
    error.add_note("The source and temporary copy matched before publication.")
    for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns"):
        before, after = getattr(written, field), getattr(verified, field)
        change = " (changed)" if before != after else ""
        error.add_note(f"{field}: temporary={before}, published={after}{change}")
    error.add_note(f"Verified SHA-256: {expected}")
    # exFAT may assign a new file ID on rename. Require a stable,
    # complete reread, even if size and timestamp still match.
    exact = same_metadata and original is not None
    try:
        with timed(activity, "published_reread"):
            advance = checked_read(check, activity)
            if exact:
                matches = identical_bytes(target, original, advance)
                if not matches:
                    error.add_note("Published bytes differ from the source.")
            else:
                observed = digest(target, advance)
                matches = observed == expected
                result = "matches" if matches else "differs"
                error.add_note(f"Published SHA-256 on reread: {observed} ({result})")
    except OSError as read_error:
        label = "bytes" if exact else "SHA-256"
        error.add_note(f"Published {label} unavailable: {read_error}")
    else:
        if same_metadata and matches:
            if signature(target.stat()) == signature(verified):
                return
            error.add_note("Published file changed during reread.")
    raise error


@dataclass
class StagedCopy:
    item: Item
    pending: Path
    current: os.stat_result
    written: os.stat_result
    expected: str
    original: tuple[bytes, ...] | None = None


@contextmanager
def timed(activity, stage):
    if not hasattr(activity, "record"):
        yield
        return
    started = time.perf_counter()
    try:
        yield
    finally:
        activity.record(stage, started)


def stage_copy(item, folder, advance, submit, activity, read_next=None, retain=False):
    original = [] if retain and 0 < item.size <= COMPARE_LIMIT else None
    retained = 0

    def keep(block):
        nonlocal retained
        retained += len(block)
        if retained > item.size:
            raise IOError(f"Source grew during copy: {item.path}")
        original.append(block)

    def copied(n):
        if activity:
            activity.add(0, "bytes", n)
            activity.add(1, "written", n)
        advance(n)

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
            opened = os.fstat(src.fileno())
            with timed(activity, "copy"):
                expected = hash_stream(src, copied, dest, hash_worker,
                                       read_next if item.size > BLOCK else None, activity,
                                       keep if original is not None else None)
            if not os.path.samestat(current, opened) or signature(os.fstat(src.fileno())) != signature(opened):
                raise IOError(f"Source changed during copy: {source}")
            with timed(activity, "flush"):
                dest.flush()
                os.fsync(dest.fileno())
        after = source.stat()
        os.utime(pending, ns=(current.st_atime_ns,item.stamp))
        written = pending.stat()
        if written.st_size != item.size or signature(after) != signature(current) or (item.sha and item.sha != expected):
            raise IOError(f"Verification failed: {source}")
        return StagedCopy(item, pending, current, written, expected, tuple(original) if original is not None else None)
    except BaseException:
        pending.unlink(missing_ok=True)
        raise


def verify_pending(staged, advance, submit, activity):
    def reread(n):
        if activity:
            activity.add(1, "bytes", n)
        advance(n)

    with timed(activity, "verify"):
        if staged.original is not None:
            matches = identical_bytes(staged.pending, staged.original, reread)
        else:
            worker = submit if staged.item.size >= BLOCK else None
            matches = digest(staged.pending, reread, worker) == staged.expected
    if not matches:
        raise IOError(f"Verification failed: {staged.item.path}")


def finish_copy(staged, check, cache, activity):
    item, pending, expected = staged.item, staged.pending, staged.expected
    source, folder = item.path, pending.parent
    current, written = staged.current, staged.written
    # A worker may have completed this check before earlier files published.
    check()
    if (signature(pending.stat()) != signature(written)
            or signature(source.stat()) != signature(current)):
        raise IOError(f"Verification failed: {source}")
    with timed(activity, "publish"):
        target, created, verified = publish(pending,folder,source,expected,item.size,check,activity)
    if cache:
        cache.remember_verified(source, current, expected)
        if created:
            pending.unlink(missing_ok=True)
            verified = target.stat()
            verify_published(target, written, verified, expected, check, activity, staged.original)
        cache.remember_verified(target, verified, expected)
    return expected,target,created


def copy_verified(item, folder, advance=lambda n:None, submit=None, check=lambda:None, cache=None, activity=None):
    staged = stage_copy(item, folder, advance, submit, activity)
    try:
        verify_pending(staged, advance, submit, activity)
        return finish_copy(staged, check, cache, activity)
    finally:
        staged.pending.unlink(missing_ok=True)


def publish(pending,folder,source,expected,size,check=lambda:None,activity=None):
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
            return target,True,None
        except FileExistsError:
            if target.is_file():
                existing = target.stat()
                if (existing.st_size==size and digest(target,checked_read(check,activity))==expected
                        and signature(target.stat())==signature(existing)):
                    return target,False,existing
            n += 1


def import_capacity(brick, groups, prefs, move=False):
    if move:
        count = sum(len(group) for _, group in groups)
        return f"{count:,} to move into shoot folders in {brick}", bool(count)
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


def family_folder(folder,unit,check=lambda:None,activity=None):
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
                item.sha=item.sha or digest(item.path,checked_read(check,activity,0))
                if digest(existing,checked_read(check,activity))!=item.sha:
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


def rename_exclusive(source, target):
    """Rename on one filesystem and refuse to replace any existing path."""
    if os.name == "nt":
        os.rename(source, target)
        return
    native = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "darwin":
        result = native.renamex_np(os.fsencode(source), os.fsencode(target), 4)
    else:
        result = native.renameat2(-100, os.fsencode(source), -100, os.fsencode(target), 1)
    if result:
        code = ctypes.get_errno()
        raise OSError(code, os.strerror(code), str(target))


def move_targets(source, brick, groups, layout, extras=(), current_folders=None):
    sources = [source, *(Path(p).resolve() for p in extras)]
    targets = {}
    for name, group in groups:
        if current_folders is not None and name in current_folders:
            folder = current_folders[name]
            if folder.resolve() != folder or not any(folder.is_relative_to(s) for s in sources):
                raise ValueError(f"Source folder changed. Scan again: {folder}")
        else:
            folder = inside(brick, output_path(name))
        if current_folders is None and any(s.is_relative_to(folder) or folder.is_relative_to(s) for s in sources):
            raise ValueError(f"Choose a shoot folder outside the source: {name}")
        for item in group:
            targets[item.path] = folder
    units = list(families([i for _, group in groups for i in group], layout))
    for unit in units:
        if len({targets[i.path] for i in unit}) > 1:
            raise ValueError("Keep companion files in the same shoot before moving.")
    return targets, units


def pending_move_matches(item, token, cache):
    # Older recovery records used a SHA-256 instead of the scan signature.
    if token and token.startswith("stat:"):
        # An interrupted batch may include sets we never started. Resume
        # only when the first file of this set has actually left the source.
        prefix = "stat:" + item.move_signature + "|"
        return token.startswith(prefix) and not os.path.lexists(token[len(prefix):])
    item.sha = cache.digest(item.path)
    return item.sha == token


def move_batches(units, targets, brick, volume, db, check):
    # Persist companion destinations before the first rename. Reserve names
    # within a batch because the preceding targets don't exist on disk yet.
    ready = set()
    for start in range(0, len(units), 64):
        batch = units[start:start+64]
        reserved = set()
        plans = []
        records = []
        for unit in batch:
            check()
            folder = targets[unit[0].path]
            shoot = display_path(folder,brick).as_posix()
            dest = folder
            resume = next((i.resume_folder for i in unit if i.resume_folder and i.resume_shoot == shoot), None)
            if resume:
                dest = inside(brick, resume)
            number = 1
            while (dest.exists() and not dest.is_dir()) or any(
                    dest/i.path.name in reserved or os.path.lexists(dest/i.path.name) for i in unit):
                check()
                number += 1
                dest = inside(folder, folder_name(f"{unit[0].path.stem}-set-{number}"))
            if dest not in ready:
                if dest.resolve() != dest:
                    raise ValueError(f"Destination changed. Scan again: {dest}")
                dest.mkdir(parents=True, exist_ok=True)
                ready.add(dest)
            if dest.stat().st_dev != volume:
                raise ValueError(f"Choose a shoot folder on the source drive: {dest}")
            reserved.update(dest/i.path.name for i in unit)
            plans.append((unit, dest))
            if len(unit) > 1:
                records.extend((str(i.path), i.size, i.stamp,
                                f"stat:{i.move_signature}|{unit[0].path}",
                                str(display_path(dest,brick)), shoot) for i in unit[1:])
        if records:
            db.executemany("insert or replace into move_family values (?,?,?,?,?,?)", records)
            db.commit()
        yield from plans
        if records or any(i.resume_folder for unit in batch for i in unit):
            db.executemany("delete from move_family where source=?",
                           [(str(i.path),) for unit in batch for i in unit])
            db.commit()


def move_groups(source, brick, groups, progress, layout, check, verified, extras=(), activity=None, current_folders=None):
    source, brick = source.resolve(), brick.resolve()
    sources = [source, *(Path(p).resolve() for p in extras)]
    for root in sources:
        validate_move_roots(root, brick)
    volume = brick.stat().st_dev
    targets, units = move_targets(source, brick, groups, layout, extras, current_folders)
    count = 0
    with import_lock(brick), ComparisonCache(check=check,stats=activity) as cache, closing(sqlite3.connect(brick/DB)) as db:
        db.execute("pragma synchronous=FULL")
        db.execute("create table if not exists move_family (source text primary key,size integer,stamp integer,sha text,folder text)")
        if "shoot" not in {r[1] for r in db.execute("pragma table_info(move_family)")}:
            db.execute("alter table move_family add column shoot text")
        for unit, dest in move_batches(units, targets, brick, volume, db, check):
            check()
            prepared = []
            for item in unit:
                path = item.path
                progress(f"{file_progress('Moving',count,len(targets))} · {path.name}", count, len(targets))
                if not any(path.is_relative_to(s) for s in sources) or path.resolve() != path:
                    raise ValueError(f"Source location changed. Scan again: {path}")
                before = path.stat()
                if before.st_dev != volume or signature(before) != item.move_signature:
                    raise ValueError(f"Source changed or is on another drive. Scan again: {path}")
                prepared.append((item, dest/path.name, before))
            check()
            moved = []
            try:
                for item, target, before in prepared:
                    if signature(item.path.stat()) != signature(before) or target.parent.resolve() != dest:
                        raise ValueError("A file or folder changed. Scan again.")
                    rename_exclusive(item.path, target)
                    moved.append((item, target, before))
                    # exFAT can change the file ID on rename. Check metadata
                    # without reading the payload or claiming a verified copy.
                    after = target.lstat()
                    if (not stat.S_ISREG(after.st_mode) or after.st_dev != volume
                            or after.st_size != item.size or after.st_mtime_ns != item.stamp):
                        raise IOError(f"Moved file changed. Scan again: {target}")
            except Exception:
                for item, target, before in reversed(moved):
                    if os.path.samestat(before, target.lstat()):
                        rename_exclusive(target, item.path)
                raise
            for item, target, before in prepared:
                cache.forget_path(item.path)
                cache.forget_path(target)
                verified(item, "", display_path(target,brick), True)
                count += 1
            progress(file_progress("Moving",count,len(targets)), count, len(targets))
    return count, 0


def ingest(brick,items,groups,progress,partial=False,layout=DEFAULT_LAYOUT,check=lambda:None,verified=None, patterned=False,activity=None):
    brick = brick.resolve()
    stage = brick if patterned else inside(brick,layout.staging)
    plan = [(output_path(name), group) for name,group in groups]
    needed = sum(item.size for _,group in plan for item in group)
    if needed and needed > available(brick,layout) and not partial:
        raise IOError("There isn’t enough space for every file. Free up space or choose “Import what fits”.")
    with import_lock(brick):
        return import_plan(brick,stage,plan,items,needed,partial,progress,layout,check,verified,record_matches=not patterned,activity=activity)


def import_plan(brick,stage,plan,items,needed,partial,progress,layout,check=lambda:None,verified=None,record_matches=True,activity=None):
    stage.mkdir(parents=True,exist_ok=True)
    count = 0
    skipped = 0
    total=sum(len(g) for _,g in plan)
    processed=0
    def copy_progress(detail):
        # Publication can require another read. Reserve completion until
        # the final file has been verified and recorded.
        work = 2*needed or total-skipped
        done = min(processed,work-1) if needed else count
        percent = f" {done*100//work}%" if work else ""
        progress(f"Copying and verifying{percent} · {detail}",done,work or None)

    companions={item.path:unit for unit in families(items,layout) for item in unit}
    progress("Recording existing matches",0,None)
    with closing(sqlite3.connect(brick/DB)) as db, ComparisonCache(stats=activity) as cache:
        db.execute("pragma synchronous=FULL")
        db.execute("create table if not exists seen (sha text primary key,size integer,path text)")
        def remember(sha,item,location):
            db.execute("insert or ignore into seen values (?,?,?)",(sha,item.size,str(location)))
        for item in items:
            check()
            if record_matches and item.match:
                remember(item.sha,item,item.match)
        db.commit()
        # Three staged files bound retained source data to 192 MiB. The
        # verifier pool never publishes or writes to the history database.
        jobs = deque()
        stop = threading.Event()
        confirmed = []
        last_commit = time.monotonic()

        def commit_history():
            nonlocal last_commit
            if not confirmed:
                return
            batch = confirmed.copy()
            confirmed.clear()
            with timed(activity, "commit"):
                with db:
                    for item, sha, location, _ in batch:
                        remember(sha, item, location)
            last_commit = time.monotonic()
            if activity:
                activity.add(1, "confirmed", len(batch))
            if verified:
                for entry in batch:
                    verified(*entry)

        def checkpoint():
            if stop.is_set():
                raise InterruptedError("Import stopped")
            check()

        def write_pending(item, dest, updates):
            def copied(n):
                checkpoint()
                updates.put(n)
            checkpoint()
            return stage_copy(item, dest, copied, hash_source, activity, read, True)

        def verify_job(future, updates):
            def compared(n):
                checkpoint()
                updates.put(n)
            try:
                staged = future.result()
                checkpoint()
                verify_pending(staged, compared, None, activity)
            finally:
                updates.put(None)

        def finish():
            nonlocal count
            item, updates, future, verification = jobs[0]

            def advance(n):
                nonlocal processed
                processed += n
                copy_progress(f"File {count+1:,} of {total-skipped:,} · {item.path.name}")

            advance(0)
            with timed(activity, "stage_wait"):
                while (amount := updates.get()) is not None:
                    advance(amount)
                verification.result()
                staged = future.result()
            sha,target,created = finish_copy(staged,check,cache,activity)
            staged.pending.unlink(missing_ok=True)
            jobs.popleft()
            count += 1
            confirmed.append((item, sha, target.relative_to(brick), created))
            # Give early feedback, then amortize durable writes. A hard
            # shutdown can leave published files for the next scan to find.
            if count == 1 or len(confirmed) >= HISTORY_BATCH or time.monotonic() - last_commit >= 1:
                commit_history()

        def drain():
            while jobs:
                finish()

        # On Windows let a second file advance while the first writer waits.
        # Each owns its handle and offset. Keep a single read-ahead queue and
        # publish strictly in input order, regardless of write completion order.
        with (background_reader(WRITE_WORKERS, io_priority=True) as copy,
              background_reader() as hash_source,
              background_reader(io_priority=True) as read, background_reader(2) as verify):
            try:
                for name,group in plan:
                    folder = inside(stage,name)
                    for unit in families(group,layout):
                        check()
                        unit_size=sum(item.size for item in unit)
                        # Reserve all outstanding bytes conservatively. Recheck
                        # actual free space after draining before skipping a family.
                        reserved = sum(item.size for item, _, job, _ in jobs if not job.done())
                        if unit_size + reserved > available(brick,layout):
                            drain()
                            if unit_size > available(brick,layout):
                                if not partial:
                                    raise IOError(f"Destination free space changed. {count:,} files verified. Cull and preview again.")
                                skipped+=len(unit)
                                needed-=unit_size
                                copy_progress(f"{skipped:,} deferred for space")
                                continue
                        folder.mkdir(parents=True,exist_ok=True)
                        family = companions.get(unit[0].path,unit)
                        if len(family) > 1:
                            # Companion collision checks must see prior published names.
                            drain()
                        dest=family_folder(folder,family,check,activity)
                        for item in unit:
                            check()
                            updates = queue.SimpleQueue()
                            future = copy(write_pending, item, dest, updates)
                            jobs.append((item, updates, future, verify(verify_job, future, updates)))
                            if len(jobs) == 3:
                                finish()
                drain()
            except OSError as error:
                if error.errno==errno.ENOSPC or getattr(error,"winerror",0) in (39,112):
                    raise IOError(f"Destination ran out of space. {count:,} files verified. Free space and preview again.") from error
                raise
            finally:
                stop.set()
                # Settle readers before unlinking, even if an earlier item failed.
                try:
                    for _, _, future, verification in jobs:
                        verification.exception()
                        if future.exception() is None:
                            future.result().pending.unlink(missing_ok=True)
                finally:
                    commit_history()
        if count:
            work = 2*needed or count
            progress(file_progress("Copying and verifying",count,count),work,work)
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


if __name__ == "__main__":
    from prototypes.web_desktop import run_web
    run_web(installed=True)

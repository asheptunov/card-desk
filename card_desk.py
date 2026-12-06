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
from concurrent.futures import Future, wait
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, font, messagebox, simpledialog, ttk
from updates import Updates
from intake_settings import Layout, Preferences, device, inside
from review import Timeline, SourceFolders, folder_list, merge_groups, exif_labels, outside_scan
from file_browser import FileBrowser
from dataclasses import replace
from comparison_cache import ComparisonCache, clear_cache
from diagnostics import open_local, record_error, report_folder


BLOCK = 4 * 1024 * 1024
DB = ".card-desk.sqlite3"
DEFAULT_LAYOUT = Layout()


def digest(path, advance=None):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(BLOCK), b""):
            h.update(block)
            if advance:
                advance(len(block))
    return h.hexdigest()


def sample(path):
    with path.open("rb") as f:
        return hashlib.sha256(f.read(8192)).digest()


def date_taken(path, labels=None):
    # Sony ARW and DNG are TIFF containers. JPEG stores TIFF in EXIF APP1.
    ext = path.suffix.lower()
    if ext in {".arw", ".dng", ".nef", ".tif", ".tiff", ".jpg", ".jpeg", ".cr2"}:
        with path.open("rb") as f:
            data = f.read(128 * 1024)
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
                m = re.search(rb'<CreationDate\b[^>]*\bvalue="(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)', f.read(65536))
            if m:
                try:
                    return datetime.fromisoformat(m[1].decode()), "Sony XML"
                except ValueError:
                    pass
    return datetime.fromtimestamp(path.stat().st_mtime), "file time"


def entries(folder):
    pending=[folder]
    while pending:
        with os.scandir(pending.pop()) as listing:
            for entry in listing:
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                if entry.is_dir(follow_symlinks=False):
                    pending.append(entry.path)
                elif entry.is_file(follow_symlinks=False):
                    yield entry


@contextmanager
def background_reader():
    # Executor pools join at interpreter exit, including on a stalled USB read.
    jobs=queue.SimpleQueue()
    def work():
        while True:
            job=jobs.get()
            if job is None:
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
    threading.Thread(target=work,daemon=True).start()
    try:
        yield submit
    finally:
        jobs.put(None)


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
        raise ValueError("No configured source folders found. Choose another source or open Settings.")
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


def scan(card, brick, progress, layout=DEFAULT_LAYOUT):
    card, brick = card.resolve(), brick.resolve()
    if card == brick or card in brick.parents or brick in card.parents:
        raise ValueError("Choose separate source and destination folders that do not contain one another.")
    if not card.is_dir() or not brick.is_dir():
        raise ValueError("Reconnect or choose both source and destination folders.")
    with ComparisonCache() as cache, background_reader() as submit:
        return scan_drives(card,brick,progress,submit,cache,layout)


def scan_drives(card,brick,progress,submit,cache,layout):
    card_status=("Finding files",0,None)
    def prepare_card():
        nonlocal card_status
        files=sorted(Path(e.path) for r in roots(card,layout) for e in entries(r))
        media_times={}
        for i,p in enumerate(files,1):
            card_status=(f"Reading dates {(i-1)*100//len(files)}% ({i-1:,} of {len(files):,} files)",i-1,len(files))
            if p.suffix.lower()[1:] in layout.media:
                labels={}
                media_times[p]=(*date_taken(p,labels),labels)
                media_times[(p.parent,p.stem.lower())]=media_times[p]
        card_status=("File dates read",len(files),len(files))
        return files,media_times
    metadata=submit(prepare_card)
    sizes = defaultdict(list)
    history = defaultdict(set)
    ignored = []
    index_roots = [inside(brick, n) for n in (layout.archive, layout.staging) if n]
    for root in dict.fromkeys(index_roots):
        if any(parent in root.parents for parent in index_roots):
            continue
        name = root.relative_to(brick)
        progress(f"Searching {name}",0,None)
        if root.is_dir():
            for i,entry in enumerate(entries(root),1):
                if i % 100 == 0:
                    progress(f"Searching {name} ({i:,} files found)",i,None)
                p=Path(entry.path)
                if p.suffix.lower()[1:] in (*layout.media, *layout.sidecars):
                    sizes[entry.stat(follow_symlinks=False).st_size].append(p)
    if (brick/DB).exists():
        # A hot journal may need SQLite's normal rollback recovery after a crash.
        mode = "rw" if (brick/(DB+"-journal")).exists() else "ro"
        with closing(sqlite3.connect((brick/DB).as_uri()+"?mode="+mode, uri=True)) as db:
            if db.execute("select 1 from sqlite_master where type='table' and name='seen'").fetchone():
                for size, sha in db.execute("select size,sha from seen"):
                    history[size].add(sha)
    while not metadata.done():
        progress(*card_status)
        wait([metadata],timeout=0.12)
    files,media_times=metadata.result()
    items, hashes = [], {}
    samples = {}
    named = defaultdict(list)
    for size, paths in sizes.items():
        for other in paths:
            named[size, other.name.casefold()].append(other)
    def matches(item, other):
        if not item.sha and other not in hashes:
            brick_hash=submit(cache.digest,other)
            item.sha=cache.digest(item.path)
            hashes[other]=brick_hash.result()
        if other not in hashes:
            hashes[other] = cache.digest(other)
        if not item.sha:
            item.sha = cache.digest(item.path)
        return hashes[other] == item.sha
    for i,p in enumerate(files,1):
        scan_status=f"Scanning {(i-1)*100//len(files)}% ({i-1:,} of {len(files):,} files)"
        progress(scan_status,i-1,len(files))
        ext = p.suffix.lower()[1:]
        if ext not in (*layout.media, *layout.sidecars):
            ignored.append(str(p.relative_to(card)))
            continue
        key = p.stem.lower()
        time = media_times.get(p) or media_times.get((p.parent,key))
        if time is None and ext in layout.sidecars:
            time = media_times.get((p.parent,re.sub(r"m\d\d$", "", key)))
        when,clock,labels = time or (*date_taken(p),{})
        stat = p.stat()
        item = Item(p,stat.st_size,stat.st_mtime_ns,when,clock,labels=labels)
        candidates = sizes.get(item.size, [])
        # Size narrows candidates. Only a full content digest establishes a match.
        if candidates or item.size in history:
            if item.size in history:
                item.sha = cache.digest(p)
            if item.sha and item.sha in history.get(item.size, ()):
                item.match = "import history"
            else:
                for other in named[item.size,p.name.casefold()]:
                    if matches(item,other):
                        item.match = str(other.relative_to(brick))
                        break
                if not item.match and candidates:
                    if item.size not in samples:
                        by_prefix = defaultdict(list)
                        for j,other in enumerate(candidates,1):
                            if j % 100 == 0:
                                progress(scan_status,i-1,len(files))
                            by_prefix[sample(other)].append(other)
                        samples[item.size] = by_prefix
                    for other in samples[item.size].get(sample(p), ()):
                        if matches(item,other):
                            item.match = str(other.relative_to(brick))
                            break
        items.append(item)
    progress(f"Scanning complete ({len(files):,} files)",len(files),len(files))
    for unit in families(items,layout):
        if any(not i.match and i.path.suffix.lower()[1:] in layout.media for i in unit):
            for i in unit:
                if i.path.suffix.lower()[1:] in layout.sidecars:
                    i.match=""
    return sorted(items,key=lambda x:(x.when,x.path.name)), ignored


def folder_name(name):
    name = name.strip()
    if (not name or len(name)>160 or re.search(r'[<>:"/\\|?*\x00-\x1f]',name)
            or name.endswith((".", " ")) or re.match(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\.|$)",name,re.I)
            or name.startswith(".")):
        raise ValueError("Enter a single folder name usable on Windows and Mac.")
    return name


def copy_verified(item, folder, advance=lambda n:None):
    source = item.path
    current = source.stat()
    if (current.st_size,current.st_mtime_ns)!=(item.size,item.stamp):
        raise ValueError(f"Source changed. Preview the card again: {source}")
    # Publish a complete, verified temporary file without replacing an existing name.
    fd, temporary = tempfile.mkstemp(prefix=".card-desk-", suffix=".partial",dir=folder)
    pending = Path(temporary)
    try:
        h = hashlib.sha256()
        with os.fdopen(fd,"wb") as dest, source.open("rb") as src:
            for block in iter(lambda:src.read(BLOCK),b""):
                h.update(block)
                dest.write(block)
                advance(len(block))
            dest.flush()
            os.fsync(dest.fileno())
        expected = h.hexdigest()
        after = source.stat()
        if ((after.st_size,after.st_mtime_ns)!=(item.size,item.stamp)
                or (item.sha and item.sha != expected) or digest(pending,advance)!=expected):
            raise IOError(f"Verification failed: {source}")
        os.utime(pending, ns=(current.st_atime_ns,item.stamp))
        return publish(pending,folder,source,expected,item.size)
    finally:
        pending.unlink(missing_ok=True)


def publish(pending,folder,source,expected,size):
    n = 1
    while True:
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
            if target.is_file() and target.stat().st_size==size and digest(target)==expected:
                return expected,target
            n += 1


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


def family_folder(folder,unit):
    if len(unit)==1:
        return folder
    # Preserve exact companion filenames when a camera reuses a clip/RAW number.
    candidate=folder
    number=1
    while True:
        for item in unit:
            existing=candidate/item.path.name
            if existing.exists():
                if not existing.is_file() or existing.stat().st_size!=item.size:
                    break
                item.sha=item.sha or digest(item.path)
                if digest(existing)!=item.sha:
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


def ingest(brick,items,groups,progress,partial=False,layout=DEFAULT_LAYOUT):
    stage = inside(brick,layout.staging)
    plan = [(folder_name(name), group) for name,group in groups]
    needed = sum(item.size for _,group in plan for item in group)
    if needed and needed > available(brick,layout) and not partial:
        raise IOError("There isn’t enough space for every file. Free up space or choose “Import what fits”.")
    with import_lock(brick):
        return import_plan(brick,stage,plan,items,needed,partial,progress,layout)


def import_plan(brick,stage,plan,items,needed,partial,progress,layout):
    stage.mkdir(parents=True,exist_ok=True)
    count = 0
    skipped = 0
    total=sum(len(g) for _,g in plan)
    processed=0
    companions={item.path:unit for unit in families(items,layout) for item in unit}
    progress("Recording existing matches",0,None)
    with closing(sqlite3.connect(brick/DB)) as db:
        db.execute("pragma synchronous=FULL")
        db.execute("create table if not exists seen (sha text primary key,size integer,path text)")
        def remember(sha,item,location):
            db.execute("insert or ignore into seen values (?,?,?)",(sha,item.size,str(location)))
        for item in items:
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
                dest=family_folder(folder,companions.get(unit[0].path,unit))
                for item in unit:
                    def advance(n):
                        nonlocal processed
                        processed+=n
                        progress(f"Copying and verifying {count+1:,} of up to {total:,} · {item.path.name}",processed,2*needed)
                    advance(0)
                    try:
                        sha,target = copy_verified(item,dest,advance)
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
        if phase!=self.phase or (self.samples and done<self.samples[-1][1]):
            self.samples.clear()
        self.phase,self.total=phase,total
        if total is None:
            self.samples.clear()
        elif not self.samples or done!=self.samples[-1][1]:
            self.samples.append((now,done))
            while len(self.samples)>2 and self.samples[1][0]<=now-30:
                self.samples.popleft()

    def label(self,now):
        if not self.samples or not self.total:
            return ""
        start,baseline=self.samples[0]
        latest,done=self.samples[-1]
        if done>=self.total:
            return ""
        if len(self.samples)<3 or latest-start<3 or now-latest>15:
            return "Estimating…"
        seconds=max(1,round((self.total-done)*(now-start)/(done-baseline)))
        if seconds<60:
            return f"About {seconds}s left"
        minutes=round(seconds/60)
        if minutes<60:
            return f"About {minutes}m left"
        hours,minutes=divmod(minutes,60)
        return f"About {hours}h {minutes}m left"


class Desk:
    def __init__(self,root):
        self.root=root
        self.events=queue.Queue()
        self.groups=[]
        self.items=[]
        self.busy=False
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
        root.geometry(f"{min(px(1100),root.winfo_screenwidth())}x{min(px(780),root.winfo_screenheight()-px(80))}")
        frame=ttk.Frame(root,padding=px(20))
        frame.pack(fill="both",expand=True)
        heading=ttk.Frame(frame)
        heading.pack(fill="x",pady=(0,10))
        ttk.Label(heading,text="Import photos and videos",font=("TkDefaultFont",22,"bold")).pack(side="left")
        ttk.Button(heading,text="Settings…",command=self.edit_settings).pack(side="right")
        self.prefs=Preferences.load()
        self.card=self.location(frame,"source","Source","Photos and videos are scanned from this card or folder.")
        self.brick=self.location(frame,"destination","Destination","New shoots are copied here. The import and archive folders are checked for duplicates.")
        bar=ttk.Frame(frame)
        bar.pack(fill="x",pady=8)
        self.preview=ttk.Button(bar,text="Preview source",command=self.start_scan)
        self.preview.pack(side="left")
        self.clear_cache_button=ttk.Button(bar,text="Clear cache",command=self.forget_checksums)
        self.clear_cache_button.pack(side="left",padx=6)
        ttk.Button(bar,text="Error reports…",command=self.open_reports).pack(side="left")
        self.restart_requested = False
        self.updates = Updates(root, bar, self.restart_to_update, lambda: self.busy) if getattr(sys, "frozen", False) else None
        self.status=tk.StringVar(value="Choose a source and destination, then preview.")
        ttk.Label(frame,textvariable=self.status,wraplength=px(850)).pack(anchor="w",pady=6)
        meter_row=ttk.Frame(frame)
        meter_row.pack(fill="x",pady=(0,8))
        self.meter=ttk.Progressbar(meter_row,maximum=100)
        self.meter.pack(side="left",fill="x",expand=True)
        self.eta_text=tk.StringVar()
        ttk.Label(meter_row,textvariable=self.eta_text).pack(side="right",padx=(8,0))
        self.tabs=ttk.Notebook(frame)
        self.tabs.pack(fill="both",expand=True)
        self.timeline=Timeline(self.tabs,self.browse_item,self.split_at,self.show_shoot)
        self.plan=ttk.Frame(self.tabs)
        self.sources=SourceFolders(self.tabs,lambda rows,title:FileBrowser(self.root,title,rows))
        self.tabs.add(self.timeline,text="Timeline")
        self.tabs.add(self.plan,text="Import plan")
        self.tabs.add(self.sources,text="Source folders")
        self.destinations=[]
        left=ttk.LabelFrame(self.plan,text="Shoots")
        left.pack(side="left",fill="both",expand=True,padx=4)
        right=self.folder_panel=ttk.LabelFrame(self.plan,text="Destination folders")
        right.pack(side="left",fill="both",expand=True,padx=4)
        actions=ttk.Frame(left)
        actions.pack(side="bottom",fill="x")
        for label,cmd in (("Browse files…",self.browse_group),("Name…",self.rename),("Split…",self.split)):
            ttk.Button(actions,text=label,command=cmd).pack(side="left")
        self.table=ttk.Treeview(left,columns=("folder","time","count","size"),show="headings",selectmode="browse")
        for key,title,width in [("folder","Folder",150),("time","Capture window",190),("count","Files",52),("size","GiB",55)]:
            self.table.heading(key,text=title)
            self.table.column(key,width=px(width),minwidth=40)
        scroll=ttk.Scrollbar(left,command=self.table.yview)
        scroll.pack(side="right",fill="y")
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(fill="both",expand=True)
        self.table.bind("<Double-1>",lambda _:self.browse_group())
        self.table.bind("<Return>",lambda _:self.browse_group())
        ttk.Label(right,text="Select a shoot and a folder to change where it goes.",wraplength=360).pack(anchor="w")
        actions=ttk.Frame(right)
        actions.pack(side="bottom",fill="x")
        ttk.Button(actions,text="Use selected folder",command=self.assign_selected).pack(side="left")
        ttk.Button(actions,text="View contents…",command=self.browse_destination).pack(side="left")
        self.folders=ttk.Treeview(right,columns=("folder","status","count"),show="headings",selectmode="browse")
        for key,title,width in (("folder","Folder",170),("status","Status",75),("count","To add",56)):
            self.folders.heading(key,text=title)
            self.folders.column(key,width=px(width),minwidth=40)
        scroll=ttk.Scrollbar(right,command=self.folders.yview)
        scroll.pack(side="right",fill="y")
        self.folders.configure(yscrollcommand=scroll.set)
        self.folders.pack(fill="both",expand=True)
        self.folders.bind("<Return>",lambda _:self.browse_destination())
        self.folders.bind("<Double-1>",lambda _:self.browse_destination())
        self.table.bind("<<TreeviewSelect>>",self.show_assignment)
        self.space=tk.StringVar()
        ttk.Label(frame,textvariable=self.space).pack(anchor="w",pady=(8,0))
        self.partial=tk.BooleanVar(value=False)
        self.override=ttk.Checkbutton(frame,text="Import what fits when space is low",
                                      variable=self.partial,command=self.capacity)
        self.override.pack(anchor="w")
        bar=ttk.Frame(frame)
        bar.pack(fill="x",pady=12)
        ttk.Button(bar,text="Scan details…",command=self.details).pack(side="left")
        self.importer=ttk.Button(bar,text="Import to destination",command=self.start_copy,state="disabled")
        self.importer.pack(side="right")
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
        self.root.withdraw()
        if self.busy:
            # Give the worker a brief chance to unwind its file and database handles.
            # A stalled device must never hold the window open.
            self.worker.join(timeout=0.5)
        self.root.destroy()

    def location(self,frame,key,label,description):
        row=ttk.Frame(frame)
        row.pack(fill="x",pady=3)
        value=tk.StringVar(value=self.prefs.available_path(key))
        ttk.Label(row,text=label,width=12).pack(side="left")
        ttk.Entry(row,textvariable=value,state="readonly").pack(side="left",expand=True,fill="x")
        ttk.Button(row,text="Choose…",command=lambda:self.choose_location(key,value)).pack(side="left",padx=5)
        help_button=ttk.Button(row,text=f"{label} help",width=16,
                               command=lambda:messagebox.showinfo(label,description,parent=self.root))
        help_button.pack(side="left")
        tip=None
        def hide(_):
            nonlocal tip
            if tip is not None:
                tip.destroy()
                tip=None
        def show(_):
            nonlocal tip
            if tip is not None: return
            tip=tk.Toplevel(row)
            tip.overrideredirect(True)
            ttk.Label(tip,text=description,wraplength=300,padding=6,relief="solid").pack()
            tip.update_idletasks()
            x=min(help_button.winfo_rootx(),row.winfo_screenwidth()-tip.winfo_width())
            y=help_button.winfo_rooty()+help_button.winfo_height()
            tip.geometry(f"+{max(0,x)}+{y}")
        for event in ("<Enter>","<FocusIn>"):
            help_button.bind(event,show)
        for event in ("<Leave>","<FocusOut>","<Escape>","<ButtonPress>","<KeyPress-space>"):
            help_button.bind(event,hide)
        return value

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
            ("archive","Archive folder","Checked for duplicates inside the destination. Optional."),
            ("media","Media file types","Separate file types with spaces, such as jpg mp4 wav."),
            ("sidecars","Companion file types","Companion files such as xmp or xml. Optional."),
            ("reserve_gib","Keep free (GiB)","Space to leave available on the destination."),
        ]
        widgets={}
        for i,(key,title,hint) in enumerate(fields):
            row=i*2
            ttk.Label(form,text=title).grid(row=row,column=0,sticky="nw",padx=(0,12))
            value=getattr(self.prefs.layout,key)
            if key=="source_dirs":
                widget=tk.Text(form,width=48,height=5,wrap="none",tabstyle="wordprocessor")
                widget.bind("<Tab>",lambda e:(e.widget.tk_focusNext().focus_set(),"break")[1])
                widget.bind("<Shift-Tab>",lambda e:(e.widget.tk_focusPrev().focus_set(),"break")[1])
                widget.insert("1.0","\n".join(value))
            else:
                widget=ttk.Entry(form,width=48)
                widget.insert(0," ".join(value) if key in ("media","sidecars") else str(value))
            widget.grid(row=row,column=1,sticky="ew")
            ttk.Label(form,text=hint,wraplength=360).grid(row=row+1,column=1,sticky="w",pady=(1,8))
            widgets[key]=widget

        def save():
            values={k:w.get().strip() for k,w in widgets.items() if k!="source_dirs"}
            dirs=widgets["source_dirs"].get("1.0","end").splitlines()
            values["source_dirs"]=tuple(s.strip().replace("\\","/") for s in dirs if s.strip())
            for key in ("archive","staging"):
                values[key]=values[key].replace("\\","/")
            for key in ("media","sidecars"):
                values[key]=tuple(e.lower().lstrip(".") for e in values[key].split())
            try:
                values["reserve_gib"]=int(values["reserve_gib"])
                candidate=replace(self.prefs,layout=Layout(**values))
                candidate.save()
            except (OSError,ValueError) as error:
                messagebox.showerror("Settings",str(error),parent=win)
                return
            self.prefs=candidate
            self.clear()
            self.status.set("Settings saved. Preview the source to apply them.")
            win.destroy()
        buttons=ttk.Frame(form)
        buttons.grid(row=len(fields)*2,columnspan=2,sticky="e")
        ttk.Button(buttons,text="Cancel",command=win.destroy).pack(side="left",padx=4)
        ttk.Button(buttons,text="Save settings",command=save).pack(side="left")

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

    def clear(self):
        self.groups=[]
        self.items=[]
        self.ignored=[]
        self.destinations=[]
        self.sources.load([],[],Path("."),())
        self.partial.set(False)
        self.space.set("")
        self.refresh()
        self.importer.config(state="disabled")

    def run(self,fn,done,importing=False):
        self.busy=True
        card,library=self.card.get(),self.brick.get()
        self.eta=PhaseETA()
        self.importing=importing
        self.preview.config(state="disabled")
        self.clear_cache_button.config(state="disabled")
        self.importer.config(state="disabled")
        self.override.config(state="disabled")
        def worker():
            last=0
            previous=None
            latest=""
            def report(label,completed,total):
                nonlocal last,previous,latest
                latest=label
                if self.stopping.is_set():
                    raise InterruptedError("Closing Card Desk")
                now=time.monotonic()
                phase=label.split(" · ")[0] if total is None else label.split(" ")[0]
                if phase!=previous or now-last>=0.1:
                    self.events.put(("progress",(label,completed,total,phase,now)))
                    previous,last=phase,now
            try:
                result=fn(report)
                self.events.put(("done",(done,result)))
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
            else:
                self.busy=False
                self.importing=False
                self.meter.stop()
                self.meter.config(mode="determinate",value=0 if kind=="error" else 100)
                self.override.config(state="normal")
                self.preview.config(state="normal")
                self.clear_cache_button.config(state="normal")
                if kind=="error":
                    self.clear()
                    self.status.set("Stopped. Preview again to resume from verified files.")
                    self.show_report(data)
                else:
                    fn,result=data
                    fn(result)
        self.eta_text.set(self.eta.label(time.monotonic()) if self.busy else "")
        self.root.after(120,self.poll)

    def start_scan(self):
        if self.busy: return
        if not self.locations_available(choose_missing=True):
            return
        self.clear()
        card,brick=Path(self.card.get()),Path(self.brick.get())
        layout=self.prefs.layout
        def preview(update):
            items,ignored=scan(card,brick,update,layout)
            root=card.resolve()
            excluded=outside_scan(root,roots(root,layout))
            destinations=folder_list(inside(brick,layout.staging))
            return items,ignored,excluded,destinations
        self.run(preview,self.scanned)

    def scanned(self,result):
        self.items,self.ignored,excluded,self.destinations=result
        days=defaultdict(list)
        for item in self.items:
            if item.match: continue
            days[item.when.date().isoformat()].append(item)
        stage=inside(Path(self.brick.get()),self.prefs.layout.staging)
        self.folder_panel.configure(text=str(stage))
        for day,group in days.items():
            existing=[name for name in self.destinations if name==day or name.startswith(day+"-")]
            self.groups.append((existing[0] if len(existing)==1 else day,group))
        self.refresh()
        self.sources.load(self.items,self.ignored,Path(self.card.get()).resolve(),self.prefs.layout.source_dirs,excluded)
        self.tabs.select(self.timeline if self.items else self.sources)
        matched=sum(bool(i.match) for i in self.items)
        self.status.set(f"{len(self.items)-matched:,} new  ·  {matched:,} already imported or found  ·  {len(self.ignored)} unsupported. Name or split shoots before importing.")
        self.capacity()

    def capacity(self):
        if self.busy or not self.items:
            return
        needed=sum(x.size for _,group in self.groups for x in group)
        try:
            free=shutil.disk_usage(self.brick.get()).free
        except OSError as error:
            self.space.set(str(error))
            self.importer.config(state="disabled")
            return
        usable=max(0,free-self.prefs.layout.reserve_gib*2**30)
        deficit=max(0,needed-usable)
        text=f"{needed/2**30:.2f} GiB planned · {free/2**30:.2f} GiB free · {self.prefs.layout.reserve_gib} GiB reserve"
        if deficit:
            text+=f" · Short by {deficit/2**30:.2f} GiB"
        self.space.set(text)
        self.importer.config(state="normal" if not deficit or self.partial.get() else "disabled")

    def refresh(self):
        root=Path(self.card.get()).resolve() if self.items or self.ignored else Path(".")
        self.timeline.load(self.items,self.groups,root,reset=self.timeline.items is not self.items)
        self.table.delete(*self.table.get_children())
        totals=defaultdict(int)
        for i,(name,g) in enumerate(self.groups):
            totals[name]+=len(g)
            end=g[-1].when.strftime("%H:%M" if g[0].when.date()==g[-1].when.date() else "%Y-%m-%d %H:%M")
            self.table.insert("","end",iid=str(i),values=(name,f"{g[0].when:%Y-%m-%d %H:%M} – {end}",len(g),f"{sum(x.size for x in g)/2**30:.2f}"))
        self.folders.delete(*self.folders.get_children())
        for name in sorted(set(self.destinations)|set(totals),key=lambda n:(n not in totals,n.casefold())):
            self.folders.insert("","end",iid=name,values=(name,"Existing" if name in self.destinations else "New",totals.get(name,0)))
        if self.groups: self.select_group(0)

    def select_group(self,index):
        self.table.selection_set(str(index))
        self.table.focus(str(index))
        self.table.see(str(index))
        name=self.groups[index][0]
        self.folders.selection_set(name)
        self.folders.see(name)

    def show_assignment(self,_):
        i=self.selected()
        if i is not None and i<len(self.groups):
            name=self.groups[i][0]
            if self.folders.exists(name):
                self.folders.selection_set(name)
                self.folders.see(name)

    def browse_group(self):
        i=self.selected()
        if i is not None:
            name,g=self.groups[i]
            FileBrowser(self.root,name,[(x.path,str(x.when)) for x in g])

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
                self.tabs.select(self.plan)
                self.select_group(i)
                self.table.focus_set()
                return
        self.status.set("This file was already found. See Source folders for its details.")

    def browse_destination(self):
        sel=self.folders.selection()
        if self.busy or not sel: return
        name=sel[0]
        if name in self.destinations:
            folder=inside(Path(self.brick.get()),self.prefs.layout.staging)
            FileBrowser(self.root,name,folder=inside(folder,name))
        else:
            rows=[(x.path,"To import") for n,g in self.groups if n==name for x in g]
            FileBrowser(self.root,name,rows)

    def assign_selected(self):
        i=self.selected()
        selected=self.folders.selection()
        if i is not None and selected:
            self.assign(i,selected[0])

    def assign(self,i,name):
        merge_groups(self.groups,i,name)
        self.refresh()
        self.select_group(next(j for j,(n,_) in enumerate(self.groups) if n==name))

    def selected(self):
        ids=self.table.selection()
        return int(ids[0]) if ids and not self.busy else None

    def rename(self):
        i=self.selected()
        if i is None: return
        name,g=self.groups[i]
        win=tk.Toplevel(self.root)
        win.title("Name shoot")
        win.transient(self.root)
        win.grab_set()
        ttk.Label(win,text=f"Folder in {self.prefs.layout.staging} · type a name or reuse a staged shoot").pack(padx=18,pady=8)
        choices=list(self.folders.get_children())
        field=ttk.Combobox(win,values=choices,width=54)
        field.set(name)
        field.pack(padx=18,pady=6)
        field.focus_set()
        field.icursor("end")
        def save(*_):
            try: new=folder_name(field.get())
            except ValueError as error:
                messagebox.showerror("Folder name",str(error),parent=win)
                return
            self.assign(i,new)
            win.destroy()
        field.bind("<Return>",save)
        def browse():
            viewer=FileBrowser(win,name,[(x.path,str(x.when)) for x in g])
            viewer.win.grab_set()
            win.wait_window(viewer.win)
            win.grab_set()
        ttk.Button(win,text="Browse shoot files…",command=browse).pack(pady=4)
        ttk.Button(win,text="Save folder name",command=save).pack(pady=10)

    def split(self,at=None):
        i=self.selected()
        if i is None: return
        name,g=self.groups[i]
        win=tk.Toplevel(self.root)
        win.title("Choose the first file of the next shoot")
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
        partial=self.partial.get()
        self.run(lambda update:ingest(brick,self.items,self.groups,update,partial,self.prefs.layout),self.finished,importing=True)

    def finished(self,result):
        count,skipped=result
        self.clear()
        if skipped:
            self.status.set(f"{count:,} files checked · {skipped:,} skipped for lack of space. Free space and preview this card again.")
        else:
            self.status.set(f"{count:,} files verified. Insert the next card and choose Preview source.")


if __name__=="__main__":
    if sys.platform=="win32" and not getattr(sys,"frozen",False):
        # Installed builds receive this context from the executable manifest.
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    root=tk.Tk()
    if "--smoke-test" in sys.argv:
        root.withdraw()
        Desk(root)
        if getattr(sys,"frozen",False):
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
        desk=Desk(root)
        root.mainloop()
        if desk.updates and not (desk.busy and desk.worker.is_alive()):
            try:
                desk.updates.install_on_quit(restart=desk.restart_requested)
            except (OSError, ValueError) as error:
                messagebox.showerror("Update could not start", str(error))

"""Live file activity and optional scan diagnostics."""
from contextlib import contextmanager
import ctypes
import json
import os
import re
import threading
import time
from collections import Counter, deque


def volume_name(path):
    if os.name == "nt":
        volume = ctypes.create_unicode_buffer(1024)
        if ctypes.windll.kernel32.GetVolumePathNameW(str(path), volume, len(volume)):
            if re.fullmatch(r"[a-zA-Z]:\\", volume.value):
                return volume.value[:2].upper()


def volume_read_bytes(drive):
    # IOCTL_DISK_PERFORMANCE, BytesRead is the first LARGE_INTEGER.
    kernel = ctypes.windll.kernel32
    create = kernel.CreateFileW
    create.restype = ctypes.c_void_p
    handle = create("\\\\.\\" + drive, 0, 7, None, 3, 0, None)
    if handle == ctypes.c_void_p(-1).value:
        return None
    handle = ctypes.c_void_p(handle)
    try:
        buffer = ctypes.create_string_buffer(128)
        count = ctypes.c_ulong()
        if kernel.DeviceIoControl(handle, 0x70020, None, 0, buffer, len(buffer),
                                  ctypes.byref(count), None) and count.value >= 8:
            return int.from_bytes(buffer.raw[:8], "little")
    finally:
        kernel.CloseHandle(handle)


def amount(value):
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{value:,} B" if unit == "B" else f"{value:,.1f} {unit}"
        value /= 1024


class FileActivity:
    """Logical file bytes, including cached reads. Sample only when the UI polls."""
    def __init__(self):
        self.rows = [Counter(), Counter()]
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.samples = deque([(self.started, 0, 0)])

    def add(self, side, key, value=1):
        with self.lock:
            self.rows[side][key] += value

    def rates(self, now):
        with self.lock:
            read = sum(row["bytes"] + row["hashed"] for row in self.rows)
            written = self.rows[1]["written"]
            if now - self.samples[-1][0] >= .1:
                self.samples.append((now, read, written))
            while len(self.samples)>1 and self.samples[1][0] <= now-2:
                self.samples.popleft()
            start, old_read, old_written = self.samples[0]
            elapsed = max(.25, now-start)
            return (read-old_read)/elapsed, (written-old_written)/elapsed


class ImportStats(FileActivity):
    """Sample independently of WebView polling. No media names or paths in records."""
    def __init__(self, folder):
        super().__init__()
        self.folder = folder
        self.history = deque(maxlen=60)
        self.timings = Counter()
        self.writers = 0
        self.write_clock = time.perf_counter()
        self.busy_seconds = self.overlap_seconds = 0.0
        self.stop = threading.Event()
        self.worker = threading.Thread(target=self._run, daemon=True)
        self.log_error = False

    def _account_writes(self):
        # Called under self.lock, including at each sampling boundary.
        now = time.perf_counter()
        elapsed = now - self.write_clock
        if self.writers:
            self.busy_seconds += elapsed
        if self.writers > 1:
            self.overlap_seconds += elapsed
        self.write_clock = now

    @contextmanager
    def writing(self):
        with self.lock:
            self._account_writes()
            self.writers += 1
            started = self.write_clock
        try:
            yield
        finally:
            with self.lock:
                self._account_writes()
                self.writers -= 1
            self.record("write", started)

    def record(self, stage, started):
        ms = (time.perf_counter() - started) * 1000
        with self.lock:
            self.timings[stage + "_ms"] += ms
            self.timings[stage + "_count"] += 1
            self.timings[stage + "_max_ms"] = max(ms, self.timings[stage + "_max_ms"])

    def start(self):
        self.worker.start()

    def finish(self):
        self.stop.set()
        self.worker.join()

    def chart(self):
        with self.lock:
            return dict(samples=list(self.history), error=self.log_error)

    def _run(self):
        previous = self.started
        old_cpu = time.process_time()
        old_write = 0
        log = None
        try:
            try:
                self.folder.mkdir(parents=True, exist_ok=True)
                log = (self.folder / "last-import.jsonl").open("w", encoding="utf-8")
            except OSError:
                self.log_error = True
            while True:
                final = self.stop.wait(1)
                now = time.monotonic()
                elapsed = max(.001, now - previous)
                with self.lock:
                    self._account_writes()
                    busy, overlap = self.busy_seconds, self.overlap_seconds
                    self.busy_seconds = self.overlap_seconds = 0.0
                    read, write = self.rows[0]["bytes"], self.rows[1]["written"]
                    timings, self.timings = self.timings, Counter()
                    self.history.append((round(now - self.started, 2),
                                         round((write - old_write) / elapsed),
                                         round(timings["preview_max_ms"], 1)))
                    verified = self.rows[1]["bytes"]
                    confirmed = self.rows[1]["confirmed"]
                cpu = time.process_time()
                if log and not self.log_error:
                    row = dict(cpu_cores=round((cpu-old_cpu)/elapsed, 3), elapsed_s=round(now-self.started, 4), interval_s=round(elapsed, 4),
                               source_bytes=read, written_bytes=write, destination_read_bytes=verified, confirmed_files=confirmed,
                               write_busy_s=round(busy, 6), write_overlap_s=round(overlap, 6),
                               write_Bps=round((write-old_write)/elapsed), final=final,
                               **{key: round(value, 3) for key, value in timings.items()})
                    try:
                        log.write(json.dumps(row) + "\n")
                        log.flush()
                    except OSError:
                        self.log_error = True
                if final:
                    break
                old_write, previous, old_cpu = write, now, cpu
        finally:
            if log:
                try:
                    log.close()
                except OSError:
                    self.log_error = True


class ScanStats(FileActivity):
    def __init__(self, source, destination, *, monitor_volumes=True):
        super().__init__()
        self.roots = (source, destination)
        self.monitor_volumes = monitor_volumes
        self.drives = ()
        self.disk = {}
        self.stop = threading.Event()
        self.ended = None
        self.phases = {}

    def mark(self, phase):
        with self.lock:
            self.phases[phase] = time.monotonic()

    @contextmanager
    def measuring(self):
        if not self.monitor_volumes:
            try:
                yield
            finally:
                self.ended = time.monotonic()
            return
        drives = tuple(volume_name(path) for path in self.roots)
        base = {drive: volume_read_bytes(drive) for drive in dict.fromkeys(drives) if drive}
        with self.lock:
            self.drives = drives
        def sample():
            for drive, start in base.items():
                end = volume_read_bytes(drive) if start is not None else None
                with self.lock:
                    if end is None or end < start:
                        self.disk.pop(drive, None)
                    else:
                        self.disk[drive] = end - start

        def monitor():
            while not self.stop.wait(.5):
                sample()

        worker = threading.Thread(target=monitor, daemon=True)
        worker.start()
        try:
            yield
        finally:
            self.stop.set()
            worker.join()
            sample()
            with self.lock:
                self.ended = time.monotonic()

    def text(self):
        with self.lock:
            now = self.ended or time.monotonic()
            lines = [f"Scan statistics   ·   {now - self.started:.1f} s"]
            for side, label in enumerate(("Source", "Destination")):
                drive = self.roots[side].drive
                row = self.rows[side]
                lines.append(f"{label} {drive}   {amount(row['bytes'] + row['hashed'])} file data read")
                lines.append(f"    {row['hit']:,} cached checksums   ·   {row['fresh']:,} computed ({amount(row['hashed'])})")
            lines.append(f"{self.rows[1]['reuse']:,} checksums reused within scan   ·   "
                         f"{self.rows[0]['history']:,} import history matches")
            disk = "   ·   ".join(f"{d} {amount(self.disk[d])}" if d in self.disk else f"{d} unavailable"
                                 for d in dict.fromkeys(self.drives) if d)
            lines.append("Volume reads (all apps)   " + (disk or "Unavailable"))
            phases = []
            for name, start, end in (("Source search", None, "dates"), ("Dates", "dates", "prepared"),
                                     ("Destination search", None, "indexed"), ("Comparisons", "compare", "done")):
                if start is None or start in self.phases:
                    duration = self.phases.get(end, now) - self.phases.get(start, self.started)
                    phases.append(f"{name} {duration:.1f} s")
            lines.extend("   ·   ".join(phases[i:i+2]) for i in range(0,len(phases),2))
            return "\n".join(lines)

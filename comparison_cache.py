"""Disposable per-computer cache of completed preview checksums."""
import hashlib
import os
import re
import sqlite3
import sys
import threading
from contextlib import closing
from pathlib import Path


def cache_file():
    if sys.platform == "win32":
        base = Path(os.environ["LOCALAPPDATA"])
    else:
        base = Path.home() / "Library/Caches"
    return base / "CardDesk" / "comparison-v1.sqlite3"


def signature(stat):
    return (f"{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}:"
            f"{stat.st_ctime_ns}:{getattr(stat, 'st_birthtime_ns', 0)}")


def fingerprint(stream, size, advance=None):
    # Camera media can reuse names, file IDs, and coarse filesystem timestamps.
    h = hashlib.sha256()
    block = 4096
    for offset in sorted({0, max(0, (size-block)//2), max(0, size-block)}):
        stream.seek(offset)
        data = stream.read(block)
        h.update(data)
        if advance:
            advance(len(data))
    return h.digest()


def full_digest(stream, check, advance=None):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(4 * 1024 * 1024), b""):
        check()
        digest.update(block)
        if advance:
            advance(len(block))
    return digest.hexdigest()


class ComparisonCache:
    def __init__(self, path=None, check=lambda: None, stats=None):
        self.stats = stats
        self.check = check
        self.path = path if path is not None else cache_file()
        self.db = None
        self.lock = threading.Lock()
        self.hits = 0

    def __enter__(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(self.path, timeout=0.25, isolation_level=None,
                                      check_same_thread=False)
            # Each completed hash remains independently committed. The local cache
            # can recompute recent entries lost to a power failure.
            if self.db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal":
                self.db.execute("PRAGMA synchronous=NORMAL")
            self.db.execute("CREATE TABLE IF NOT EXISTS checksums "
                            "(path TEXT PRIMARY KEY, signature TEXT, probe BLOB, sha TEXT)")
        except (sqlite3.Error, OSError):
            self.close()
        return self

    def close(self):
        with self.lock:
            if self.db is not None:
                self.db.close()
                self.db = None

    def __exit__(self, *exc):
        self.close()

    def remember_verified(self, path, verified, sha):
        """Seed a scan entry only while the verified file identity still matches."""
        if self.db is None:
            return
        try:
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                identity = signature(opened)
                # Windows can report different ctimes for stat and fstat.
                if not os.path.samestat(opened, verified) or signature(path.stat()) != signature(verified):
                    return
                advance = (lambda n: self.stats.add(1, "bytes", n)) if self.stats else None
                probe = fingerprint(stream, verified.st_size, advance)
                if signature(os.fstat(stream.fileno())) != identity or signature(path.stat()) != signature(verified):
                    return
            with self.lock:
                self.db.execute("INSERT OR REPLACE INTO checksums VALUES (?,?,?,?)",
                                (os.path.normcase(str(path)), identity, probe, sha))
        except (OSError, sqlite3.Error):
            pass

    def digest(self, path, side=0):
        self.check()
        path_identity = signature(path.stat())
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            identity = signature(before)
            key = os.path.normcase(str(path))
            advance = (lambda n: self.stats.add(side, "bytes", n)) if self.stats else None
            probe = fingerprint(stream, before.st_size, advance)
            with self.lock:
                row = None
                if self.db is not None:
                    try:
                        row = self.db.execute("SELECT sha FROM checksums WHERE path=? "
                                              "AND signature=? AND probe=?",
                                              (key, identity, probe)).fetchone()
                    except sqlite3.Error:
                        pass
            hit = row is not None and isinstance(row[0], str) and re.fullmatch("[0-9a-f]{64}", row[0])
            if hit:
                sha = row[0]
            else:
                stream.seek(0)
                if self.stats:
                    sha = full_digest(stream, self.check, lambda n: self.stats.add(side, "hashed", n))
                else:
                    sha = full_digest(stream, self.check)
            if signature(os.fstat(stream.fileno())) != identity or signature(path.stat()) != path_identity:
                raise OSError(f"File changed during comparison. Preview again: {path}")
            with self.lock:
                if hit:
                    self.hits += 1
                elif self.db is not None:
                    try:
                        self.db.execute("INSERT OR REPLACE INTO checksums VALUES (?,?,?,?)",
                                        (key, identity, probe, sha))
                    except sqlite3.Error:
                        pass
            if self.stats:
                self.stats.add(side, "hit" if hit else "fresh")
            return sha

    def forget_path(self, path):
        with self.lock:
            if self.db is not None:
                try:
                    self.db.execute("DELETE FROM checksums WHERE path=?", (os.path.normcase(str(path)),))
                except sqlite3.Error:
                    pass


def clear_cache(path=None):
    path = path if path is not None else cache_file()
    if not path.exists():
        return
    # A normal clear is transactional, including when another window is open.
    try:
        with closing(sqlite3.connect(path, timeout=1)) as db, db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checksums'").fetchone():
                db.execute("DELETE FROM checksums")
    except sqlite3.DatabaseError as error:
        if getattr(error, "sqlite_errorcode", None) not in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB):
            raise
        path.unlink()

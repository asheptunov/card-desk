"""Card Desk desktop interface. Run with python -m prototypes.web_desktop."""
import base64
import io
import sys
import threading
import time
from collections import defaultdict
from concurrent.futures import CancelledError
from dataclasses import asdict, replace
from functools import lru_cache
from pathlib import Path

from card_desk import PhaseETA, SearchTimes, import_capacity, ingest, move_groups, move_targets, scan, shoot_groups
from scan_stats import FileActivity, ScanStats, ImportStats
from comparison_cache import clear_cache
from diagnostics import open_local, record_error, report_folder
from file_browser import PREVIEW_TYPES, directory_files, thumbnail
from folder_map import FolderMap
from intake_settings import Preferences, device, display_path, inside, output_path
from safe_eject import eject_available, eject_drive
from updates import UpdateSession
from prototypes.web_review import WebReview
from review import PlanHistory, combine_shoots, split_name, merge_groups


def _jpeg(path, size, stamp, bounds=(256,160)):
    try:
        image = thumbnail(path, preview_size=bounds)
        if image is not None:
            with image, io.BytesIO() as out:
                image.thumbnail(bounds)
                image.save(out, "JPEG", quality=80)
                return "data:image/jpeg;base64," + base64.b64encode(out.getvalue()).decode("ascii")
    except Exception:
        # Missing, damaged or unsupported images still have a file card.
        pass
    return None


class ReviewAPI:
    def __init__(self, preferences, *, updates=None):
        self._preferences = preferences
        self._locations = {k: preferences.available_path(k) for k in ("source", "destination")}
        self._updates = updates
        self._restart_requested = False
        self._move = False
        self._moved_paths = {}
        self._layout = preferences.layout
        self._lock = threading.RLock()
        self._progress_lock = threading.Lock()
        self._decoders = threading.BoundedSemaphore(2)
        self._closed = threading.Event()
        self._cancel = threading.Event()
        self._window = None
        self._review = None
        self._version = 0
        self._last_folder = None
        self._history = PlanHistory()
        self._groups = []
        self._current_folders = None
        self._planned = []
        self._dialog_rows = []
        self._dialog_id = 0
        self._thumbnails = lru_cache(maxsize=128)(_jpeg)
        self._remap = {}
        self._busy = False
        self._import_complete = False
        self._needs_rescan = False
        self._verified = []
        self._next_import_refresh = 0
        self._importing = False
        self._import_worker = None
        self._stats = None
        self._activity = None
        self._scan_worker = None
        self._eta = PhaseETA()
        self._search_times = SearchTimes()
        self._percent = None
        self._message = "Ready to scan." if all(self._locations.values()) else "Choose your folders to scan a card."

    def _reset(self):
        self._import_complete = False
        self._needs_rescan = False
        self._verified.clear()
        self._moved_paths.clear()
        self._stats = None
        self._activity = None
        self._version += 1
        self._review = None
        self._remap = {}
        self._dialog_rows = []
        self._last_folder = None
        self._history = PlanHistory()
        self._groups = []
        self._current_folders = None
        self._planned = []

    def _transfers(self):
        return self._groups if self._current_folders is None else self._planned

    def _changes(self, groups, destination):
        if self._current_folders is None:
            return groups
        changes = []
        for name, items in groups:
            folder = self._current_folders.get(name) or inside(destination, output_path(name))
            moved = [item for item in items if item.path.parent != folder]
            if moved:
                changes.append((name, moved))
        return changes

    def set_move(self, enabled):
        with self._lock:
            if self._busy or type(enabled) is not bool or enabled == self._move:
                return
            self._move = enabled
            self._reset()
            self._message = "Scan folders to review the move." if enabled else "Ready to scan."

    def choose(self, side, previous=None):
        import webview
        with self._lock:
            if side not in self._locations or self._busy:
                return
            search = self._preferences.search
            if previous is not None and previous not in getattr(search,side+"s"):
                raise ValueError("Choose a current folder row.")
            directory = previous or self._locations[side]
        choice = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=directory)
        if choice:
            with self._lock:
                if not self._busy:
                    paths = list(getattr(search,side+"s"))
                    path = Path(choice[0])
                    if any(Path(p)==path for p in paths if p!=previous) or (previous and Path(self._locations[side])==path):
                        raise ValueError("This folder is already selected.")
                    if previous:
                        if self._preferences.search != search:
                            raise ValueError("The folders changed. Try again.")
                        flags = dict(getattr(search,side+"_options"))
                        flags[str(path)] = flags.pop(previous)
                        paths[paths.index(previous)] = str(path)
                        updated = replace(search,**{side+"s":paths,side+"_options":flags})
                        self._save_search(updated)
                        return
                    changes = {side: choice[0]}
                    if side == "destination":
                        changes["destination_device"] = device(choice[0])
                    candidate = replace(self._preferences, **changes)
                    if candidate == self._preferences and choice[0] == self._locations[side]:
                        return
                    candidate.save()
                    self._preferences = candidate
                    self._locations[side] = choice[0]
                    self._reset()
                    self._message = "Ready to scan." if all(self._locations.values()) else "Choose both folders to scan."

    def state(self, seen):
        with self._lock:
            now = time.monotonic()
            if now >= self._next_import_refresh and self._verified:
                self._show_verified()
                self._next_import_refresh = time.monotonic() + 0.5
            with self._progress_lock:
                message, percent = self._message, self._percent
                eta = (self._search_times.label(now) or self._eta.label(now)) if self._busy else ""
            result = dict(locations=self._locations.copy(), output=self._output_path(), scanned=bool(self._review and not self._busy), search=asdict(self._preferences.search), busy=self._busy, cancelling=self._cancel.is_set(), message=message,
                          importing=self._importing, import_complete=self._import_complete, needs_rescan=self._needs_rescan,
                          capacity="", can_import=False, move=self._move, planned=sum(len(g) for _,g in self._transfers()),
                          smooth_scrolling=self._preferences.smooth_scrolling, hover_timing=self._preferences.hover_timing,
                          scan_statistics=self._stats.text() if self._stats and self._preferences.scan_statistics and not self._importing else "",
                          updates_enabled=self._updates is not None,
                          percent=percent if self._busy else None,
                          rates=self._activity.rates(now) if self._busy and self._activity else None,
                          eta=eta,
                          profile=self._activity.chart() if self._preferences.scan_statistics and isinstance(self._activity, ImportStats) else None,
                          undo=bool(self._history.undo), redo=bool(self._history.redo),
                          version=self._version,
                          can_scan=bool(self._preferences.source and self._preferences.destination))
            if not self._busy and not self._needs_rescan and not self._import_complete and self._review and self._review.items:
                result["capacity"], result["can_import"] = import_capacity(
                    self._output_path(), self._transfers(), self._preferences, self._move)
            if seen != self._version:
                result.update(scene=dict(self._review.scene,version=self._version) if self._review else None, remap=self._remap)
            return result

    def _row_path(self, side, extra):
        if extra is None:
            path = self._preferences.available_path(side)
            return path if path == self._locations[side] else ""
        if extra not in getattr(self._preferences.search,side+"s"):
            raise ValueError("Choose a current folder row.")
        return extra if Path(extra).is_dir() else ""

    def can_eject(self, side, extra=None):
        with self._lock:
            if side not in self._locations:
                return False
            folder = self._row_path(side,extra)
            if not folder:
                return False
        return eject_available(folder)

    def eject(self, side, extra=None):
        with self._lock:
            if self._busy or side not in self._locations:
                raise ValueError("Wait for the current operation to finish.")
            folder=self._row_path(side,extra)
            if not folder:
                if extra is None:
                    self._locations[side]=""
                self._reset()
                self._message=f"Reconnect or choose the {side} drive."
                return
            self._busy=True
            self._message=f"Ejecting {side} drive…"
        try:
            confirmation = eject_drive(folder)
        except Exception as error:
            message=f"Couldn’t eject {side}. {error}"
        else:
            with self._lock:
                self._locations={key:self._preferences.available_path(key) if extra is not None or key!=side else "" for key in self._locations}
                self._reset()
            message=confirmation or f"{side.capitalize()} drive ejected. Safe to unplug."
        finally:
            with self._lock:
                self._busy=False
                self._message=message

    def settings(self):
        with self._lock:
            prefs = self._preferences
            return dict(layout=asdict(prefs.layout), scan_statistics=prefs.scan_statistics, hover_timing=prefs.hover_timing, import_what_fits=prefs.import_what_fits,
                        smooth_scrolling=prefs.smooth_scrolling)

    def update_state(self, command=None):
        with self._lock:
            updates=self._updates
            if updates is None:
                return None
            updates.refresh()
            if command=="check":
                updates.check(True)
            elif command=="automatic_on" or command=="automatic_off":
                updates.set_automatic(command=="automatic_on")
            elif command=="periodic":
                updates.check_due()
            elif command=="restart" and not self._busy and updates.ready and updates.lease.alone():
                self._restart_requested=True
                self._closed.set()
            alone=not updates.ready or updates.lease.alone()
            return dict(message=updates.message if alone else updates.message+" · Close the other Card Desk window to apply",
                        automatic=not updates.off.exists(),running=updates.running,
                        ready=bool(updates.ready),can_restart=bool(updates.ready and alone and not self._busy),
                        restarting=self._restart_requested)

    def clear_checksums(self):
        with self._lock:
            if self._busy:
                raise ValueError("Wait for the current operation to finish.")
            clear_cache()
            self._reset()
            self._message = "Cache cleared. The next scan may take longer."

    def open_reports(self):
        folder = report_folder()
        folder.mkdir(parents=True, exist_ok=True)
        open_local(folder)

    def _error_message(self, error, operation):
        _, path = record_error(error, operation, card=self._locations["source"],
                               library=self._locations["destination"], progress=self._message)
        return f"{operation} stopped. {error}" + (" See Error reports for details." if path else "")

    def scan_details(self, version):
        with self._lock:
            if self._busy or self._review is None or version != self._version:
                raise ValueError("Scan folders to see the details.")
            model = self._review.model
            lines = [f"{item.when}  {item.clock}  {display_path(item.path,model.root)}  ·  {model.status(item)}"
                     for item in model.items]
            lines.extend(f"Unhandled · {display_path(p,model.root)}" for rows in model.rows.values()
                         for p, status in rows if status == "Unsupported file type")
            return "\n".join(lines) or "No files found."

    def _save_search(self, search):
        candidate = replace(self._preferences,search=search)
        if search.output_base and not candidate.destination:
            candidate = replace(candidate,destination=search.output_base,destination_device=search.output_device)
        candidate.save()
        self._preferences = candidate
        self._locations["destination"] = candidate.available_path("destination")
        self._reset()
        self._message = "Ready to scan."

    def choose_output(self):
        import webview
        with self._lock:
            if self._busy:
                return
            folder = self._output_path()
            search = self._preferences.search
        choice = self._window.create_file_dialog(webview.FileDialog.FOLDER,directory=folder)
        if not choice:
            return
        with self._lock:
            if self._busy or self._preferences.search != search or self._output_path()!=folder:
                raise ValueError("The folder choices changed. Try again.")
            base = Path(choice[0])
            pattern = search.pattern
            parts = pattern.replace("\\","/").split("/")
            token = next((i for i,part in enumerate(parts) if "{" in part),0)
            if folder and token and base == Path(folder).joinpath(*parts[:token]):
                pattern = "/".join(parts[token:])
            if folder and base == Path(folder) and pattern == search.pattern:
                return
            self.change_search("output",dict(base=str(base),pattern=pattern))

    def _output_path(self):
        return self._preferences.search.output_base or self._locations["destination"]

    def change_search(self, field, value=None):
        with self._lock:
            if self._busy or field not in ("sources","destinations","source_recursive","destination_recursive","source_options","destination_options","output","pattern"):
                raise ValueError("Finish the current operation first.")
            search = self._preferences.search
        if field in ("sources","destinations"):
            paths = list(getattr(search,field))
            if value is None:
                import webview
                side = field[:-1]
                choice = self._window.create_file_dialog(webview.FileDialog.FOLDER, directory=self._locations[side])
                if not choice:
                    return
                path = Path(choice[0]).resolve()
                if path == Path(self._locations[side]).resolve() or path in map(Path,paths):
                    raise ValueError("This folder is already selected.")
                paths.append(str(path))
            else:
                paths.remove(value)
            value = paths
        with self._lock:
            if self._busy or self._preferences.search != search:
                raise ValueError("The folder choices changed. Try again.")
            if field=="output":
                base = value["base"]
                if base and (not Path(base).is_absolute() or not Path(base).is_dir()):
                    raise ValueError("Choose an available output folder.")
                updated = replace(search,output_base=base,pattern=value["pattern"],output_device=device(base) if base else "")
            elif field.endswith("_options"):
                path,deep = value
                options = dict(getattr(search,field))
                if path not in options:
                    raise ValueError("Choose a current folder row.")
                options[path] = deep
                updated = replace(search,**{field:options})
            else:
                updated = replace(search,**{field:value})
            self._save_search(updated)

    def save_settings(self, values, partial, smooth, scan_statistics=None, hover_timing=None):
        with self._lock:
            if self._busy:
                raise ValueError("Wait for the current operation to finish.")
            layout = replace(self._layout, **values)
            prefs = replace(self._preferences, layout=layout, import_what_fits=partial,
                            scan_statistics=self._preferences.scan_statistics if scan_statistics is None else scan_statistics,
                            hover_timing=self._preferences.hover_timing if hover_timing is None else hover_timing,
                            smooth_scrolling=smooth)
            prefs.save()
            if layout != self._layout:
                self._reset()
                self._message = "Settings saved. Scan folders to apply the new layout."
            self._preferences = prefs
            self._layout = layout

    def _locations_ready(self):
        self._locations = {key: self._preferences.available_path(key) for key in self._locations}
        missing = [key for key, path in self._locations.items() if not path]
        base = self._preferences.search.output_base
        if base and (not Path(base).is_dir() or (self._preferences.search.output_device and device(base)!=self._preferences.search.output_device)):
            missing.append("output")
        if missing:
            self._reset()
            self._message = "Reconnect or choose the " + " and ".join(missing) + " folder."
        return not missing

    def start_scan(self):
        with self._lock:
            if self._closed.is_set() or self._busy or not self._locations_ready():
                return
            self._busy = True
            self._cancel.clear()
            self._eta = PhaseETA()
            self._search_times = SearchTimes()
            self._percent = None
            self._message = "Finding files…"
            source, destination = (Path(self._locations[k]) for k in ("source", "destination"))
            destination = Path(self._output_path())
            self._reset()
            self._stats = ScanStats(source, destination, monitor_volumes=self._preferences.scan_statistics)
            self._activity = self._stats
            self._thumbnails = lru_cache(maxsize=128)(_jpeg)
            self._scan_worker=threading.Thread(target=self._scan,args=(source,destination),daemon=True)
            self._scan_worker.start()

    def cancel_scan(self):
        with self._lock:
            if self._busy:
                with self._progress_lock:
                    self._cancel.set()
                    self._message = "Cancelling import…" if self._importing else "Cancelling scan…"

    def start_import(self, version):
        with self._lock:
            if self._closed.is_set() or self._busy or self._needs_rescan or self._import_complete or version != self._version or not self._review or not self._review.items:
                raise ValueError("Scan the folders again before importing.")
            if not self._locations_ready():
                return
            destination = Path(self._output_path())
            transfers = self._transfers()
            self._check_outputs(destination,transfers)
            capacity, enabled = import_capacity(destination, transfers, self._preferences, self._move)
            if not enabled:
                self._message = capacity
                return
            self._busy = self._importing = True
            self._next_import_refresh = 0
            self._cancel.clear()
            self._message = "Starting import…"
            self._activity = (ImportStats(report_folder()) if self._preferences.scan_statistics and not self._move
                              else FileActivity())
            self._search_times = SearchTimes()
            self._eta = PhaseETA()
            self._percent = None
            self._import_worker = threading.Thread(target=self._import,
                args=(destination, self._review.items, transfers, self._preferences))
            self._import_worker.start()

    def _check_cancel(self):
        if self._closed.is_set() or self._cancel.is_set():
            raise CancelledError()

    def _progress(self, message, done, total):
        with self._progress_lock:
            self._check_cancel()
            self._message = message
            self._percent = None if total is None else 100 * done / max(1, total)
            self._eta.observe(message.partition(" ")[0], done, total, time.monotonic())

    def _file_verified(self, item, sha, location, created):
        with self._progress_lock:
            self._verified.append((item, sha, location, created))

    def _show_verified(self):
        with self._progress_lock:
            if not self._verified:
                return
            batch, self._verified = self._verified, []
        started = time.perf_counter()
        previous = self._review
        model = previous.model
        for item, sha, location, created in batch:
            if self._move:
                self._moved_paths[item.path] = Path(self._output_path())/location
            item.sha, item.match = sha, str(location)
        groups = []
        for name, group in self._groups:
            remaining = [item for item in group if not item.match]
            if remaining:
                groups.append((name, remaining))
        # Reused files can have multiple sources. Recompute their fractional
        # ribbon weights, and handle moves with the general map builder.
        if not self._move and all(created for _, _, _, created in batch):
            model.copied(item for item, *_ in batch)
            updated = model
        else:
            existing = model.existing.copy()
            for item, _, _, created in batch:
                name = model.target[item.path]
                existing[name] = max(1, existing.get(name, 0) + int(created))
            updated = FolderMap(model.root, model.items, groups, model.ignored, model.excluded,
                                existing, model.staging, model.current_folders)
            updated.colors.update(model.colors)
        review = WebReview(updated, previous=previous)
        matches = previous.scene["matches"].copy()
        for item, *_ in batch:
            matches[updated.row_indices[item.path][0]] = item.match
        review.scene["matches"] = matches
        self._review, self._groups = review, groups
        self._planned = self._changes(groups, Path(self._output_path()))
        self._remap = review.remap(previous)
        self._version += 1
        self._history = PlanHistory()
        if isinstance(self._activity, ImportStats):
            self._activity.record("preview", started)

    def _import(self, destination, items, groups, prefs):
        complete = False
        profile = self._activity if isinstance(self._activity, ImportStats) else None
        if profile:
            profile.start()
        try:
            if self._move:
                count, skipped = move_groups(Path(self._locations["source"]), destination, groups,
                    self._progress, prefs.layout, self._check_cancel, self._file_verified, prefs.search.sources,activity=self._activity,
                    current_folders=self._current_folders)
            else:
                count, skipped = ingest(destination, items, groups, self._progress, prefs.import_what_fits,
                                    prefs.layout, self._check_cancel, self._file_verified, patterned=True,activity=self._activity)
            message = f"{count:,} {'file' if count == 1 else 'files'} {'moved' if self._move else 'verified'}."
            complete = not skipped
            if skipped:
                message += f" {skipped:,} skipped for lack of space. Free space and scan again."
        except CancelledError:
            message = "Import cancelled. Scan again to resume."
        except Exception as error:
            message = self._error_message(error, "Import") + " Scan again to resume."
        finally:
            with self._lock:
                self._show_verified()
                if profile:
                    profile.finish()
                self._import_complete = complete
                self._needs_rescan = not complete
                self._cancel.clear()
                self._busy = self._importing = False
                self._message = message

    def _confirm_close(self, confirm=None):
        with self._lock:
            if not self._importing:
                self._closed.set()
                return True
            worker = self._import_worker
        confirm=confirm or self._window.create_confirmation_dialog
        if not confirm("Stop import and close?",
                "Completed files stay in the destination. Scan the source again to resume. Stop and close?"):
            return False
        self._cancel.set()
        self._closed.set()
        worker.join()
        return True

    def _scan(self, source, destination):
        check = self._check_cancel
        progress = self._progress

        counts = {}

        def publish(items, ignored, excluded, names):
            check()
            existing = {name: counts.get(name, 0) for name in names}
            sources = [source, *(Path(p).resolve() for p in self._preferences.search.sources)]
            current_folders = None
            if self._move and any(destination.is_relative_to(s) for s in sources):
                current_folders = {}
                by_folder = defaultdict(list)
                items = [replace(item, match="", comparison=item.match) for item in items]
                for item in items:
                    parent = item.path.parent
                    name = display_path(parent, destination).as_posix()
                    current_folders[name] = parent
                    by_folder[name].append(item)
                groups = list(by_folder.items())
            else:
                groups = shoot_groups(items, existing, self._layout if self._move else None, self._preferences.search.pattern)
                groups = [(name+"-shoot" if any(s == destination/name for s in sources) else name, group)
                          for name, group in groups]
            model = FolderMap(source, items, groups, ignored, excluded,
                              existing, "." if self._move else "", current_folders=current_folders)
            review = WebReview(model)
            with self._lock:
                check()
                self._remap = review.remap(self._review) if self._review else {}
                self._review = review
                self._groups = groups
                self._current_folders = current_folders
                self._planned = self._changes(groups, destination)
                self._version += 1

        message = "Scan stopped."
        try:
            source, destination = source.resolve(), destination.resolve()
            # The scanner inventories the destination before delivering its first captures.
            def first(items):
                publish(items, [], [], counts)
            items, ignored = scan(source, destination, progress, self._layout, counts, first, check=check, search_times=self._search_times, stats=self._stats, move=self._move, search=self._preferences.search, comparison_root=Path(self._locations["destination"]).resolve())
            publish(items, ignored, [], counts)
            found = sum(bool(i.match) for i in items)
            message = (f"Scan complete · {len(items)-found:,} to {'move' if self._move else 'copy'} · {found:,} already found"
                       if items else "No supported captures found in the configured source folders.")
            if ignored:
                message += f" · {len(ignored):,} unsupported"
            if self._current_folders is not None and items:
                message = "Scan complete · Edit a folder to plan a move."
        except CancelledError:
            message = "Scan cancelled."
        except Exception as error:
            with self._lock:
                self._reset()
            message = self._error_message(error, "Scan")
        finally:
            with self._lock:
                if self._cancel.is_set():
                    self._reset()
                    self._cancel.clear()
                    message = "Scan cancelled."
                self._busy = False
                self._message = message

    def files(self, version, key, page):
        with self._lock:
            review = self._review if version == self._version else None
        if review is None or not isinstance(key, str) or type(page) is not int or page < 0:
            return None
        members = review.members.get(key, ())
        extra = review.extra_paths.get(key, ())
        page_size = 12
        begin,end = page*page_size,(page+1)*page_size
        rows = []
        for i in members[begin:end]:
            path = review.items[i].path
            rows.append(dict(id=i, name=path.name, image=path.suffix.lower() in PREVIEW_TYPES))
        for path in extra[max(0,begin-len(members)):max(0,end-len(members))]:
            rows.append(dict(id=None,name=path.name,image=False))
        total = len(members)+len(extra)
        return dict(rows=rows, total=total, pages=(total+page_size-1)//page_size)

    def _target(self, version, key, capture):
        review = self._review
        if self._busy or version != self._version or not review or key not in review.identities:
            raise ValueError("Select a folder, ribbon or shoot after the scan finishes.")
        identity = review.identities[key]
        members = review.members.get(key, ())
        current = None
        if key.startswith("shoot-"):
            if type(capture) is not int or not 0 <= capture < len(members):
                capture = 0
            current = review.items[members[capture]]
            dest = review.model.target.get(current.path) or review.model.matched_target.get(current.path)
            source,kind = None,None
        elif len(identity)==3:
            source,dest,kind = identity
        else:
            source = identity[1] if identity[0]=="source" else None
            dest = identity[1] if identity[0]=="destination" else None
            kind = None
        group = next((g for name,g in self._groups if name==dest),[])
        editable = bool(group) and kind in (None,"copy")
        return review, members, current, source, dest, group, editable

    def actions(self,version,key,capture):
        with self._lock:
            review,members,current,source,dest,group,editable = self._target(version,key,capture)
            first = review.items[0].when if members else None
            times = [(review.items[i].when-first).total_seconds() for i in (members[0],members[-1])] if members else []
            node = ("destination",dest) if dest else ("source",display_path(current.path.parent,review.model.root)) if current else None
            return dict(source=bool(members or review.extra_paths.get(key)),destination=dest in review.model.existing,
                        rename=editable,split=editable and len(group)>1,
                        merge=editable and (len(self._groups)>1 or
                            (not self._move and any(n != dest for n in review.model.linked_existing))),
                        shoot=review.shoot_by_path[group[0].path] if editable else None,
                        plan=review.keys.get(node) if current else None,times=times,
                        timelineFile=members[0] if members else None,
                        splitName=self._split_name(dest) if editable and len(group)>1 else None)

    def _split_name(self, dest):
        if self._current_folders is not None:
            dest = Path(dest).name or "Shoot"
        return split_name(dest,self._review.model.destinations)

    def dialog(self,version,key,capture,action):
        with self._lock:
            review,members,current,source,dest,group,editable = self._target(version,key,capture)
            choices = review.model.destinations
            selected = 0
            self._dialog_id += 1
            token = self._dialog_id
            self._dialog_rows = []
            folder = None
            if action == "destination" and dest in review.model.existing:
                folder = inside(inside(Path(self._output_path()),review.model.staging),dest)
                title = dest
            elif action == "source":
                title = "Source files"
                rows = [(review.items[i].path,review.model.status(review.items[i])) for i in members]
                rows.extend((p,"Unsupported file type") for p in review.extra_paths.get(key,()))
                if current:
                    selected = next(n for n,i in enumerate(members) if review.items[i] is current)
            elif action=="rename" and editable:
                title = "Change folder"
                files = group if source is None else [i for i in group if i.path.parent==review.model.root/source]
                rows = [(i.path,str(i.when)) for i in files]
            else:
                raise ValueError("This action is unavailable for the selection.")
        if folder is not None:
            rows = directory_files(folder)
        with self._lock:
            if token != self._dialog_id or version != self._version:
                raise ValueError("The preview changed. Select the files again.")
            self._dialog_rows = rows
        return dict(token=token,title=title,name=dest,choices=choices,selected=selected,
                    rows=[dict(name=str(display_path(p,folder or review.model.root)),status=status) for p,status in rows])

    def dialog_photo(self,version,token,index):
        with self._lock:
            if version!=self._version or token!=self._dialog_id or type(index) is not int or not 0<=index<len(self._dialog_rows):
                return None
            path = self._dialog_rows[index][0]
            path = self._moved_paths.get(path, path)
        with self._decoders:
            try:
                stat = path.stat()
                return self._thumbnails(path,stat.st_size,stat.st_mtime_ns,(620,420))
            except OSError:
                return None

    def open_dialog_file(self, version, token, index):
        with self._lock:
            if (self._busy or version != self._version or token != self._dialog_id
                    or type(index) is not int or not 0 <= index < len(self._dialog_rows)):
                raise ValueError("Select a file again.")
            path = self._dialog_rows[index][0]
            path = self._moved_paths.get(path, path)
            if not path.is_file():
                raise ValueError("The selected file is no longer available.")
            open_local(path)

    def edit(self,version,key,capture,action,name,boundary):
        with self._lock:
            review,_,current,source,dest,group,editable = self._target(version,key,capture)
            if not editable:
                raise ValueError("Choose a shoot with incoming files.")
            if action=="split" and name is None:
                name = self._split_name(dest)
            if action in ("rename","shoot_name"):
                name = name.replace("\\","/")
                if name not in review.model.destinations:
                    name = next((d for d in review.model.destinations if d != dest and d.lower() == name.lower()),name)
            if self._current_folders is None or name not in self._current_folders:
                name = output_path(name)
            if action=="split":
                if type(boundary) is not int or not 0<boundary<len(group) or name==dest:
                    raise ValueError("Choose a file after the first and a different folder name.")
                # Use the displayed capture order even when several folders share a timestamp.
                shoot = review.shoot_by_path[group[0].path]
                ordered = [review.items[i] for i in review.members[shoot] if not review.items[i].match]
                keep,moved = ordered[:boundary],ordered[boundary:]
            elif action in ("rename","shoot_name"):
                if name==dest:
                    return review.keys["destination",dest]
                if action=="shoot_name":
                    source = None
                moved = [i for i in group if source is None or i.path.parent==review.model.root/source]
                paths = {i.path for i in moved}
                keep = [i for i in group if i.path not in paths]
            else:
                raise ValueError("Unknown shoot action.")
            groups = list(self._groups)
            i = next(i for i,(n,_) in enumerate(groups) if n==dest)
            groups[i:i+1] = ([(dest,keep)] if keep else []) + [(name,moved)]
            merge_groups(groups,i+bool(keep),name)
            return self._apply(groups,name,dest)

    def _check_outputs(self, destination, groups):
        destination = destination.resolve()
        protected = [Path(self._locations["source"]).resolve(), *(Path(p).resolve() for p in self._preferences.search.sources)]
        if self._current_folders is not None:
            protected = []
        protected.extend(p for p in map(Path,self._preferences.search.destinations) if not destination.is_relative_to(p))
        for name,_ in groups:
            target = (self._current_folders or {}).get(name) or inside(destination, output_path(name))
            if any(target.is_relative_to(p) or p.is_relative_to(target) for p in protected):
                raise ValueError(f"Choose a shoot outside the search folders: {name}")

    def _apply(self,groups,name,previous,record=True):
        changes = self._changes(groups, Path(self._output_path()))
        if self._locations["destination"]:
            self._check_outputs(Path(self._output_path()),changes)
        if self._move:
            move_targets(self._review.model.root, Path(self._output_path()).resolve(), groups, self._layout, self._preferences.search.sources,self._current_folders)
        model = self._review.model.with_groups(groups)
        updated = WebReview(model,previous=self._review)
        if record:
            self._history.record(self._groups,previous)
        self._remap = updated.remap(self._review)
        self._last_folder = name
        self._groups,self._review = groups,updated
        self._planned = changes
        if self._current_folders is not None:
            count = sum(len(items) for _,items in changes)
            self._message = f"{count:,} to move"
        self._version += 1
        return updated.keys.get(("destination",name))

    def merge(self,version,keys,target):
        with self._lock:
            if not isinstance(keys,list) or not all(isinstance(k,str) for k in keys) or target not in keys or len(set(keys)) < 2:
                raise ValueError("Choose at least two shoots and a destination.")
            names = []
            for key in keys:
                _,_,_,_,name,_,editable = self._target(version,key,0)
                existing_target = key == target and not self._move and name in self._review.model.linked_existing
                if not key.startswith("shoot-") or not (editable or existing_target):
                    raise ValueError("Choose shoots with incoming files.")
                names.append(name)
            groups = list(self._groups)
            dest = names[keys.index(target)]
            # A shoot with only verified matches has no incoming group yet.
            if dest not in self._review.model.incoming:
                groups.append((dest, []))
            sources = {i for i,(n,_) in enumerate(groups) if n in names and n != dest}
            combine_shoots(groups,next(i for i,(n,_) in enumerate(groups) if n==dest),sources)
            return self._apply(groups,dest,names[0])

    def restore(self,version,redo):
        with self._lock:
            if self._busy or self._version != version:
                raise ValueError("The preview changed.")
            stack = self._history.redo if redo else self._history.undo
            if not stack:
                raise ValueError("No shoot edit to restore.")
            previous = self._last_folder
            groups,name = self._history.restore(self._groups,previous,redo)
            return self._apply(groups,name,previous,False)

    def apply_edit(self,version,action,key=None,capture=0,value=None,boundary=0):
        """Return the confirmed plan and its focus target in the same bridge response."""
        with self._lock:
            if action in ("undo","redo"):
                selected = self.restore(version,action=="redo")
            elif action=="merge":
                selected = self.merge(version,value,key)
            else:
                selected = self.edit(version,key,capture,action,value,boundary)
            state = self.state(version)
            if "scene" in state:
                # These IDs index the same scan. Capture names, times and copy/found status stay fixed.
                for field in ("paths", "matches", "metadata"):
                    del state["scene"][field]
                state["scene"]["shoots"] = [
                    {field:shoot[field] for field in ("name","dst","sources","routes","found","files")}
                    for shoot in self._review.scene["shoots"]]
                state["scene"]["assignmentsOnly"] = True
            return dict(state,selection=selected)

    def photo(self, version, index, large=False):
        with self._decoders:
            with self._lock:
                if (version != self._version or self._review is None or type(index) is not int
                        or not 0 <= index < len(self._review.items)):
                    return None
                item = self._review.items[index]
                path = self._moved_paths.get(item.path, item.path)
                decode = self._thumbnails
            if large:
                return decode(path, item.size, item.stamp, (1280, 800))
            return decode(path, item.size, item.stamp)


def desktop_page():
    folder = Path(__file__).resolve().parent
    chart = (folder / "gpu_preview.html").read_text(encoding="utf-8")
    shell = (folder / "web_desktop.html").read_text(encoding="utf-8")
    controls, gallery = shell.split("<!-- gallery -->")
    chart = chart.replace('<section id="charts">', '<section id="charts" data-workspace>')
    chart = chart.replace("<h1>Import preview</h1>", "")
    chart = chart.replace('<span class="help">Shift + wheel to pan</span>', '')
    chart = chart.replace('Ctrl + 0 to fit</p>', 'Ctrl + 0 to fit · Shift + wheel to pan · F to open filmstrip · S to split</p>')
    chart = chart.replace('<!-- desktop shoot actions -->',
                          '<button id="shootActions" aria-haspopup="menu" aria-controls="reviewMenu" aria-expanded="false" title="Shift-click to select a range. Ctrl-click to select individual shoots.">Shoot actions</button>')
    return chart.replace("<!-- desktop controls -->", controls).replace("<!-- desktop gallery -->", gallery)


def create_window(api):
    import webview
    webview.settings["ALLOW_FILE_URLS"] = False
    window = webview.create_window("Card Desk", html=desktop_page(),
                                   width=1280, height=880, min_size=(640, 480),
                                   background_color="#f6f8f8", text_select=True)
    window.expose(api.settings, api.save_settings, api.change_search, api.start_import, api.can_eject, api.eject, api.update_state,
                  api.clear_checksums, api.open_reports, api.scan_details, api.open_dialog_file,
                  api.choose, api.choose_output, api.set_move, api.state, api.start_scan, api.cancel_scan, api.files, api.photo,
                  api.actions, api.dialog, api.dialog_photo, api.apply_edit)
    api._window = window
    def finish_restart(event, key, value):
        if key=="restartAcknowledged" and value is True and api._restart_requested:
            window.destroy()
    window.state += finish_restart
    def closing():
        if sys.platform=="darwin" and threading.current_thread() is threading.main_thread():
            # Cocoa delivers windowShouldClose on its UI thread. A pywebview
            # confirmation would synchronously wait for this same thread.
            def confirm(title, message):
                from AppKit import NSAlert, NSAlertSecondButtonReturn
                alert=NSAlert.alloc().init()
                alert.setMessageText_(title)
                alert.setInformativeText_(message)
                alert.addButtonWithTitle_("Keep importing")
                alert.addButtonWithTitle_("Stop and close")
                return alert.runModal()==NSAlertSecondButtonReturn
            return api._confirm_close(confirm)
        return api._confirm_close()
    window.events.closing += closing
    window.events.closed += api._closed.set
    if sys.platform == "win32":
        def require_webview2(renderer):
            if renderer != "edgechromium":
                import ctypes
                ctypes.windll.user32.MessageBoxW(0, "Install the Microsoft Edge WebView2 Runtime, then reopen Card Desk.",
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


def run_web(installed=False):
    import webview
    engine = "edgechromium" if sys.platform == "win32" else None
    if "--installed-smoke-test" in sys.argv:
        from prototypes.web_desktop_smoke import check_installed
        check_installed(ReviewAPI, create_window, engine)
    elif "--smoke-test" in sys.argv:
        from prototypes.web_desktop_smoke import run_smoke
        run_smoke(ReviewAPI, create_window, engine)
    else:
        prototype_marker=Path(__file__).resolve().parents[1]/"prototype-build"
        updates=None
        if installed and getattr(sys,"frozen",False) and not prototype_marker.is_file():
            updates=UpdateSession()
        api=ReviewAPI(Preferences.load(), updates=updates)
        create_window(api)
        webview.start(gui=engine)
        if api._scan_worker:
            api._scan_worker.join()
        if updates:
            try:
                updates.install_on_quit(restart=api._restart_requested)
            except (OSError, ValueError) as error:
                record_error(error, "Starting update")
                if sys.platform == "win32":
                    import ctypes
                    ctypes.windll.user32.MessageBoxW(0, str(error), "Update could not start", 0x10)
                elif sys.platform == "darwin":
                    from AppKit import NSAlert
                    alert = NSAlert.alloc().init()
                    alert.setMessageText_("Update could not start")
                    alert.setInformativeText_(str(error))
                    alert.runModal()


if __name__ == "__main__":
    run_web()

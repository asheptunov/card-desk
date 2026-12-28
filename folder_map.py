"""Folder connections for the import preview."""
from collections import Counter, defaultdict
from copy import copy
from pathlib import Path
from intake_settings import display_path


COLORS=("#177568","#426bb2","#b25b24","#8a599c","#726624","#356e86")
FOUND_COLOR = "#afb8be"
COPY_LABEL = "⧉ To copy"
FOUND_LABEL = "Already found"
UNSUPPORTED_COLOR = "#c9bdad"


class FolderMap:
    def __init__(self,root,items,groups,ignored,excluded,existing,staging=None,current_folders=None):
        self.root=root
        self.staging=staging
        self.current_folders=current_folders
        self.existing=existing
        self.excluded=set(excluded)
        self.ignored=tuple(ignored)
        self.items=items
        self.target={item.path:name for name,group in groups for item in group}
        self.incoming=Counter(self.target.values())
        self.flows=defaultdict(Counter)
        self.matched_target = {}
        self.matched_flows = defaultdict(Counter)
        self.matched_weights = defaultdict(Counter)
        self.linked_existing = Counter()
        matches = defaultdict(Counter)
        self.found=Counter()
        self.unsupported=Counter()
        self.rows=defaultdict(list)
        relative = {}
        self.item_sources = []
        self.row_indices = {}
        for item in items:
            parent = item.path.parent
            if parent not in relative:
                relative[parent] = display_path(parent,root)
            folder = relative[parent]
            self.item_sources.append(folder)
            target=self.target.get(item.path)
            if target is None:
                self.found[folder]+=1
                status=f"Already found · {item.match}"
                path = Path(item.match)
                if staging is not None and not path.is_absolute() and path.is_relative_to(staging):
                    name = next((p.as_posix() for p in path.relative_to(staging).parents if p.as_posix() in existing), None)
                    if name:
                        self.matched_target[item.path] = name
                        self.matched_flows[folder][name] += 1
                        matches[name,path][folder] += 1
            else:
                self.flows[folder][target]+=1
                status=f"To {target}"
            self.row_indices[item.path] = (len(self.item_sources)-1, len(self.rows[folder]))
            self.rows[folder].append((item.path,status))
        # Multiple card files may match a single existing file.
        for (name,path), sources in matches.items():
            self.linked_existing[name] += 1
            copies = sum(sources.values())
            for folder, count in sources.items():
                self.matched_weights[folder][name] += count / copies
        for rel in self.ignored:
            folder=Path(rel).parent
            self.unsupported[folder]+=1
            self.rows[folder].append((root/rel,"Unsupported file type"))
        self.sources=sorted(set(self.rows)|self.excluded,key=lambda p:(p in self.excluded,str(p).casefold()))
        self._set_destinations()

    def _set_destinations(self):
        self.destinations=sorted(set(self.existing)|set(self.incoming),key=lambda n:(n not in self.incoming,n.casefold()))
        self.colors={name:COLORS[i%len(COLORS)] for i,name in enumerate(sorted(self.incoming))}

    def copied(self, batch):
        """Apply newly created files to this live copy preview under the UI lock."""
        for item in batch:
            path = item.path
            index, row = self.row_indices[path]
            source = self.item_sources[index]
            dest = self.target.pop(path)
            self.incoming[dest] -= 1
            if not self.incoming[dest]:
                del self.incoming[dest]
            self.flows[source][dest] -= 1
            if not self.flows[source][dest]:
                del self.flows[source][dest]
            self.rows[source][row] = (path, f"Already found · {item.match}")
            self.found[source] += 1
            self.matched_target[path] = dest
            self.matched_flows[source][dest] += 1
            self.matched_weights[source][dest] += 1
            self.linked_existing[dest] += 1
            self.existing[dest] = self.existing.get(dest, 0) + 1
        self.destinations.sort(key=lambda n: (n not in self.incoming, n.casefold()))

    def with_groups(self,groups):
        """Reassign incoming files within the same scan, sharing its immutable match inventory."""
        updated = copy(self)
        updated.target = {item.path:name for name,group in groups for item in group}
        updated.incoming = Counter(updated.target.values())
        updated.flows = defaultdict(Counter)
        updated.rows = self.rows.copy()
        for source,rows in self.rows.items():
            revised = None
            for index,(path,status) in enumerate(rows):
                name = updated.target.get(path)
                if name is None:
                    continue
                updated.flows[source][name] += 1
                if self.target[path]!=name:
                    if revised is None:
                        revised = list(rows)
                    revised[index] = path,"To "+name
            if revised is not None:
                updated.rows[source] = revised
        updated._set_destinations()
        return updated

    def summary(self, side, key):
        if self.current_folders is not None:
            count = self.incoming[key] if side=="destination" else len(self.rows.get(key, ()))
            return f"{count:,} {'file' if count == 1 else 'files'}"
        label = "To move" if self.staging == "." else COPY_LABEL
        if side == "destination":
            incoming = self.incoming[key]
            return f"{label} · {incoming:,}" if incoming else f"Existing · {self.existing.get(key, 0):,}"
        total = len(self.rows.get(key, ()))
        if self.flows.get(key):
            return f"{label} · {sum(self.flows[key].values()):,}"
        if self.found[key] and self.found[key] == total:
            return f"{FOUND_LABEL} · {total:,}"
        if key in self.excluded:
            return "Outside scan"
        return "1 file" if total == 1 else f"{total:,} files"

    def status(self, item):
        if item.match:
            return item.match
        if self.current_folders is None:
            return "To move" if self.staging == "." else "To import"
        name = self.target[item.path]
        status = "In place" if self.current_folders.get(name) == item.path.parent else f"Move to {name}"
        return f"{status} · Also found at {item.comparison}" if item.comparison else status


def section_identity(side, key, color):
    if side == "destination":
        return None,key,"unmatched"
    return key,None,"unsupported" if color == UNSUPPORTED_COLOR else "unlinked"


def folder_bands(m, full_height, min_band):
    """Size the two ends of each ribbon independently of the chart renderer."""
    largest = max([1, *(len(rows) for rows in m.rows.values()),
                   *(m.incoming[d] + m.existing.get(d, 0) for d in m.destinations)])
    scale = full_height / largest
    dest_order = {d: i for i, d in enumerate(m.destinations)}
    routes = []
    heights = Counter()
    ends = {}
    for s in m.sources:
        copies = m.flows.get(s, {})
        found = m.matched_flows.get(s, {})
        for d in sorted(copies.keys() | found.keys(), key=dest_order.__getitem__):
            for kind, count, dest_count in (("copy", copies.get(d, 0), copies.get(d, 0)),
                                            ("found", found.get(d, 0), m.matched_weights.get(s, {}).get(d, 0))):
                if count:
                    h1, h2 = max(min_band, count * scale), max(min_band, dest_count * scale)
                    routes.append((s, d, kind, h1, h2))
                    heights["source", s] += h1
                    heights["destination", d] += h2
        ends["source", s] = [(m.found[s] - sum(found.values()), FOUND_COLOR, "already found · no linked folder"),
                             (m.unsupported[s], UNSUPPORTED_COLOR, "unsupported")]
    for d in m.destinations:
        ends["destination", d] = [(m.existing.get(d, 0) - m.linked_existing[d], FOUND_COLOR, "unmatched")]
    ends = {key: [(n, color, label, max(min_band, n * scale)) for n, color, label in parts if n]
            for key, parts in ends.items()}
    return routes, heights, ends

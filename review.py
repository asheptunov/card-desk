"""Review a scan without changing any files."""
import struct


def exif_labels(data, base, order):
    """Read only fields wholly contained in the already-loaded TIFF header."""
    def fields(offset):
        pos = base + offset
        count, = struct.unpack_from(order + "H", data, pos)
        if pos + 2 + 12 * count > len(data):
            return {}
        result = {}
        for i in range(count):
            entry = pos + 2 + i * 12
            tag, kind, n, value = struct.unpack_from(order + "HHII", data, entry)
            unit = {2: 1, 4: 4, 5: 8}.get(kind)
            if not unit or not n or n * unit > 2048:
                continue
            start = entry + 8 if n * unit <= 4 else base + value
            raw = data[start:start + n * unit]
            if len(raw) != n * unit:
                continue
            if kind == 2:
                result[tag] = raw.split(b"\0")[0].decode("ascii", "replace").strip()
            elif kind == 4 and n == 1:
                result[tag] = value
            elif kind == 5 and n == 3:
                pairs = struct.iter_unpack(order + "II", raw)
                values = [a/b for a,b in pairs if b]
                if len(values) == 3:
                    result[tag] = values[0] + values[1]/60 + values[2]/3600
        return result
    result = {}
    try:
        root = fields(struct.unpack_from(order+"I",data,base+4)[0])
        if isinstance(root.get(272),str) and root[272]:
            result["Camera"] = root[272]
        if isinstance(root.get(34665),int):
            lens = fields(root[34665]).get(42036)
            if isinstance(lens,str) and lens:
                result["Lens"] = lens
        if isinstance(root.get(34853),int):
            gps = fields(root[34853])
            if gps.get(1) in ("N","S") and gps.get(3) in ("E","W"):
                lat, lon = gps.get(2), gps.get(4)
                if isinstance(lat,float) and isinstance(lon,float) and lat<=90 and lon<=180:
                    result["Location"] = f"{lat if gps[1]=='N' else -lat:.2f}, {lon if gps[3]=='E' else -lon:.2f}"
    except (struct.error, OverflowError):
        pass
    return result


def folder_list(stage):
    if not stage.exists():
        return []
    return sorted((p.name for p in stage.iterdir() if not p.name.startswith(".")
                   and not p.is_symlink() and p.is_dir() and p.resolve().parent==stage.resolve()),key=str.casefold)


class PlanHistory:
    """Group edits replace file lists, so snapshots only copy the folder list."""
    def __init__(self):
        self.undo = []
        self.redo = []

    def record(self, groups, selected):
        self.undo.append((list(groups), selected))
        self.redo.clear()

    def restore(self, groups, selected, redo=False):
        source, target = (self.redo, self.undo) if redo else (self.undo, self.redo)
        if not source:
            return None
        target.append((list(groups), selected))
        return source.pop()


def split_name(name, existing):
    used = {folder.casefold() for folder in existing}
    number = 2
    while True:
        suffix = f"-{number}"
        parent, separator, leaf = name.rpartition("/")
        candidate = parent + separator + leaf[:160-len(suffix)] + suffix
        if candidate.casefold() not in used:
            return candidate
        number += 1


def combine_shoots(groups,target,sources):
    """Keep the target folder and return its index in the updated plan."""
    name,items = groups[target]
    combined = items + [item for i in sorted(sources) for item in groups[i][1]]
    groups[target] = (name,sorted(combined,key=lambda x:(x.when,str(x.path))))
    groups[:] = [group for i,group in enumerate(groups) if i not in sources]
    return target - sum(i < target for i in sources)


def merge_groups(groups,index,name):
    """Assign a shoot to a folder, combining its time window with any existing assignment."""
    moved = groups[index][1]
    for i,(other,_) in enumerate(groups):
        if i != index and other == name:
            combine_shoots(groups,i,{index})
            return
    groups[index] = (name,moved)


def outside_scan(root,included):
    """Show excluded branches without opening or counting the files inside them."""
    if root in included:
        return []
    parents={ancestor for folder in included for ancestor in folder.parents
             if ancestor==root or root in ancestor.parents}
    skipped=[]
    for parent in parents:
        for child in parent.iterdir():
            if child not in included and child not in parents and child.is_dir():
                skipped.append(child.relative_to(root))
    return skipped

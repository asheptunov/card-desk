"""Chart geometry and selection membership for the GPU review windows."""
from collections import Counter, defaultdict
from datetime import timedelta
from intake_settings import display_path

from file_browser import IMAGE_TYPES, RAW_TYPES
from folder_map import FOUND_COLOR, folder_bands, section_identity


def capture_clusters(model):
    clusters = []
    routes = []
    latest = {}
    for i, item in enumerate(model.items):
        dest = model.target.get(item.path) or model.matched_target.get(item.path)
        kind = "found" if item.match else "copy"
        route = (model.item_sources[i], dest, kind)
        routes.append(route)
        key = dest, item.match == "import history"
        cluster = latest.get(key)
        if cluster is None or (dest is None and item.when - model.items[cluster[-1]].when > timedelta(minutes=60)):
            cluster = []
            clusters.append(cluster)
            latest[key] = cluster
        cluster.append(i)
    return routes, clusters


class WebReview:
    def __init__(self, model, full_height=72, min_band=20/3, *, previous=None):
        self.items = model.items
        self.model = model
        self.extra_paths = defaultdict(list)
        self.members = defaultdict(list)
        self.identities = {}
        self.keys = {}
        self.shoot_by_path = {}
        bands, heights, endings = folder_bands(model, full_height, min_band)
        folders = {"source": [], "destination": []}
        indices = {}
        ends = []
        for side, names in (("source", model.sources), ("destination", model.destinations)):
            indices[side] = {name: i for i, name in enumerate(names)}
            for i, name in enumerate(names):
                node = side, name
                self._register(f"{side}-{i}", node)
                height = heights[node]
                for count, color, label, h in endings[node]:
                    key = f"end-{len(ends)}"
                    self._register(key,section_identity(side,name,color))
                    ends.append(dict(side=side, node=i, y=height, h=h, color=color,
                                     key=key, label=f"{count:,} {label}"))
                    height += h
                title = str(name) if str(name) != "." else model.root.name or "Source"
                folders[side].append(dict(name=title, summary=model.summary(side, name), height=height))

        routes = []
        offsets = Counter()
        for source, dest, kind, lh, rh in bands:
            left, right = ("source", source), ("destination", dest)
            counts = model.flows if kind == "copy" else model.matched_flows
            routes.append(((source, dest, kind), dict(
                src=indices["source"][source], dst=indices["destination"][dest], kind=kind,
                files=counts[source][dest], color=model.colors[dest] if kind == "copy" else FOUND_COLOR,
                left=offsets[left], right=offsets[right], lh=lh, rh=rh)))
            if model.current_folders is not None and model.current_folders.get(dest) == model.root/source:
                routes[-1][1].update(color=FOUND_COLOR, stationary=True)
            offsets[left] += lh
            offsets[right] += rh
        routes.sort(key=lambda pair: max(pair[1]["lh"], pair[1]["rh"]), reverse=True)
        route_ids = {identity: i for i, (identity, _) in enumerate(routes)}
        for identity, i in route_ids.items():
            self._register(f"route-{i}", identity)

        assignments, clusters = capture_clusters(model)
        shoots = []
        first = self.items[0].when if self.items else None
        if previous is not None and previous.items is self.items:
            self.names,self.photo,self.times = previous.names,previous.photo,previous.times
        else:
            photo_types = IMAGE_TYPES | RAW_TYPES
            self.names = [item.path.name for item in self.items]
            self.photo = [item.path.suffix.lower() in photo_types for item in self.items]
            self.times = [(item.when-first).total_seconds() for item in self.items]
        for n, cluster in enumerate(clusters):
            i = cluster[0]
            dest = assignments[i][1]
            name = dest or ("Import history" if self.items[i].match == "import history" else "Other existing files")
            linked = {assignments[j] for j in cluster}
            shoots.append(dict(name=name, dst=indices["destination"].get(dest),
                               sources=sorted({indices["source"][s] for s, _, _ in linked}),
                               routes=sorted(route_ids[r] for r in linked if r in route_ids),
                               found=all(kind == "found" or (model.current_folders is not None and
                                         model.current_folders.get(dest) == model.root/source)
                                         for source,dest,kind in linked),
                               files=cluster,
                               names=[self.names[j] for j in cluster],
                               photos=[k for k,j in enumerate(cluster) if self.photo[j]],
                               incoming=[k for k,j in enumerate(cluster) if not self.items[j].match],
                               times=[self.times[j] for j in cluster]))
            key = f"shoot-{n}"
            self._register(key, ("shoot", self.items[i].path))
            self.members[key] = cluster
            for j in cluster:
                self.shoot_by_path[self.items[j].path] = key

        for i, route in enumerate(assignments):
            source, dest, _ = route
            self.members[self.keys["source", source]].append(i)
            if dest is not None:
                self.members[self.keys["destination", dest]].append(i)
            if route in route_ids:
                self.members[self.keys[route]].append(i)
                pair = source, dest, None
                if pair not in self.keys:
                    self._register(f"pair-{indices['source'][source]}-{indices['destination'][dest]}",pair)
                self.members[self.keys[pair]].append(i)
            elif dest is None:
                self.members[self.keys[source,None,"unlinked"]].append(i)
        for source,rows in model.rows.items():
            for path,status in rows:
                if status == "Unsupported file type":
                    self.extra_paths[self.keys["source",source]].append(path)
                    self.extra_paths[self.keys[source,None,"unsupported"]].append(path)
        for n, source in enumerate(model.sources):
            folders["source"][n]["caption"] = (f"{sum(model.flows.get(source, {}).values()):,} to {'move' if model.staging == '.' else 'copy'} · "
                f"{model.found[source]:,} already found · {model.unsupported[source]:,} unsupported"
                if source not in model.excluded else "Outside scan")
        for n, dest in enumerate(model.destinations):
            folders["destination"][n]["existing"] = dest in model.existing
            caption = f"{model.existing.get(dest, 0):,} existing · {model.incoming[dest]:,} incoming"
            members = self.members[self.keys["destination", dest]]
            incoming = [self.items[i] for i in members if not self.items[i].match]
            if incoming:
                caption += (f" · {incoming[0].when} – {incoming[-1].when}"
                            f" · {sum(item.size for item in incoming)/2**30:.2f} GiB planned")
            folders["destination"][n]["caption"] = caption
        if model.current_folders is not None:
            for side in folders.values():
                for node in side:
                    node["caption"] = node["summary"]
        self.scene = dict(folders=folders, routes=[r for _, r in routes], ends=ends, shoots=shoots, staging=model.staging,
                          paths=previous.scene["paths"] if previous else [str(display_path(item.path,model.root)) for item in self.items],
                          matches=previous.scene["matches"] if previous else [str(item.match or "") for item in self.items],
                          metadata=previous.scene["metadata"] if previous else [item.labels or {} for item in self.items],
                          start=first.isoformat() + "Z" if first else None,
                          seconds=max(1, (self.items[-1].when - first).total_seconds()) if first else 1,
                          captures=len(self.items))

    def _register(self, key, identity):
        self.keys[identity] = key
        self.identities[key] = identity

    def remap(self, earlier):
        return {key: self.shoot_by_path.get(identity[1]) if identity[0] == "shoot" else self.keys.get(identity)
                for key, identity in earlier.identities.items()}

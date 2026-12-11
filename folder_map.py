"""Folder connections for the import preview."""
import tkinter as tk
import math
import time
import sys
from collections import Counter, defaultdict
from copy import copy
from bisect import bisect_left, bisect_right
from functools import lru_cache
from pathlib import Path
from random import Random
from tkinter import font, ttk
from timeline_navigation import AnimationClock, ViewMotion, wheel_steps

try:
    from PIL import Image, ImageChops, ImageDraw, ImageTk
except ImportError:
    Image = None

COLORS=("#177568","#426bb2","#b25b24","#8a599c","#726624","#356e86")
FOUND_COLOR = "#afb8be"
COPY_LABEL = "⧉ To copy"
FOUND_LABEL = "Already found"
UNSUPPORTED_COLOR = "#c9bdad"
STRIPE_SPACING = 14
MUTED_CHANNELS = [round(.32*value+.68*246) for value in range(256)]


def draw_copy_stripes(canvas, left, top, right, bottom, color, tags):
    """Draw the clipped parallel stripes as a single canvas item."""
    path = []
    bridges = []
    half_width = math.sqrt(2)
    for phase in range(math.ceil((left+top-half_width)/STRIPE_SPACING)*STRIPE_SPACING,
                       math.ceil(right+bottom+half_width), STRIPE_SPACING):
        lo, hi = max(left+top,phase-half_width), min(right+bottom,phase+half_width)
        start = (max(left,lo-bottom), min(bottom,lo-left))
        bridges.append(start)
        path.extend((start,(min(right,lo-top),max(top,lo-right))))
        if lo < right+top < hi:
            path.append((right,top))
        path.extend(((min(right,hi-top),max(top,hi-right)),(max(left,hi-bottom),min(bottom,hi-left))))
        if lo < left+bottom < hi:
            path.append((left,bottom))
        path.append(start)
    if path:
        # Connect back through the same starting points in reverse.
        # Each subpath is closed before the connector to the next one.
        path.extend(reversed(bridges))
        canvas.create_polygon(path,fill=color,outline="",tags=tags)


@lru_cache(maxsize=256)
def muted_color(color):
    channels = (int(color[i:i+2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{MUTED_CHANNELS[c]:02x}" for c in channels)


@lru_cache(maxsize=256)
def rgb(color):
    return tuple(int(color[i:i+2], 16) for i in (1, 3, 5))


@lru_cache(maxsize=2048)
def mix_color(start, end, amount):
    return "#" + "".join(f"{round(a+(b-a)*amount):02x}" for a,b in zip(rgb(start), rgb(end)))


def motion_enabled():
    if sys.platform == "win32":
        import ctypes
        enabled = ctypes.c_int(1)
        if ctypes.windll.user32.SystemParametersInfoW(0x1042, 0, ctypes.byref(enabled), 0):
            return bool(enabled.value)
    elif sys.platform == "darwin":
        import subprocess
        setting = subprocess.run(["/usr/bin/defaults", "read", "com.apple.universalaccess", "reduceMotion"],
                                 capture_output=True)
        return setting.stdout.strip() not in (b"1", b"true")
    return True


# A focused copy stream travels ten times as fast as its idle drift.
FLOW_IDLE_SPEED = .16
FLOW_FOCUS_SPEED = 1.6
FLOW_RESPONSE = .12


def advance_flow_clocks(clocks, routes, focused, dt):
    """Integrate speed per ribbon so existing particles keep their positions on focus changes."""
    ease = -math.expm1(-dt/FLOW_RESPONSE)
    for route in routes:
        phase, speed = clocks.get(route, (0., FLOW_IDLE_SPEED))
        target = FLOW_FOCUS_SPEED if route in focused else FLOW_IDLE_SPEED
        gain = (target-speed)*ease
        clocks[route] = phase + target*dt - gain*FLOW_RESPONSE, speed + gain


class HoverSurface:
    """Cache visible route IDs so hover changes need only a palette lookup."""

    def __init__(self,size,routes,gutter):
        self.grains = {}
        self.gutter = gutter
        self.ids = {route:n for n,route in enumerate(routes,1)}
        self.routes = [None, *routes]
        left,right = gutter
        edges = sorted({0,left,*(round(left+(right-left)*i/4) for i in range(1,4)),right,size[0]})
        self.columns = list(zip(edges,edges[1:]))
        self.rows = {}
        self.pending_tiles = {}
        self.levels = 256 if len(routes)<256 else 65536
        self.owners = Image.new("L" if self.levels==256 else "I",size)
        self.rims = Image.new("L",size)
        self.owner_draw = ImageDraw.Draw(self.owners)
        self.rim_draw = ImageDraw.Draw(self.rims)

    def add(self,route,upper,lower):
        face = upper+lower
        self.owner_draw.polygon(face,fill=self.ids[route])
        self.rim_draw.polygon(face,fill=0)
        self.rim_draw.line(upper,fill=255)
        self.rim_draw.line(lower,fill=255)
        # Keep the two flat ends separate from the long diagonal in the
        # gutter. A change to a narrow band often touches only a few rows.
        xs = [p[0] for p in upper]
        bottom_edge = lower[::-1]
        bounds = []
        for left,right in self.columns:
            first = max(0,bisect_right(xs,left)-1)
            last = min(len(xs)-1,bisect_left(xs,right))
            top = min(upper[first][1],upper[last][1])
            bottom = max(bottom_edge[first][1],bottom_edge[last][1])
            bounds.append((max(0,math.floor(top)-1),min(self.owners.height,math.ceil(bottom)+2)))
        self.rows[route] = bounds

    def seed_particles(self, route, a, b, lh, rh):
        # The seed identifies the route even when scrolling changes paint order.
        rng = Random(str(route))
        grains = []
        self.grains[route] = grains
        count = min(288, math.ceil(16*math.sqrt((lh+rh)/2)))
        for _ in range(4*count):
            lane = rng.uniform(.09,.91)
            grains.append((a+lh*lane,b+rh*lane,
                           rng.random(),rng.uniform(.075,.155),rng.choice((1,1,2)),
                           rng.randint(115,195)))

    def draw_particles(self, frame, y_offset, clocks):
        """Blend flecks into the displayed colors, clipped to their visible copy ribbon."""
        width,height = frame.size
        left,right = self.gutter
        owners = self.owners.load()
        pen = ImageDraw.Draw(frame, "RGBA")
        for route, grains in self.grains.items():
            now, speed = clocks[route]
            focus = min(1.,max(0.,(speed-FLOW_IDLE_SPEED)/(FLOW_FOCUS_SPEED-FLOW_IDLE_SPEED)))
            owner = self.ids[route]
            idle_count = len(grains)//2
            for i,(a,b,phase,rate,radius,alpha) in enumerate(grains):
                if i >= idle_count:
                    if focus < 1/510:
                        break
                    alpha *= focus
                u = (phase + now*rate) % 1
                x = u*(width-1)
                t = min(1,max(0,(x-left)/(right-left)))
                if 0 < t < 1:
                    x = left+(right-left)*(1.5*t-1.5*t*t+t*t*t)
                x = round(x)
                y = round(a+(b-a)*t*t*(3-2*t))
                if not (radius <= x < width-radius and y_offset+radius <= y < y_offset+height-radius):
                    continue
                # Check the small sprite footprint at crossings and along rims.
                if any(owners[xx,yy] != owner for xx in (x-radius,x,x+radius) for yy in (y-radius,y,y+radius)):
                    continue
                y -= y_offset
                opacity = round(alpha*min(1,u/.026,(1-u)/.026))
                pen.ellipse((x-radius,y-radius,x+radius,y+radius), fill=(246,248,248,opacity))

    def tiles(self, routes):
        for i,(left,right) in enumerate(self.columns):
            rows = {}
            for route in routes:
                if route in self.rows:
                    y,z = self.rows[route][i]
                    if y >= z:
                        continue
                    for row in range(y//96,(z-1)//96+1):
                        top,bottom = rows.get(row,(z,y))
                        rows[row] = min(y,top),max(z,bottom)
            for row,(y,z) in rows.items():
                top,bottom = row*96,min((row+1)*96,self.owners.height)
                yield (left,top,right,bottom),(left,max(y,top),right,min(z,bottom))

    def route_mask(self,routes,box=None):
        table = bytearray(self.levels)
        for route in routes:
            if route in self.ids:
                table[self.ids[route]] = 255
        owners = self.owners.crop(box) if box else self.owners
        return owners.point(table,"L")

    def finish(self,bitmap,selected,dimmed_gutter=None,gutter_x=0):
        self.normal = bitmap
        self.hot = bitmap.copy()
        self.hot.paste("#527582",mask=self.rims)
        dim = self.route_mask(self.ids.keys()-selected)
        muted = bitmap.point(MUTED_CHANNELS*3)
        if dimmed_gutter is not None:
            muted.paste(dimmed_gutter,(gutter_x,0))
        self.filtered = Image.composite(muted,bitmap,dim)

    def paint(self,filtering,hovered):
        if not filtering:
            return self.normal
        if not hovered:
            return self.filtered
        return Image.composite(self.hot,self.filtered,self.route_mask(hovered))

    def patch(self, filtering, hovered, box, mask=None):
        if not filtering:
            return self.normal.crop(box)
        pixels = self.filtered.crop(box)
        if hovered:
            pixels.paste(self.hot.crop(box), mask=mask.crop(box) if mask is not None else self.route_mask(hovered,box))
        return pixels


class FolderMap:
    def __init__(self,root,items,groups,ignored,excluded,existing,staging=None):
        self.root=root
        self.staging=staging
        self.existing=existing
        self.excluded=set(excluded)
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
        for item in items:
            parent = item.path.parent
            if parent not in relative:
                relative[parent] = parent.relative_to(root)
            folder = relative[parent]
            self.item_sources.append(folder)
            target=self.target.get(item.path)
            if target is None:
                self.found[folder]+=1
                status=f"Already found · {item.match}"
                path = Path(item.match)
                if staging and path.is_relative_to(staging):
                    parts = path.relative_to(staging).parts
                    if len(parts) > 1 and parts[0] in existing:
                        name = parts[0]
                        self.matched_target[item.path] = name
                        self.matched_flows[folder][name] += 1
                        matches[path][folder] += 1
            else:
                self.flows[folder][target]+=1
                status=f"To {target}"
            self.rows[folder].append((item.path,status))
        # Multiple card files may match a single existing file.
        for path, sources in matches.items():
            name = path.relative_to(staging).parts[0]
            self.linked_existing[name] += 1
            copies = sum(sources.values())
            for folder, count in sources.items():
                self.matched_weights[folder][name] += count / copies
        for rel in ignored:
            folder=Path(rel).parent
            self.unsupported[folder]+=1
            self.rows[folder].append((root/rel,"Unsupported file type"))
        self.sources=sorted(set(self.rows)|self.excluded,key=lambda p:(p in self.excluded,str(p).casefold()))
        self._set_destinations()

    def _set_destinations(self):
        self.destinations=sorted(set(self.existing)|set(self.incoming),key=lambda n:(n not in self.incoming,n.casefold()))
        self.colors={name:COLORS[i%len(COLORS)] for i,name in enumerate(sorted(self.incoming))}
        self.source=self.destination=self.band=None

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

    def check_rename(self,current,name):
        if name!=current and any(other.casefold()==name.casefold() and (other!=current or other in self.existing)
                                 for other in self.destinations):
            raise ValueError("That folder already exists. Choose another name.")

    def summary(self, side, key):
        if side == "destination":
            incoming = self.incoming[key]
            return f"{COPY_LABEL} · {incoming:,}" if incoming else f"Existing · {self.existing.get(key, 0):,}"
        total = len(self.rows.get(key, ()))
        if self.flows.get(key):
            return f"{COPY_LABEL} · {sum(self.flows[key].values()):,}"
        if self.found[key] and self.found[key] == total:
            return f"{FOUND_LABEL} · {total:,}"
        if key in self.excluded:
            return "Outside scan"
        return "1 file" if total == 1 else f"{total:,} files"

    def choose(self,side,key):
        self.band=None
        if side=="source":
            self.source=None if self.source==key else key
            if self.source is not None and not self.connected():
                self.destination=None
        else:
            self.destination=None if self.destination==key else key
            if self.destination is not None and self.source is not None and not self.connected():
                self.source=None

    def connected(self):
        return any(self.destination in routes.get(self.source, {}) for routes in (self.flows, self.matched_flows))

    def paths(self):
        if self.source is None and self.destination is None:
            return None
        if self.destination is not None:
            if self.band == "unmatched":
                return set()
            mappings = {"copy": self.target, "found": self.matched_target}
            selected = (mappings[self.band],) if self.band else mappings.values()
            return {p for mapping in selected for p, name in mapping.items() if name == self.destination
                    and (self.source is None or p.parent == self.root / self.source)}
        rows = self.rows.get(self.source,())
        if self.band == "unsupported":
            return {p for p,status in rows if status == "Unsupported file type"}
        if self.band == "unlinked":
            return {p for p,status in rows if p not in self.matched_target and status.startswith("Already found")}
        return {p for p,_ in rows}

    def caption(self):
        s,d=self.source,self.destination
        if self.band in ("unmatched","unlinked","unsupported"):
            label = {"unmatched":"Unmatched destination files","unlinked":"Already found · no linked folder",
                     "unsupported":"Unsupported files"}[self.band]
            return f"{s if s is not None else d} · {label}"
        if s is not None and d is not None:
            counts = []
            if self.band != "found" and self.flows[s][d]:
                counts.append(f"{self.flows[s][d]:,} to copy")
            if self.band != "copy" and self.matched_flows[s][d]:
                counts.append(f"{self.matched_flows[s][d]:,} already found")
            return f"{s} → {d} · {' · '.join(counts)}"
        if s in self.excluded:
            return f"{s} · Outside scan"
        if s is not None:
            return f"{s} · {sum(self.flows.get(s,{}).values()):,} to copy · {self.found[s]:,} already found · {self.unsupported[s]:,} unsupported"
        if d is not None:
            return f"{d} · {self.existing.get(d,0):,} existing · {self.incoming[d]:,} incoming"
        return ""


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


class FolderFlowView(ttk.Frame):
    """A shared scrolling surface keeps every ribbon attached to both folders."""

    def __init__(self, parent, choose_folder, choose_flow, clear_selection):
        super().__init__(parent)
        self.choose_folder = choose_folder
        self.choose_flow = choose_flow
        self.clear_selection = clear_selection
        self.model = None
        self.nodes = {}
        self.edges = {}
        self.hit_targets = {}
        self.borders = {}
        self.band_labels = {}
        self.count_text = {}
        self.curves = {}
        self.render_pending = None
        self.curve_image = None
        self.display_bitmap = None
        self.hover_surface = None
        self.display_styles = {}
        self.target_styles = {}
        self.transition_timer = None
        self.fade_clock = AnimationClock()
        self.transition_duration = 0
        self.fading_surface = False
        self.display_origin = None
        self.scroll_position = None
        self.hover = None
        self.leave_timer = None
        self.heading_text = {}
        self.selection = (None, None, None)
        self.selected_routes = set()
        self.timeline_selection = set()
        self.timeline_hover = set()
        self.emphasized = set()
        self.allow_motion = motion_enabled()
        self.animate = Image is not None and self.allow_motion
        self.flow_timer = self.flow_image = None
        self.flow_clocks = {}
        self.last_flow_frame = time.monotonic()
        self.heading_font = font.nametofont("TkDefaultFont", root=self)
        self.count_font = self.heading_font.copy()
        self.count_font.configure(size=8)
        self.measure_count = lru_cache(maxsize=2048)(self.count_font.measure)
        self.heading_width = self.font_signature = None
        self.canvas = tk.Canvas(self, height=115, borderwidth=0, highlightthickness=0,
                                background="#f6f8f8", takefocus=True)
        # A native label can stack above the folder buttons embedded in the canvas.
        self.count_tip = tk.Label(self.canvas, background="#fffef8", foreground="#203236",
                                  highlightbackground="#87989c", highlightthickness=1,
                                  font=self.count_font, padx=6, pady=3, takefocus=False)
        self.scroll_motion = ViewMotion(self.canvas)
        self.zoom_motion = ViewMotion(self.canvas)
        self.zoom_scale = 1.0
        self.smooth_scrolling = True
        scroll = ttk.Scrollbar(self, command=self.yview)
        def scrolled(first, last):
            scroll.set(first, last)
            if first != self.scroll_position:
                self.scroll_position = first
                self.count_tip.place_forget()
                top = int(self.canvas.canvasy(0))
                if (self.display_bitmap is None or top < self.display_origin[1] or
                        top+self.canvas.winfo_height() > self.display_origin[1]+self.display_bitmap.height):
                    self.schedule_render()
        self.canvas.configure(yscrollcommand=scrolled)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self.layout())
        self.canvas.bind("<Button-1>", self.activate)
        self.canvas.bind("<Escape>", lambda _: self.clear_map_selection())
        self.canvas.bind("<FocusOut>", lambda _: self.count_tip.place_forget())
        self.canvas.bind("<Motion>", self.pointer_motion)
        self.canvas.bind("<Leave>", lambda _: self.leave_hover())
        self.bind("<Unmap>", lambda _: self.stop_motion())
        self.bind("<Map>", lambda _: self.highlight())
        self.bind("<Destroy>", self.cancel_render)
        self.bind_wheel(self.canvas)

    def bind_wheel(self, widget):
        for event in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            widget.bind(event, self.wheel)
        for event in ("<Control-MouseWheel>", "<Control-Button-4>", "<Control-Button-5>"):
            widget.bind(event, self.zoom_wheel)
        self.bind_zoom_keys(widget)
        if sys.platform == "win32":
            from windows_pinch import bind_pinch
            def pinch(factor,y):
                self.zoom(1/factor,widget.winfo_pointerx()-self.canvas.winfo_rootx(),
                          y+widget.winfo_rooty()-self.canvas.winfo_rooty())
            bind_pinch(widget,pinch,axis="y")

    def bind_zoom_keys(self, widget):
        modifier = "Command" if sys.platform == "darwin" else "Control"
        for key,factor in (("plus",2),("equal",2),("KP_Add",2),("minus",.5),("KP_Subtract",.5),("0",0)):
            widget.bind(f"<{modifier}-{key}>",lambda _,f=factor:self.zoom(f))
        widget.bind(f"<{modifier}-9>",lambda _:self.fit_selection())

    def zoom_wheel(self, event):
        return self.zoom(2**max(-4,min(4,-wheel_steps(event)/3)),
                         event.x_root-self.canvas.winfo_rootx(),event.y_root-self.canvas.winfo_rooty())

    def zoom(self, factor, x=None, y=None):
        if not self.nodes:
            return "break"
        goal, = self.zoom_motion.target or (self.zoom_scale,)
        goal = min(8,max(1,goal*factor)) if factor else 1
        if x is None:
            focus = self.focus_get()
            if isinstance(focus,tk.Button) and focus.master is self.canvas:
                x = focus.winfo_x()+focus.winfo_width()/2
                y = focus.winfo_y()+focus.winfo_height()/2
            else:
                x = self.canvas.winfo_width()/2
                y = self.canvas.winfo_height()/2
        self.scroll_motion.cancel()
        start = self.zoom_scale
        canvas_y = self.canvas.canvasy(y)
        # Only colored bands grow. Exclude heading heights and folder gaps
        # when measuring the distance above the pointer in either column.
        def band_distance(side):
            return sum(max(0,min(canvas_y,bottom)-top)
                       for top,bottom in self.band_extents[side])
        left,right = self.body_edges
        across = min(1,max(0,(x-left)/max(1,right-left)))
        distance = (1-across)*band_distance("source")+across*band_distance("destination")

        def display(scale):
            if scale != self.zoom_scale:
                self.zoom_scale = scale
                self.layout()
                top = canvas_y-y+distance*(scale/start-1)
                self.canvas.yview_moveto(max(0,top)/self.height)

        self.zoom_motion.move((start,), (goal,), display, self.smooth_scrolling and self.allow_motion)
        return "break"

    def wheel(self, event):
        self.yview("scroll", 2 * wheel_steps(event), "units")
        return "break"

    def selection_extents(self):
        m = self.model
        if m is None:
            return []
        route = m.source,m.destination,m.band
        if route in self.sections:
            _,top,_,bottom = self.canvas.coords(self.sections[route])
            return [("source" if m.source is not None else "destination",top,bottom)]
        if route in self.curves:
            a,b,c,e = self.curves[route]
            return [("source",a,c),("destination",b,e)]
        return [(side,self.canvas.coords(self.nodes[side,key][1])[1]-1,self.node_bottom[side,key])
                for side,key in (("source",m.source),("destination",m.destination)) if (side,key) in self.nodes]

    def fit_selection(self):
        extents = self.selection_extents()
        if not extents:
            return
        self.zoom_motion.cancel()
        height = self.canvas.winfo_height()
        # Headings and gaps stay fixed. Only the colored distance above each endpoint scales.
        endpoints = [(y,sum(max(0,min(y,b)-a) for a,b in self.band_extents[side]))
                     for side,top,bottom in extents for y in (top,bottom)]
        def bounds(scale):
            points = [y+colored*(scale/self.zoom_scale-1) for y,colored in endpoints]
            return min(points),max(points)
        low,high = 1.,8.
        for _ in range(12):
            mid = (low+high)/2
            top,bottom = bounds(mid)
            if bottom-top <= height-12:
                low = mid
            else:
                high = mid
        top,bottom = bounds(low)
        self.zoom_scale = low
        self.layout()
        self.canvas.yview_moveto(max(0,(top+bottom-height)/2)/self.height)
        return "break"

    def yview(self, mode, value, unit=None):
        self.zoom_motion.cancel()
        if mode == "moveto":
            self.scroll_motion.cancel()
            self.canvas.yview_moveto(value)
        else:
            self.scroll_motion.scroll_canvas(self.canvas, float(value)*(.9 if unit=="pages" else .1),
                                             self.smooth_scrolling and self.allow_motion)

    def load(self, model):
        self.zoom_motion.cancel()
        if self.model is None or self.model.root != model.root or not model.sources:
            self.zoom_scale = 1.0
        self.stop_particles()
        self.flow_clocks.clear()
        self.cancel_leave()
        self.hover = None
        self.heading_text.clear()
        self.heading_width = None
        self.selection = (None, None, None)
        self.model = model
        for button, _ in self.nodes.values():
            button.destroy()
        self.nodes.clear()
        self.canvas.delete("all")
        self.edges.clear()
        for folder in model.sources:
            self.add_node("source", folder, str(folder if folder.parts else model.root), model.summary("source", folder))
        for name in model.destinations:
            self.add_node("destination", name, name, model.summary("destination", name))
        self.canvas.yview_moveto(0)
        self.layout()

    def add_node(self, side, key, title, summary):
        self.heading_text[side, key] = title, summary
        button = tk.Button(self.canvas, text=title, command=lambda: self.choose_folder(side, key),
                           anchor="w", justify="left", relief="flat", borderwidth=0, highlightthickness=1,
                           background="#f6f8f8", activebackground="#e4eaea", highlightbackground="#f6f8f8",
                           highlightcolor="#204c63", foreground="#182d32", padx=4, pady=2, takefocus=True,
                           cursor="hand2")
        button.bind("<FocusIn>", lambda _: self.reveal(side, key))
        button.bind("<ButtonPress-1>", lambda _: button.focus_set())
        button.bind("<Return>", lambda _: self.activate_focused(side, key))
        button.bind("<Down>", lambda _: self.browse_ribbons(side, key, 1))
        button.bind("<Up>", lambda _: self.browse_ribbons(side, key, -1))
        button.bind("<Escape>", lambda _: self.clear_map_selection())
        button.bind("<FocusOut>", lambda _: self.leave_hover())
        button.bind("<Enter>", lambda _: self.set_hover((side, key)))
        button.bind("<Leave>", lambda _: self.leave_hover())
        self.bind_wheel(button)
        self.nodes[side, key] = button, self.canvas.create_window(0, 0, window=button, anchor="nw")

    def fit_heading(self, node, width):
        title, summary = self.heading_text[node]
        face = self.heading_font
        suffix = "   ·   " + summary
        room = width - face.measure(suffix) - 12
        if face.measure(title) > room:
            # Keep the leaf of long paths visible while leaving room for the count.
            lo, hi = 0, len(title)
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if face.measure("…" + title[-mid:]) <= room:
                    lo = mid
                else:
                    hi = mid-1
            title = "…" + (title[-lo:] if lo else "")
        return title + suffix

    def browse_ribbons(self, side, key, step):
        index = 0 if side == "source" else 1
        routes = [route for route in (*self.edges,*self.sections) if route[index] == key]
        if routes:
            current = routes.index(self.hover) if self.hover in routes else (-1 if step > 0 else 0)
            self.set_hover(routes[(current+step) % len(routes)])
            button, _ = self.nodes[side, key]
            item = self.edges.get(self.hover) or self.sections[self.hover]
            self.show_count(item, button.winfo_x(), button.winfo_y()+button.winfo_height())
        return "break"

    def activate_focused(self, side, key):
        index = 0 if side == "source" else 1
        if (self.hover in self.edges or self.hover in self.sections) and self.hover[index] == key:
            self.choose_flow(*self.hover)
        else:
            self.choose_folder(side, key)
        return "break"

    def reveal(self, side, key):
        self.zoom_motion.cancel()
        self.scroll_motion.cancel()
        _, window = self.nodes[side, key]
        _, y = self.canvas.coords(window)
        top = self.canvas.canvasy(0)
        visible = self.canvas.winfo_height()
        bottom = self.node_bottom[side, key]
        if y < top or bottom > top + visible:
            offset = y if y < top or bottom-y >= visible else bottom-visible
            self.canvas.yview_moveto(max(0, offset) / self.height)

    def layout(self):
        self.scroll_motion.cancel()
        self.stop_transition()
        self.stop_particles()
        self.canvas.delete("smooth")
        self.display_bitmap = None
        self.hover_surface = None
        self.display_styles.clear()
        self.target_styles.clear()
        self.canvas.delete("ink")
        self.canvas.delete("decoration")
        self.count_tip.place_forget()
        self.count_text.clear()
        self.borders.clear()
        self.band_labels.clear()
        self.curves.clear()
        self.edges.clear()
        self.hit_targets.clear()
        self.node_bottom = {}
        self.sections = {}

        self.folder_backgrounds = []
        self.unlinked_bands = []
        if not self.nodes:
            self.height = 1
            self.canvas.configure(scrollregion=(0, 0, 1, 1))
            return
        m = self.model
        width = max(30, self.canvas.winfo_width())
        pad = 5
        body_width = max(1, int(width * .34))
        signature = self.heading_font.actual(),self.count_font.actual(),self.tk.call("tk","scaling")
        if self.font_signature != signature:
            self.measure_count.cache_clear()
            self.count_height = self.count_font.metrics("linespace")
            self.heading_width = None
            self.font_signature = signature
        left = pad + body_width
        right = width - left
        self.body_edges = left, right
        self.folder_bounds = pad, right + body_width
        routes, heights, ends = folder_bands(m, self.canvas.winfo_fpixels("54p") * self.zoom_scale,
                                            self.canvas.winfo_fpixels("5p") * self.zoom_scale)
        offsets = {}
        self.height = 1
        self.band_extents = {"source": [], "destination": []}
        for side, keys, x in (("source", m.sources, pad), ("destination", m.destinations, right)):
            y = pad
            for key in keys:
                node = side, key
                button, window = self.nodes[node]
                top = y
                if body_width != self.heading_width:
                    button.configure(text=self.fit_heading(node, body_width))
                self.canvas.coords(window, x+1, y+1)
                self.canvas.itemconfigure(window, width=max(1, body_width-2))
                y += button.winfo_reqheight()+1
                offsets[node] = y
                y += heights[node]
                for count, color, status, h in ends[node]:
                    bottom = y + h
                    section = self.canvas.create_rectangle(x, y, x+body_width, bottom,
                                                           fill=color, outline="", tags="ink")
                    target = section_identity(side,key,color)
                    self.sections[target] = section
                    self.hit_targets[section] = target
                    self.unlinked_bands.append((x,y,x+body_width,bottom,color))
                    self.count_text[section] = f"{count:,} {status}"
                    self.add_count(section, x, y, body_width, bottom-y, "#182d32")
                    y = bottom
                self.node_bottom[node] = y
                self.band_extents[side].append((offsets[node],y))
                shadow = self.canvas.create_rectangle(
                    x+2, top+3, x+body_width+2, y+3, fill="#c4cecf", outline="", tags="ink")
                self.canvas.tag_lower(shadow)
                self.folder_backgrounds.append((x,top,x+body_width,y))
                self.borders[node] = self.canvas.create_rectangle(
                    x, top, x+body_width, y, outline="#73858a", tags="decoration")
                self.hit_targets[window] = node
                y += 5
            self.height = max(self.height, y)
        self.heading_width = body_width
        self.canvas.configure(scrollregion=(0, 0, width, self.height))
        mid = (left + right) / 2
        for s, d, kind, h1, h2 in routes:
            a, b = offsets["source", s], offsets["destination", d]
            c, e = a + h1, b + h2
            # Straight extensions and the two cubic curves form one continuous body.
            coords = (pad,a, pad,a, left,a, left,a, mid,a, mid,b, right,b,
                      right,b, width-pad,b, width-pad,b, width-pad,b, width-pad,e, width-pad,e,
                      width-pad,e, right,e, right,e, mid,e, mid,c, left,c,
                      left,c, pad,c, pad,c, pad,c, pad,a)
            route = s, d, kind
            base_color = FOUND_COLOR if kind == "found" else m.colors[d]
            # Tk picks unfilled polygons by their interior. Pillow supplies
            # their visible face, so redrawing that face in Tk wastes a pass.
            edge = self.canvas.create_polygon(*coords, smooth="raw", splinesteps=24,
                                              fill=base_color if Image is None else "", outline="", tags="ink")
            self.edges[route] = edge
            self.hit_targets[edge] = route
            self.curves[route] = (a, b, c, e)
            count = (m.flows if kind == "copy" else m.matched_flows)[s][d]
            status = "to copy" if kind == "copy" else "matched"
            self.count_text[edge] = f"{count:,} {status}"
            self.band_labels[route] = [
                self.add_count(edge, pad, a, body_width, h1),
                self.add_count(edge, right, b, body_width, h2)]
            offsets["source", s] = c
            offsets["destination", d] = e
        # Set stacking after assigning the endpoint slots so depth never changes
        # either folder's band order. Stable ties retain their layout order.
        def thickness(route):
            a, b, c, e = self.curves[route]
            return max(c-a, e-b)

        self.paint_order = sorted(self.edges, key=thickness, reverse=True)
        for route in self.paint_order:
            edge = self.edges[route]
            self.canvas.tag_raise(edge)
            if Image is None and route[2] == "copy":
                a, b, c, e = self.curves[route]
                tags = ("ink", f"slice-stripes-{edge}")
                color = mix_color(m.colors[route[1]], "#ffffff", 1/3)
                draw_copy_stripes(self.canvas, pad, a, left, c, color, tags)
                draw_copy_stripes(self.canvas, right, b, width-pad, e, color, tags)
        self.canvas.tag_raise("decoration")
        self.highlight()

    def add_count(self, item, x, y, width, height, color="#ffffff"):
        text = self.count_text[item]
        if height < self.count_height or width < self.measure_count(text) + 16:
            return None
        return self.canvas.create_text(x+8, y+height/2, anchor="w", text=text, font=self.count_font,
                                       fill=color, tags="decoration")

    def pointer_motion(self, event):
        item = self.hit_item(event)
        if item is None:
            self.leave_hover()
        else:
            self.set_hover(self.hit_targets[item])
        self.show_count(item, event.x, event.y)

    def show_count(self, item, x, y):
        text = self.count_text.get(item)
        if text is None:
            self.count_tip.place_forget()
            return
        if self.count_tip.cget("text") != text:
            self.count_tip.configure(text=text)
        showing = self.count_tip.winfo_manager() == "place"
        w, h = self.count_tip.winfo_reqwidth(), self.count_tip.winfo_reqheight()
        left = max(0, min(x+12, self.canvas.winfo_width()-w))
        top = y+14 if y+14+h <= self.canvas.winfo_height() else max(0, y-h-10)
        self.count_tip.place(x=left, y=top)
        if not showing:
            self.count_tip.lift()

    def set_hover(self, target):
        self.cancel_leave()
        if target != self.hover:
            self.hover = target
            self.count_tip.place_forget()
            self.canvas.configure(cursor="hand2" if target else "")
            self.highlight()

    def cancel_leave(self):
        if self.leave_timer is not None:
            self.after_cancel(self.leave_timer)
            self.leave_timer = None

    def leave_hover(self):
        self.count_tip.place_forget()
        if self.hover is not None and self.leave_timer is None:
            self.leave_timer = self.after(75, self.set_hover, None)

    def hit_item(self, event):
        y = self.canvas.canvasy(event.y)
        cache = self.hover_surface
        if cache is not None:
            x0,y0 = cache.origin
            pixel = math.floor(event.x-x0),math.floor(y-y0)
            if 0 <= pixel[0] < cache.owners.width and 0 <= pixel[1] < cache.owners.height:
                route = cache.routes[cache.owners.getpixel(pixel)]
                if route is not None:
                    return self.edges[route]
        # Decoration strokes and animation layers never own the pointer.
        for radius in (0, 1.25):
            hits = self.canvas.find_overlapping(event.x-radius, y-radius, event.x+radius, y+radius)
            for item in reversed(hits):
                if item in self.hit_targets:
                    return item
        return None

    def clear_map_selection(self):
        self.set_hover(None)
        self.clear_selection()
        return "break"

    def activate(self, event):
        self.canvas.focus_set()
        target = self.hit_targets.get(self.hit_item(event))
        if target is None:
            self.clear_map_selection()
            return
        if len(target) == 2:
            self.choose_folder(*target)
            return
        self.choose_flow(*target)

    def highlight(self):
        m = self.model
        if m is None:
            return
        selection = (m.source, m.destination, m.band)
        changed = selection != self.selection
        self.selection = selection
        selected_nodes = {("source", m.source), ("destination", m.destination)}
        selected_nodes.update(("destination", dest) for _,dest,_ in self.timeline_selection if dest is not None)
        selected_nodes.update(("source", src) for src,dest,_ in self.timeline_selection if dest is None)
        hovered_sources = {src for src,dest,_ in self.timeline_hover if dest is None}
        related = set()
        self.selected_routes.clear()
        self.emphasized.clear()
        filtering = any(v is not None for v in selection) or self.hover is not None or bool(self.timeline_selection or self.timeline_hover)
        styles = {}
        for section,item in self.sections.items():
            styles[item] = dict(fill=UNSUPPORTED_COLOR if section[2]=="unsupported" else FOUND_COLOR,
                                outline="#23404c" if section == selection or section == self.hover else "")
        for (src, dest, kind), edge in self.edges.items():
            route = src, dest, kind
            ends = (("source", src), ("destination", dest))
            selected = ((m.source is not None or m.destination is not None)
                        and (m.source is None or src == m.source) and (m.destination is None or dest == m.destination)
                        and (m.band is None or m.band == kind))
            selected = selected or route in self.timeline_selection
            hovered = self.hover == route or self.hover in ends or route in self.timeline_hover
            active = selected or hovered or not filtering
            if selected:
                self.selected_routes.add(route)
            if selected or hovered:
                related.update(ends)
                self.emphasized.add(route)
            color = FOUND_COLOR if kind == "found" else m.colors[dest]
            styles[edge] = dict(fill=color if active else muted_color(color),
                                outline="#23404c" if selected else "#527582" if hovered else "")
            if Image is None and kind == "copy":
                styles[f"slice-stripes-{edge}"] = dict(fill=mix_color(styles[edge]["fill"], "#ffffff", 1/3))
            for label in self.band_labels[src, dest, kind]:
                if label is not None:
                    styles[label] = dict(fill="#ffffff" if active and kind == "copy" else "#182d32")
        for node, (button, _) in self.nodes.items():
            picked = node in selected_nodes
            hot = self.hover == node or (node[0] == "source" and node[1] in hovered_sources)
            fill = "#c8dfe6" if picked else "#e2eef0" if hot or node in related else "#f6f8f8"
            styles[button] = dict(background=fill)
            styles[self.borders[node]] = dict(width=3 if picked else 2 if hot or node in related else 1,
                                              outline="#204c63" if picked or hot else "#526f79" if node in related else "#73858a")
        styles_changed = styles != self.target_styles or changed
        if styles_changed:
            self.transition_duration = (0.20 if changed else 0.10) if self.animate else 0
            self.transition_started = time.monotonic()
            self.target_styles = styles
        if Image is None or not self.display_styles:
            self.apply_styles(styles)
        if self.flow_timer is None and self.animate and self.hover_surface and self.hover_surface.grains and self.winfo_ismapped():
            self.particle_frame()
        if styles_changed or self.display_bitmap is None:
            self.schedule_render()

    def schedule_render(self):
        if Image is not None and self.render_pending is None:
            self.render_pending = self.after_idle(self.render_curves)

    def cancel_render(self, event):
        if event.widget is self:
            self.cancel_leave()
            self.stop_motion()
            if self.render_pending is not None:
                self.after_cancel(self.render_pending)
                self.render_pending = None

    def stop_transition(self):
        self.fade_clock.stop()
        if self.transition_timer is not None:
            self.after_cancel(self.transition_timer)
            self.transition_timer = None
        self.transition_duration = 0

    def stop_motion(self):
        if self.transition_timer is not None:
            self.display_bitmap = self.hover_surface = None
        self.stop_transition()
        self.stop_particles()

    def apply_styles(self, styles):
        for item, style in styles.items():
            if style == self.display_styles.get(item):
                continue
            if isinstance(item, tk.Button):
                item.configure(**style, activebackground=style["background"])
            elif Image is None or item not in self.hit_targets:
                self.canvas.itemconfigure(item, **style)
            self.display_styles[item] = style

    def stop_particles(self):
        if self.flow_timer is not None:
            self.after_cancel(self.flow_timer)
        self.flow_timer = self.flow_image = None
        if self.canvas.winfo_exists():
            self.canvas.delete("particles")

    def particle_frame(self):
        self.flow_timer = None
        cache = self.hover_surface
        if not (self.animate and cache and cache.grains and self.winfo_ismapped()):
            self.stop_particles()
            return
        left, top = cache.origin
        y1 = max(0, int(self.canvas.canvasy(0)) - top)
        y2 = min(cache.normal.height, y1 + self.canvas.winfo_height())
        if y2 > y1:
            frame = self.display_bitmap.crop((0, y1, cache.normal.width, y2))
            now = time.monotonic()
            dt = min(.1, now-self.last_flow_frame)
            self.last_flow_frame = now
            advance_flow_clocks(self.flow_clocks, cache.grains, self.emphasized, dt)
            cache.draw_particles(frame, y1, self.flow_clocks)
            if self.flow_image and (self.flow_image.width(), self.flow_image.height()) == frame.size:
                self.flow_image.paste(frame)
            else:
                self.flow_image = ImageTk.PhotoImage(frame, master=self.canvas)
            layer = self.canvas.find_withtag("particles")
            if layer:
                self.canvas.coords(layer[0],left,top+y1)
                self.canvas.itemconfigure(layer[0],image=self.flow_image)
            else:
                self.canvas.create_image(left,top+y1,image=self.flow_image,anchor="nw",tags="particles")
                self.canvas.tag_raise("particles","smooth")
        self.flow_timer = self.after(32, self.particle_frame)

    def render_curves(self):
        """Supersample the visible gutter, leaving the native shapes available for hit testing."""
        self.render_pending = None
        if not self.nodes or self.canvas.winfo_width() <= 30:
            self.canvas.delete("smooth")
            self.curve_image = None
            return
        left, right = self.body_edges
        width = right-left
        visible_top = int(self.canvas.canvasy(0))
        visible_height = self.canvas.winfo_height()
        key = frozenset(self.selected_routes)
        if self.hover_surface is not None and self.hover_surface.key == key:
            cache = self.hover_surface
            if cache.origin[1] <= visible_top and visible_top+visible_height <= cache.origin[1]+cache.normal.height:
                self.update_cached_hover(cache)
                return
        # Keep a margin in canvas coordinates so nearby scroll frames only
        # move the existing image. Bound its size independently of the map.
        moving = self.zoom_motion.target is not None
        margin = 0 if moving else visible_height//2
        top = max(0,visible_top-margin)
        bottom = max(visible_top+visible_height,min(math.ceil(self.height),visible_top+visible_height+margin))
        height = bottom-top
        factor = 1 if moving else 2
        start,end = self.folder_bounds
        visible_routes = []
        for route in self.paint_order:
            a,b,c,e = self.curves[route]
            if min(a,b)<bottom and max(c,e)>top:
                visible_routes.append(route)
        cache = None
        if not moving and len(visible_routes)<65536:
            cache = HoverSurface((end-start,height),visible_routes,(left-start,right-start))
        bitmap = Image.new("RGB", (width*factor, height*factor), "#f6f8f8")
        draw = ImageDraw.Draw(bitmap)
        shadows = ImageDraw.Draw(bitmap, "RGBA")
        copy_area = Image.new("L", bitmap.size)
        copy_draw = ImageDraw.Draw(copy_area)
        # Keep the nearest selected face at each pixel, independent of how
        # many other ribbons pass in front of it.
        if self.selected_routes:
            selected_face = Image.new("RGB", bitmap.size)
            selected_draw = ImageDraw.Draw(selected_face)
            selected_area = Image.new("L", bitmap.size)
            area_draw = ImageDraw.Draw(selected_area)
        mask = Image.new("L", bitmap.size) if self.selected_routes else None
        mask_draw = ImageDraw.Draw(mask) if mask is not None else None
        steps = max(24, width//8)
        samples = []
        for i in range(steps+1):
            t = i/steps
            easing = t*t*(3-2*t)
            x = width*factor*(1.5*t - 1.5*t*t + t*t*t)
            # The ribbon lifts in the gutter and meets each folder flush.
            lift = 4*t*(1-t)
            samples.append((x, easing, lift))
        for route in visible_routes:
            item = self.edges[route]
            a, b, c, e = self.curves[route]
            upper = [(x, (a+(b-a)*u-top)*factor) for x,u,_ in samples]
            lower = [(x, (c+(e-c)*u-top)*factor) for x,u,_ in reversed(samples)]
            # Cast the shadow just below the rim so it doesn't muddy the glass.
            for depth, alpha in (() if moving else ((4, 14), (2.5, 22), (1.25, 30))):
                shadow_edge = [(x, (c+(e-c)*u-top + depth*lift)*factor)
                               for x,u,lift in reversed(samples)]
                shadows.polygon(list(reversed(lower))+shadow_edge, fill=(25, 44, 50, alpha))
            face = upper + lower
            if cache is not None:
                upper_edge = [(0,a-top),*((left-start+x/factor,y/factor) for x,y in upper),(end-start,b-top)]
                lower_edge = [(end-start,e-top),*((left-start+x/factor,y/factor) for x,y in lower),(0,c-top)]
                cache.add(route,upper_edge,lower_edge)
                if self.animate and route[2] == "copy":
                    cache.seed_particles(route,a-top,b-top,c-a,e-b)
                color = FOUND_COLOR if route[2]=="found" else self.model.colors[route[1]]
            else:
                color = self.target_styles[item]["fill"]
            draw.polygon(face, fill=color)
            copy_draw.polygon(face, fill=255 if route[2] == "copy" else 0)
            if route in (self.selected_routes if cache is not None else self.emphasized):
                outline = self.target_styles[item]["outline"]
                draw.line(upper, fill=outline, width=factor)
                draw.line(lower, fill=outline, width=factor)
            if mask_draw is not None:
                mask_draw.polygon(face, fill=255 if route in self.selected_routes else 0)
            if route in self.selected_routes:
                selected_draw.polygon(face, fill=color)
                selected_draw.line(upper, fill=outline, width=factor)
                selected_draw.line(lower, fill=outline, width=factor)
                area_draw.polygon(face, fill=255)
        # Clip the diagonal marks to the frontmost copy ribbon at each crossing.
        stripes = Image.new("L", bitmap.size)
        pattern = ImageDraw.Draw(stripes)
        spacing = STRIPE_SPACING * factor
        for x in range(-height * factor - ((left+top)*factor) % spacing, width * factor, spacing):
            pattern.line((x, height * factor, x + height * factor, 0), fill=85, width=2 * factor)
        bitmap.paste("white", mask=ImageChops.multiply(copy_area, stripes))
        dimmed_gutter = None
        if self.selected_routes:
            # Reveal only the hidden portions of the selected faces.
            reveal = ImageChops.subtract(selected_area, mask).point(lambda p: p * 0.60)
            if cache is not None:
                # A selected ribbon showing through a crossing keeps its color
                # when the foreground ribbon is muted by a hover.
                dimmed_gutter = bitmap.point(MUTED_CHANNELS*3)
                dimmed_gutter.paste(selected_face,mask=reveal)
                dimmed_gutter = dimmed_gutter.resize((width,height),Image.Resampling.LANCZOS)
            bitmap.paste(selected_face, mask=reveal)
        bitmap = bitmap.resize((width, height), Image.Resampling.LANCZOS)
        # Compose an opaque frame before sending it to Tk. Sparse transparent
        # photos are expensive on Windows, especially for diagonal stripes.
        start, end = self.folder_bounds
        surface = Image.new("RGB",(end-start,height),"#f6f8f8")
        folders = ImageDraw.Draw(surface)
        for x,y,r,bottom in self.folder_backgrounds:
            folders.rectangle((x+2-start,y+3-top,r+2-start,bottom+3-top),fill="#c4cecf")
            folders.rectangle((x-start,y-top,r-start,bottom-top),fill="#f6f8f8")
        for x,y,r,bottom,color in self.unlinked_bands:
            folders.rectangle((x-start,y-top,r-start,bottom-top),fill=color)
        copy_ends = Image.new("L",(end-start,height))
        for route,(a,b,c,e) in self.curves.items():
            style = self.target_styles[self.edges[route]]
            color = style["fill"]
            if cache is not None:
                color = FOUND_COLOR if route[2]=="found" else self.model.colors[route[1]]
            outline = style["outline"] if cache is None or route in self.selected_routes else None
            for box in ((0,round(a-top),left-start,round(c-top)),
                        (right-start,round(b-top),end-start,round(e-top))):
                folders.rectangle(box,fill=color,outline=outline or None)
                if route[2] == "copy":
                    copy_ends.paste(255,box)
        marks = Image.new("L",copy_ends.size)
        pen = ImageDraw.Draw(marks)
        for x in range(-height-(start+top)%STRIPE_SPACING,end-start,STRIPE_SPACING):
            pen.line((x,height,x+height,0),fill=85,width=2)
        surface.paste("white",mask=ImageChops.multiply(marks,copy_ends))
        surface.paste(bitmap,(left-start,0))
        origin = start, top
        self.hover_surface = cache
        if cache is not None:
            cache.key,cache.origin = key,origin
            cache.finish(surface,self.selected_routes,dimmed_gutter,left-start)
            cache.filtering,cache.hovered = self.hover_state()
            surface = cache.paint(cache.filtering,cache.hovered)
            # Keep the displayed pixels writable across interrupted fades.
            if surface is cache.normal or surface is cache.filtered:
                surface = surface.copy()
        self.present_surface(surface,origin)

    def hover_state(self):
        filtering = (any(v is not None for v in self.selection) or self.hover is not None
                     or self.timeline_selection or self.timeline_hover)
        return bool(filtering), self.emphasized-self.selected_routes

    def update_cached_hover(self, cache):
        filtering,hovered = self.hover_state()
        if self.fading_surface:
            cache.filtering,cache.hovered = filtering,hovered
            self.present_surface(cache.paint(filtering,hovered).copy(),cache.origin)
            return
        changed = (set(cache.ids) if filtering != cache.filtering else cache.hovered ^ hovered)
        cache.filtering,cache.hovered = filtering,hovered
        # Each tile keeps its own deadline. Moving across several ribbons
        # during a fade only retargets pixels belonging to those ribbons.
        pending = cache.pending_tiles
        mask = cache.route_mask(hovered) if hovered and cache.levels > 256 else None
        for box,area in cache.tiles(changed):
            if box in pending:
                x,y,r,b = pending[box][2]
                area = min(x,area[0]),min(y,area[1]),max(r,area[2]),max(b,area[3])
            first = self.display_bitmap.crop(area)
            last = cache.patch(filtering,hovered,area,mask)
            dirty = ImageChops.difference(first,last).getbbox()
            if dirty:
                x,y = area[:2]
                dest = x+dirty[0],y+dirty[1],x+dirty[2],y+dirty[3]
                pending[box] = first.crop(dirty),last.crop(dirty),dest,self.transition_started
            else:
                pending.pop(box,None)
        duration = self.transition_duration
        def paint(amount):
            now = time.monotonic()
            visible_top = self.canvas.canvasy(0)-cache.origin[1]
            visible_bottom = visible_top+self.canvas.winfo_height()
            for box,(first,last,dirty,started) in list(pending.items()):
                offscreen = dirty[1] >= visible_bottom or dirty[3] <= visible_top
                t = 1 if offscreen or amount >= 1 else min(1,(now-started)/duration)
                pixels = last if t >= 1 else Image.blend(first,last,t*t*(3-2*t))
                self.display_bitmap.paste(pixels,dirty)
                # Binary PPM writes a rectangle directly into the existing
                # Tk photo, with no temporary photo or second Tk copy.
                header = f"P6\n{pixels.width} {pixels.height}\n255\n".encode("ascii")
                self.tk.call(str(self.curve_image),"put",header+pixels.tobytes(),"-format","PPM","-to",*dirty[:2])
                if t >= 1:
                    del pending[box]
        self.fade_styles(paint)

    def fade_styles(self, paint):
        duration = self.transition_duration
        self.stop_transition()
        targets = self.target_styles
        if not duration or not self.animate or not self.winfo_ismapped():
            paint(1)
            self.apply_styles(targets)
            return
        changes = [(item,self.display_styles[item],end) for item,end in targets.items()
                   if self.display_styles[item] != end and item not in self.hit_targets]
        started = self.transition_started
        self.fade_clock.start()
        def frame():
            self.transition_timer = None
            now = time.monotonic()
            t = min(1,(now-started)/duration)
            amount = t*t*(3-2*t)
            paint(amount)
            if t >= 1:
                self.apply_styles(targets)
                self.fade_clock.stop()
                return
            styles = {}
            for item,start,end in changes:
                style = {}
                for key,value in end.items():
                    if start[key] == value:
                        style[key] = value
                    elif key == "width":
                        style[key] = start[key]+(value-start[key])*amount
                    else:
                        style[key] = mix_color(start[key] or start["fill"],value or end["fill"],amount)
                styles[item] = style
            self.apply_styles(styles)
            self.transition_timer = self.after(self.fade_clock.delay(now),frame)
        frame()

    def present_surface(self,bitmap,origin):
        if (self.transition_duration and self.animate and self.winfo_ismapped() and self.display_bitmap is not None
                and self.display_bitmap.size == bitmap.size and self.display_origin == origin
                and self.display_styles.keys() == self.target_styles.keys()):
            # Rasterize the destination once. Interrupted fades start from the
            # last displayed frame, including its native controls and hit areas.
            source = self.display_bitmap
            dirty = ImageChops.difference(source,bitmap).getbbox()
            shown = source.copy() if dirty else source
            if dirty:
                initial = source.crop(dirty)
                final = bitmap.crop(dirty)
            patch = None
            self.fading_surface = True
            def paint(amount):
                nonlocal patch
                if dirty:
                    pixels = final if amount>=1 else Image.blend(initial,final,amount)
                    shown.paste(pixels,dirty)
                    if patch is None:
                        patch = ImageTk.PhotoImage(pixels,master=self.canvas)
                    else:
                        patch.paste(pixels)
                    self.tk.call(str(self.curve_image),"copy",str(patch),"-to",*dirty[:2])
                self.fading_surface = amount < 1
                self.set_display_frame(shown if self.fading_surface else bitmap,origin)

            self.fade_styles(paint)
        else:
            self.fading_surface = False
            self.stop_transition()
            self.apply_styles(self.target_styles)
            self.show_frame(bitmap, origin)

    def show_frame(self, bitmap, origin):
        left, top = origin
        image = ImageTk.PhotoImage(bitmap, master=self.canvas)
        layer = self.canvas.find_withtag("smooth")
        if layer:
            self.canvas.coords(layer[0], left, top)
            self.canvas.itemconfigure(layer[0], image=image)
        else:
            self.canvas.create_image(left, top, image=image, anchor="nw", tags="smooth")
            self.canvas.tag_lower("smooth","decoration")
        self.curve_image = image
        self.set_display_frame(bitmap,origin)

    def set_display_frame(self,bitmap,origin):
        self.display_bitmap, self.display_origin = bitmap, origin
        if self.flow_timer is None and self.animate and self.hover_surface and self.hover_surface.grains:
            self.particle_frame()

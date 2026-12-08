"""Folder connections for the import preview."""
import tkinter as tk
import math
import time
import sys
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
from tkinter import font, ttk
from timeline_navigation import ViewMotion, wheel_steps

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


def draw_copy_stripes(canvas, left, top, right, bottom, color, tags):
    """Keep diagonals aligned in canvas coordinates across adjoining surfaces."""
    for phase in range(math.ceil((left+top)/STRIPE_SPACING)*STRIPE_SPACING,
                       math.ceil(right+bottom), STRIPE_SPACING):
        x1, x2 = max(left, phase-bottom), min(right, phase-top)
        if x2 > x1:
            canvas.create_line(x1, phase-x1, x2, phase-x2, width=2, fill=color, tags=tags)


def muted_color(color):
    channels = (int(color[i:i+2], 16) for i in (1, 3, 5))
    return "#" + "".join(f"{round(0.32*c + 0.68*246):02x}" for c in channels)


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


class FolderMap:
    def __init__(self,root,items,groups,ignored,excluded,existing,staging=None):
        self.root=root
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
        for item in items:
            folder=item.path.parent.relative_to(root)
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
        self.destinations=sorted(set(existing)|set(self.incoming),key=lambda n:(n not in self.incoming,n.casefold()))
        self.colors={name:COLORS[i%len(COLORS)] for i,name in enumerate(sorted(self.incoming))}
        self.source=None
        self.destination=None
        self.band=None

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
        self.display_mask = None
        self.display_styles = {}
        self.target_styles = {}
        self.transition_timer = None
        self.transition_duration = 0
        self.display_origin = None
        self.scroll_position = None
        self.hover = None
        self.leave_timer = None
        self.heading_text = {}
        self.pulse_routes = set()
        self.selection = (None, None, None)
        self.selected_routes = set()
        self.timeline_selection = set()
        self.timeline_hover = set()
        self.emphasized = set()
        self.allow_motion = motion_enabled()
        self.animate = Image is not None and self.allow_motion
        self.pulse_start = None
        self.pulse_timer = None
        self.pulse_surface = None
        self.heading_font = font.nametofont("TkDefaultFont", root=self)
        self.count_font = self.heading_font.copy()
        self.count_font.configure(size=8)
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
        self.stop_pulse()
        self.cancel_leave()
        self.hover = None
        self.heading_text.clear()
        self.selection = (None, None, None)
        self.model = model
        for button, _ in self.nodes.values():
            button.destroy()
        self.nodes.clear()
        self.canvas.delete("all")
        self.edges.clear()
        for folder in model.sources:
            total = len(model.rows.get(folder, ()))
            summary = "Outside scan" if folder in model.excluded else self.file_count(total)
            if model.flows.get(folder):
                summary = f"{COPY_LABEL} · {sum(model.flows[folder].values()):,}"
            elif model.found[folder] and model.found[folder] == total:
                summary = f"{FOUND_LABEL} · {total:,}"
            self.add_node("source", folder, str(folder if folder.parts else model.root), summary)
        for name in model.destinations:
            total = model.existing.get(name, 0) + model.incoming[name]
            incoming = model.incoming[name]
            summary = f"{COPY_LABEL} · {incoming:,}" if incoming else f"Existing · {total:,}"
            self.add_node("destination", name, name, summary)
        self.canvas.yview_moveto(0)
        self.layout()

    @staticmethod
    def file_count(total):
        return "1 file" if total == 1 else f"{total:,} files"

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
        self.display_bitmap = None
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
        if not self.nodes:
            self.height = 1
            self.canvas.configure(scrollregion=(0, 0, 1, 1))
            return
        m = self.model
        width = max(30, self.canvas.winfo_width())
        pad = 5
        body_width = max(1, int(width * .34))
        left = pad + body_width
        right = width - left
        self.body_edges = left, right
        self.folder_bounds = pad, right + body_width
        largest = max([1, *(len(rows) for rows in m.rows.values()),
                       *(m.incoming[d] + m.existing.get(d, 0) for d in m.destinations)])
        scale = self.canvas.winfo_fpixels("54p") * self.zoom_scale / largest
        min_band = self.canvas.winfo_fpixels("5p") * self.zoom_scale

        offsets = {}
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

        self.height = 1
        self.band_extents = {"source": [], "destination": []}
        for side, keys, x in (("source", m.sources, pad), ("destination", m.destinations, right)):
            y = pad
            for key in keys:
                node = side, key
                button, window = self.nodes[node]
                top = y
                button.configure(text=self.fit_heading(node, body_width))
                self.canvas.coords(window, x+1, y+1)
                self.canvas.itemconfigure(window, width=max(1, body_width-2))
                y += button.winfo_reqheight()+1
                offsets[node] = y
                y += heights[node]
                for count, color, status in ends[node]:
                    if count:
                        bottom = y + max(min_band, count * scale)
                        section = self.canvas.create_rectangle(x, y, x+body_width, bottom,
                                                               fill=color, outline="", tags="ink")
                        if side == "source":
                            target = (key,None,"unsupported" if color == UNSUPPORTED_COLOR else "unlinked")
                        else:
                            target = (None,key,"unmatched")
                        self.sections[target] = section
                        self.hit_targets[section] = target
                        self.count_text[section] = f"{count:,} {status}"
                        self.add_count(section, x, y, body_width, bottom-y, "#182d32")
                        y = bottom
                self.node_bottom[node] = y
                self.band_extents[side].append((offsets[node],y))
                shadow = self.canvas.create_rectangle(
                    x+2, top+3, x+body_width+2, y+3, fill="#c4cecf", outline="", tags="ink")
                self.canvas.tag_lower(shadow)
                self.borders[node] = self.canvas.create_rectangle(
                    x, top, x+body_width, y, outline="#73858a", tags="decoration")
                self.hit_targets[window] = node
                y += 5
            self.height = max(self.height, y)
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
            edge = self.canvas.create_polygon(*coords, smooth="raw", splinesteps=24,
                                              fill=base_color, outline="", tags="ink")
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

        for route in sorted(self.edges, key=thickness, reverse=True):
            edge = self.edges[route]
            self.canvas.tag_raise(edge)
            if route[2] == "copy":
                a, b, c, e = self.curves[route]
                tags = ("ink", f"slice-stripes-{edge}")
                color = mix_color(m.colors[route[1]], "#ffffff", 1/3)
                draw_copy_stripes(self.canvas, pad, a, left, c, color, tags)
                draw_copy_stripes(self.canvas, right, b, width-pad, e, color, tags)
        self.highlight()

    def add_count(self, item, x, y, width, height, color="#ffffff"):
        text = self.count_text[item]
        if height < self.count_font.metrics("linespace") or width < self.count_font.measure(text) + 16:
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
        self.count_tip.configure(text=text)
        w, h = self.count_tip.winfo_reqwidth(), self.count_tip.winfo_reqheight()
        left = max(0, min(x+12, self.canvas.winfo_width()-w))
        top = y+14 if y+14+h <= self.canvas.winfo_height() else max(0, y-h-10)
        self.count_tip.place(x=left, y=top)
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
            if kind == "copy":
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
        if styles != self.target_styles or changed:
            self.transition_duration = (0.20 if changed else 0.10) if self.animate else 0
            self.target_styles = styles
        if Image is None or not self.display_styles:
            self.apply_styles(styles)
        pulse_routes = self.selected_routes if any(value is not None for value in selection) else {
            route for route in self.edges if route[2] == "copy"}
        if changed or self.pulse_routes != pulse_routes:
            self.stop_pulse()
        self.pulse_routes = set(pulse_routes)
        if self.animate and self.pulse_routes and self.pulse_start is None and self.winfo_ismapped():
            self.pulse_start = time.monotonic()
        self.canvas.tag_raise("decoration")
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
        if self.transition_timer is not None:
            self.after_cancel(self.transition_timer)
            self.transition_timer = None
        self.transition_duration = 0

    def stop_motion(self):
        self.stop_transition()
        self.stop_pulse()

    def apply_styles(self, styles):
        for item, style in styles.items():
            if style == self.display_styles.get(item):
                continue
            if isinstance(item, tk.Button):
                item.configure(**style, activebackground=style["background"])
            else:
                self.canvas.itemconfigure(item, **style)
            self.display_styles[item] = style

    def stop_pulse(self):
        if self.pulse_timer is not None:
            self.after_cancel(self.pulse_timer)
        self.pulse_timer = self.pulse_start = self.pulse_surface = None
        if self.canvas.winfo_exists():
            self.canvas.delete("pulse")
        self.pulse_image = None

    def pulse_frame(self):
        self.pulse_timer = None
        if self.pulse_surface is None or not self.winfo_ismapped():
            self.stop_pulse()
            return
        elapsed = (time.monotonic() - self.pulse_start) % 5.0
        if elapsed >= 2.5:
            self.canvas.delete("pulse")
            self.pulse_timer = self.after(max(1, round(1000*(5.0-elapsed))), self.pulse_frame)
            return
        progress = elapsed / 2.5
        mask, left, top = self.pulse_surface
        width, height = mask.size
        radius = max(12, width // 4)
        center = round(progress * (width + 2*radius)) - radius
        x1, x2 = max(0, center-radius), min(width, center+radius)
        if x2 > x1:
            box = (x1, 0, x2, height)
            gradient = Image.new("L", (x2-x1, 1))
            gradient.putdata([round(105*(1-abs(x-center)/radius)**2) for x in range(x1, x2)])
            stripe = Image.new("RGBA", (x2-x1, height), "white")
            stripe.putalpha(ImageChops.multiply(gradient.resize(stripe.size), mask.crop(box)))
            image = ImageTk.PhotoImage(stripe, master=self.canvas)
            layer = self.canvas.find_withtag("pulse")
            if layer:
                self.canvas.coords(layer[0],left+x1,top)
                self.canvas.itemconfigure(layer[0],image=image)
            else:
                self.canvas.create_image(left+x1, top, image=image, anchor="nw", tags="pulse")
            self.pulse_image = image
            self.canvas.tag_raise("pulse")
            self.canvas.tag_raise("decoration")
        self.pulse_timer = self.after(30, self.pulse_frame)

    def render_curves(self):
        """Supersample the visible gutter, leaving the native shapes available for hit testing."""
        self.render_pending = None
        if not self.nodes or self.canvas.winfo_width() <= 30:
            self.canvas.delete("smooth")
            self.curve_image = None
            return
        left, right = self.body_edges
        width = right-left
        top = int(self.canvas.canvasy(0))
        height = self.canvas.winfo_height()
        factor = 4
        bitmap = Image.new("RGB", (width*factor, height*factor), "#f6f8f8")
        draw = ImageDraw.Draw(bitmap, "RGBA")
        copy_area = Image.new("L", bitmap.size)
        copy_draw = ImageDraw.Draw(copy_area)
        # Keep the nearest selected face at each pixel, independent of how
        # many other ribbons pass in front of it.
        if self.selected_routes:
            selected_face = Image.new("RGB", bitmap.size)
            selected_draw = ImageDraw.Draw(selected_face)
            selected_area = Image.new("L", bitmap.size)
            area_draw = ImageDraw.Draw(selected_area)
        mask = Image.new("L", bitmap.size) if self.selected_routes or self.pulse_start is not None else None
        mask_draw = ImageDraw.Draw(mask) if mask is not None else None
        steps = max(24, width//3)
        samples = []
        for i in range(steps+1):
            t = i/steps
            easing = t*t*(3-2*t)
            x = width*factor*(1.5*t - 1.5*t*t + t*t*t)
            # The ribbon lifts in the gutter and meets each folder flush.
            lift = 4*t*(1-t)
            samples.append((x, easing, lift))
        for item in self.canvas.find_all():
            route = self.hit_targets.get(item)
            if route not in self.curves:
                continue
            a, b, c, e = self.curves[route]
            if min(a,b) >= top+height or max(c,e) <= top:
                continue
            upper = [(x, (a+(b-a)*u-top)*factor) for x,u,_ in samples]
            lower = [(x, (c+(e-c)*u-top)*factor) for x,u,_ in reversed(samples)]
            # Cast the shadow just below the rim so it doesn't muddy the glass.
            for depth, alpha in ((4, 14), (2.5, 22), (1.25, 30)):
                shadow_edge = [(x, (c+(e-c)*u-top + depth*lift)*factor)
                               for x,u,lift in reversed(samples)]
                draw.polygon(list(reversed(lower))+shadow_edge, fill=(25, 44, 50, alpha))
            face = upper + lower
            color = self.target_styles[item]["fill"]
            draw.polygon(face, fill=color)
            copy_draw.polygon(face, fill=255 if route[2] == "copy" else 0)
            if route in self.emphasized:
                outline = self.target_styles[item]["outline"]
                draw.line(upper, fill=outline, width=factor)
                draw.line(lower, fill=outline, width=factor)
            if mask_draw is not None:
                mask_draw.polygon(face, fill=255 if route in self.pulse_routes else 0)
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
        if self.selected_routes:
            # During selection the pulse mask also identifies the exposed
            # selected faces. Reveal only their hidden portions.
            reveal = ImageChops.subtract(selected_area, mask).point(lambda p: p * 0.60)
            bitmap.paste(selected_face, mask=reveal)
            mask = ImageChops.lighter(mask, reveal)
        bitmap = bitmap.resize((width, height), Image.Resampling.LANCZOS)
        if mask is not None:
            gutter_mask = mask.resize(bitmap.size, Image.Resampling.LANCZOS)
            start, end = self.folder_bounds
            mask = Image.new("L", (end-start, height))
            for route in self.pulse_routes:
                a, b, c, e = self.curves[route]
                mask.paste(255, (0, round(a-top), left-start, round(c-top)))
                mask.paste(255, (right-start, round(b-top), end-start, round(e-top)))
            mask.paste(gutter_mask, (left-start, 0))
        duration = self.transition_duration
        self.stop_transition()
        origin = left, top
        if (duration and self.animate and self.winfo_ismapped() and self.display_bitmap is not None
                and self.display_bitmap.size == bitmap.size and self.display_origin == origin
                and self.display_styles.keys() == self.target_styles.keys()):
            # Rasterize the destination once. Interrupted fades start from the
            # last displayed frame, including its native controls and hit areas.
            source = self.display_bitmap
            source_mask = self.display_mask
            targets = self.target_styles
            changes = [(item, self.display_styles[item], end) for item, end in targets.items()
                       if self.display_styles[item] != end]
            started = time.monotonic()

            def frame():
                self.transition_timer = None
                t = min(1, (time.monotonic()-started)/duration)
                if t >= 1:
                    self.apply_styles(targets)
                    self.show_frame(bitmap, mask, origin)
                    return
                amount = t*t*(3-2*t)
                styles = {}
                for item, start, end in changes:
                    style = {}
                    for key, value in end.items():
                        if start[key] == value:
                            style[key] = value
                        elif key == "width":
                            style[key] = start[key] + (value-start[key])*amount
                        else:
                            # An absent outline fades into the ribbon's fill.
                            style[key] = mix_color(start[key] or start["fill"], value or end["fill"], amount)
                    styles[item] = style
                self.apply_styles(styles)
                blended_mask = Image.blend(source_mask, mask, amount) if source_mask is not None and mask is not None else mask
                self.show_frame(Image.blend(source, bitmap, amount), blended_mask, origin)
                self.transition_timer = self.after(16, frame)

            frame()
        else:
            self.apply_styles(self.target_styles)
            self.show_frame(bitmap, mask, origin)

    def show_frame(self, bitmap, mask, origin):
        self.display_bitmap, self.display_mask, self.display_origin = bitmap, mask, origin
        left, top = origin
        image = ImageTk.PhotoImage(bitmap, master=self.canvas)
        layer = self.canvas.find_withtag("smooth")
        if layer:
            self.canvas.coords(layer[0], left, top)
            self.canvas.itemconfigure(layer[0], image=image)
        else:
            self.canvas.create_image(left, top, image=image, anchor="nw", tags="smooth")
        self.curve_image = image
        self.canvas.tag_raise("smooth")
        self.canvas.tag_raise("decoration")
        if self.pulse_start is not None and mask is not None:
            self.pulse_surface = mask, self.folder_bounds[0], top
            if self.pulse_timer is not None:
                self.after_cancel(self.pulse_timer)
            self.pulse_frame()

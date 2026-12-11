"""Interactive filmstrip for the Card Desk import preview."""
import sys
import math
import tkinter as tk
from tkinter import ttk, font
from collections import Counter, defaultdict
from bisect import bisect_left, bisect_right
from functools import lru_cache
from datetime import datetime, timedelta

from file_browser import IMAGE_TYPES, RAW_TYPES
from shoot_thumbnails import ThumbnailCache
from folder_map import FOUND_LABEL, FolderFlowView, draw_copy_stripes, mix_color
from review import Timeline, attach_hint
from timeline_navigation import ViewMotion, ruler, tick_interval, wheel_steps


def bind_context_menu(widget, callback, keyboard=True):
    widget.bind("<<ContextMenu>>",callback)
    if widget.tk.call("tk","windowingsystem")=="aqua":
        widget.bind("<Control-Button-1>",callback)
    if keyboard:
        widget.bind("<Shift-F10>",callback)
        widget.bind("<Menu>",callback)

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


class FilmstripFlow(FolderFlowView):
    def add_node(self, side, key, title, summary):
        super().add_node(side,key,title,summary)
        button=self.nodes[side,key][0]
        def menu(event):
            target = side,key
            if event.type == tk.EventType.KeyPress and self.hover and len(self.hover)==3:
                if self.hover[0 if side=="source" else 1] == key:
                    target = self.hover
            return self.timeline.desk.map_menu(event,target)
        bind_context_menu(button,menu)
        if side=="destination" and self.model.incoming[key]:
            desk = self.timeline.desk
            def extend(event):
                button.focus_set()
                self.extend_selection(key,event)
                return "break"
            toggle = "Command" if sys.platform=="darwin" else "Control"
            for modifier in ("Shift",toggle):
                button.bind(f"<{modifier}-Button-1>",extend)
                button.bind(f"<{modifier}-ButtonRelease-1>",lambda _: "break")
            button.bind("<Alt-m>",lambda _:desk.merge_button.invoke())
            button.bind("<Alt-s>",lambda _:desk.edit_buttons[1].invoke())
            def rename(event):
                if event.keysym=="Return" and (desk.map.destination!=key or self.hover in self.edges or self.hover in self.sections):
                    return self.activate_focused(side,key)
                if not desk.busy and not desk.editor.mode and len(desk.editor.selected)<=1:
                    desk.choose_flow(None,key,None)
                    desk.rename_shoot()
                return "break"
            button.bind(f"<{desk.rename_key}>",rename)

    def extend_selection(self,name,event):
        order = [n for n in self.model.destinations if n in self.model.incoming]
        return self.timeline.desk.editor.pick_name(name,event.state,order)

    def activate(self,event):
        target = self.hit_targets.get(self.hit_item(event))
        if target and (target[0]=="destination" or len(target)==3 and target[2]=="copy"):
            if self.extend_selection(target[1],event):
                self.canvas.focus_set()
                return
        super().activate(event)

    def set_hover(self, target):
        old = self.hover
        super().set_hover(target)
        if old != target:
            self.timeline.update_hover()


class CaptureTimeline(Timeline):
    supports_thumbnails = True
    shared_actions = True
    shoot_views = ("All shoots", "Rows by shoot")

    def __init__(self, *args):
        super().__init__(*args)
        self.flow = None
        self.view_motion = ViewMotion(self.plot)
        self.row_motion = ViewMotion(self.plot)
        self.selected = self.hot = None
        self.boxes = []
        self.hover_items = []
        self.tiles = []
        self.images = ThumbnailCache(self,self.draw)
        self.photo_types = IMAGE_TYPES | RAW_TYPES
        self.relative = tk.BooleanVar(value=False)
        self.file_steps = []
        for title,direction,key in (("Previous file",-1,"←"),("Next file",1,"→")):
            button = ttk.Button(self.toolbar,text=title,width=len(title)+1,
                                command=lambda d=direction:self.step(d),state="disabled")
            button.pack(side="left",padx=2)
            attach_hint(button,f"Alt + {key} to select the {title.lower()}")
            self.file_steps.append(button)
        ttk.Checkbutton(self.toolbar,text="Elapsed time",variable=self.relative,
                        command=self.draw,underline=0).pack(side="left")
        self.toolbar.pack_configure(pady=(8,6))
        self.axis.configure(height=2*font.nametofont("TkDefaultFont",root=self).metrics("linespace")+10)
        self.legend.destroy()
        scroll_row=ttk.Frame(self)
        scroll_row.pack(side="bottom",fill="x",before=self.plot.master)
        self.hscroll = ttk.Scrollbar(scroll_row,orient="horizontal",command=self.xview)
        self.hscroll.pack(side="left",fill="x",expand=True)
        self.legend=ttk.Frame(scroll_row)
        self.legend.pack(side="right")
        self.copy_key = tk.StringVar(self,value="/// To copy")
        ttk.Label(self.legend,textvariable=self.copy_key,foreground="#116c64").pack(side="left",padx=(8,2))
        ttk.Label(self.legend,text=FOUND_LABEL,foreground="#52636a").pack(side="left",padx=(8,2))
        attach_hint(self.hscroll,"Shift + wheel to pan")
        self.hscroll.bind("<Shift-MouseWheel>",self.pan_wheel)
        attach_hint(self.axis,"Wheel to pan after zooming in")
        self.tick_bottom = 0
        self.scrollbar_set = self.plot.cget("yscrollcommand")
        self.plot.configure(yscrollcommand=self.on_vertical_scroll)
        self.label_font = font.nametofont("TkDefaultFont",root=self)
        self.measure = lru_cache(maxsize=4096)(self.label_font.measure)
        self.font_signature = None
        self.rows_height = 48
        self.size_job = None
        self.plot.bind("<Motion>", self.motion)
        self.plot.bind("<Leave>", lambda _: self.desk.editor.preview(None,self.desk.editor.cut) if self.desk.editor.mode else self.preview(None))
        self.plot.bind("<Escape>", lambda _: self.clear_selection())
        self.plot.configure(yscrollincrement=1)
        for widget in (self.axis, self.plot):
            widget.bind("<MouseWheel>", self.wheel)
            widget.bind("<Shift-MouseWheel>",self.pan_wheel)
            widget.bind("<Control-MouseWheel>",self.zoom_wheel)
            widget.bind("<Control-Shift-MouseWheel>",self.zoom_wheel)
            for button in (4,5):
                widget.bind(f"<Button-{button}>", self.wheel)
                widget.bind(f"<Shift-Button-{button}>", self.pan_wheel)
                widget.bind(f"<Control-Button-{button}>", self.zoom_wheel)
        for key, amount, unit in (("Up",-1,"units"),("Down",1,"units"),
                                  ("Prior",-1,"pages"),("Next",1,"pages")):
            self.plot.bind(f"<{key}>",lambda _, n=amount, u=unit: self.scroll(n,u))
        modifier = "Command" if sys.platform == "darwin" else "Control"
        prefix = "⌘" if sys.platform == "darwin" else "Ctrl"
        for title,key,verb in (("Zoom in","+","zoom in"),("Zoom out","−","zoom out"),("Fit","0","fit all captures")):
            self.zoom_buttons[title].configure(width=len(title)+1)
            attach_hint(self.zoom_buttons[title],f"{prefix} + {key} to {verb}")
        for widget in (self.plot,*self.zoom_buttons.values(),*self.file_steps):
            for key,factor in (("plus",.5),("equal",.5),("KP_Add",.5),("minus",2),("KP_Subtract",2)):
                widget.bind(f"<{modifier}-{key}>",lambda _,f=factor:self.zoom(f))
            widget.bind(f"<{modifier}-0>",lambda _:self.fit_view())
            for key,direction in (("Left",-1),("Right",1)):
                widget.bind(f"<Alt-{key}>",lambda _,d=direction:self.step(d))
        self.zoom_buttons["Fit"].configure(command=self.fit_view)
        self.plot.bind("<Alt-e>",lambda _:self.toggle_relative())
        for key,direction in (("Left",-1),("Right",1)):
            self.plot.bind(f"<{key}>",lambda _,d=direction:self.arrow(d))
        self.bind("<Configure>",lambda _:self.request_size())
        for key,delta in (("Up",-24),("Down",24)):
            self.plot.bind(f"<Alt-{key}>",lambda _,d=delta:self.move_divider(d))
        if sys.platform == "win32":
            from windows_pinch import bind_pinch
            for widget in (self.axis,self.plot):
                bind_pinch(widget,self.pinch)

    def pinch(self,factor,x):
        left,right = getattr(self,"bounds",(0,1))
        self.zoom(factor,min(1,max(0,(x-left)/max(1,right-left))))

    def on_vertical_scroll(self,first,last):
        self.tk.call(self.scrollbar_set,first,last)
        bottom = self.plot.canvasy(self.plot.winfo_height()-3)
        if bottom != self.tick_bottom:
            self.plot.move("bottom-tick",0,bottom-self.tick_bottom)
            self.tick_bottom = bottom
            if self.view_start is not None and self.desk.prefs.shoot_thumbnails:
                self.after_idle(self.draw)

    def request_size(self):
        if self.size_job is None:
            self.size_job = self.after_idle(self.apply_size)

    def move_divider(self,delta):
        panes = self.master
        panes.initial_fit_pending = False
        panes.sash_place(0,0,panes.sash_coord(0)[1]+delta)
        return "break"

    def apply_size(self):
        self.size_job = None
        if self.flow:
            self.master.size_to_rows(self,self.rows_height)

    def toggle_relative(self):
        self.relative.set(not self.relative.get())
        self.draw()
        return "break"

    def arrow(self,direction):
        if self.desk.editor.mode:
            self.desk.editor.step(direction)
            return "break"
        if self.visible and self.width < self.span:
            return self.xview("scroll",direction,"units")
        self.step(direction)
        return "break"

    def set_offset(self,value):
        value = min(max(0,value),max(0,self.span-self.width))
        self.view_start = self.first + timedelta(seconds=value)
        self.preview(None)
        self.draw()

    def viewport(self):
        return (self.view_start-self.first).total_seconds(), self.width

    def move_view(self,offset,width,smooth=True):
        offset = min(max(0,offset),self.span-width)
        def display(position,span):
            self.width = span
            self.set_offset(position)
        self.view_motion.move(self.viewport(), (offset,width), display,
                              smooth and self.flow.smooth_scrolling and self.flow.allow_motion)

    def fit_view(self):
        if self.visible:
            self.move_view(0,self.span)
        return "break"

    def fit_selection(self):
        if not self.selected:
            return super().fit_selection()
        start = self.items[self.selected[0]].when
        end = self.items[self.selected[-1]].when
        if self.day.get() != "All dates" and start.date() != end.date():
            self.day.set("All dates")
            self.fit()
        self.show_interval(start,max(1,(end-start).total_seconds()))

    def xview(self,mode,value,unit=None):
        if self.visible:
            if mode == "moveto":
                self.move_view(float(value)*self.span,self.width,False)
            else:
                offset,width = self.view_motion.target or self.viewport()
                self.move_view(offset+float(value)*width*(.85 if unit == "pages" else .08),width)
        return "break"

    def pan_wheel(self,event):
        return self.xview("scroll",wheel_steps(event),"units")

    def zoom_wheel(self,event):
        left,right = getattr(self,"bounds",(0,1))
        anchor = min(1,max(0,(event.x-left)/max(1,right-left)))
        return self.zoom(2**max(-4,min(4,wheel_steps(event)/3)),anchor)

    def show_interval(self,start,width):
        self.move_view((start-self.first).total_seconds(),min(width,self.span))

    def zoom(self,factor,anchor=None):
        if self.visible:
            offset,old = self.view_motion.target or self.viewport()
            if anchor is None:
                point = ((self.items[self.current].when-self.first).total_seconds()-offset)/old
                anchor = point if self.selected and 0 <= point <= 1 else .5
            width = min(self.span,max(1,old*factor))
            self.move_view(offset+anchor*(old-width),width)
        return "break"

    def scroll(self, amount, unit="units"):
        if self.rows_height <= self.plot.winfo_height()-4 or self.plot.yview() == (0.,1.):
            return "break"
        self.preview(None)
        distance = .9 if unit == "pages" else 12/max(1,self.plot.winfo_height()-4)
        self.row_motion.scroll_canvas(self.plot, amount*distance,
                                      self.flow.smooth_scrolling and self.flow.allow_motion)
        return "break"

    def wheel(self, event):
        if self.visible and (self.view_motion.target or self.viewport())[1] < self.span:
            if event.widget is self.axis or self.rows_height <= self.plot.winfo_height()-4:
                return self.pan_wheel(event)
        return self.scroll(3*wheel_steps(event))

    def group_name(self, i):
        dest = self.routes[i][1]
        if dest:
            return dest
        return "Import history" if self.items[i].match == "import history" else "Other existing files"

    def group_details(self, cluster, i):
        item = self.items[i]
        count = len(cluster)
        times = [self.items[j].when for j in (cluster[0],cluster[-1])]
        period = " – ".join(dict.fromkeys(t.strftime("%b %d %H:%M") for t in times))
        context = f"Found in {item.match}" if item.match else f"To copy into {self.routes[i][1]}"
        return (f"{count:,} {'file' if count == 1 else 'files'} · {period}",
                str(item.path.relative_to(self.root_path)),context)

    def load(self, items, groups, root, reset=False):
        self.view_motion.cancel()
        self.row_motion.cancel()
        if reset:
            self.images.reset()
        self.selected = self.hot = None
        self.flow.timeline_selection.clear()
        self.flow.timeline_hover.clear()
        model = self.desk.map
        self.routes, self.clusters = capture_clusters(model)
        self.membership = {i: cluster for cluster in self.clusters for i in cluster}
        self.capture_seconds = [(item.when-items[0].when).total_seconds() for item in items]
        self.cluster_found = {cluster[0]:all(self.routes[i][2]=="found" for i in cluster)
                              for cluster in self.clusters}
        self.hover_targets = {}
        self.cluster_routes = {cluster[0]:{self.routes[i] for i in cluster} for cluster in self.clusters}
        super().load(items, groups, root, reset)
        self.update_navigation()

    def update_navigation(self):
        for button,boundary in zip(self.file_steps,(0,-1)):
            enabled = bool(self.visible) and (self.selected is None or self.current!=self.visible[boundary])
            button.configure(state="normal" if enabled else "disabled")

    def change(self, var):
        if self.desk.editor.mode:
            self.desk.editor.cancel()
        self.view_motion.cancel()
        self.row_motion.cancel()
        self.preview(None)
        if var is self.day:
            self.clear_selection()
        super().change(var)
        self.update_navigation()

    def clear_selection(self):
        if self.desk.editor.mode:
            self.desk.editor.cancel()
            return "break"
        self.preview(None)
        self.desk.reset_selection()
        return "break"

    def route_set(self, cluster):
        # Callers own the returned set and may clear it on the next load.
        return self.cluster_routes[cluster[0]].copy() if cluster else set()

    def preview(self, cluster):
        if cluster is None:
            self.plot.delete("tip")
        if cluster is self.hot:
            return
        self.hot = cluster
        self.flow.timeline_hover = self.route_set(cluster)
        self.flow.highlight()
        self.update_hover()
        if self.layer.get() in self.shoot_views:
            self.update_caption()

    def update_hover(self):
        for index,(cluster,targets,lines,was_hot) in enumerate(self.hover_items):
            hot = cluster is self.hot or self.flow.hover in targets
            if hot != was_hot:
                self.plot.itemconfigure(lines,state="normal" if hot else "hidden")
                self.hover_items[index] = cluster,targets,lines,hot

    def draw(self):
        signature = self.label_font.actual(), self.tk.call("tk","scaling")
        if self.font_signature != signature:
            self.measure.cache_clear()
            self.font_signature = signature
        self.copy_key.set("/// To copy" if self.layer.get() in self.shoot_views else "▲ To copy")
        self.boxes = []
        self.painted_shoots = []
        self.hover_items.clear()
        self.tiles = []
        self.tile_counts = {}
        self.images.begin()
        if self.view_start is None:
            self.hscroll.set(0,1)
            self.rows_height = 48
            self.plot.configure(scrollregion=(0,0,1,1))
        else:
            offset = (self.view_start-self.first).total_seconds()
            self.hscroll.set(offset/self.span,(offset+self.width)/self.span)
        if self.view_start is None or self.layer.get() not in self.shoot_views:
            super().draw()
            if self.view_start is not None:
                self.rows_height = max(48,len(self.ranges)*self.row_height)
                self.draw_ruler()
            if self.master.initial_fit_pending:
                self.request_size()
            return
        c = self.plot
        c.delete("all")
        self.axis.delete("all")
        self.ranges = {}
        one = self.layer.get() == "All shoots"
        photos = self.desk.prefs.shoot_thumbnails
        self.track_height = 94 if photos else (59 if self.width <= 3600 else 43)
        width = max(40, c.winfo_width()-12)
        left = 10 if one else min(175, width//3)
        right = max(left+1, width-6)
        self.bounds = left, right
        lanes = defaultdict(list)
        offset = (self.view_start-self.items[0].when).total_seconds()
        pixels_per_second = (right-left)/self.width
        first_on_screen = bisect_left(self.capture_seconds,offset)
        after_screen = bisect_right(self.capture_seconds,offset+self.width)
        def xpos(i):
            return left+(self.capture_seconds[i]-offset)*pixels_per_second
        for cluster in self.clusters:
            # A short shoot's padded label can still reach into the viewport.
            if xpos(cluster[0]) > right+220 or xpos(cluster[-1]) < left-220:
                continue
            first = bisect_left(cluster,self.visible[0])
            stop = bisect_right(cluster,self.visible[-1])
            if first == stop:
                continue
            # Keep the nearest capture on either side for picking a shoot in a
            # gap. The other offscreen captures cannot affect its visible marks.
            lo = max(first,bisect_left(cluster,first_on_screen,first,stop)-1)
            hi = min(stop,bisect_left(cluster,after_screen,first,stop)+1)
            points = [(xpos(i),i) for i in cluster[lo:hi]]
            label = "" if one else self.group_name(cluster[first])
            lanes[label].append((self.capture_seconds[cluster[first]],points,cluster,first,stop))
        y = 6
        self.row_height = 38
        for label, chunks in lanes.items():
            ends = []
            for _,points,cluster,first,stop in sorted(chunks,key=lambda entry:entry[0]):
                start, end = xpos(cluster[0]), xpos(cluster[-1])
                name = self.group_name(points[0][1])
                count = f"{len(cluster):,} file" + ("s" if len(cluster)!=1 else "")
                room = min(220,right-left)-self.measure(count+" · ")-14
                short = name
                if self.measure(name)>room:
                    while short and self.measure(short+"…")>room:
                        short = short[:-1]
                    short = short+"…" if short else ""
                detail = f"{short} · {count}" if short else count
                size = max(end-start,min(right-left,max(self.measure(detail)+14,124)))
                # Clamp minimum-width labels to the full date range. Only the final
                # paint coordinates depend on the current viewport.
                origin = xpos(0)
                limit = max(xpos(len(self.items)-1),origin+size)
                full_start = max(origin,min(limit-size,(start+end-size)/2))
                full_end = max(full_start+size,points[-1][0])
                start,end = max(left,full_start),min(right,full_end)
                if end <= start:
                    continue
                level = next((j for j,x in enumerate(ends) if x+4 < start),len(ends))
                if level == len(ends):
                    ends.append(end)
                else:
                    ends[level] = end
                row_size = self.track_height
                top = y+level*row_size+self.desk.editor.lifts.get(cluster[0],0)
                extents = self.desk.editor.display_parts(cluster,(start,end,top))
                for (start,end,top),members in extents:
                    self.painted_shoots.append(((start,end,top),members))
                    part_points = points if members is cluster else [(x,i) for x,i in points if i in members]
                    selected = name in self.desk.editor.selected or cluster is self.selected or bool(self.highlighted and any(
                        self.items[i].path in self.highlighted for i in cluster[first:stop]))
                    found = self.cluster_found[cluster[0]]
                    fill = "#ebeff1" if found else "#d6eae6"
                    y1,y2 = top+2,top+row_size-4
                    c.create_rectangle(start,y1,end,y2,fill=fill,outline="",tags="shoot-body")
                    if not found:
                        draw_copy_stripes(c,start,y1,end,y2,"#afcfc8","shoot-stripes")
                    on_screen = [(x,i) for x,i in part_points if start-.01 <= x <= end+.01]
                    if photos:
                        bands = defaultdict(Counter)
                        for x,i in on_screen:
                            bands[int(x//12)*12][self.routes[i][2]] += 1
                        for x,kinds in bands.items():
                            palette = ("#a6cfc7","#80b9af","#579f93","#287d73","#116c64") if kinds["copy"] else (
                                "#c0cace","#a6b4ba","#899ca3","#70858c","#566d75")
                            shade = palette[min(4,int(math.log2(sum(kinds.values()))))]
                            if not kinds["copy"]:
                                shade = mix_color(shade,"#f6f8f8",.30)
                            x1,x2 = max(start,x),min(end,x+12)
                            c.create_rectangle(x1,y1,x2,y2,fill=shade,outline="",tags="density")
                            if kinds["copy"]:
                                draw_copy_stripes(c,x1,y1,x2,y2,mix_color(shade,"#ffffff",.55),"shoot-stripes")
                    tag = f"shoot-outline-{cluster[0]}"
                    style = dict(fill="#102f3e" if selected else "#507984",width=3 if selected else 2,tags=tag)
                    if not selected:
                        key = cluster[0],first,stop
                        targets = self.hover_targets.get(key)
                        if targets is None:
                            routes = {self.routes[i] for i in cluster[first:stop]}
                            targets = routes | {("source",r[0]) for r in routes} | {("destination",r[1]) for r in routes}
                            self.hover_targets[key] = targets
                        hot = cluster is self.hot or self.flow.hover in targets
                        style["state"] = "normal" if hot else "hidden"
                        self.hover_items.append((cluster,targets,tag,hot))
                    c.create_line(start,y1,end,y1,**style)
                    c.create_line(start,y2,end,y2,**style)
                    if full_start >= left:
                        c.create_line(start,y1,start,y2,**style)
                    if full_end <= right:
                        c.create_line(end,y1,end,y2,**style)
                    bins = Counter((min(right,max(left,round(x/3)*3)),self.routes[i][2]) for x,i in on_screen) if not photos else {}
                    marks = defaultdict(list)
                    base = top+row_size-6
                    for (x,kind),n in sorted(bins.items()):
                        h = min(12,3+2*math.log2(n))
                        marks[kind].extend(((x-1,base),(x-1,base-h),(x+1,base-h),(x+1,base)))
                    # One filled path per color. The closing edge retraces the
                    # baseline, leaving the spaces between capture marks empty.
                    for kind,path in marks.items():
                        c.create_polygon(path,outline="",fill="#8f9ea4" if kind=="found" else "#116c64")
                    if not photos and self.measure(detail)+6 <= end-start:
                        c.create_text((start+end)/2,top+13,text=detail,fill="#172a31",tags="group-label")
                    if not photos and self.width <= 3600:
                        last = start
                        for x,i in on_screen:
                            if x < last-1 and len(on_screen)>1:
                                continue
                            filename = self.items[i].path.name
                            tx = min(x,end-self.measure(filename)-4)
                            if tx >= last-1 or (len(on_screen)==1 and self.measure(filename)+8 <= end-start):
                                tx = max(start+3,tx)
                                c.create_text(tx,top+33,text=filename,anchor="w",fill="#263e46",tags="file-label")
                                last = tx+self.measure(filename)+5
                    if photos and top+row_size>=c.canvasy(0) and top<=c.canvasy(c.winfo_height()):
                        self.draw_photos(on_screen,start,end,top+4)
                    if selected and not photos:
                        for x,i in on_screen:
                            if i == self.current:
                                c.create_line(x,top+row_size-15,x,top+row_size-4,fill="#122c36",width=2)
                                break
                    if part_points:
                        self.boxes.append((start,end,top,part_points,cluster))
            if ends:
                if label:
                    c.create_text(4,y+13,anchor="w",text=label if len(label)<22 else label[:20]+"…")
                y += row_size*len(ends)+6
        y = max([y]+[top+self.track_height for _,_,top,_,_ in self.boxes])
        c.configure(scrollregion=(0,0,right,max(1,y)))
        self.rows_height = y
        self.draw_ruler()
        if self.master.initial_fit_pending:
            self.request_size()
        self.update_caption()
        self.desk.editor.decorate()
        self.images.finish()

    def update_caption(self):
        active = self.hot if self.hot is not None else self.selected
        if active:
            i = self.current if self.current in active else active[0]
            details = [self.group_name(i),*self.group_details(active,i)]
            if i in self.tile_counts:
                details.insert(1,self.tile_counts[i])
            self.caption.set(" · ".join(details))
        else:
            self.caption.set("Select a capture group." if self.boxes else "No captures in this time range.")

    def draw_photos(self,points,left,right,top):
        width = right-left
        if width < 122:
            return
        slots = 1 if self.width >= self.span else max(1,int(width//124))
        buckets = defaultdict(list)
        for x,i in points:
            if self.items[i].path.suffix.lower() in self.photo_types:
                buckets[min(slots-1,max(0,int((x-left)*slots/width)))].append((x,i))
        for slot,members in buckets.items():
            center = left+(slot+.5)*width/slots
            def priority(member):
                x,index = member
                item = self.items[index]
                failed = self.images.cache.get((item.path,item.size,item.stamp,bool(item.match))) is False
                return index!=self.current or self.selected is None,failed,abs(x-center)
            number,(_,i) = min(enumerate(members,1),key=lambda pair:priority(pair[1]))
            item = self.items[i]
            image = self.images.get((item.path,item.size,item.stamp,bool(item.match)))
            c = self.plot
            active = self.selected is not None and self.current==i
            if image:
                photo=c.create_image(center,top+42,image=image,tags="shoot-photo")
                if active:
                    c.create_rectangle(c.bbox(photo),outline="#173d42",width=1)
            else:
                c.create_text(center,top+42,text="No preview" if image is False else "…",fill="#34494d")
            self.tiles.append((center-60,center+60,top,top+84,i))
            self.tile_counts[i] = f"Photo {number:,} of {len(members):,} in this interval"

    def tile_at(self,event,points):
        y = self.plot.canvasy(event.y)
        cluster = self.membership[points[0][1]]
        for left,right,top,bottom,i in self.tiles:
            if left<=event.x<=right and top<=y<=bottom and self.membership[i] is cluster:
                return left,right,i

    def pointed_file(self,event,points):
        tile = self.tile_at(event,points)
        if tile:
            return tile[2]
        index = bisect_left(points,(event.x,))
        if index and (index == len(points) or event.x-points[index-1][0] <= points[index][0]-event.x):
            index = bisect_left(points,(points[index-1][0],))
        return points[index][1]

    def draw_ruler(self):
        self.axis.delete("all")
        self.tick_bottom = self.plot.canvasy(self.plot.winfo_height()-3)
        left,right = self.bounds
        last_day = None
        for frac,label in ruler(self.view_start,self.width,right-left,self.first,self.relative.get()):
            x = left+(right-left)*frac
            if "\n" in label:
                day,time = label.split("\n")
                label = ("\n" if day==last_day else day+"\n")+time
                last_day = day
            text = self.axis.create_text(x,self.axis.winfo_reqheight()/2,text=label,justify="center")
            a,_,b,_ = self.axis.bbox(text)
            self.axis.move(text,max(0,left-a)+min(0,right-b),0)
        major = tick_interval(self.width,right-left)
        origin = self.first if self.relative.get() else datetime(1970,1,5)
        elapsed = (self.view_start-origin).total_seconds()
        tiny = major/16
        depth = max(self.rows_height,self.plot.winfo_height())
        for n in range(math.ceil(elapsed/tiny),math.floor((elapsed+self.width)/tiny)+1):
            x = left+(n*tiny-elapsed)/self.width*(right-left)
            if n%4==0:
                self.plot.create_line(x,0,x,depth,fill="#bfcacd" if n%16==0 else "#e3e9e9",tags="grid")
            length = 8 if n%16==0 else 5 if n%4==0 else 2
            self.plot.create_line(x,self.tick_bottom-length,x,self.tick_bottom,fill="#a3adb0",tags="bottom-tick")
        self.plot.tag_lower("grid")

    def hit(self, event):
        y = self.plot.canvasy(event.y)
        hits = [(max(a-event.x,0,event.x-b),points,cluster) for a,b,top,points,cluster in self.boxes
                if top-2 <= y <= top+self.track_height-4 and a-7 <= event.x <= b+7]
        return min(hits,key=lambda hit:hit[0]) if hits else None

    def motion(self, event):
        hit = self.hit(event)
        if self.desk.editor.mode:
            self.desk.editor.hover(event,hit)
            return
        self.preview(hit[2] if hit else None)
        c = self.plot
        if not hit:
            c.delete("tip")
        else:
            i = self.pointed_file(event,hit[1])
            lines = [self.group_name(i),*self.group_details(hit[2],i)]
            if self.desk.prefs.shoot_thumbnails:
                if any(a<=event.x<=b and y<=c.canvasy(event.y)<=z for a,b,y,z,_ in self.tiles):
                    lines.append(self.tile_counts[i])
                else:
                    bucket = int(event.x//12)*12
                    nearby = bisect_left(hit[1],(bucket+12,))-bisect_left(hit[1],(bucket,))
                    if nearby:
                        lines.append(f"{nearby:,} {'file' if nearby==1 else 'files'} in this interval")
            message = "\n".join(lines)
            tip = c.find_withtag("tip")
            if not tip:
                box = c.create_rectangle(0,0,0,0,fill="#fffef8",outline="#87989c",tags="tip")
                text = c.create_text(0,0,anchor="nw",width=max(40,c.winfo_width()-24),tags="tip")
                self.tip_position = (0,0)
            else:
                box,text = tip
            if not tip or message != self.tip_message:
                c.itemconfigure(text,text=message)
                x0,y0,x1,y1 = c.bbox(text)
                c.coords(box,x0-4,y0-3,x1+4,y1+3)
                self.tip_message,self.tip_size = message,(x1-self.tip_position[0],y1-y0)
            w,h = self.tip_size
            x = max(6,min(event.x+12,c.winfo_width()-w-8))
            y = c.canvasy(max(5,min(event.y+14,c.winfo_height()-h-7)))
            c.move("tip",x-self.tip_position[0],y-self.tip_position[1])
            self.tip_position = x,y

    def select_file(self, i):
        _,dest,_ = self.routes[i]
        model = self.desk.map
        model.source = model.band = None
        model.destination = dest
        self.desk.update_selection()
        self.current = i
        self.selected = self.membership[i]
        self.flow.timeline_selection = self.route_set(self.selected)
        self.flow.highlight()
        self.draw()
        self.desk.update_review_actions()
        self.update_navigation()

    def pick(self, event):
        if self.layer.get() not in self.shoot_views:
            super().pick(event)
            if self.ranges:
                self.select_file(self.current)
            return
        self.plot.focus_set()
        hit = self.hit(event)
        if self.desk.editor.pick(event,hit):
            return
        if hit:
            self.select_file(self.pointed_file(event,hit[1]))
        else:
            self.clear_selection()

    def step(self, direction):
        self.view_motion.cancel()
        self.row_motion.cancel()
        if self.layer.get() not in self.shoot_views:
            super().step(direction)
            if self.visible:
                self.select_file(self.current)
            return
        if self.visible:
            self.preview(None)
            pos = self.visible.index(self.current)
            if self.selected is not None:
                pos = max(0,min(len(self.visible)-1,pos+direction))
            self.select_file(self.visible[pos])
            if not 0 <= (self.items[self.current].when-self.view_start).total_seconds() <= self.width:
                self.center()
                self.draw()
            for _,_,top,points,cluster in self.boxes:
                if cluster is self.selected and any(i == self.current for _,i in points):
                    if not self.plot.canvasy(0) <= top <= self.plot.canvasy(self.plot.winfo_height()-25):
                        self.plot.yview_moveto(top/max(1,float(self.plot.cget("scrollregion").split()[-1])))
                    break

    def action(self, fn):
        if self.desk.editor.mode:
            if fn==self.inspect:
                self.desk.editor.apply()
                return "break"
            self.desk.editor.cancel()
        if self.layer.get() not in self.shoot_views or self.selected or self.highlighted:
            super().action(fn)

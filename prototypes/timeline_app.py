"""Standalone Card Desk entry point for trying the capture timeline on a card."""
import sys
import math
import tkinter as tk
from tkinter import ttk, font
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from card_desk import Desk, Item
from file_browser import FileBrowser, IMAGE_TYPES, RAW_TYPES
from shoot_thumbnails import ThumbnailCache
from folder_map import FolderFlowView
from review import Timeline, attach_hint
from timeline_navigation import TimelinePanes, ruler, tick_interval


class PreviewFlow(FolderFlowView):
    def set_hover(self, target):
        old = self.hover
        super().set_hover(target)
        if old != target:
            self.timeline.draw()


class CaptureTimeline(Timeline):
    supports_thumbnails = True
    shared_actions = True
    shoot_views = ("All shoots", "Rows by shoot")

    def __init__(self, *args):
        super().__init__(*args)
        self.flow = None
        self.selected = self.hot = None
        self.boxes = []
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
        for label,color in (("To copy","#116c64"),("Already found","#657780")):
            ttk.Label(self.legend,text="■",foreground=color).pack(side="left",padx=(8,2))
            ttk.Label(self.legend,text=label).pack(side="left")
        attach_hint(self.hscroll,"Shift + wheel to pan")
        self.hscroll.bind("<Shift-MouseWheel>",lambda e:self.xview("scroll",-e.delta/120,"units"))
        self.tick_bottom = 0
        self.scrollbar_set = self.plot.cget("yscrollcommand")
        self.plot.configure(yscrollcommand=self.on_vertical_scroll)
        self.measure = font.nametofont("TkDefaultFont",root=self).measure
        self.rows_height = 48
        self.size_job = None
        self.plot.bind("<Motion>", self.motion)
        self.plot.bind("<Leave>", lambda _: self.preview(None))
        self.plot.bind("<Escape>", lambda _: self.clear_selection())
        self.plot.configure(yscrollincrement=12)
        for widget in (self.axis, self.plot):
            widget.bind("<MouseWheel>", self.wheel)
            widget.bind("<Shift-MouseWheel>",lambda e:self.xview("scroll",-e.delta/120,"units"))
            widget.bind("<Control-MouseWheel>",self.zoom_wheel)
            widget.bind("<Control-Shift-MouseWheel>",self.zoom_wheel)
            widget.bind("<Button-4>", lambda _: self.scroll(-3))
            widget.bind("<Button-5>", lambda _: self.scroll(3))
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
            widget.bind(f"<{modifier}-0>",lambda _:self.fit())
            for key,direction in (("Left",-1),("Right",1)):
                widget.bind(f"<Alt-{key}>",lambda _,d=direction:self.step(d))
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
        if self.visible and self.width < self.span:
            return self.xview("scroll",direction,"units")
        self.step(direction)
        return "break"

    def set_offset(self,value):
        value = min(max(0,value),max(0,self.span-self.width))
        self.view_start = self.first + timedelta(seconds=value)
        self.preview(None)
        self.draw()

    def xview(self,mode,value,unit=None):
        if self.visible:
            if mode == "moveto":
                offset = float(value)*self.span
            else:
                offset = (self.view_start-self.first).total_seconds()
                offset += float(value)*self.width*(.85 if unit == "pages" else .08)
            self.set_offset(offset)
        return "break"

    def zoom_wheel(self,event):
        left,right = getattr(self,"bounds",(0,1))
        anchor = min(1,max(0,(event.x-left)/max(1,right-left)))
        return self.zoom(2**(-max(-4,min(4,event.delta/360))),anchor)

    def fit_selection(self):
        super().fit_selection()
        if self.visible:
            self.set_offset((self.view_start-self.first).total_seconds())

    def zoom(self,factor,anchor=None):
        if self.visible:
            if anchor is None:
                point = (self.items[self.current].when-self.view_start).total_seconds()/self.width
                anchor = point if self.selected and 0 <= point <= 1 else .5
            old = self.width
            self.width = min(self.span,max(1,old*factor))
            self.set_offset((self.view_start-self.first).total_seconds()+anchor*(old-self.width))
        return "break"

    def scroll(self, amount, unit="units"):
        if self.rows_height <= self.plot.winfo_height()-4 or self.plot.yview() == (0.,1.):
            return "break"
        self.preview(None)
        self.plot.yview_scroll(amount, unit)
        return "break"

    def wheel(self, event):
        amount = max(1,round(abs(event.delta)/120*3))
        return self.scroll(-amount if event.delta > 0 else amount)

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
        if reset:
            self.images.reset()
        self.selected = self.hot = None
        self.flow.timeline_selection.clear()
        self.flow.timeline_hover.clear()
        model = self.desk.map
        self.clusters = []
        self.membership = {}
        self.routes = []
        latest = {}
        for i, item in enumerate(items):
            dest = model.target.get(item.path) or model.matched_target.get(item.path)
            kind = "found" if item.match else "copy"
            route = (item.path.parent.relative_to(root), dest, kind)
            self.routes.append(route)
            key = dest, item.match == "import history"
            cluster = latest.get(key)
            if cluster is None or (dest is None and item.when - items[cluster[-1]].when > timedelta(minutes=60)):
                cluster = []
                self.clusters.append(cluster)
                latest[key] = cluster
            cluster.append(i)
            self.membership[i] = cluster
        super().load(items, groups, root, reset)
        self.update_navigation()

    def update_navigation(self):
        for button,boundary in zip(self.file_steps,(0,-1)):
            enabled = bool(self.visible) and (self.selected is None or self.current!=self.visible[boundary])
            button.configure(state="normal" if enabled else "disabled")

    def change(self, var):
        self.preview(None)
        if var is self.day:
            self.clear_selection()
        super().change(var)
        self.update_navigation()

    def clear_selection(self):
        self.preview(None)
        self.desk.reset_selection()
        return "break"

    def route_set(self, cluster):
        return {self.routes[i] for i in cluster or ()}

    def preview(self, cluster):
        if cluster is self.hot:
            return
        self.hot = cluster
        self.flow.timeline_hover = self.route_set(cluster)
        self.flow.highlight()
        self.draw()

    def draw(self):
        self.boxes = []
        self.tiles = []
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
        caption_space = font.nametofont("TkDefaultFont",root=self).metrics("linespace")+12 if photos else 0
        self.track_height = (59 if self.width <= 3600 else 43)+(62+caption_space if photos else 0)
        width = max(40, c.winfo_width()-12)
        left = 10 if one else min(175, width//3)
        right = max(left+1, width-6)
        self.bounds = left, right
        lanes = defaultdict(list)
        visible = set(self.visible)
        def xpos(i):
            seconds = (self.items[i].when-self.view_start).total_seconds()
            return left+(right-left)*seconds/self.width
        for cluster in self.clusters:
            # A short shoot's padded label can still reach into the viewport.
            if xpos(cluster[0]) > right+220 or xpos(cluster[-1]) < left-220:
                continue
            points = [(xpos(i),i) for i in cluster if i in visible]
            if points:
                lanes["" if one else self.group_name(points[0][1])].append((points,cluster))
        y = 6
        self.row_height = 38
        for label, chunks in lanes.items():
            ends = []
            for points, cluster in sorted(chunks,key=lambda entry:entry[0][0]):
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
                size = max(end-start,min(right-left,max(self.measure(detail)+14,120)))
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
                top = y+level*row_size
                routes = {self.routes[i] for _,i in points}
                hover = self.flow.hover
                hot = cluster is self.hot or any(hover in (r,("source",r[0]),("destination",r[1])) for r in routes)
                selected = cluster is self.selected or bool(self.highlighted and any(self.items[i].path in self.highlighted for _,i in points))
                found = all(self.routes[i][2]=="found" for i in cluster)
                fill = "#e1e7ea" if found else "#d6eae6"
                y1,y2 = top+2,top+row_size-4
                c.create_rectangle(start,y1,end,y2,fill=fill,outline="",tags="shoot-body")
                if selected or hot:
                    style = dict(fill="#102f3e" if selected else "#507984",width=3 if selected else 2)
                    c.create_line(start,y1,end,y1,**style)
                    c.create_line(start,y2,end,y2,**style)
                    if full_start >= left:
                        c.create_line(start,y1,start,y2,**style)
                    if full_end <= right:
                        c.create_line(end,y1,end,y2,**style)
                on_screen = [(x,i) for x,i in points if left <= x <= right]
                bins = Counter((min(right,max(left,round(x/3)*3)),self.routes[i][2]) for x,i in on_screen)
                for (x,kind),n in bins.items():
                    h = min(12,3+2*math.log2(n))
                    base = top+row_size-6
                    c.create_line(x,base,x,base-h,fill="#657780" if kind=="found" else "#116c64",width=2)
                if self.measure(detail)+6 <= end-start:
                    c.create_text((start+end)/2,top+13,text=detail,fill="#172a31",tags="group-label")
                if self.width <= 3600:
                    last = start
                    for x,i in on_screen:
                        filename = self.items[i].path.name
                        tx = min(x,end-self.measure(filename)-4)
                        if tx >= last-1 or (len(on_screen)==1 and self.measure(filename)+8 <= end-start):
                            tx = max(start+3,tx)
                            c.create_text(tx,top+33,text=filename,anchor="w",fill="#263e46",tags="file-label")
                            last = tx+self.measure(filename)+5
                if photos and top+row_size>=c.canvasy(0) and top<=c.canvasy(c.winfo_height()):
                    self.draw_photos(on_screen,start,end,top+(43 if self.width<=3600 else 23))
                if selected:
                    for x,i in on_screen:
                        if i == self.current:
                            c.create_line(x,top+row_size-15,x,top+row_size-4,fill="#122c36",width=2)
                            break
                self.boxes.append((start,end,top,points,cluster))
            if ends:
                if label:
                    c.create_text(4,y+13,anchor="w",text=label if len(label)<22 else label[:20]+"…")
                y += row_size*len(ends)+6
        c.configure(scrollregion=(0,0,right,max(1,y)))
        self.rows_height = y
        self.draw_ruler()
        self.images.finish()
        if self.master.initial_fit_pending:
            self.request_size()
        active = self.hot if self.hot is not None else self.selected
        if active:
            i = self.current if self.current in active else active[0]
            self.caption.set(" · ".join(self.group_details(active,i)))
        else:
            self.caption.set("Select a capture group." if self.boxes else "No captures in this time range.")

    def draw_photos(self,points,left,right,top):
        width = right-left
        if width < 88:
            return
        slots = 1 if self.width >= self.span else max(1,int(width//92))
        buckets = defaultdict(list)
        for x,i in points:
            if self.items[i].path.suffix.lower() in self.photo_types:
                buckets[min(slots-1,max(0,int((x-left)*slots/width)))].append((x,i))
        for slot,members in buckets.items():
            center = left+(slot+.5)*width/slots
            def priority(member):
                x,index = member
                item = self.items[index]
                failed = self.images.cache.get((item.path,item.size,item.stamp)) is False
                return index!=self.current or self.selected is None,failed,abs(x-center)
            number,(_,i) = min(enumerate(members,1),key=lambda pair:priority(pair[1]))
            item = self.items[i]
            image = self.images.get((item.path,item.size,item.stamp))
            c = self.plot
            active = self.selected is not None and self.current==i
            c.create_rectangle(center-43,top-1,center+43,top+57,fill="#f6f8f7",
                               outline="#173d42" if active else "#9baeb0",width=2 if active else 1)
            if image:
                c.create_image(center,top+28,image=image,tags="shoot-photo")
            else:
                c.create_text(center,top+28,text="No preview" if image is False else "…",fill="#485b61")
            bottom = top+57
            if len(members)>1:
                caption=c.create_text(center,bottom+4,anchor="n",text=f"{number:,} of {len(members):,}",
                                      fill="#344a50",tags="photo-count")
                bottom=c.bbox(caption)[3]
            self.tiles.append((center-43,center+43,top-1,bottom,i))

    def pointed_file(self,event,points):
        y=self.plot.canvasy(event.y)
        for left,right,top,bottom,i in self.tiles:
            if left<=event.x<=right and top<=y<=bottom:
                return i
        return min(points,key=lambda p:abs(p[0]-event.x))[1]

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
        self.preview(hit[2] if hit else None)
        c = self.plot
        c.delete("tip")
        if hit:
            i = self.pointed_file(event,hit[1])
            message = "\n".join(self.group_details(hit[2],i))
            text = c.create_text(0,0,text=message,anchor="nw",width=max(40,c.winfo_width()-24),tags="tip")
            x0,y0,x1,y1 = c.bbox(text)
            x = max(6,min(event.x+12,c.winfo_width()-x1-8))
            y = c.canvasy(max(5,min(event.y+14,c.winfo_height()-(y1-y0)-7)))
            c.move(text,x,y)
            box = c.create_rectangle(x+x0-4,y+y0-3,x+x1+4,y+y1+3,
                                     fill="#fffef8",outline="#87989c",tags="tip")
            c.tag_lower(box,text)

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
        if hit:
            self.select_file(self.pointed_file(event,hit[1]))
        else:
            self.clear_selection()

    def step(self, direction):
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
        if self.layer.get() not in self.shoot_views or self.selected or self.highlighted:
            super().action(fn)


class PreviewDesk(Desk):
    workspace_type = TimelinePanes
    timeline_type = CaptureTimeline
    flow_type = PreviewFlow
    enable_updates = False

    def __init__(self, root):
        super().__init__(root)
        root.title("Card Desk · Timeline prototype")
        self.timeline.desk = self
        self.timeline.flow = self.folder_flow
        self.folder_flow.timeline = self.timeline
        self.timeline.plan_button.configure(state="disabled")
        self.browse_source_btn.configure(command=self.browse_selection)
        self.edit_buttons[1].configure(command=self.split_selection)
        self.minimum_binding = self.timeline.master.bind("<Configure>",self.set_window_minimum,add=True)

    def set_window_minimum(self,event):
        # Reserve both panes' controls and two rows even at the smallest window size.
        t = self.timeline
        panes = t.master
        plan = self.folder_flow.master
        if event.height < 100 or self.root.winfo_height() < event.height:
            return
        panes.unbind("<Configure>",self.minimum_binding)
        outside = self.root.winfo_height()-event.height
        chrome = t.winfo_reqheight()-t.plot.winfo_reqheight()
        plan_min = plan.winfo_reqheight()-self.folder_flow.winfo_reqheight()+54
        self.root.minsize(min(self.root.winfo_screenwidth(),t.toolbar.winfo_reqwidth()+60),
                          outside+chrome+plan_min+88)

    def update_selection(self):
        self.timeline.selected = None
        self.folder_flow.timeline_selection.clear()
        super().update_selection()
        self.update_review_actions()
        self.timeline.update_navigation()

    def update_review_actions(self):
        t = self.timeline
        paths = self.map.paths()
        can_browse = bool(t.selected or self.map.source in self.map.rows or paths)
        self.browse_source_btn.configure(state="normal" if can_browse else "disabled")
        self.timeline.plan_button.configure(state="normal" if t.selected else "disabled")

    def browse_selection(self):
        if self.busy:
            return
        if self.timeline.selected:
            self.browse_item(self.items[self.timeline.current])
        elif self.map.source is not None:
            self.browse_source()
        elif self.map.destination:
            paths = self.map.paths()
            rows = [(x.path,x.match or str(x.when)) for x in self.items if x.path in paths]
            FileBrowser(self.root,self.map.destination,rows)

    def split_selection(self):
        if self.busy:
            return
        t = self.timeline
        if t.selected and not self.items[t.current].match:
            self.split_at(self.items[t.current])
        else:
            self.split()

    def browse_item(self, item):
        timeline = self.timeline
        if self.busy:
            return
        i = timeline.current
        group = timeline.membership[i]
        rows = [(self.items[j].path, self.items[j].match or str(self.items[j].when)) for j in group]
        FileBrowser(self.root,f"{timeline.group_name(i)} · {len(rows):,} files",rows,selected=item.path)

    def show_shoot(self, item):
        if self.busy:
            return
        i = self.timeline.current
        src,dest,_ = self.timeline.routes[i]
        self.timeline.select_file(i)
        node = ("destination",dest) if dest is not None else ("source",src)
        self.folder_flow.reveal(*node)
        self.folder_flow.nodes[node][0].focus_set()
        self.scope.set(" · ".join(self.timeline.group_details(self.timeline.selected,i)))


if __name__ == "__main__":
    root = tk.Tk()
    desk = PreviewDesk(root)
    if "--smoke-test" in sys.argv:
        # Check the compact layout first, then enable photo previews in the fixture below.
        desk.prefs.shoot_thumbnails=False
        root.withdraw()
        source = Path.cwd().resolve()
        desk.card.set(str(source))
        start = datetime(2026, 9, 27, 14)
        desk.items = [Item(source/f"sample-{n}.jpg", 10, 0, start+timedelta(hours=h), "sample")
                      for n,h in enumerate((0,.25,25,50,53))]
        desk.items[0].match = desk.items[1].match = desk.items[2].match = str(source/"existing.jpg")
        desk.groups = [("New shoot",desk.items[3:])]
        desk.refresh()
        root.update_idletasks()
        timeline = desk.timeline
        assert list(map(len,timeline.clusters)) == [2,1,2]
        timeline.step(1)
        assert timeline.selected == [0,1]
        desk.show_shoot(desk.items[0])
        assert (Path("."),None,"found") in desk.folder_flow.timeline_selection
        desk.browse_item(desk.items[0])
        browser = next(w for w in root.winfo_children() if isinstance(w,tk.Toplevel))
        assert browser.title() == "Other existing files · 2 files"
        browser.destroy()
        timeline.layer.set("Rows by shoot")
        timeline.change(timeline.layer)
        assert len(timeline.boxes) == 3
        from types import SimpleNamespace
        a,b,y,points,_ = timeline.boxes[0]
        timeline.motion(SimpleNamespace(x=int((a+b)/2),y=int(y+12-timeline.plot.canvasy(0))))
        assert timeline.plot.find_withtag("tip")
        timeline.plot.configure(scrollregion=(0,0,400,3000))
        timeline.wheel(SimpleNamespace(delta=-15))
        assert timeline.plot.yview()[0] > 0 and not timeline.plot.find_withtag("tip")
        timeline.select_file(3)
        assert desk.map.destination == "New shoot" and not desk.edit_buttons[0].instate(["disabled"])
        route = (Path("."),"New shoot","copy")
        assert route in desk.folder_flow.selected_routes
        timeline.clear_selection()
        assert timeline.selected is None
        desk.choose_flow(*route)
        assert timeline.highlighted == {i.path for i in desk.items[3:]}
        desk.folder_flow.set_hover(route)
        desk.folder_flow.set_hover(None)
        # Map off screen to exercise real geometry, bind dispatch and scrollbars.
        root.geometry("+10000+10000")
        root.deiconify()
        root.update()
        timeline.fit()
        root.update()
        assert timeline.plot.winfo_height() >= 44
        assert len(timeline.plot.find_withtag("group-label")) == len(timeline.boxes)
        assert timeline.legend.master == timeline.hscroll.master
        assert desk.browse_source_btn.master.master == timeline.action_bar
        assert all(timeline.axis.type(i)=="text" for i in timeline.axis.find_all())
        assert len(timeline.plot.find_withtag("bottom-tick")) > len(timeline.axis.find_all())
        panes = timeline.master
        assert not panes.initial_fit_pending
        initial_height = timeline.winfo_height()
        full_rows = timeline.rows_height
        timeline.zoom(1/timeline.span,0)
        root.update()
        assert timeline.rows_height < full_rows
        assert timeline.winfo_height() == initial_height
        timeline.xview("moveto",.5)
        root.update()
        assert timeline.winfo_height() == initial_height
        timeline.fit()
        root.update()
        assert timeline.winfo_height() == initial_height
        timeline.move_divider(-24)
        root.update()
        chosen_height = timeline.winfo_height()
        assert chosen_height != initial_height
        timeline.zoom(.01,0)
        root.update()
        assert timeline.winfo_height() == chosen_height
        timeline.fit()
        panes.sash_place(0,0,panes.winfo_height()+500)
        root.update()
        assert timeline.plot.winfo_height() >= 40
        assert timeline.plot.master.winfo_y()+timeline.plot.master.winfo_height() <= timeline.winfo_height()
        timeline.plot.event_generate("<Control-Shift-MouseWheel>",delta=120,x=100,y=14)
        root.update()
        assert timeline.width < timeline.span
        timeline.xview("moveto",1)
        assert abs(timeline.hscroll.get()[1]-1) < .00001
        timeline.xview("moveto",0)
        timeline.zoom(3600/timeline.width,0)
        assert len(timeline.boxes)==1 and timeline.boxes[0][-1]==[0,1]
        assert len(timeline.plot.find_withtag("file-label"))==2
        timeline.zoom(1/60,0)
        for offset in (90, 240, 600):
            timeline.set_offset(offset)
            a,b,_,points,group = timeline.boxes[0]
            assert (a,b)==timeline.bounds and group==[0,1]
            assert not any(a<=x<=b for x,_ in points)
            assert not timeline.plot.find_withtag("file-label")
        timeline.set_offset(870)
        assert timeline.boxes[0][0]==timeline.bounds[0]
        assert abs(timeline.boxes[0][1]-sum(timeline.bounds)/2)<1
        desk.folder_flow.layout()
        for route,edge in desk.folder_flow.edges.items():
            assert desk.folder_flow.canvas.itemcget(edge,"fill")==desk.folder_flow.target_styles[edge]["fill"]
        timeline.set_offset(0)
        timeline.zoom(.0000001,0)
        assert timeline.width == 1 and timeline.plot.find_withtag("file-label")
        timeline.zoom(.25)
        assert timeline.width == 1
        timeline.toggle_relative()
        assert any(timeline.axis.itemcget(t,"text").startswith("+") for t in timeline.axis.find_all()
                   if timeline.axis.type(t)=="text")
        timeline.scroll(3)
        assert timeline.plot.yview()[0] == 0
        timeline.fit()
        assert timeline.hscroll.get() == (0.,1.)
        import tempfile
        import time
        from PIL import Image
        with tempfile.TemporaryDirectory() as folder:
            photos = []
            for i,color in enumerate(("red","green","blue","yellow")):
                path = Path(folder)/f"frame-{i}.jpg"
                Image.new("RGB",(120,80),color).save(path)
                if i==1:
                    raw = path.with_suffix(".ARW")
                    raw.write_bytes(b"sample header"+path.read_bytes())
                    path = raw
                photos.append(Item(path,path.stat().st_size,0,start+timedelta(minutes=i),"sample"))
            desk.card.set(folder)
            desk.items = photos
            desk.groups = [("Portraits",photos)]
            desk.prefs.shoot_thumbnails = True
            desk.refresh()
            root.update()
            assert len(timeline.tiles)==1
            caption=timeline.plot.bbox("photo-count")
            a,b,top,bottom,i=timeline.tiles[0]
            assert caption[1]>top+58 and caption[3]==bottom
            timeline.pick(SimpleNamespace(x=(a+b)/2,y=(caption[1]+bottom)/2-timeline.plot.canvasy(0)))
            assert timeline.current==i
            timeline.zoom(.75,0)
            until = time.monotonic()+5
            while len(timeline.plot.find_withtag("shoot-photo"))<3 and time.monotonic()<until:
                root.update()
                time.sleep(.01)
            assert len(timeline.plot.find_withtag("shoot-photo"))==3
            a,b,top,bottom,i=timeline.tiles[1]
            timeline.pick(SimpleNamespace(x=(a+b)/2,y=(top+bottom)/2-timeline.plot.canvasy(0)))
            assert timeline.current==i==1 and timeline.selected==[0,1,2,3]
            desk.prefs.shoot_thumbnails=False
            timeline.draw()
            assert not timeline.tiles and not timeline.images.wanted
        root.destroy()
    else:
        root.mainloop()

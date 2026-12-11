"""Review a scan without changing any files."""
import math
import struct
import tkinter as tk
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from tkinter import ttk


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
        candidate = name[:160-len(suffix)] + suffix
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


def attach_hint(button,description):
    tip=None
    def hide(_):
        nonlocal tip
        if tip is not None:
            tip.destroy()
            tip=None
    def show(_):
        nonlocal tip
        if tip is not None: return
        tip=tk.Toplevel(button)
        tip.overrideredirect(True)
        ttk.Label(tip,text=description,wraplength=300,padding=6,relief="solid").pack()
        tip.update_idletasks()
        x=min(button.winfo_rootx(),button.winfo_screenwidth()-tip.winfo_width())
        y=button.winfo_rooty()+button.winfo_height()
        tip.geometry(f"+{max(0,x)}+{y}")
    for event in ("<Enter>","<FocusIn>"):
        button.bind(event,show)
    for event in ("<Leave>","<FocusOut>","<Escape>","<ButtonPress>","<KeyPress-space>"):
        button.bind(event,hide)


class Timeline(ttk.Frame):
    supports_thumbnails = False
    shared_actions = False
    shoot_views = ("Shoot",)
    guide = "Taller bars show more files. Select a bar or use the arrow keys to browse."
    def __init__(self,parent,inspect,split,show_shoot):
        super().__init__(parent)
        self.inspect,self.split=inspect,split
        self.items=[]
        self.groups={}
        self.current=0
        self.view_start=None
        self.ranges={}
        self.highlighted=None
        top=ttk.Frame(self)
        top.pack(fill="x")
        self.day=tk.StringVar(value="All dates")
        self.layer=tk.StringVar(value=self.shoot_views[0])
        for label,var,width in (("Date",self.day,13),("Show",self.layer,14)):
            ttk.Label(top,text=label).pack(side="left",padx=(5,2))
            box=ttk.Combobox(top,state="readonly",width=width,textvariable=var)
            box.pack(side="left")
            if var is self.day: self.days=box
            else: self.layers=box
            box.bind("<<ComboboxSelected>>",lambda _,v=var:self.change(v))
        self.zoom_buttons = {}
        for label,cmd in (("Zoom in",lambda:self.zoom(.25)),("Zoom out",lambda:self.zoom(4)),("Fit",self.fit)):
            button=ttk.Button(top,text=label,command=cmd)
            button.pack(side="left",padx=2)
            self.zoom_buttons[label]=button
        self.zoom_selection=ttk.Button(top,text="Zoom to selection",command=self.fit_selection,state="disabled")
        self.zoom_selection.pack(side="left",padx=2)
        self.toolbar = top
        self.axis=tk.Canvas(self,height=24,highlightthickness=0,background="#f5f6f8")
        self.axis.pack(fill="x")
        self.legend = ttk.Label(self,text=self.guide)
        self.legend.pack(anchor="w")
        body=ttk.Frame(self)
        body.pack(fill="both",expand=True)
        self.plot=tk.Canvas(body,background="#ffffff",height=90,takefocus=True,highlightthickness=2)
        scroll=ttk.Scrollbar(body,command=self.plot.yview)
        scroll.pack(side="right",fill="y")
        self.plot.configure(yscrollcommand=scroll.set)
        self.plot.pack(fill="both",expand=True)
        self.plot.bind("<Configure>",lambda _:self.draw())
        self.plot.bind("<Button-1>",self.pick)
        self.plot.bind("<Left>",lambda _:self.step(-1))
        self.plot.bind("<Right>",lambda _:self.step(1))
        self.plot.bind("<Return>",lambda _:self.action(self.inspect))
        bar=ttk.Frame(self)
        self.action_bar=bar
        bar.pack(side="bottom",fill="x",before=body)
        self.caption=tk.StringVar(value="Preview the source to see its timeline.")
        if not self.shared_actions:
            ttk.Button(bar,text="Browse files…",command=lambda:self.action(self.inspect)).pack(side="right")
            ttk.Button(bar,text="Split here…",command=lambda:self.action(self.split)).pack(side="right")
        self.plan_button=ttk.Button(bar,text="Show in plan",command=lambda:self.action(show_shoot))
        self.plan_button.pack(side="right")
        self.caption_label=ttk.Label(bar,textvariable=self.caption,width=1)
        self.caption_label.pack(side="left",fill="x",expand=True)
        self.visible=[]

    def load(self,items,groups,root,reset=False):
        old=self.items[self.current].path if self.items and self.current<len(self.items) else None
        self.items=items
        self.groups={x.path:name for name,group in groups for x in group}
        self.root_path=root
        dates=sorted({x.when.date().isoformat() for x in items})
        self.days.configure(values=["All dates",*dates])
        keys=sorted({key for x in items for key in (x.labels or {})})
        layers=[*self.shoot_views,"Source folder","File type",*keys]
        self.layers.configure(values=layers)
        if self.layer.get() not in layers: self.layer.set(self.shoot_views[0])
        if reset or self.day.get() not in dates: self.day.set("All dates")
        self.current=next((i for i,x in enumerate(items) if x.path==old),0)
        if reset or self.view_start is None: self.fit()
        else: self.draw()

    def change(self,var):
        if var is self.day: self.fit()
        else: self.draw()

    def highlight(self,paths):
        self.highlighted=paths
        self.zoom_selection.configure(state="normal" if paths and any(x.path in paths for x in self.items) else "disabled")
        if paths and self.visible and self.items[self.current].path not in paths:
            self.current=next((i for i in self.visible if self.items[i].path in paths and
                               0<=(self.items[i].when-self.view_start).total_seconds()<=self.width),self.current)
        self.draw()

    def fit_selection(self):
        selected=[i for i,x in enumerate(self.items) if self.highlighted and x.path in self.highlighted]
        if not selected: return
        if self.day.get()!="All dates" and any(self.items[i].when.date().isoformat()!=self.day.get() for i in selected):
            self.day.set("All dates")
            self.fit()
        self.current=selected[0]
        start=self.items[self.current].when
        self.show_interval(start,max(1,(self.items[selected[-1]].when-start).total_seconds()))

    def show_interval(self,start,width):
        self.view_start,self.width=start,width
        self.draw()

    def fit(self):
        self.visible=[i for i,x in enumerate(self.items) if self.day.get()=="All dates" or x.when.date().isoformat()==self.day.get()]
        if self.visible:
            if self.current not in self.visible: self.current=self.visible[0]
            self.first=self.items[self.visible[0]].when
            self.span=max(1,(self.items[self.visible[-1]].when-self.first).total_seconds())
            self.view_start,self.width=self.first,self.span
        else: self.view_start=None
        self.draw()

    def zoom(self,factor):
        if not self.visible: return
        self.width=min(self.span,max(1,self.width*factor))
        self.center()
        self.draw()

    def center(self):
        center=(self.items[self.current].when-self.first).total_seconds()
        self.view_start=self.first+timedelta(seconds=max(0,min(self.span-self.width,center-self.width/2)))

    def lane(self,item):
        attr=self.layer.get()
        if attr=="Shoot": return self.groups.get(item.path,"Already found")
        if attr=="Source folder": return str(item.path.parent.relative_to(self.root_path))
        if attr=="File type": return item.path.suffix.upper().lstrip(".")
        return (item.labels or {}).get(attr,"Unknown")

    def draw(self):
        c=self.plot
        c.delete("all")
        self.axis.delete("all")
        self.ranges={}
        if self.view_start is None or not self.items:
            self.caption.set("Preview the source to see its timeline.")
            return
        width=max(1,c.winfo_width()-8)
        left=min(175,width//3)
        right=max(left+1,width-3)
        self.bounds=(left,right)
        for fraction,anchor in ((0,"w"),(.5,"center"),(1,"e")):
            t=self.view_start+timedelta(seconds=self.width*fraction)
            self.axis.create_text(left+(right-left)*fraction,12,text=t.strftime("%m/%d %H:%M" if self.width>=86400 else "%H:%M:%S"),anchor=anchor)
        lanes=defaultdict(list)
        for i in self.visible:
            offset=(self.items[i].when-self.view_start).total_seconds()
            if 0<=offset<=self.width: lanes[self.lane(self.items[i])].append((offset,i))
        self.row_height=38
        for row,(label,points) in enumerate(lanes.items()):
            top=row*self.row_height
            self.ranges[row]=points
            c.create_text(4,top+18,text=label if len(label)<=24 else label[:21]+"…",anchor="w")
            def xpos(offset): return left+(right-left)*offset/self.width
            xs=[xpos(offset) for offset,_ in points]
            if self.layer.get()=="Shoot":
                c.create_rectangle(xs[0]-1,top+6,xs[-1]+2,top+31,fill="#e1edf6",outline="#849aaa")
            bins=Counter((int(x//3)*3,self.items[i].path in self.highlighted if self.highlighted is not None
                          else not self.items[i].match) for x,(_,i) in zip(xs,points))
            for (x,active),count in sorted(bins.items(),key=lambda pair:pair[0][1]):
                height=min(24,5+4*math.log2(count))
                c.create_line(x,top+30,x,top+30-height,width=2,fill="#096779" if active else "#a3acb1")
            copy_bins = {int(x//3)*3 for x,(_,i) in zip(xs,points) if not self.items[i].match}
            for x in copy_bins:
                c.create_polygon(x-3,top+32,x+3,top+32,x,top+27,fill="#174d55",outline="")
            for x,(_,i) in zip(xs,points):
                if i==self.current:
                    c.create_line(x,top+2,x,top+33,fill="#ac4600",width=2)
                    break
        c.configure(scrollregion=(0,0,right,max(1,len(lanes))*self.row_height))
        x=self.items[self.current]
        self.caption.set(f"{x.when:%Y-%m-%d %H:%M:%S}  ·  {x.path.name}  ·  {self.lane(x)}")

    def pick(self,event):
        self.plot.focus_set()
        row=int(self.plot.canvasy(event.y)//self.row_height) if self.ranges else -1
        if row not in self.ranges: return
        left,right=self.bounds
        target=(event.x-left)/(right-left)*self.width
        self.current=min(self.ranges[row],key=lambda entry:abs(entry[0]-target))[1]
        self.draw()

    def step(self,direction):
        if not self.visible: return
        index=self.visible.index(self.current)
        self.current=self.visible[max(0,min(len(self.visible)-1,index+direction))]
        offset=(self.items[self.current].when-self.view_start).total_seconds()
        if not 0<=offset<=self.width: self.center()
        self.draw()
        for row,points in self.ranges.items():
            if any(i==self.current for _,i in points):
                y=row*self.row_height
                if y<self.plot.canvasy(0) or y+self.row_height>self.plot.canvasy(self.plot.winfo_height()):
                    self.plot.yview_moveto(row/max(1,len(self.ranges)))
                break

    def action(self,fn):
        if self.visible: fn(self.items[self.current])

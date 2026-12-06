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


def merge_groups(groups,index,name):
    """Assign a shoot to a folder, combining its time window with any existing assignment."""
    moved = groups[index][1]
    for i,(other,items) in enumerate(groups):
        if i != index and other == name:
            groups[i] = (name,sorted(items+moved,key=lambda x:(x.when,str(x.path))))
            del groups[index]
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


def scroll_tree(frame, **options):
    tree=ttk.Treeview(frame,**options)
    scroll=ttk.Scrollbar(frame,command=tree.yview)
    tree.configure(yscrollcommand=scroll.set)
    scroll.pack(side="right",fill="y")
    tree.pack(fill="both",expand=True)
    return tree


class SourceFolders(ttk.Frame):
    def __init__(self,parent,browse):
        super().__init__(parent)
        self.browse=browse
        self.paths=defaultdict(list)
        self.summary=tk.StringVar()
        ttk.Label(self,textvariable=self.summary).pack(anchor="w")
        ttk.Button(self,text="Browse selected folder…",command=self.open).pack(anchor="w")
        self.tree=scroll_tree(self,columns=("new","found","skipped"),show="tree headings",selectmode="browse")
        for key,title,width in (("#0","Source folder",320),("new","To import",90),("found","Already found",110),("skipped","Unsupported",110)):
            self.tree.heading(key,text=title)
            self.tree.column(key,width=width)
        self.tree.bind("<Return>",lambda _:self.open())

    def load(self,items,ignored,root,dirs,excluded=()):
        self.tree.delete(*self.tree.get_children())
        self.paths.clear()
        self.summary.set("Included in this scan: "+", ".join(dirs) if items or ignored or excluded else "")
        counts=defaultdict(Counter)
        def add(path,column,status):
            rel=path.relative_to(root)
            for folder in rel.parents:
                counts[folder][column]+=1
            self.paths[rel.parent].append((path,status))
        for x in items:
            add(x.path,"found" if x.match else "new",f"Already found · {x.match}" if x.match else "To import")
        for rel in ignored:
            add(root/rel,"skipped","Unsupported file type")
        for folder in excluded:
            for parent in folder.parents:
                counts[parent]
        for folder in sorted(counts,key=lambda f:(len(f.parts),str(f).casefold())):
            c=counts[folder]
            self.tree.insert("" if folder==Path(".") else str(folder.parent),"end",iid=str(folder),
                             text=folder.name or str(root),open=len(folder.parts)<2,
                             values=(c["new"],c["found"],c["skipped"]))
        self.excluded=set(excluded)
        for folder in sorted(excluded,key=str):
            self.tree.insert(str(folder.parent),"end",iid=str(folder),text=f"{folder.name} (outside scan)")

    def open(self):
        selected=self.tree.selection()
        if selected:
            root=Path(selected[0])
            if root in self.excluded: return
            rows=[entry for folder,entries in self.paths.items() if root==folder or root in folder.parents for entry in entries]
            self.browse(rows,str(root))


class Timeline(ttk.Frame):
    def __init__(self,parent,inspect,split,show_shoot):
        super().__init__(parent)
        self.inspect,self.split=inspect,split
        self.items=[]
        self.groups={}
        self.current=0
        self.view_start=None
        self.ranges={}
        top=ttk.Frame(self)
        top.pack(fill="x")
        self.day=tk.StringVar(value="All dates")
        self.layer=tk.StringVar(value="Shoot")
        for label,var,width in (("Date",self.day,13),("Show",self.layer,14)):
            ttk.Label(top,text=label).pack(side="left",padx=(5,2))
            box=ttk.Combobox(top,state="readonly",width=width,textvariable=var)
            box.pack(side="left")
            if var is self.day: self.days=box
            else: self.layers=box
            box.bind("<<ComboboxSelected>>",lambda _,v=var:self.change(v))
        for label,cmd in (("Zoom in",lambda:self.zoom(.25)),("Zoom out",lambda:self.zoom(4)),("Fit",self.fit)):
            ttk.Button(top,text=label,command=cmd).pack(side="left",padx=2)
        self.axis=tk.Canvas(self,height=24,highlightthickness=0,background="#f5f6f8")
        self.axis.pack(fill="x")
        ttk.Label(self,text="Select a bar or use the arrow keys. Taller bars mean more files. Gray files were already found. Shaded bands show shoot windows.",wraplength=760).pack(anchor="w")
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
        bar.pack(fill="x")
        self.caption=tk.StringVar(value="Preview the source to see its timeline.")
        ttk.Label(bar,textvariable=self.caption).pack(side="left",fill="x",expand=True)
        ttk.Button(bar,text="Browse files…",command=lambda:self.action(self.inspect)).pack(side="right")
        ttk.Button(bar,text="Split here…",command=lambda:self.action(self.split)).pack(side="right")
        ttk.Button(bar,text="Show in plan",command=lambda:self.action(show_shoot)).pack(side="right")
        self.visible=[]

    def load(self,items,groups,root,reset=False):
        old=self.items[self.current].path if self.items and self.current<len(self.items) else None
        self.items=items
        self.groups={x.path:name for name,group in groups for x in group}
        self.root_path=root
        dates=sorted({x.when.date().isoformat() for x in items})
        self.days.configure(values=["All dates",*dates])
        keys=sorted({key for x in items for key in (x.labels or {})})
        layers=["Shoot","Source folder","File type",*keys]
        self.layers.configure(values=layers)
        if self.layer.get() not in layers: self.layer.set("Shoot")
        if reset or self.day.get() not in dates: self.day.set("All dates")
        self.current=next((i for i,x in enumerate(items) if x.path==old),0)
        if reset or self.view_start is None: self.fit()
        else: self.draw()

    def change(self,var):
        if var is self.day: self.fit()
        else: self.draw()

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
            bins=Counter((int(x//3)*3,bool(self.items[i].match)) for x,(_,i) in zip(xs,points))
            for (x,found),count in bins.items():
                height=min(24,5+4*math.log2(count))
                c.create_line(x,top+30,x,top+30-height,width=2,fill="#626872" if found else "#096779")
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

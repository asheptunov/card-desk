"""Linked folder selections for the import preview."""
import tkinter as tk
from collections import Counter, defaultdict
from pathlib import Path
from tkinter import ttk

COLORS=("#177568","#426bb2","#b25b24","#8a599c","#726624","#356e86")
FOUND="#9ba6ab"
UNSUPPORTED="#cbd1d4"


class FolderMap:
    def __init__(self,root,items,groups,ignored,excluded,existing):
        self.root=root
        self.existing=existing
        self.excluded=set(excluded)
        self.items=items
        self.target={item.path:name for name,group in groups for item in group}
        self.incoming=Counter(self.target.values())
        self.flows=defaultdict(Counter)
        self.found=Counter()
        self.unsupported=Counter()
        self.rows=defaultdict(list)
        for item in items:
            folder=item.path.parent.relative_to(root)
            target=self.target.get(item.path)
            if target is None:
                self.found[folder]+=1
                status=f"Already found · {item.match}"
            else:
                self.flows[folder][target]+=1
                status=f"To {target}"
            self.rows[folder].append((item.path,status))
        for rel in ignored:
            folder=Path(rel).parent
            self.unsupported[folder]+=1
            self.rows[folder].append((root/rel,"Unsupported file type"))
        self.sources=sorted(set(self.rows)|self.excluded,key=lambda p:(p in self.excluded,str(p).casefold()))
        self.destinations=sorted(set(existing)|set(self.incoming),key=lambda n:(n not in self.incoming,n.casefold()))
        self.colors={name:COLORS[i%len(COLORS)] for i,name in enumerate(sorted(self.incoming))}
        self.source=None
        self.destination=None

    def choose(self,side,key):
        if side=="source":
            self.source=None if self.source==key else key
            if self.source is not None and self.destination not in self.flows.get(self.source,{}):
                self.destination=None
        else:
            self.destination=None if self.destination==key else key
            if self.destination is not None and self.destination not in self.flows.get(self.source,{}) and self.source is not None:
                self.source=None

    def paths(self):
        if self.source is None and self.destination is None:
            return None
        if self.source is None:
            return {path for path,name in self.target.items() if name==self.destination}
        return {p for p,_ in self.rows.get(self.source,())
                if self.destination is None or self.target.get(p)==self.destination}

    def caption(self):
        s,d=self.source,self.destination
        if s is not None and d is not None:
            return f"{self.flows[s][d]:,} files from {s} → {d}"
        if s in self.excluded:
            return f"{s} · Outside scan"
        if s is not None:
            return f"{s} · {sum(self.flows.get(s,{}).values()):,} to copy · {self.found[s]:,} already found · {self.unsupported[s]:,} unsupported"
        if d is not None:
            return f"{d} · {self.existing.get(d,0):,} existing · {self.incoming[d]:,} incoming"
        return "Select a folder to see where its files go."


class Cards(ttk.Frame):
    """Equal-height cards with a keyboard-focusable button and a proportional bar."""
    def __init__(self,parent,choose,segment):
        super().__init__(parent)
        self.choose,self.segment=choose,segment
        self.canvas=tk.Canvas(self,highlightthickness=0,height=115)
        scroll=ttk.Scrollbar(self,command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.canvas.pack(fill="both",expand=True)
        self.inner=ttk.Frame(self.canvas)
        self.window=self.canvas.create_window(0,0,anchor="nw",window=self.inner)
        self.inner.bind("<Configure>",lambda _:self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",lambda e:self.canvas.itemconfigure(self.window,width=e.width))
        self.widgets={}

    def wheel(self,event):
        direction=-1 if getattr(event,"num",0)==4 or event.delta>0 else 1
        self.canvas.yview_scroll(direction*2,"units")
        return "break"

    def populate(self,rows):
        for child in self.inner.winfo_children(): child.destroy()
        self.widgets={}
        for key,title,summary,legend,segments in rows:
            panel=tk.Frame(self.inner,highlightthickness=2,borderwidth=0)
            panel.pack(fill="x",padx=3,pady=2)
            button=ttk.Button(panel,text=title,command=lambda k=key:self.choose(k))
            button.pack(fill="x")
            button.bind("<FocusIn>",lambda _,k=key:self.reveal(k))
            label=tk.Label(panel,text=summary,anchor="w")
            label.pack(fill="x",padx=4)
            label.bind("<Button-1>",lambda _,k=key:self.choose(k))
            bar=tk.Canvas(panel,height=12,bd=0,highlightthickness=0)
            bar.pack(fill="x",padx=5,pady=(0,4))
            detail=tk.Label(panel,text=legend,anchor="w")
            detail.pack(fill="x",padx=4)
            detail.bind("<Button-1>",lambda _,k=key:self.choose(k))
            bar.bind("<Configure>",lambda e,k=key:self.paint(k))
            for w in (panel,button,label,bar,detail):
                for event in ("<MouseWheel>","<Button-4>","<Button-5>"): w.bind(event,self.wheel)
            self.widgets[key]=(panel,button,label,bar,segments,detail,legend)
            bar.bind("<Button-1>",lambda e,k=key:self.hit(k,e.x))
            bar.bind("<Motion>",lambda e,k=key:self.hint(k,e.x))
            bar.bind("<Leave>",lambda _,w=detail:w.configure(text=w.resting_text))

    def hint(self,key,x):
        detail=self.widgets[key][5]
        for value,left,right,color,count in self.spans(key):
            if left<=x<right:
                if value is not None: text=f"{count:,} files to {value}"
                elif color==UNSUPPORTED: text=f"{count:,} unsupported"
                else: text=detail.resting_text
                detail.configure(text=text)
                break

    def reveal(self,key):
        if key not in self.widgets: return
        panel=self.widgets[key][0]
        y,high=panel.winfo_y(),panel.winfo_height()
        top=self.canvas.canvasy(0)
        height=self.canvas.winfo_height()
        if y<top or y+high>top+height:
            self.canvas.yview_moveto(max(0,y if y<top else y+high-height)/max(1,self.inner.winfo_height()))

    def spans(self,key):
        _,_,_,bar,segments,_,_=self.widgets[key]
        total=sum(n for _,n,_ in segments)
        start=0
        for value,n,color in segments:
            end=start+n
            if n: yield value,start*bar.winfo_width()/total,end*bar.winfo_width()/total,color,n
            start=end

    def paint(self,key):
        bar=self.widgets[key][3]
        bar.delete("all")
        for _,left,right,color,_ in self.spans(key):
            bar.create_rectangle(left,0,right,bar.winfo_height(),fill=color,outline="")

    def hit(self,key,x):
        for value,left,right,_,_ in self.spans(key):
            if left<=x<right and value is not None:
                self.segment(key,value)
                return
        self.choose(key)

    def highlight(self,selected,related):
        # Keep connected cards together so a small contribution remains visible.
        order=sorted(self.widgets,key=lambda k:(k!=selected,k not in related))
        packed=self.inner.pack_slaves()
        if packed!=[self.widgets[k][0] for k in order]:
            for k in order:
                self.widgets[k][0].pack_forget()
                self.widgets[k][0].pack(fill="x",padx=3,pady=2)
            self.canvas.yview_moveto(0)
        for key,(panel,button,label,bar,_,detail,legend) in self.widgets.items():
            chosen=key==selected
            linked=key in related
            color="#cce9e3" if chosen else "#e6f2ef" if linked else "#f4f5f5"
            panel.configure(background=color,highlightbackground="#17675c" if chosen or linked else "#c9cfcf")
            bar.configure(background=color)
            note=related.get(key,"")
            label.configure(bg=color,fg="#192b2b")
            detail.resting_text=note or legend
            detail.configure(bg=color,fg="#194c44",text=detail.resting_text)

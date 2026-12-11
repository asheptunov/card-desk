"""Local file browser for reviewing shoots before import."""
import io
import os
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from diagnostics import open_local


IMAGE_TYPES = {".jpg",".jpeg",".png",".webp",".bmp",".gif",".tif",".tiff"}
RAW_TYPES = {".arw",".dng",".nef",".cr2",".cr3",".raf",".rw2",".orf",".pef"}


def thumbnail(path, *, preview_size=None):
    from PIL import Image, ImageOps
    bounds = preview_size or (620, 420)

    def render(image):
        image.draft("RGB", bounds)
        image.thumbnail(bounds)
        return ImageOps.exif_transpose(image).convert("RGB")
    ext=path.suffix.lower()
    if ext in IMAGE_TYPES:
        with Image.open(path) as img:
            return render(img)
    if ext not in RAW_TYPES:
        return None

    def embedded_preview(data, first_fit=False):
        pos = 0
        best = None
        best_area = 0
        while (start := data.find(b"\xff\xd8\xff", pos)) >= 0:
            pos = start + 3
            try:
                with Image.open(io.BytesIO(data[start:])) as img:
                    if img.format != "JPEG":
                        continue
                    if first_fit:
                        if max(img.size) >= max(bounds) and min(img.size) >= min(bounds):
                            return render(img)
                    elif img.width * img.height > best_area:
                        area = img.width * img.height
                        best = render(img)
                        best_area = area
            except (ValueError, OSError, Image.DecompressionBombError):
                continue
        return best

    limit = 12 * 1024 * 1024
    with path.open("rb") as stream:
        data = b""
        if preview_size:
            # Many camera RAWs store a complete, screen-sized JPEG near the front.
            data = stream.read(512 * 1024)
            preview = embedded_preview(data, first_fit=True)
            if preview is not None:
                return preview
        data += stream.read(limit - len(data))
    return embedded_preview(data)


def directory_files(folder):
    rows=[]
    def failed(error): raise error
    for base,dirs,files in os.walk(folder,onerror=failed):
        dirs[:]=[d for d in dirs if not d.startswith(".") and not (Path(base)/d).is_symlink()]
        for name in files:
            path=Path(base)/name
            if not name.startswith(".") and not path.is_symlink():
                rows.append((path,str(path.relative_to(folder))))
    return sorted(rows,key=lambda row:str(row[0]).casefold())


class FileBrowser:
    def __init__(self,parent,title,rows=None,folder=None,selected=None):
        win=self.win=tk.Toplevel(parent)
        win.title(title)
        win.transient(parent)
        win.bind("<Escape>",lambda _:win.destroy())
        self.rows=[]
        self.events=queue.SimpleQueue()
        self.loading=False
        self.index=-1
        self.request=0
        self.photo=None
        left=ttk.Frame(win,padding=8)
        left.pack(side="left",fill="both")
        self.list=tk.Listbox(left,width=38,height=18,exportselection=False)
        scroll=ttk.Scrollbar(left,command=self.list.yview)
        self.list.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right",fill="y")
        self.list.pack(fill="both",expand=True)
        self.list.bind("<<ListboxSelect>>",self.select)
        self.list.bind("<Return>",lambda _:self.open())
        self.list.bind("<Double-1>",lambda _:self.open())
        right=ttk.Frame(win,padding=8)
        right.pack(fill="both",expand=True)
        self.picture=ttk.Label(right,text="Loading files…",anchor="center",width=44)
        self.picture.pack(fill="both",expand=True)
        self.info=tk.StringVar()
        ttk.Label(right,textvariable=self.info,wraplength=440).pack(anchor="w")
        ttk.Button(right,text="Open file",command=self.open).pack(anchor="e")
        self.selected=selected
        self.list.focus_set()
        if folder is not None:
            self.start("files",lambda:directory_files(folder))
        else:
            self.fill(rows)
        self.timer=win.after(50,self.poll)
        win.bind("<Destroy>",self.closed,add=True)

    def closed(self,event):
        if event.widget is self.win:
            self.win.after_cancel(self.timer)

    def start(self,key,fn):
        events = self.events  # The decoder may outlive the Tk window.
        def worker():
            try: result=fn()
            except Exception: result=None
            events.put((key,result))
        threading.Thread(target=worker,daemon=True).start()

    def fill(self,rows):
        if rows is None:
            self.picture.configure(text="Couldn’t read this folder.")
            return
        self.rows=rows
        if not rows:
            self.picture.configure(text="No files in this folder.")
            return
        self.list.insert("end",*(p.name for p,_ in rows))
        i=next((i for i,(p,_) in enumerate(rows) if p==self.selected),0)
        self.list.selection_set(i)
        self.list.activate(i)
        self.list.see(i)
        self.select()

    def select(self,_=None):
        selection=self.list.curselection()
        if not selection or self.index==selection[0]: return
        self.index=selection[0]
        self.request+=1
        p,status=self.rows[self.index]
        self.info.set(f"{p.name}\n{status}\n{p.parent}")
        self.picture.configure(image="",text="Loading preview…")
        self.photo=None
        if not self.loading: self.load()

    def load(self):
        self.loading=True
        p=self.rows[self.index][0]
        self.start(self.request,lambda:thumbnail(p))

    def poll(self):
        while not self.events.empty():
            key,result=self.events.get()
            if key=="files": self.fill(result)
            else:
                self.loading=False
                if key!=self.request:
                    self.load()
                elif result is None:
                    self.picture.configure(text="Use Open file to view this file.")
                else:
                    from PIL import ImageTk
                    self.photo=ImageTk.PhotoImage(result,master=self.win)
                    self.picture.configure(image=self.photo,text="",width=0)
        self.timer=self.win.after(50,self.poll)

    def open(self):
        if self.index>=0:
            try: open_local(self.rows[self.index][0])
            except OSError as error: messagebox.showerror("Couldn’t open file",str(error),parent=self.win)

"""Load only current filmstrip requests. Tk images stay on the UI thread."""
import queue
import threading
from collections import OrderedDict

from file_browser import thumbnail


class ThumbnailCache:
    def __init__(self, widget, redraw):
        self.widget = widget
        self.redraw = redraw
        self.cache = OrderedDict()
        self.results = queue.SimpleQueue()
        self.wanted = {}
        self.loading = None
        self.timer = None
        self.generation = 0
        widget.bind("<Destroy>",self.close,add=True)

    def close(self,event):
        if event.widget == self.widget and self.timer is not None:
            self.widget.after_cancel(self.timer)
            self.timer = None

    def begin(self):
        self.wanted.clear()

    def reset(self):
        self.generation += 1
        self.cache.clear()
        self.begin()

    def get(self,key):
        self.wanted[key] = None
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key]
        return None

    def finish(self):
        if self.timer is None:
            key = next((k for k in self.wanted if k not in self.cache),None)
            if key is not None:
                self.loading = self.generation
                threading.Thread(target=self.decode,args=(key,self.results),daemon=True).start()
                self.timer = self.widget.after(35,self.collect)

    @staticmethod
    def decode(key,results):
        path, _, _, already_found = key
        image = None
        try:
            image = thumbnail(path)
            if image is not None:
                image.thumbnail((120,84))
                if already_found:
                    from PIL import Image
                    image = Image.blend(image, Image.new("RGB",image.size,"#f6f8f8"), .30)
        except Exception:
            image = None
        results.put((key,image))

    def collect(self):
        from PIL import ImageTk
        try:
            key,image = self.results.get_nowait()
        except queue.Empty:
            self.timer = self.widget.after(35,self.collect)
            return
        self.timer = None
        if self.loading == self.generation and key in self.wanted:
            self.cache[key] = ImageTk.PhotoImage(image,master=self.widget) if image is not None else False
            while len(self.cache)>max(192,len(self.wanted)):
                self.cache.popitem(last=False)
            self.redraw()
        else:
            self.finish()

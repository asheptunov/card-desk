"""Time ruler and bounded divider for the native timeline prototype."""
import math
import tkinter as tk
from datetime import datetime, timedelta


def tick_interval(seconds,pixels):
    target = seconds / max(1, pixels // 115)
    day = 86400
    intervals = (1,2,5,10,15,30,60,120,300,600,900,1800,3600,7200,10800,
                 21600,43200,day,2*day,7*day,14*day,28*day,91*day,365*day)
    return next((n for n in intervals if n >= target), max(365*day,math.ceil(target/day)*day))


def ruler(start, seconds, pixels, first, elapsed):
    day = 86400
    interval = tick_interval(seconds,pixels)
    origin = first if elapsed else datetime(1970,1,5)
    offset = math.ceil((start-origin).total_seconds()/interval)*interval
    while True:
        when = origin + timedelta(seconds=offset)
        delta = (when-start).total_seconds()
        if delta > seconds:
            break
        if elapsed:
            days, rest = divmod(offset,day)
            hours, rest = divmod(rest,3600)
            minutes, sec = divmod(rest,60)
            label = f"+{days}d" if interval >= day else f"+{days}d {hours:02}:{minutes:02}"
            if interval < 60:
                label += f":{sec:02}"
        elif interval >= day:
            label = when.strftime("%a %b %d" if seconds < 366*day else "%b %d %Y")
        else:
            label = when.strftime("%a %b %d\n%H:%M:%S" if interval < 60 else "%a %b %d\n%H:%M")
        yield delta / seconds, label
        offset += interval


class TimelinePanes(tk.PanedWindow):
    def __init__(self,parent,**options):
        super().__init__(parent,**options,showhandle=True,sashwidth=10,handlesize=9,
                         sashrelief="raised",borderwidth=0,opaqueresize=True)
        self.initial_fit_pending = True
        self.bind("<ButtonPress-1>", self.start_drag)

    def add(self, child, weight):
        super().add(child,stretch="always" if not self.panes() else "never",minsize=70)

    def start_drag(self,event):
        if self.identify(event.x,event.y):
            self.initial_fit_pending = False

    def size_to_rows(self,timeline,rows_height):
        if len(self.panes()) != 2 or self.winfo_height() < 100:
            return
        plan = self.nametowidget(str(self.panes()[0]))
        chrome = timeline.winfo_reqheight()-timeline.plot.winfo_reqheight()
        top_min = plan.winfo_reqheight()-timeline.flow.winfo_reqheight()+54
        bottom_min = chrome+76
        for pane,minimum in ((plan,top_min),(timeline,bottom_min)):
            if int(self.panecget(pane,"minsize")) != minimum:
                self.paneconfigure(pane,minsize=minimum)
        height = self.winfo_height()
        if self.initial_fit_pending and timeline.visible and timeline.plot.winfo_width() > 1:
            self.initial_fit_pending = False
            wanted = max(bottom_min,min(chrome+rows_height+6,round(height*.43)))
            position = max(top_min,height-wanted-int(self.cget("sashwidth")))
            if abs(self.sash_coord(0)[1]-position)>1:
                self.sash_place(0,0,position)

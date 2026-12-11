"""Time ruler and bounded divider for the native timeline prototype."""
import math
import time
import sys
import tkinter as tk
from datetime import datetime, timedelta


class AnimationClock:
    """Use short Windows timer waits only while an interaction is moving."""

    def __init__(self):
        self.precise = False

    def start(self):
        if sys.platform == "win32" and not self.precise:
            from ctypes import windll
            self.precise = windll.winmm.timeBeginPeriod(1) == 0

    def stop(self):
        if self.precise:
            from ctypes import windll
            windll.winmm.timeEndPeriod(1)
            self.precise = False

    @staticmethod
    def delay(frame_start):
        return max(1,round(4-1000*(time.monotonic()-frame_start)))


def wheel_steps(event):
    button = getattr(event, "num", None)
    if button in (4, 5):
        return -1 if button == 4 else 1
    return -event.delta / (1 if sys.platform == "darwin" else 120)


class ViewMotion:
    """Ease toward the accumulated input target, starting from the displayed view."""
    def __init__(self, widget):
        self.widget = widget
        self.clock = AnimationClock()
        self.target = self.timer = None
        widget.bind("<Unmap>", lambda _: self.cancel(), add="+")
        widget.bind("<Destroy>", lambda _: self.cancel(), add="+")

    def cancel(self):
        self.clock.stop()
        if self.timer is not None:
            self.widget.after_cancel(self.timer)
        self.target = self.timer = None

    def move(self, start, end, apply, smooth, duration=.16):
        self.cancel()
        if not smooth or start == end or not self.widget.winfo_ismapped():
            apply(*end)
            return
        self.target = end
        self.clock.start()
        started = time.monotonic()

        def frame():
            self.timer = None
            frame_start = time.monotonic()
            t = (frame_start-started) / duration
            if t >= 1:
                self.target = None
                self.clock.stop()
                apply(*end)
                return
            weight = 1-(1-t)**3
            apply(*(a+(b-a)*weight for a,b in zip(start,end)))
            self.timer = self.widget.after(self.clock.delay(frame_start), frame)

        self.timer = self.widget.after(1, frame)

    def scroll_canvas(self, canvas, distance, smooth):
        first, last = canvas.yview()
        extent = last-first
        if 0 < extent < 1:
            origin = self.target[0] if self.target else first
            target = min(1-extent,max(0,origin+distance*extent))
            self.move((first,), (target,), canvas.yview_moveto, smooth)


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

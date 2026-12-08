"""Measure linked hover work in the real Card Desk widgets.

Run from the checkout with python -m prototypes.hover_benchmark. The test
uses synthetic paths, an offscreen mapped window and the regular Tk event
loop. Times include pending Tk paints, up to the window compositor.
"""
import argparse
import math
import statistics
import tkinter as tk
from datetime import datetime, timedelta
from pathlib import Path
from time import perf_counter

from card_desk import CardDesk, Item


def fixture(root, width, height, interactive=False):
    desk = CardDesk(root)
    source = Path.cwd()
    desk.card.set(str(source))
    desk.prefs.shoot_thumbnails = False
    if not interactive:
        desk.folder_flow.allow_motion = desk.folder_flow.animate = True
    start = datetime(2026, 1, 1)
    for i in range(6000):
        path = source / f"Folder {i % 12:02}" / f"{i:04}.jpg"
        desk.items.append(Item(path, 1, 0, start + timedelta(seconds=i * 30), "sample"))
    desk.groups = [(f"Shoot {i:02}", desk.items[i*500:(i+1)*500]) for i in range(12)]
    desk.refresh()
    if interactive:
        root.title("Card Desk · Sample captures")
        desk.importer.configure(state="disabled")
    root.geometry(f"{width}x{height}"+("+40+40" if interactive else "+10000+10000"))
    root.update()
    return desk


def report(name, values):
    values = sorted(values)
    if values:
        print(f"{name:<30} {len(values):5}  {statistics.median(values):7.2f}  "
              f"{values[math.ceil(.95*len(values))-1]:7.2f}  {max(values):7.2f}  "
              f"{100*sum(v < 4 for v in values)/len(values):5.1f}%")


def measure(root, desk, rounds):
    flow, timeline = desk.folder_flow, desk.timeline
    sources = []
    for route, (a, _, c, _) in flow.curves.items():
        y = round((a+c)/2 - flow.canvas.canvasy(0))
        if 0 < y < flow.canvas.winfo_height():
            sources.append((flow.canvas, 20, y))
    shoots = [(timeline.plot, round((a+b)/2), round(y+12-timeline.plot.canvasy(0)))
              for a,b,y,_,_ in timeline.boxes if 0 <= y < timeline.plot.winfo_height()-14]
    assert len(sources) >= 2 and len(shoots) >= 2

    def settle(ms):
        root.after(ms, root.quit)
        root.mainloop()

    # Measure callback work and start-to-start cadence independently. Force
    # pending canvas redraws into the work measurement for each fade sample.
    frame_work, intervals = [], []
    original_after = flow.after
    previous_callback = last = None

    def timed_after(ms, callback=None, *args):
        if getattr(callback, "__name__", "") != "frame":
            return original_after(ms, callback, *args)
        def sample():
            nonlocal previous_callback,last
            start = perf_counter()
            if callback is previous_callback:
                intervals.append((start-last)*1000)
            previous_callback,last = callback,start
            callback(*args)
            root.update_idletasks()
            frame_work.append((perf_counter()-start)*1000)
        return original_after(ms, sample)

    flow.after = timed_after
    print(f"Tk {root.tk.call('info','patchlevel')}, {len(desk.items)} captures, "
          f"{len(flow.edges)} ribbons, map {flow.canvas.winfo_width()}x{flow.canvas.winfo_height()}")
    print("Milliseconds                        n   median      p95      max   <4 ms")
    for label, series in (("Sankey", sources), ("Timeline", shoots)):
        entered, inside = [], []
        for i in range(rounds):
            widget, x, y = series[i % len(series)]
            started = perf_counter()
            widget.event_generate("<Motion>", x=x, y=y)
            root.update_idletasks()
            entered.append((perf_counter()-started)*1000)
            settle(130)
            for dx in (1, 2, 3, 4):
                started = perf_counter()
                widget.event_generate("<Motion>", x=x+dx, y=y)
                root.update_idletasks()
                inside.append((perf_counter()-started)*1000)
        report(label+" target change", entered)
        report(label+" same target", inside)
        widget.event_generate("<Leave>")
        settle(250)
    report("Fade work including Tk paint", frame_work)
    report("Fade callback interval", intervals)
    flow.after = original_after
    for label,series in (("Sankey",sources),("Timeline",shoots)):
        work, cadence = [], []
        previous = None
        def sweep():
            nonlocal previous
            start = perf_counter()
            if previous is not None:
                cadence.append(1000*(start-previous))
            previous = start
            widget,x,y = series[len(work)%len(series)]
            widget.event_generate("<Motion>",x=x,y=y)
            root.update_idletasks()
            elapsed = 1000*(perf_counter()-start)
            work.append(elapsed)
            if len(work)<rounds*2:
                root.after(max(1,round(4-elapsed)),sweep)
            else:
                root.quit()
        root.after_idle(sweep)
        root.mainloop()
        report(label+" sweep work",work)
        report(label+" sweep interval",cadence)
        series[0][0].event_generate("<Leave>")
        settle(250)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--width", type=int, default=1440)
    parser.add_argument("--height", type=int, default=1000)
    parser.add_argument("--rounds", type=int, default=48)
    parser.add_argument("--interactive", action="store_true",help="open the sample in Card Desk for hands-on testing")
    args = parser.parse_args()
    window = tk.Tk()
    try:
        desk = fixture(window,args.width,args.height,args.interactive)
        if args.interactive:
            window.mainloop()
        else:
            measure(window,desk,args.rounds)
    finally:
        if not args.interactive:
            window.destroy()

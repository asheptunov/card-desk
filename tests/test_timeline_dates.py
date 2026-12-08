import tkinter as tk
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from filmstrip import CaptureTimeline
from timeline_navigation import TimelinePanes


class TimelineDateTests(unittest.TestCase):
    def setUp(self):
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(str(exc))
        self.addCleanup(root.destroy)
        root.geometry("960x300")
        panes = TimelinePanes(root)
        panes.pack(fill="both", expand=True)
        self.timeline = t = CaptureTimeline(panes, None, None, None)
        panes.add(t, weight=1)
        t.flow = Mock(timeline_selection=set(), timeline_hover=set(), hover=None)
        t.desk = Mock()
        t.desk.prefs.shoot_thumbnails = False
        source = Path("card")
        items = [SimpleNamespace(path=source / f"{i}.jpg", when=datetime(2026, 3, day, hour),
                                 labels={}, match=None)
                 for i, (day, hour) in enumerate([(1, 0), (3, 1), (3, 20), (5, 0)])]
        t.desk.map.target = {item.path: "Shoot" for item in items}
        root.focus_force()
        root.update()
        t.load(items, [], source, reset=True)
        root.update()

    def click_label(self, prefix):
        axis = self.timeline.axis
        item = next(i for i in axis.find_all() if axis.itemcget(i, "text").startswith(prefix))
        left, top, right, bottom = axis.bbox(item)
        for event in ("<Motion>", "<ButtonPress-1>", "<ButtonRelease-1>"):
            axis.event_generate(event, x=(left + right) // 2, y=top + 4)
        axis.update()

    def test_click_filters_to_the_labeled_capture_day(self):
        t = self.timeline
        self.click_label(datetime(2026, 3, 3).strftime("%a %b %d"))
        self.assertEqual(t.day.get(), "2026-03-03")
        self.assertEqual(t.visible, [1, 2])
        self.assertEqual(t.view_start, t.items[1].when)
        t.desk.reset_selection.assert_called_once()
        self.assertEqual(t.focus_get(), t.days)

    def test_empty_day_and_elapsed_ticks_keep_all_dates(self):
        self.click_label(datetime(2026, 3, 2).strftime("%a %b %d"))
        self.assertEqual(self.timeline.day.get(), "All dates")
        self.timeline.toggle_relative()
        self.click_label("+")
        self.assertEqual(self.timeline.day.get(), "All dates")

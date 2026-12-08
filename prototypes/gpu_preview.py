"""Run Card Desk with a developer-only button for the local WebGL preview."""
import ctypes
import json
import sys
import tempfile
import tkinter as tk
import webbrowser
from pathlib import Path
from tkinter import messagebox, ttk

from card_desk import CardDesk
from review import attach_hint


def chart_snapshot(desk):
    flow, model, timeline = desk.folder_flow, desk.map, desk.timeline
    folders = {}
    keys = {"source": model.sources, "destination": model.destinations}
    index = {side: {key: i for i, key in enumerate(names)} for side, names in keys.items()}
    for side, names in keys.items():
        folders[side] = [
            dict(name=str(key) if str(key) != "." else (model.root.name or "Source"),
                 summary=flow.heading_text[side, key][1], height=(bottom - top) / flow.zoom_scale)
            for key, (top, bottom) in zip(names, flow.band_extents[side])
        ]
    routes = []
    route_ids = {}
    for route in flow.paint_order:
        source, destination, kind = route
        src, dst = index["source"][source], index["destination"][destination]
        left, right, left_bottom, right_bottom = flow.curves[route]
        source_top = flow.band_extents["source"][src][0]
        destination_top = flow.band_extents["destination"][dst][0]
        counts = model.flows if kind == "copy" else model.matched_flows
        route_ids[route] = len(routes)
        routes.append(dict(src=src, dst=dst, kind=kind, files=counts[source][destination],
                           color=model.colors[destination] if kind == "copy" else "#afb8be",
                           left=(left - source_top) / flow.zoom_scale,
                           right=(right - destination_top) / flow.zoom_scale,
                           lh=(left_bottom - left) / flow.zoom_scale,
                           rh=(right_bottom - right) / flow.zoom_scale))
    # Sections ending at a folder have no corresponding ribbon in the gutter.
    ends = []
    for x, y, _, bottom, color in flow.unlinked_bands:
        side = "source" if x < flow.body_edges[0] else "destination"
        for i, (top, limit) in enumerate(flow.band_extents[side]):
            if top <= y < limit:
                ends.append(dict(side=side, node=i, y=(y-top) / flow.zoom_scale,
                                 h=(bottom-y) / flow.zoom_scale, color=color))
                break
    shoots = []
    first = desk.items[0].when
    for cluster in timeline.clusters:
        members = {timeline.routes[i] for i in cluster}
        shoots.append(dict(name=timeline.group_name(cluster[0]),
                           dst=index["destination"].get(timeline.routes[cluster[0]][1]),
                           sources=sorted({index["source"][s] for s, _, _ in members}),
                           routes=sorted(route_ids[r] for r in members if r in route_ids),
                           found=timeline.cluster_found[cluster[0]],
                           times=[(desk.items[i].when - first).total_seconds() for i in cluster]))
    # The desktop axis uses camera wall times. Use a fixed offset for the
    # browser axis so daylight-saving changes cannot move a shoot's label.
    return dict(folders=folders, routes=routes, ends=ends, shoots=shoots,
                start=first.replace(tzinfo=None).isoformat() + "Z",
                seconds=max(1, (desk.items[-1].when - first).total_seconds()), captures=len(desk.items))


def snapshot_page(desk):
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    data = json.dumps(chart_snapshot(desk), separators=(",", ":"), allow_nan=False)
    return template.replace("<!-- chart snapshot -->",
                            '<script id="snapshot" type="application/json">' + data.replace("<", r"\u003c") + "</script>")


class PreviewDesk(CardDesk):
    def __init__(self, root, folder):
        super().__init__(root)
        root.title("Card Desk · GPU preview")
        self.snapshot_folder = folder
        self.preview_button = ttk.Button(self.map_zoom_buttons[0].master, text="Open GPU preview",
                                         command=self.open_gpu, state="disabled")
        self.preview_button.pack(side="left", padx=4)
        attach_hint(self.preview_button, "Alt + G to open this chart in your browser")
        root.bind("<Alt-g>", lambda _: self.preview_button.invoke())

    def refresh(self):
        super().refresh()
        if hasattr(self, "preview_button"):
            self.preview_button.configure(state="normal" if self.items else "disabled")

    def open_gpu(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.snapshot_folder,
                                         suffix=".html", delete=False) as page:
            page.write(snapshot_page(self))
        if not webbrowser.open(Path(page.name).as_uri()):
            messagebox.showinfo("Open GPU preview", f"Open this file in your browser.\n\n{page.name}", parent=self.root)


if __name__ == "__main__":
    if sys.platform == "win32":
        ctypes.windll.user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))
    root = tk.Tk()
    with tempfile.TemporaryDirectory(prefix="card-desk-preview-") as folder:
        PreviewDesk(root, folder)
        root.mainloop()

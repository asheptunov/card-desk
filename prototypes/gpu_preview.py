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
from prototypes.web_review import WebReview


def chart_snapshot(desk):
    canvas = desk.folder_flow.canvas
    return WebReview(desk.map, canvas.winfo_fpixels("54p"), canvas.winfo_fpixels("5p")).scene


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

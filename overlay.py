"""See-through, click-through overlay that draws markers on top of everything (Windows).

Used by the Mob Farm tab's "Show clicks" button: red circles where a recording clicks, so you can
line the camera up with the mobs. Mouse clicks pass straight through the overlay to the game.
"""

import sys
import tkinter as tk

KEY = "#010203"  # colour made fully transparent
RED = "#ff3b3b"


def _virtual_screen():
    """(x, y, width, height) of the whole desktop across all monitors, in real pixels."""
    if sys.platform != "win32":
        return 0, 0, 1920, 1080
    import ctypes
    m = ctypes.windll.user32.GetSystemMetrics
    return m(76), m(77), m(78), m(79)  # SM_X/YVIRTUALSCREEN, SM_CX/CYVIRTUALSCREEN


def _make_click_through(win):
    if sys.platform != "win32":
        return
    import ctypes
    u = ctypes.windll.user32
    hwnd = u.GetAncestor(win.winfo_id(), 2)  # GA_ROOT: the real top-level window
    GWL_EXSTYLE, WS_EX_LAYERED, WS_EX_TRANSPARENT, WS_EX_TOOLWINDOW = -20, 0x80000, 0x20, 0x80
    style = u.GetWindowLongW(hwnd, GWL_EXSTYLE)
    u.SetWindowLongW(hwnd, GWL_EXSTYLE, style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW)


class ClickOverlay:
    def __init__(self, root):
        self.root = root
        self.win = None

    @property
    def visible(self):
        return self.win is not None

    def show(self, points):
        """points: list of (x, y, label) in screen pixels (as recorded)."""
        self.hide()
        vx, vy, vw, vh = _virtual_screen()
        w = tk.Toplevel(self.root)
        w.overrideredirect(True)
        w.attributes("-topmost", True)
        w.configure(bg=KEY)
        w.attributes("-transparentcolor", KEY)
        w.geometry(f"{vw}x{vh}+{vx}+{vy}")
        c = tk.Canvas(w, bg=KEY, highlightthickness=0, width=vw, height=vh)
        c.pack()
        r = 24
        for x, y, label in points:
            cx, cy = x - vx, y - vy
            c.create_oval(cx - r - 1, cy - r - 1, cx + r + 1, cy + r + 1, outline="#000000", width=5)  # dark edge
            c.create_oval(cx - r, cy - r, cx + r, cy + r, outline=RED, width=3)
            c.create_oval(cx - 3, cy - 3, cx + 3, cy + 3, fill=RED, outline=RED)
            for dx, dy in ((1, 1), (-1, 1), (1, -1), (-1, -1)):  # outlined number, readable on any background
                c.create_text(cx + r + 5 + dx, cy - r + dy, text=label, fill="#000000", anchor="w",
                              font=("Segoe UI", 13, "bold"))
            c.create_text(cx + r + 5, cy - r, text=label, fill=RED, anchor="w", font=("Segoe UI", 13, "bold"))
        w.update_idletasks()
        _make_click_through(w)
        self.win = w

    def hide(self):
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None

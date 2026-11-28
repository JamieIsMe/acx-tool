"""ACX Tool - small window to pick a mode, start/stop it, and watch the log.

Run:  python main.py
Stop: Stop button, the hotkey (F8 by default), or mouse into a screen corner.
"""

import queue
import threading
import time
import tkinter as tk
from tkinter import ttk

from pynput import keyboard

from core import Context, capture_screenshot, load_config
from modes import MODES

START_DELAY = 5  # seconds to click into Roblox after pressing Start


class App:
    def __init__(self, root):
        self.root = root
        self.ctx = None
        self.worker = None
        self.logq = queue.Queue()
        root.title("ACX Tool")
        root.attributes("-topmost", True)

        top = ttk.Frame(root, padding=8)
        top.pack(fill="x")
        ttk.Label(top, text="Mode:").pack(side="left")
        self.mode_var = tk.StringVar(value=next(iter(MODES)))
        box = ttk.Combobox(top, textvariable=self.mode_var, values=list(MODES), state="readonly", width=12)
        box.pack(side="left", padx=4)
        box.bind("<<ComboboxSelected>>", lambda e: self.show_desc())
        self.start_btn = ttk.Button(top, text="Start", command=self.start)
        self.start_btn.pack(side="left", padx=4)
        self.stop_btn = ttk.Button(top, text="Stop", command=self.stop, state="disabled")
        self.stop_btn.pack(side="left")
        ttk.Button(top, text="Screenshot", command=self.screenshot).pack(side="right")

        opt = ttk.Frame(root, padding=(8, 0))
        opt.pack(fill="x")
        ttk.Label(opt, text="Option:").pack(side="left")
        self.option_var = tk.StringVar()
        ttk.Entry(opt, textvariable=self.option_var, width=30).pack(side="left", padx=4)
        ttk.Label(opt, text="(map name for Record Route / Raid)", foreground="gray").pack(side="left")

        self.desc = ttk.Label(root, padding=(8, 0), foreground="gray")
        self.desc.pack(fill="x")
        self.status = ttk.Label(root, text="Idle", padding=(8, 2))
        self.status.pack(fill="x")

        self.text = tk.Text(root, height=14, width=60, state="disabled")
        self.text.pack(fill="both", expand=True, padx=8, pady=8)

        self.show_desc()
        hotkey = load_config().get("stop_hotkey", "f8")
        keyboard.GlobalHotKeys({f"<{hotkey}>": lambda: self.root.after(0, self.stop)}).start()
        self.root.after(100, self.drain_log)

    def show_desc(self):
        self.desc.config(text=MODES[self.mode_var.get()].description)

    def log(self, line):
        self.logq.put(line)

    def drain_log(self):
        while not self.logq.empty():
            self.text.config(state="normal")
            self.text.insert("end", self.logq.get() + "\n")
            self.text.see("end")
            self.text.config(state="disabled")
        if self.worker and not self.worker.is_alive():
            self.finished()
        self.root.after(100, self.drain_log)

    def start(self):
        mode = MODES[self.mode_var.get()]()
        self.ctx = Context(load_config(), self.log, self.option_var.get())  # reload config each start
        self.start_btn.config(state="disabled")
        self.stop_btn.config(state="normal")
        self.status.config(text=f"Running: {mode.name} (starting in {START_DELAY}s; click into Roblox)")

        def work():
            try:
                if self.ctx.sleep(START_DELAY, exact=True):
                    mode.run(self.ctx)
            except Exception as e:  # includes pyautogui FailSafeException
                self.log(f"Stopped: {type(e).__name__}: {e}")

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def stop(self):
        if self.ctx:
            self.ctx.stop()
            self.status.config(text="Stopping...")

    def finished(self):
        self.worker = None
        self.start_btn.config(state="normal")
        self.stop_btn.config(state="disabled")
        self.status.config(text="Idle")

    def screenshot(self):
        name = time.strftime("shot_%H%M%S")
        self.log("Screenshot in 3s; switch to the game")
        threading.Thread(
            target=lambda: self.log(f"Saved {capture_screenshot(name)}"), daemon=True
        ).start()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()

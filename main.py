"""ACX Tool - pick a mode tab, set its option, press Start.

Run:  python main.py
Stop: Stop button or the hotkey (F8 by default).
"""

import json
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import simpledialog, ttk

from pynput import keyboard

from core import (ROOT, Context, active_profile, create_profile, list_profiles, load_config,
                  route_names,
                  overridden_paths, save_config, save_dir, set_profile)
from modes import MODES
from modes.mob_farm import TARGETED, TIMED, click_points, farm_names
from onboarding import ImageGuide
from overlay import ClickOverlay

START_DELAY = 5  # seconds to click into Roblox after pressing Start
NO_PROFILE = "Shared"  # profile dropdown entry for "no profile": shared files only

# Settings shown in the Settings tab unless "Show all" is ticked (values a profile changes always show).
# Image file names are left to the Images tab; the rest is fine-tuning most people never need.
COMMON_SETTINGS = {
    ("stop_hotkey",), ("match_confidence",),
    ("afk", "interval_min_sec"), ("afk", "interval_max_sec"), ("afk", "extra_key"),
    ("raid", "reuse_first_stage"), ("raid", "auto_attack", "key"),
    ("raid", "fight", "max_seconds"), ("raid", "fight", "stall_seconds"), ("raid", "fight", "boss_spawn_wait_sec"),
}

# ---- look ---------------------------------------------------------------------
C = {
    "bg": "#101219",
    "panel": "#191c26",
    "field": "#232735",
    "border": "#2d3244",
    "text": "#e9eaf2",
    "muted": "#868ba3",
    "faint": "#5a5f75",
    "accent": "#7c5cff",
    "accent_hi": "#9479ff",
    "green": "#3ddc84",
    "red": "#ff5c6c",
    "red_hi": "#ff7a87",
    "orange": "#ffb547",
    "log": "#0c0e14",
}
FONT = "Segoe UI"
MONO = "Consolas"


def f(size, weight="normal"):
    return (FONT, size, weight)


class FlatButton(tk.Label):
    """A flat, coloured button with hover and disabled states (tk.Button can't be styled well on Windows)."""

    def __init__(self, parent, text, command, bg, hover, fg="#ffffff", size=11, padx=18, pady=8, bold=True):
        super().__init__(parent, text=text, bg=bg, fg=fg, font=f(size, "bold" if bold else "normal"),
                         padx=padx, pady=pady, cursor="hand2")
        self.command, self.colours, self.enabled = command, (bg, hover, fg), True
        self.bind("<Enter>", lambda e: self.enabled and self.config(bg=hover))
        self.bind("<Leave>", lambda e: self.enabled and self.config(bg=bg))
        self.bind("<Button-1>", lambda e: self.enabled and self.command())

    def set_enabled(self, on):
        bg, _, fg = self.colours
        self.enabled = on
        self.config(bg=bg if on else C["field"], fg=fg if on else C["faint"], cursor="hand2" if on else "arrow")


class App:
    def __init__(self, root):
        self.root = root
        self.ctx = None
        self.worker = None
        self.logq = queue.Queue()
        self.events = queue.Queue()  # thread-safe requests from the hotkey listener
        self.modes = sorted(MODES.values(), key=lambda m: (m.order, m.name))
        if not self.modes:
            raise RuntimeError("No modes found - the modes folder is missing from this build.")
        self.current = self.modes[0]
        self.option_values = {}  # remembered option per mode while the app is open
        self.action_values = {}  # remembered Play/Record choice per mode
        self.farm_type = TARGETED
        self.countdown_until = None
        self.overlay = ClickOverlay(root)
        self.clicks_btn = None
        self.settings_open = False  # a page tab (Settings / Images) is showing instead of a mode
        self.page = None  # "settings" | "images" while settings_open
        self.settings_canvas = None
        self.settings_fields = []
        self.settings_show_all = False
        self.image_step = 0  # Images tab: the step being shown
        self.busy_capturing = False  # Images tab: a capture or test countdown is running

        root.title("ACX Tool")
        root.configure(bg=C["bg"])
        root.geometry("600x550")
        root.minsize(520, 440)
        root.attributes("-topmost", True)
        self._style()

        self._header()
        self._tabs()
        self.card = tk.Frame(root, bg=C["panel"], highlightthickness=1, highlightbackground=C["border"])
        self.card.pack(fill="x", padx=18, pady=(0, 12))
        self._controls()
        self._log_area()
        self._footer()
        root.bind_all("<MouseWheel>", self._on_wheel, add="+")

        self.select_mode(self.current)
        hotkey = load_config().get("stop_hotkey", "f8")
        keyboard.GlobalHotKeys({f"<{hotkey}>": lambda: self.events.put("stop")}).start()
        self.root.after(100, self.tick)

    # ---- styling for the few ttk widgets we use -----------------------------------
    def _style(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure("Dark.TCombobox", fieldbackground=C["field"], background=C["field"], foreground=C["text"],
                    arrowcolor=C["text"], bordercolor=C["border"], lightcolor=C["field"], darkcolor=C["field"],
                    padding=6, selectbackground=C["field"], selectforeground=C["text"])
        s.map("Dark.TCombobox", fieldbackground=[("readonly", C["field"]), ("disabled", C["panel"])],
              foreground=[("disabled", C["faint"])], arrowcolor=[("disabled", C["faint"])])
        self.root.option_add("*TCombobox*Listbox.background", C["field"])
        self.root.option_add("*TCombobox*Listbox.foreground", C["text"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")
        self.root.option_add("*TCombobox*Listbox.font", f(10))
        s.configure("Dark.Vertical.TScrollbar", background=C["field"], troughcolor=C["log"], bordercolor=C["log"],
                    arrowcolor=C["muted"], lightcolor=C["field"], darkcolor=C["field"])

    # ---- layout ----------------------------------------------------------------------
    def _header(self):
        h = tk.Frame(self.root, bg=C["bg"])
        h.pack(fill="x", padx=18, pady=(16, 10))
        tk.Label(h, text="◆", bg=C["bg"], fg=C["accent"], font=f(20, "bold")).pack(side="left")
        titles = tk.Frame(h, bg=C["bg"])
        titles.pack(side="left", padx=(8, 0))
        tk.Label(titles, text="ACX Tool", bg=C["bg"], fg=C["text"], font=f(17, "bold")).pack(anchor="w")
        tk.Label(titles, text="Anime Champions X helper", bg=C["bg"], fg=C["muted"], font=f(9)).pack(anchor="w")

        # Profile: profiles/<name>/ holds one person's own config values, images, routes and farms.
        box = tk.Frame(h, bg=C["bg"])
        box.pack(side="right")
        tk.Label(box, text="Profile", bg=C["bg"], fg=C["muted"], font=f(10, "bold")).pack(side="left", padx=(0, 8))
        self.profile_var = tk.StringVar(value=active_profile() or NO_PROFILE)
        self.profile_box = ttk.Combobox(box, textvariable=self.profile_var, state="readonly", width=14,
                                        style="Dark.TCombobox", font=f(10), postcommand=self._list_profiles)
        self.profile_box.pack(side="left")
        self.profile_box.bind("<<ComboboxSelected>>", lambda e: self._pick_profile())
        self.new_profile_btn = FlatButton(box, "+ New", self._new_profile, C["field"], C["border"], fg=C["text"],
                                          size=10, padx=10, pady=5)
        self.new_profile_btn.pack(side="left", padx=(6, 0))
        self._list_profiles()

    def _list_profiles(self):
        """Refreshed every time the dropdown opens, so a newly made profiles/<name>/ folder shows up."""
        self.profile_box["values"] = [NO_PROFILE] + list_profiles()

    def _new_profile(self):
        if self.running():
            return
        name = simpledialog.askstring("New profile", "Profile name (e.g. your name):", parent=self.root)
        if name is None:
            return
        made = create_profile(name)
        if not made:
            self.log("That name can't be used for a profile.", tag="warn")
            return
        self._list_profiles()
        self.profile_var.set(made)
        self.log(f"Profile: {made} (new: profiles/{made}/). Add config.json or images/ there for overrides.")
        self._refresh_view()

    def _pick_profile(self):
        if self.running():
            return
        name = self.profile_var.get()
        set_profile("" if name == NO_PROFILE else name)
        self.profile_var.set(active_profile() or NO_PROFILE)
        self.log(f"Profile: {active_profile() or 'none (shared files only)'}")
        self._refresh_view()  # reload the lists, the info line or the settings for this profile

    def _tabs(self):
        bar = tk.Frame(self.root, bg=C["bg"])
        bar.pack(fill="x", padx=18)
        self.tab_widgets = {}
        for mode in self.modes:
            wrap = tk.Frame(bar, bg=C["bg"])
            wrap.pack(side="left", padx=(0, 6))
            lbl = tk.Label(wrap, text=mode.name, bg=C["bg"], fg=C["muted"], font=f(11, "bold"),
                           padx=14, pady=8, cursor="hand2")
            lbl.pack()
            line = tk.Frame(wrap, bg=C["bg"], height=3)
            line.pack(fill="x")
            lbl.bind("<Button-1>", lambda e, m=mode: self.select_mode(m))
            lbl.bind("<Enter>", lambda e, m=mode: self._tab_hover(m, True))
            lbl.bind("<Leave>", lambda e, m=mode: self._tab_hover(m, False))
            self.tab_widgets[mode.name] = (lbl, line)
        self.page_tabs = {}
        for page, text in (("settings", "⚙ Settings"), ("images", "Images")):  # packed right to left
            wrap = tk.Frame(bar, bg=C["bg"])
            wrap.pack(side="right")
            lbl = tk.Label(wrap, text=text, bg=C["bg"], fg=C["muted"], font=f(11, "bold"),
                           padx=10, pady=8, cursor="hand2")
            lbl.pack()
            line = tk.Frame(wrap, bg=C["bg"], height=3)
            line.pack(fill="x")
            lbl.bind("<Button-1>", lambda e, p=page: self.open_page(p))
            lbl.bind("<Enter>", lambda e, p=page: self._page_hover(p, True))
            lbl.bind("<Leave>", lambda e, p=page: self._page_hover(p, False))
            self.page_tabs[page] = (lbl, line)
        tk.Frame(self.root, bg=C["border"], height=1).pack(fill="x", padx=18, pady=(0, 14))

    def _controls(self):
        row = tk.Frame(self.root, bg=C["bg"])
        row.pack(fill="x", padx=18, pady=(0, 12))
        self.start_btn = FlatButton(row, "▶  Start", self.start, C["accent"], C["accent_hi"])
        self.start_btn.pack(side="left")
        self.stop_btn = FlatButton(row, "■  Stop", self.stop, C["red"], C["red_hi"])
        self.stop_btn.pack(side="left", padx=(8, 0))

        status = tk.Frame(row, bg=C["bg"])
        status.pack(side="right")
        self.raids_lbl = tk.Label(status, text="", bg=C["bg"], fg=C["green"], font=f(10, "bold"))
        self.raids_lbl.pack(side="right", padx=(12, 0))
        self.status_lbl = tk.Label(status, text="Idle", bg=C["bg"], fg=C["muted"], font=f(10, "bold"))
        self.status_lbl.pack(side="right")
        self.dot = tk.Label(status, text="●", bg=C["bg"], fg=C["faint"], font=f(11))
        self.dot.pack(side="right", padx=(0, 6))

    def _log_area(self):
        head = tk.Frame(self.root, bg=C["bg"])
        head.pack(fill="x", padx=18)
        tk.Label(head, text="ACTIVITY", bg=C["bg"], fg=C["muted"], font=f(9, "bold")).pack(side="left")
        clear = tk.Label(head, text="Clear", bg=C["bg"], fg=C["faint"], font=f(9), cursor="hand2")
        clear.pack(side="right")
        clear.bind("<Button-1>", lambda e: self._clear_log())
        clear.bind("<Enter>", lambda e: clear.config(fg=C["text"]))
        clear.bind("<Leave>", lambda e: clear.config(fg=C["faint"]))

        box = tk.Frame(self.root, bg=C["log"], highlightthickness=1, highlightbackground=C["border"])
        box.pack(fill="both", expand=True, padx=18, pady=(6, 8))
        self.text = tk.Text(box, height=8, bg=C["log"], fg=C["text"], font=(MONO, 10), relief="flat", bd=0,
                            padx=10, pady=8, wrap="word", state="disabled", insertbackground=C["text"],
                            selectbackground=C["accent"])
        sb = ttk.Scrollbar(box, orient="vertical", command=self.text.yview, style="Dark.Vertical.TScrollbar")
        self.text.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        for tag, colour in (("time", C["faint"]), ("good", C["green"]), ("warn", C["orange"]), ("bad", C["red"])):
            self.text.tag_configure(tag, foreground=colour)

    def _footer(self):
        hotkey = load_config().get("stop_hotkey", "f8").upper()
        tk.Label(self.root, text=f"Press {hotkey} to stop at any time",
                 bg=C["bg"], fg=C["faint"], font=f(9)).pack(pady=(0, 10))

    # ---- tabs & option panel ----------------------------------------------------------
    def _tab_hover(self, mode, on):
        if (mode is not self.current or self.settings_open) and not self.running():
            self.tab_widgets[mode.name][0].config(fg=C["text"] if on else C["muted"])

    def select_mode(self, mode):
        if self.running() or self.busy_capturing:
            return
        self._remember_option()
        self._hide_clicks()
        self.current = mode
        self.settings_open, self.page = False, None
        self.settings_canvas = None
        for lbl, line in self.page_tabs.values():
            lbl.config(fg=C["muted"])
            line.config(bg=C["bg"])
        self.start_btn.set_enabled(True)
        for name, (lbl, line) in self.tab_widgets.items():
            on = name == mode.name
            lbl.config(fg=C["text"] if on else C["muted"])
            line.config(bg=C["accent"] if on else C["bg"])
        self._build_card()

    # ---- page tabs (Settings, Images): not modes, so Start is off while one is showing ---------------
    def _page_hover(self, page, on):
        if self.page != page and not self.running():
            self.page_tabs[page][0].config(fg=C["text"] if on else C["muted"])

    def _refresh_view(self):
        if self.settings_open:
            self.open_page(self.page)
        else:
            self.select_mode(self.current)

    def open_page(self, page):
        if self.running() or self.busy_capturing:
            return
        self._remember_option()
        self._hide_clicks()
        self.settings_open, self.page = True, page
        self.settings_canvas = None
        for lbl, line in self.tab_widgets.values():
            lbl.config(fg=C["muted"])
            line.config(bg=C["bg"])
        for p, (lbl, line) in self.page_tabs.items():
            lbl.config(fg=C["text"] if p == page else C["muted"])
            line.config(bg=C["accent"] if p == page else C["bg"])
        self.option_widget, self.clicks_btn, self.action_btns = None, None, {}
        self.start_btn.set_enabled(False)  # Start runs a mode; pick a mode tab first
        if page == "images":
            for w in self.card.winfo_children():
                w.destroy()
            ImageGuide(self, self.card, C, f, FlatButton)
        else:
            self._build_settings()

    # ---- Settings tab: edit shared/config.json (or the active profile's changes to it) --------
    def _toggle_show_all(self):
        self.settings_show_all = not self.settings_show_all
        self._build_settings()

    def _build_settings(self, msg="", colour=None):
        for w in self.card.winfo_children():
            w.destroy()
        inner = tk.Frame(self.card, bg=C["panel"])
        inner.pack(fill="x", padx=16, pady=14)
        top = tk.Frame(inner, bg=C["panel"])
        top.pack(fill="x")
        tk.Label(top, text="Settings", bg=C["panel"], fg=C["text"], font=f(13, "bold")).pack(side="left")
        FlatButton(top, "Save", self._save_settings, C["accent"], C["accent_hi"], size=10, padx=14,
                   pady=5).pack(side="right")
        FlatButton(top, "Revert", lambda: self._build_settings(), C["field"], C["border"], fg=C["text"], size=10, padx=12,
                   pady=5).pack(side="right", padx=(0, 6))
        FlatButton(top, "Show fewer" if self.settings_show_all else "Show all", self._toggle_show_all, C["panel"],
                   C["field"], fg=C["muted"], size=9, padx=10, pady=5, bold=False).pack(side="right", padx=(0, 6))
        prof = active_profile()
        where = (f"Saving to profile '{prof}'. Only values that differ from shared/config.json are stored "
                 f"there (marked ●); set one back to the shared value to drop it." if prof else
                 "Saving to shared/config.json (no profile picked).")
        tk.Label(inner, text=where, bg=C["panel"], fg=C["muted"], font=f(9), wraplength=520,
                 justify="left").pack(anchor="w", pady=(4, 0))
        # Save results show here too: the activity log is mostly off-screen while Settings is open.
        self.settings_msg = tk.Label(inner, text=msg, bg=C["panel"], fg=colour or C["muted"], font=f(9, "bold"),
                                     wraplength=520, justify="left", anchor="w")
        self.settings_msg.pack(fill="x", pady=(2, 6))

        area = tk.Frame(inner, bg=C["panel"])
        area.pack(fill="x")
        canvas = tk.Canvas(area, bg=C["panel"], highlightthickness=0, height=170)
        sb = ttk.Scrollbar(area, orient="vertical", command=canvas.yview, style="Dark.Vertical.TScrollbar")
        body = tk.Frame(canvas, bg=C["panel"])
        win = canvas.create_window((0, 0), window=body, anchor="nw")
        body.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        canvas.pack(side="left", fill="x", expand=True)
        self.settings_canvas = canvas

        self.settings_fields = []
        cfg, over = load_config(), overridden_paths()
        self._settings_section(body, cfg, (), over)

    def _settings_section(self, parent, d, path, over):
        """Plain values first, under a heading for this section, then each sub-section."""
        plain = [(k, v) for k, v in d.items() if not (isinstance(v, dict) and v)
                 and (self.settings_show_all or path + (k,) in COMMON_SETTINGS or path + (k,) in over)]
        if plain:
            title = " › ".join(path) if path else "General"
            tk.Label(parent, text=title, bg=C["panel"], fg=C["accent_hi"], font=f(10, "bold"),
                     anchor="w").pack(fill="x", pady=(10 if self.settings_fields else 0, 2))
            for k, v in plain:
                self._settings_row(parent, path + (k,), v, path + (k,) in over)
        for k, v in d.items():
            if isinstance(v, dict) and v:
                self._settings_section(parent, v, path + (k,), over)

    def _settings_row(self, parent, path, value, changed):
        row = tk.Frame(parent, bg=C["panel"])
        row.pack(fill="x", pady=2, padx=(0, 6))
        tk.Label(row, text=("● " if changed else "") + path[-1], bg=C["panel"],
                 fg=C["accent_hi"] if changed else C["text"], font=f(10), width=24, anchor="w").pack(side="left")
        if isinstance(value, bool):
            var = tk.BooleanVar(value=value)
            widget = tk.Checkbutton(row, variable=var, bg=C["panel"], activebackground=C["panel"],
                                    selectcolor=C["field"], fg=C["text"], highlightthickness=0, bd=0)
            widget.pack(side="left")
        else:
            var = tk.StringVar(value=value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
            widget = tk.Entry(row, textvariable=var, bg=C["field"], fg=C["text"], insertbackground=C["text"],
                              relief="flat", font=f(10), highlightthickness=1, highlightbackground=C["border"],
                              highlightcolor=C["accent"])
            widget.pack(side="left", fill="x", expand=True, ipady=3)
        self.settings_fields.append((path, value, var, widget))

    @staticmethod
    def _parse_setting(original, text):
        """Turn the typed text back into the same kind of value it was. Raises ValueError if it can't."""
        if isinstance(original, str):
            return text
        if isinstance(original, int):
            try:
                return int(text)
            except ValueError:
                return float(text)
        if isinstance(original, float):
            return float(text)
        try:  # lists, null and anything else: JSON, e.g. ["Shackles", "Steady Footing"]
            return json.loads(text)
        except ValueError:
            if original is None:  # e.g. afk.extra_key: null -> a key name, or blank for none
                return text.strip() or None
            raise

    def _save_settings(self):
        new, bad = load_config(), []
        for path, original, var, widget in self.settings_fields:
            try:
                value = var.get() if isinstance(original, bool) else self._parse_setting(original, var.get())
            except ValueError:
                bad.append(".".join(path))
                widget.config(highlightbackground=C["red"])
                continue
            if isinstance(widget, tk.Entry):
                widget.config(highlightbackground=C["border"])
            d = new
            for k in path[:-1]:
                d = d[k]
            d[path[-1]] = value
        if bad:
            msg = (f"Not saved: {', '.join(bad)} {'isn' if len(bad) == 1 else 'aren'}'t valid "
                   f"(lists look like [\"a\", \"b\"]).")
            self.log(msg, tag="warn")
            self.settings_msg.config(text=msg, fg=C["orange"])
            return
        try:
            out = save_config(new)
        except Exception as e:
            self.log(f"Couldn't save settings: {e}", tag="bad")
            self.settings_msg.config(text=f"Couldn't save settings: {e}", fg=C["red"])
            return
        msg = f"✓ Saved to {out.relative_to(ROOT).as_posix()}. Takes effect on the next Start."
        self.log(msg, tag="good")
        self._build_settings(msg, C["green"])  # refresh the ● marks

    def _on_wheel(self, e):
        c = self.settings_canvas
        if not self.settings_open or c is None:
            return
        try:
            w = self.root.winfo_containing(e.x_root, e.y_root)
        except Exception:
            return
        if w is not None and (w == c or str(w).startswith(str(c) + ".")):
            c.yview_scroll(-1 if e.delta > 0 else 1, "units")

    def _build_card(self):
        for w in self.card.winfo_children():
            w.destroy()
        mode = self.current
        inner = tk.Frame(self.card, bg=C["panel"])
        inner.pack(fill="x", padx=16, pady=14)
        tk.Label(inner, text=mode.name, bg=C["panel"], fg=C["text"], font=f(13, "bold")).pack(anchor="w")
        tk.Label(inner, text=mode.description, bg=C["panel"], fg=C["muted"], font=f(10),
                 wraplength=520, justify="left").pack(anchor="w", pady=(4, 0))
        try:
            extra = ("" if mode.name == "Mob Farm" and self.farm_type == TIMED
                     else mode().info(load_config()))
        except Exception:
            extra = ""
        if extra:
            tk.Label(inner, text=extra, bg=C["panel"], fg=C["faint"], font=f(9)).pack(anchor="w", pady=(6, 0))

        self.option_var = tk.StringVar(value=self.option_values.get(mode.name, ""))
        self.option_widget = None
        self.clicks_btn = None
        self.action_btns = {}
        self.farm_type_btns = {}
        self.farm_type_var = tk.StringVar(value=self.farm_type if mode.name == "Mob Farm" else TARGETED)
        if mode.name == "Mob Farm":
            row = tk.Frame(inner, bg=C["panel"])
            row.pack(fill="x", pady=(12, 0))
            tk.Label(row, text="Farm mode", bg=C["panel"], fg=C["text"], font=f(10, "bold"),
                     width=10, anchor="w").pack(side="left")
            seg = tk.Frame(row, bg=C["field"], highlightthickness=1, highlightbackground=C["border"])
            seg.pack(side="left")
            for value, label in ((TIMED, "Timed Replay"), (TARGETED, "Enemy Detection")):
                b = tk.Label(seg, text=label, font=f(10, "bold"), padx=12, pady=5, cursor="hand2")
                b.pack(side="left")
                b.bind("<Button-1>", lambda e, v=value: self._set_farm_type(v))
                self.farm_type_btns[value] = b
        self.action_var = tk.StringVar(value=self.action_values.get(mode.name, (mode.actions or ("",))[0]))
        if mode.actions:
            row = tk.Frame(inner, bg=C["panel"])
            row.pack(fill="x", pady=(10 if mode.name == "Mob Farm" else 12, 0))
            tk.Label(row, text="Action", bg=C["panel"], fg=C["text"], font=f(10, "bold"),
                     width=10, anchor="w").pack(side="left")
            seg = tk.Frame(row, bg=C["field"], highlightthickness=1, highlightbackground=C["border"])
            seg.pack(side="left")
            for a in mode.actions:
                b = tk.Label(seg, text=a, font=f(10, "bold"), padx=16, pady=5, cursor="hand2")
                b.pack(side="left")
                b.bind("<Button-1>", lambda e, a=a: self._set_action(a))
                self.action_btns[a] = b
        if mode.option_kind in ("text", "routes", "farms"):
            row = tk.Frame(inner, bg=C["panel"])
            row.pack(fill="x", pady=(10 if mode.actions else 12, 0))
            self.option_label = tk.Label(row, text=mode.option_label or "Option", bg=C["panel"], fg=C["text"],
                                         font=f(10, "bold"), width=10, anchor="w")
            self.option_label.pack(side="left")
            if mode.option_kind == "text":
                self.option_widget = tk.Entry(row, textvariable=self.option_var, bg=C["field"], fg=C["text"],
                                              insertbackground=C["text"], relief="flat", font=f(10),
                                              highlightthickness=1, highlightbackground=C["border"],
                                              highlightcolor=C["accent"])
                self.option_widget.pack(side="left", fill="x", expand=True, ipady=6)
            else:
                self.option_widget = ttk.Combobox(row, textvariable=self.option_var, state="readonly",
                                                  style="Dark.TCombobox", font=f(10))
                self.option_widget.pack(side="left", fill="x", expand=True)
                refresh = FlatButton(row, "↻", self._load_options, C["field"], C["border"], fg=C["text"],
                                     size=11, padx=10, pady=4)
                refresh.pack(side="left", padx=(6, 0))
                self._load_options()
                if mode.option_kind == "farms":
                    self.option_widget.bind("<<ComboboxSelected>>", lambda e: self._refresh_clicks())
                    self.clicks_btn = FlatButton(row, "◎ Show clicks", self._toggle_clicks, C["field"],
                                                 C["border"], fg=C["text"], size=10, padx=10, pady=5)
                    self.clicks_btn.pack(side="left", padx=(6, 0))
        self._set_action(self.action_var.get())
        if mode.name == "Mob Farm":
            self._set_farm_type(self.farm_type_var.get(), refresh=False)

    def _set_action(self, action):
        """Play/Record switch (only on tabs that have one)."""
        if self.running() or not self.action_btns:
            return
        self.action_var.set(action)
        self.action_values[self.current.name] = action
        for a, b in self.action_btns.items():
            on = a == action
            b.config(bg=C["accent"] if on else C["field"], fg="#ffffff" if on else C["muted"])
        if self.current.option_kind == "farms" and self.option_widget is not None:
            recording = action == "Record"
            # Record: type a new name (or pick one to replace). Play: pick from the list.
            self.option_widget.config(state="normal" if recording else "readonly")
            self.option_label.config(text="New name" if recording else (self.current.option_label or "Option"))
            if not recording and self.option_var.get() not in self.option_widget["values"]:
                vals = self.option_widget["values"]
                self.option_var.set(vals[0] if vals else "")

    def _set_farm_type(self, farm_type, refresh=True):
        if self.running() or not self.farm_type_btns:
            return
        self.farm_type = farm_type
        self.farm_type_var.set(farm_type)
        for value, button in self.farm_type_btns.items():
            on = value == farm_type
            button.config(bg=C["accent"] if on else C["field"], fg="#ffffff" if on else C["muted"])
        if farm_type == TIMED:
            self._hide_clicks()
            if self.clicks_btn is not None:
                self.clicks_btn.pack_forget()
        elif self.clicks_btn is not None and not self.clicks_btn.winfo_manager():
            self.clicks_btn.pack(side="left", padx=(6, 0))
        if refresh:
            self._load_options()

    # ---- Mob Farm placement helper: red circles where the recording clicks -------------------
    def _toggle_clicks(self):
        if self.overlay.visible:
            self._hide_clicks()
        else:
            self._show_clicks()

    def _show_clicks(self):
        name = self.option_var.get().strip()
        if self.current.name != "Mob Farm" or self.farm_type != TARGETED:
            return
        points = click_points(name, self.farm_type)
        if not points:
            self.log(f"'{name}' has no clicks to show." if name else "Pick a recording first.", tag="warn")
            return
        self.overlay.show(points)
        if self.clicks_btn is not None:
            self.clicks_btn.config(text="◎ Hide clicks")
        self.log(f"Showing {len(points)} click{'s' if len(points) != 1 else ''} from '{name}': "
                 f"line the mobs up with the red circles")

    def _hide_clicks(self):
        self.overlay.hide()
        if self.clicks_btn is not None:
            try:
                self.clicks_btn.config(text="◎ Show clicks")
            except Exception:
                pass

    def _refresh_clicks(self):
        if self.overlay.visible:
            self._show_clicks()

    def _load_options(self):
        kind = self.current.option_kind
        if kind not in ("routes", "farms") or not isinstance(self.option_widget, ttk.Combobox):
            return
        if self.current.name == "Mob Farm":
            names = farm_names(self.farm_type)
        else:
            names = route_names()
        self.option_widget["values"] = names
        recording = self.current.actions and self.action_var.get() == "Record"
        if not recording and self.option_var.get() not in names:
            self.option_var.set(names[0] if names else "")
        if not names and self.current.option_kind == "routes":
            self.log("No recorded routes yet: use the Record Route tab first.")

    def _remember_option(self):
        if getattr(self, "option_var", None) is not None:
            self.option_values[self.current.name] = self.option_var.get()

    # ---- run / stop -----------------------------------------------------------------------
    def running(self):
        return self.worker is not None

    def start(self):
        if self.running() or self.settings_open:
            return
        mode_cls = self.current
        option = self.option_var.get().strip() if self.option_widget is not None else ""
        if mode_cls.option_kind == "routes" and not option:
            self.log("Pick a route first (record one in the Record Route tab).", tag="warn")
            return
        if mode_cls.option_kind == "text" and not option:
            self.log(f"Enter a {mode_cls.option_label.lower() or 'value'} first.", tag="warn")
            return
        if mode_cls.option_kind == "farms" and not active_profile():
            self.log("Select a profile before recording or playing Mob Farm sequences.", tag="warn")
            return
        if mode_cls.name == "Record Route" and not active_profile():
            self.log("Select a profile before recording a route.", tag="warn")
            return
        action = self.action_var.get() if mode_cls.actions else ""
        if mode_cls.option_kind == "farms":
            farm_type = self.farm_type if mode_cls.name == "Mob Farm" else TARGETED
            if action == "Record" and not option:
                self.log("Type a name for the new recording first.", tag="warn")
                return
            if action == "Record" and (save_dir("farms") / farm_type / f"{option}.json").exists():
                self.log(f"'{option}' already exists - it will be replaced when you press F8.", tag="warn")
            if action == "Play" and not option:
                self.log("Pick a recording first (switch to Record to make one).", tag="warn")
                return
        self._remember_option()
        self._hide_clicks()
        self.ctx = Context(load_config(), self.log, option)  # config is re-read every start
        self.ctx.action = action
        self.ctx.farm_type = self.farm_type if mode_cls.name == "Mob Farm" else TARGETED
        self.raids_lbl.config(text="")
        self._set_running_ui(True)
        self.countdown_until = time.time() + START_DELAY
        self.log(f"Starting {mode_cls.name}" + (f" {action.lower()}" if action else "") +
                 (f" ({option})" if option else "") +
                 f" in {START_DELAY}s - click into Roblox now")

        def work():
            try:
                if self.ctx.sleep(START_DELAY, exact=True):
                    self.countdown_until = None
                    mode_cls().run(self.ctx)
            except Exception as e:
                self.log(f"Stopped: {type(e).__name__}: {e}", tag="bad")

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def stop(self):
        if self.ctx and self.running():
            self.ctx.stop()
            self._set_status("Stopping…", C["orange"])

    def finished(self):
        self.worker = None
        self.countdown_until = None
        self._set_running_ui(False)

    def _set_running_ui(self, on):
        self.start_btn.set_enabled(not on)
        self.profile_box.config(state="disabled" if on else "readonly")
        self.new_profile_btn.set_enabled(not on)
        for lbl, _ in self.page_tabs.values():
            lbl.config(cursor="arrow" if on else "hand2")
        self.stop_btn.set_enabled(on)
        for name, (lbl, _) in self.tab_widgets.items():
            lbl.config(cursor="arrow" if on else "hand2")
            if name != self.current.name:
                lbl.config(fg=C["faint"] if on else C["muted"])
        for b in self.action_btns.values():
            b.config(cursor="arrow" if on else "hand2")
        if self.clicks_btn is not None:
            self.clicks_btn.set_enabled(not on)
        if self.option_widget is not None:
            if on:
                self.option_widget.config(state="disabled")
            elif isinstance(self.option_widget, ttk.Combobox):
                editable = self.current.option_kind == "farms" and self.action_var.get() == "Record"
                self.option_widget.config(state="normal" if editable else "readonly")
                self._load_options()  # pick up a recording that was just saved
            else:
                self.option_widget.config(state="normal")
        if on:
            self._set_status("Starting…", C["orange"])
        else:
            self._set_status("Idle", C["muted"], C["faint"])

    def _set_status(self, text, colour, dot=None):
        self.status_lbl.config(text=text, fg=colour)
        self.dot.config(fg=dot or colour)

    # ---- log ----------------------------------------------------------------------------------
    def log(self, line, tag=None):
        self.logq.put((line, tag))

    def _write(self, line, tag):
        m = re.match(r"^(\d\d:\d\d:\d\d)\s+(.*)$", line)
        stamp, msg = (m.group(1), m.group(2)) if m else (time.strftime("%H:%M:%S"), line)
        if tag is None:
            low = msg.lower()
            if any(k in low for k in ("raids completed", "confirmed retry", "saved ", "loop ")):
                tag = "good"
            elif any(k in low for k in ("stopped:", "error", "gave up", "couldn't")):
                tag = "bad"
            elif any(k in low for k in ("didn't register", "warning", "timed out", "not found", "searching")):
                tag = "warn"
        self.text.config(state="normal")
        self.text.insert("end", stamp + "  ", "time")
        self.text.insert("end", msg + "\n", tag or ())
        self.text.see("end")
        self.text.config(state="disabled")
        loop = re.search(r"Loop (\d+) done", msg)
        if loop:
            self.raids_lbl.config(text=f"✓ {loop.group(1)} loop{'s' if loop.group(1) != '1' else ''}")
        done = re.search(r"Raids completed: (\d+)", msg)
        if done:
            self.raids_lbl.config(text=f"✓ {done.group(1)} raid{'s' if done.group(1) != '1' else ''}")

    def _clear_log(self):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.config(state="disabled")

    # ---- main loop ----------------------------------------------------------------------------
    def tick(self):
        while not self.events.empty():
            if self.events.get() == "stop":
                self.stop()
        while not self.logq.empty():
            self._write(*self.logq.get())
        if self.running():
            if not self.worker.is_alive():
                self.finished()
            elif self.ctx.stopped:
                self._set_status("Stopping…", C["orange"])
            elif self.countdown_until:
                left = max(0, int(self.countdown_until - time.time() + 0.99))
                self._set_status(f"Starting in {left}s…", C["orange"])
            else:
                self._set_status(f"Running {self.current.name}", C["green"])
        self.root.after(100, self.tick)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()

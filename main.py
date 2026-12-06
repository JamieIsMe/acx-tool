"""ACX Tool - pick a mode tab, set its option, press Start.

Run:  python main.py
Stop: Stop button or the hotkey (F8 by default).
"""

import ctypes
from ctypes import wintypes
import json
import math
import queue
import re
import sys
import threading
import time
import traceback
import tkinter as tk
import urllib.error
from tkinter import font as tkfont
from tkinter import simpledialog, ttk

from pynput import keyboard, mouse

from core import (ROOT, Context, active_profile, create_profile, list_profiles, load_config,
                  profile_route_names, route_names, overridden_paths, save_config, save_dir, save_window_geometry,
                  set_profile, window_bounds, window_bounds_fits_screen, window_geometry,
                  window_geometry_fits_screen, window_geometry_for_restore, window_geometry_size,
                  window_size_fits_screen, window_state, save_webhook_config)
from modes import MODES
from modes.afk import normalize_click_rate
from modes.mob_farm import TARGETED, TIMED, click_points, farm_names, safe_name
from cards_tab import CardsTab
from onboarding import ImageGuide
from overlay import ClickOverlay
from monitor import RobloxMonitor, send_discord

NO_PROFILE = "Shared"  # profile dropdown entry for "no profile": shared files only
DEFAULT_WINDOW_GEOMETRY = "600x600"
SELECTED_RAID_ROUTE = "selected_raid_route"
INTERNAL_SETTINGS = {(SELECTED_RAID_ROUTE,)}

# Settings shown by default; "Show all" displays every config value.
# Image file names are left to the Images tab; the rest is fine-tuning most people never need.
COMMON_SETTINGS = {
    ("stop_hotkey",), ("raid_pause_hotkey",), ("match_confidence",), ("always_on_top",), ("start_delay",),
    ("debug_images",),
    ("monitor", "roblox_game_id"), ("monitor", "discord_user_id"), ("monitor", "discord_webhook"),
    ("afk", "extra_key"),
    ("raid", "reuse_first_stage"), ("raid", "min_raid_duration_sec"), ("raid", "auto_attack", "key"),
    ("raid", "auto_attack", "off_before_next_stage"),
    ("mob_farm", "combat_timeout_sec"),
    ("raid", "home", "zoom_out_duration_sec"),
    ("raid", "home", "pan_view_distance_px"), ("raid", "home", "pan_view_duration_sec"),
    ("raid", "fight", "max_seconds"), ("raid", "fight", "stall_seconds"), ("raid", "fight", "boss_spawn_wait_sec"),
}
HIDDEN_SETTINGS = {
    ("afk", "rate_unit"), ("afk", "rate_value"), ("afk", "location_mode"),
    ("afk", "location"), ("afk", "show_location"),
    ("raid", "cards", "priority"),  # edited in the Cards tab
    ("raid", "fight", "wander_when_stalled"),
    ("monitor", "enabled"),
}
SETTINGS_SECTION_TITLES = {
    (): "General",
    ("afk",): "Auto-clicker",
    ("hud",): "HUD",
    ("mob_farm",): "Mob Farm",
    ("raid",): "Raid",
    ("raid", "maps"): "Maps",
    ("raid", "images"): "Images",
    ("raid", "fight"): "Fight",
    ("raid", "cards"): "Cards",
    ("raid", "end"): "End",
    ("raid", "home"): "Homing",
    ("raid", "auto_attack"): "Auto Attack",
    ("monitor",): "Game Monitor",
}
KEYBIND_SETTINGS = {
    ("stop_hotkey",), ("raid_pause_hotkey",), ("afk", "extra_key"), ("raid", "auto_attack", "key"),
}
KEYSYM_ALIASES = {
    "return": "enter", "kp_enter": "enter", "escape": "esc",
    "backspace": "backspace", "prior": "page_up", "next": "page_down",
    "control_l": "ctrl", "control_r": "ctrl",
    "shift_l": "shift", "shift_r": "shift",
    "alt_l": "alt", "alt_r": "alt",
    "minus": "-", "equal": "=", "bracketleft": "[", "bracketright": "]",
    "backslash": "\\", "semicolon": ";", "apostrophe": "'",
    "comma": ",", "period": ".", "slash": "/", "grave": "`",
    "exclam": "1", "at": "2", "numbersign": "3", "dollar": "4",
    "percent": "5", "asciicircum": "6", "ampersand": "7", "asterisk": "8",
    "parenleft": "9", "parenright": "0", "underscore": "-", "plus": "=",
    "braceleft": "[", "braceright": "]", "bar": "\\", "colon": ";",
    "quotedbl": "'", "less": ",", "greater": ".", "question": "/",
    "asciitilde": "`",
}


def _hotkey_spec(value):
    """Convert a configured key name to pynput's single-key hotkey syntax."""
    key = str(value or "").strip().lower()
    if not key:
        return None
    key = KEYSYM_ALIASES.get(key, key)
    spec = key if len(key) == 1 else f"<{key}>"
    try:
        keyboard.HotKey.parse(spec)
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"unsupported key {value!r}") from exc
    return spec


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
    "green_hi": "#6be69c",
    "red": "#ff5c6c",
    "red_hi": "#ff7a87",
    "orange": "#ffb547",
    "log": "#0c0e14",
}
FONT = "Segoe UI"
MONO = "Consolas"


def f(size, weight="normal"):
    return (FONT, size, weight)


def _virtual_screen_bounds(root):
    if sys.platform == "win32":
        user32 = ctypes.windll.user32
        return tuple(user32.GetSystemMetrics(index) for index in (76, 77, 78, 79))
    return (root.winfo_vrootx(), root.winfo_vrooty(),
            root.winfo_vrootwidth(), root.winfo_vrootheight())


def _window_handle(root):
    return int(str(root.frame()), 0)


def _current_window_bounds(root):
    root.update_idletasks()
    if sys.platform == "win32":
        rect = wintypes.RECT()
        if not ctypes.windll.user32.GetWindowRect(_window_handle(root), ctypes.byref(rect)):
            raise ctypes.WinError()
        return (rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top)
    return (root.winfo_rootx(), root.winfo_rooty(), root.winfo_width(), root.winfo_height())


def _apply_window_bounds(root, bounds, screen):
    left, top, width, height = bounds
    root.update_idletasks()
    if sys.platform == "win32":
        flags = 0x0004 | 0x0010  # SWP_NOZORDER | SWP_NOACTIVATE
        if not ctypes.windll.user32.SetWindowPos(
                _window_handle(root), 0, left, top, width, height, flags):
            raise ctypes.WinError()
    else:
        geometry = window_geometry_for_restore(f"{width}x{height}+{left}+{top}", screen)
        if geometry is None:
            raise ValueError("Saved window bounds could not be converted to Tk geometry")
        root.geometry(geometry)


def _default_screen_size(root):
    if sys.platform == "win32":
        user32 = ctypes.windll.user32
        return user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    return root.winfo_screenwidth(), root.winfo_screenheight()


def _use_default_position(root, saved_size=None):
    screen_size = _default_screen_size(root)
    if not saved_size or not window_size_fits_screen(saved_size, screen_size):
        saved_size = tuple(map(int, DEFAULT_WINDOW_GEOMETRY.split("x")))
    root.state("normal")
    root.geometry(f"{saved_size[0]}x{saved_size[1]}")


def _restore_saved_window(root):
    screen = _virtual_screen_bounds(root)
    saved_bounds = window_bounds()
    saved_geometry = window_geometry()
    try:
        if saved_bounds is not None:
            if not window_bounds_fits_screen(saved_bounds, screen):
                _use_default_position(root, saved_bounds[2:])
                print("[warn] Saved window position does not fit the current screens; using a default position.")
                return
            _apply_window_bounds(root, saved_bounds, screen)
        else:
            if not saved_geometry:
                return
            if not window_geometry_fits_screen(saved_geometry, screen):
                _use_default_position(root, window_geometry_size(saved_geometry))
                print("[warn] Saved window position does not fit the current screens; using a default position.")
                return
            geometry = window_geometry_for_restore(saved_geometry, screen)
            if geometry is None:
                return
            root.geometry(geometry)

        if window_state() == "zoomed":
            root.state("zoomed")
    except (OSError, tk.TclError, ValueError) as exc:
        saved_size = saved_bounds[2:] if saved_bounds is not None else window_geometry_size(saved_geometry)
        _use_default_position(root, saved_size)
        print(f"[warn] Could not restore window state; using default: {exc}")


class FlatButton(tk.Label):
    """A flat, coloured button with hover and disabled states (tk.Button can't be styled well on Windows)."""

    def __init__(self, parent, text, command, bg, hover, fg="#ffffff", size=11, padx=18, pady=8, bold=True):
        super().__init__(parent, text=text, bg=bg, fg=fg, font=f(size, "bold" if bold else "normal"),
                         padx=padx, pady=pady, cursor="hand2")
        self.command, self.colours, self.enabled = command, (bg, hover, fg), True
        self.bind("<Enter>", lambda e: self.enabled and self.config(bg=self.colours[1]))
        self.bind("<Leave>", lambda e: self.enabled and self.config(bg=self.colours[0]))
        self.bind("<Button-1>", lambda e: self.enabled and self.command())

    def set_colours(self, bg, hover, fg="#ffffff"):
        self.colours = (bg, hover, fg)
        if self.enabled:
            self.config(bg=bg, fg=fg)

    def set_enabled(self, on):
        bg, _, fg = self.colours
        self.enabled = on
        self.config(bg=bg if on else C["field"], fg=fg if on else C["faint"], cursor="hand2" if on else "arrow")


class App:
    def __init__(self, root):
        self.root = root
        self.ctx = None
        self.worker = None
        self.hotkey_listener = None
        self.logq = queue.Queue()
        self.events = queue.Queue()  # thread-safe requests from global input listeners
        self.modes = sorted(MODES.values(), key=lambda m: (m.order, m.name))
        if not self.modes:
            raise RuntimeError("No modes found - the modes folder is missing from this build.")
        self.raid_mode = MODES["Raid"]
        self.record_route_mode = MODES["Record Route"]
        self.tab_modes = [mode for mode in self.modes if mode is not self.record_route_mode]
        self.current = self.tab_modes[0]
        self.raid_action = "play"
        self.record_use_home = True
        self.option_values = {}  # remembered option per mode while the app is open
        self.action_values = {}  # remembered Play/Record choice per mode
        self.farm_type = TARGETED
        self.countdown_until = None
        self.overlay = ClickOverlay(root)
        self.monitor_thread = None
        self.monitor_stop_event = None
        self.monitor_btn = None
        self.location_listener = None
        self.autoclicker_rate_var = None
        self.autoclicker_unit_var = None
        self._last_autoclicker_rate_unit = None
        self.autoclicker_target_var = None
        self.autoclicker_show_var = None
        self.autoclicker_position = None
        self.autoclicker_save_btn = None
        self.autoclicker_saved_state = None
        self.autoclicker_location_label = None
        self.autoclicker_pick_btn = None
        self.autoclicker_show_widget = None
        self.autoclicker_message = None
        self.autoclicker_message_visible = False
        self.clicks_btn = None
        self.raid_action_btns = {}
        self.raid_home_menu_btn = None
        self.settings_open = False  # a page tab (Settings / Images) is showing instead of a mode
        self.page = None  # "settings" | "images" | "cards" while settings_open
        self.settings_canvas = None
        self.settings_fields = []
        self.settings_items = []
        self.settings_search_text = ""
        self.key_capture_widget = None
        self.key_capture_var = None
        self.settings_save_btn = None
        self.settings_saved_state = None
        self.settings_show_all = False
        self.image_step = 0  # Images tab: the step being shown
        self.busy_capturing = False  # Images tab: a capture or test countdown is running

        root.title("ACX Tool")
        root.configure(bg=C["bg"])
        root.geometry(DEFAULT_WINDOW_GEOMETRY)
        root.minsize(520, 440)
        root.attributes("-topmost", bool(load_config().get("always_on_top", True)))
        root.protocol("WM_DELETE_WINDOW", self._on_close)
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
        config = load_config()
        self._sync_hotkeys(config)
        self._sync_monitor(config)
        self.root.after(100, self.tick)
        _restore_saved_window(root)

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
        profile_group = tk.Frame(
            box, bg=C["field"], highlightthickness=1, highlightbackground=C["border"], padx=6, pady=3
        )
        profile_group.pack(side="left")
        tk.Label(profile_group, text="Profile", bg=C["field"], fg=C["muted"], font=f(10, "bold")).pack(
            side="left", padx=(0, 6)
        )
        self.profile_var = tk.StringVar(value=active_profile() or NO_PROFILE)
        self.profile_box = ttk.Combobox(profile_group, textvariable=self.profile_var, state="readonly", width=14,
                                        style="Dark.TCombobox", font=f(10), postcommand=self._list_profiles)
        self.profile_box.pack(side="left")
        self.profile_box.bind("<<ComboboxSelected>>", lambda e: self._pick_profile())
        self.new_profile_btn = FlatButton(profile_group, "+ New", self._new_profile, C["field"], C["border"],
                                          fg=C["text"], size=10, padx=10, pady=5)
        self.new_profile_btn.pack(side="left", padx=(6, 0))
        self.monitor_btn = FlatButton(box, "Monitor: Off", self._toggle_monitor, C["field"], C["border"],
                                      fg=C["text"], size=10, padx=10, pady=5)
        self.monitor_btn.pack(side="left", padx=(6, 0))
        self.pin_btn = FlatButton(box, "📌", self._toggle_always_on_top, C["field"], C["border"], fg=C["text"],
                                  size=10, padx=8, pady=5)
        self.pin_btn.pack(side="left", padx=(6, 0))
        self._sync_always_on_top()
        self._sync_monitor_button(load_config())
        self._list_profiles()

    def _update_pin_button(self, pinned):
        if getattr(self, "pin_btn", None) is None:
            return
        if pinned:
            self.pin_btn.set_colours(C["accent"], C["accent_hi"], "#ffffff")
        else:
            self.pin_btn.set_colours(C["field"], C["border"], C["muted"])

    def _sync_always_on_top(self, config=None):
        pinned = bool((config if config is not None else load_config()).get("always_on_top", True))
        try:
            self.root.attributes("-topmost", pinned)
        except tk.TclError:
            pass
        self._update_pin_button(pinned)

    def _toggle_always_on_top(self):
        new = load_config()
        pinned = not bool(new.get("always_on_top", True))
        new["always_on_top"] = pinned
        try:
            webhook = new.pop("monitor", None)
            out = save_config(new)
            webhook_out = save_webhook_config(webhook) if webhook is not None else out
        except Exception as e:
            self.log(f"Couldn't save always-on-top: {e}", tag="bad")
            return
        try:
            self.root.attributes("-topmost", pinned)
        except tk.TclError as e:
            self._update_pin_button(pinned)
            self.log(f"Saved always-on-top, but couldn't apply it: {e}", tag="bad")
            return
        self._update_pin_button(pinned)
        self.log(f"Always on top {'on' if pinned else 'off'} (saved to {out.relative_to(ROOT).as_posix()})", tag="good")
        if self.settings_open and self.page == "settings":
            self._build_settings()

    def _sync_monitor_button(self, config=None):
        enabled = bool((config if config is not None else load_config()).get("monitor", {}).get("enabled", False))
        if getattr(self, "monitor_btn", None) is None:
            return
        if enabled:
            self.monitor_btn.set_colours(C["green"], C["green_hi"], "#101219")
            self.monitor_btn.config(text="Monitor: On")
        else:
            self.monitor_btn.set_colours(C["field"], C["border"], C["muted"])
            self.monitor_btn.config(text="Monitor: Off")

    def _stop_monitor(self):
        stop_event = getattr(self, "monitor_stop_event", None)
        if stop_event is not None:
            stop_event.set()
        self.monitor_thread = None
        self.monitor_stop_event = None

    def _start_monitor(self, config=None):
        if getattr(self, "monitor_thread", None) is not None and self.monitor_thread.is_alive():
            return
        config = config if config is not None else load_config()
        settings = config.get("monitor", {})
        if not settings.get("enabled", False):
            return
        self.monitor_stop_event = threading.Event()
        monitor = RobloxMonitor(
            settings,
            log_callback=self.log,
            stop_event=self.monitor_stop_event,
        )
        self.monitor_thread = threading.Thread(target=monitor.run, daemon=True, name="RobloxMonitor")
        self.monitor_thread.start()

    def _sync_monitor(self, config=None):
        config = config if config is not None else load_config()
        enabled = bool(config.get("monitor", {}).get("enabled", False))
        self._sync_monitor_button(config)
        if enabled:
            self._stop_monitor()
            self._start_monitor(config)
        else:
            self._stop_monitor()

    def _toggle_monitor(self):
        config = load_config()
        monitor = config.setdefault("monitor", {})
        enabled = not bool(monitor.get("enabled", False))
        monitor["enabled"] = enabled
        try:
            out = save_webhook_config(monitor)
        except Exception as exc:
            self.log(f"Couldn't save game monitor setting: {exc}", tag="bad")
            return
        self._sync_monitor(config)
        self.log(
            f"Game monitor {'enabled' if enabled else 'disabled'} "
            f"(saved to {out.relative_to(ROOT).as_posix()})",
            tag="good" if enabled else None,
        )
        if self.settings_open and self.page == "settings":
            self._build_settings()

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
        self._sync_hotkeys(load_config())
        self.log(f"Profile: {made} (new: profiles/{made}/). Add config.json or images/ there for overrides.")
        self._reset_raid_route_for_profile()
        self._refresh_view()

    def _pick_profile(self):
        if self.running():
            return
        name = self.profile_var.get()
        set_profile("" if name == NO_PROFILE else name)
        self.profile_var.set(active_profile() or NO_PROFILE)
        self.log(f"Profile: {active_profile() or 'none (shared files only)'}")
        self._sync_hotkeys(load_config())
        self._reset_raid_route_for_profile()
        self._refresh_view()  # reload the lists, the info line or the settings for this profile

    def _tabs(self):
        bar = tk.Frame(self.root, bg=C["bg"])
        bar.pack(fill="x", padx=18)
        self.tab_widgets = {}
        for mode in self.tab_modes:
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
        for page, text in (("settings", "⚙ Settings"), ("images", "Images"), ("cards", "Cards")):  # right to left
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
        self.controls_row = row
        self.start_btn = FlatButton(row, "▶  Start", self.start, C["accent"], C["accent_hi"])
        self.start_btn.pack(side="left")
        self.stop_btn = FlatButton(row, "■  Stop", self.stop, C["red"], C["red_hi"])
        self.stop_btn.pack(side="left", padx=(8, 0))

        status = tk.Frame(row, bg=C["bg"])
        status.pack(side="right")
        counts = tk.Frame(status, bg=C["bg"])
        counts.pack(side="right", padx=(12, 0))
        self.failed_lbl = tk.Label(counts, text="", bg=C["bg"], fg=C["red"], font=f(10, "bold"))
        self.completed_lbl = tk.Label(counts, text="", bg=C["bg"], fg=C["green"], font=f(10, "bold"))
        self.average_lbl = tk.Label(counts, text="", bg=C["bg"], fg=C["muted"], font=f(9))
        self.completed_lbl.pack(side="left")
        self.status_lbl = tk.Label(status, text="Idle", bg=C["bg"], fg=C["muted"], font=f(10, "bold"))
        self.status_lbl.pack(side="right")
        self.dot = tk.Label(status, text="●", bg=C["bg"], fg=C["faint"], font=f(11))
        self.dot.pack(side="right", padx=(0, 6))

    def _log_area(self):
        head = tk.Frame(self.root, bg=C["bg"])
        head.pack(fill="x", padx=18)
        self.activity_head = head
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

    def _set_controls_visible(self, visible):
        if visible:
            if not self.controls_row.winfo_manager():
                self.controls_row.pack(fill="x", padx=18, pady=(0, 12), before=self.activity_head)
        else:
            self.controls_row.pack_forget()

    def _footer(self):
        config = load_config()
        hotkey = str(config.get("stop_hotkey", "f8")).strip().upper() or "F8"
        pause_hotkey = str(config.get("raid_pause_hotkey", "f9")).strip().upper()
        pause_text = (f"{pause_hotkey} to pause/resume active automation"
                      if pause_hotkey and pause_hotkey != hotkey else "pause shortcut disabled")
        self.hotkey_hint = tk.Label(
            self.root, text=f"Press {hotkey} to stop at any time; {pause_text}",
            bg=C["bg"], fg=C["faint"], font=f(9),
        )
        self.hotkey_hint.pack(pady=(0, 10))

    # ---- tabs & option panel ----------------------------------------------------------
    def _tab_hover(self, mode, on):
        if (mode is not self.current or self.settings_open) and not self.running():
            self.tab_widgets[mode.name][0].config(fg=C["text"] if on else C["muted"])

    def _active_mode(self):
        if self.current is self.raid_mode and self.raid_action == "record":
            return self.record_route_mode
        return self.current

    def select_mode(self, mode):
        if self.running() or self.busy_capturing:
            return
        self._stop_location_pick()
        self._remember_option()
        self._hide_clicks()
        self.current = mode
        self.settings_open, self.page = False, None
        self.settings_canvas = None
        self._set_controls_visible(True)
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
        self._sync_always_on_top()
        self._sync_monitor(load_config())
        if self.settings_open:
            self.open_page(self.page)
        else:
            self.select_mode(self.current)

    def open_page(self, page):
        if self.running() or self.busy_capturing:
            return
        self._stop_location_pick()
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
        self.raid_action_btns = {}
        self.raid_home_menu_btn = None
        self._set_controls_visible(page == "images")
        self.start_btn.set_enabled(False)  # Start runs a mode; pick a mode tab first
        if page == "images":
            for w in self.card.winfo_children():
                w.destroy()
            ImageGuide(self, self.card, C, f, FlatButton)
        elif page == "cards":
            for w in self.card.winfo_children():
                w.destroy()
            CardsTab(self, self.card, C, f, FlatButton)
        else:
            self._build_settings()

    # ---- Settings tab: edit shared/config.json (or the active profile's changes to it) --------
    def _toggle_show_all(self):
        self.settings_show_all = not self.settings_show_all
        self._build_settings()

    def _build_settings(self, msg="", colour=None):
        self._hide_setting_description()
        try:
            with open(ROOT / "shared" / "config_descriptions.json", encoding="utf-8") as descriptions_file:
                self.setting_descriptions = json.load(descriptions_file)
        except (OSError, json.JSONDecodeError) as exc:
            self.setting_descriptions = {}
            self.log(f"Couldn't load settings descriptions: {exc}", tag="warn")
        self.settings_label_font = tkfont.Font(root=self.root, font=f(10))
        self.key_capture_widget = None
        self.key_capture_var = None
        for w in self.card.winfo_children():
            w.destroy()
        inner = tk.Frame(self.card, bg=C["panel"])
        inner.pack(fill="x", padx=16, pady=14)
        top = tk.Frame(inner, bg=C["panel"])
        top.pack(fill="x")
        tk.Label(top, text="Settings", bg=C["panel"], fg=C["text"], font=f(13, "bold")).pack(side="left")
        self.settings_save_btn = FlatButton(
            top, "Save", self._save_settings, C["accent"], C["accent_hi"], size=10, padx=14, pady=5
        )
        self.settings_save_btn.pack(side="right")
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

        search_row = tk.Frame(inner, bg=C["panel"])
        search_row.pack(fill="x", pady=(0, 6))
        tk.Label(search_row, text="Search", bg=C["panel"], fg=C["muted"], font=f(9)).pack(side="left")
        self.settings_search_var = tk.StringVar(value=self.settings_search_text)
        search_entry = tk.Entry(
            search_row, textvariable=self.settings_search_var, bg=C["field"], fg=C["text"],
            insertbackground=C["text"], relief="flat", font=f(10), highlightthickness=1,
            highlightbackground=C["border"], highlightcolor=C["accent"],
        )
        search_entry.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=3)

        area = tk.Frame(inner, bg=C["panel"])
        area.pack(fill="x")
        canvas = tk.Canvas(area, bg=C["panel"], highlightthickness=0, height=238)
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
        self.settings_items = []
        cfg, over = load_config(), overridden_paths()
        self._settings_section(body, cfg, (), over)
        self.settings_saved_state = self._settings_form_state()
        for _, _, var, _ in self.settings_fields:
            var.trace_add("write", self._settings_changed)
        self.settings_search_var.trace_add("write", self._filter_settings)
        self._filter_settings()
        self._update_settings_save_button()

    def _settings_form_state(self):
        return tuple(var.get() for _, _, var, _ in self.settings_fields)

    def _settings_changed(self, *_):
        self._update_settings_save_button()

    def _update_settings_save_button(self):
        if self.settings_save_btn is not None and self.settings_saved_state is not None:
            self.settings_save_btn.set_enabled(self._settings_form_state() != self.settings_saved_state)

    def _settings_section(self, parent, d, path, over):
        """Plain values first, under a heading for this section, then each sub-section."""
        plain = [(k, v) for k, v in d.items() if not (isinstance(v, dict) and v)
                 and path + (k,) not in INTERNAL_SETTINGS
                 and (self.settings_show_all or (
                     path + (k,) not in HIDDEN_SETTINGS
                     and (path + (k,) in COMMON_SETTINGS or path + (k,) in over)
                 ))]
        if plain:
            title = SETTINGS_SECTION_TITLES.get(path, " › ".join(path))
            heading = tk.Label(parent, text=title, bg=C["panel"], fg=C["accent_hi"], font=f(10, "bold"),
                               anchor="w")
            heading.pack(fill="x", pady=(10 if self.settings_fields else 0, 2))
            if not hasattr(self, "settings_items"):
                self.settings_items = []
            self.settings_items.append((path, heading, True, {"fill": "x",
                                                              "pady": (10 if self.settings_fields else 0, 2)}))
            for k, v in plain:
                self._settings_row(parent, path + (k,), v, path + (k,) in over)
        for k, v in d.items():
            if path + (k,) in INTERNAL_SETTINGS:
                continue
            if isinstance(v, dict) and v:
                self._settings_section(parent, v, path + (k,), over)

    def _settings_row(self, parent, path, value, changed):
        row = tk.Frame(parent, bg=C["panel"])
        row.pack(fill="x", pady=2, padx=(0, 6))
        if not hasattr(self, "settings_items"):
            self.settings_items = []
        self.settings_items.append((tuple(path), row, False, {"fill": "x", "pady": 2, "padx": (0, 6)}))
        label = tk.Label(row, text=("● " if changed else "") + path[-1], bg=C["panel"],
                         fg=C["accent_hi"] if changed else C["text"], font=f(10), width=24, anchor="w")
        label.pack(side="left")
        text_width = self.settings_label_font.measure(label.cget("text"))
        label.bind("<Enter>", lambda e, p=tuple(path), w=text_width: self._setting_label_motion(e, p, w))
        label.bind("<Motion>", lambda e, p=tuple(path), w=text_width: self._setting_label_motion(e, p, w))
        label.bind("<Leave>", self._hide_setting_description)
        if isinstance(value, bool):
            var = tk.BooleanVar(value=value)
            widget = tk.Checkbutton(row, variable=var, bg=C["panel"], activebackground=C["panel"],
                                    selectcolor=C["field"], fg=C["text"], highlightthickness=0, bd=0)
            widget.pack(side="left")
        elif tuple(path) in KEYBIND_SETTINGS:
            var = tk.StringVar(value=value if isinstance(value, str) else "")
            widget = tk.Label(
                row, text=self._keybind_label(var.get()), bg=C["field"], fg=C["text"],
                font=f(10), anchor="w", padx=8, cursor="hand2", takefocus=True,
                highlightthickness=1, highlightbackground=C["border"], highlightcolor=C["accent"],
            )
            widget.pack(side="left", fill="x", expand=True, ipady=4)
            widget.bind("<Button-1>", lambda e, v=var, w=widget: self._begin_key_capture(v, w))
            widget.bind("<KeyPress>", lambda e, v=var, w=widget: self._capture_setting_key(e, v, w))
            widget.bind("<FocusOut>", lambda e, v=var, w=widget: self._cancel_key_capture(v, w))
            if value is None:
                clear = tk.Label(row, text="Clear", bg=C["panel"], fg=C["muted"],
                                 font=f(9), cursor="hand2", padx=8)
                clear.pack(side="left")
                clear.bind("<Button-1>", lambda e, v=var, w=widget: self._clear_keybind(v, w))
        else:
            var = tk.StringVar(value=value if isinstance(value, str) else json.dumps(value, ensure_ascii=False))
            widget = tk.Entry(row, textvariable=var, bg=C["field"], fg=C["text"], insertbackground=C["text"],
                              relief="flat", font=f(10), highlightthickness=1, highlightbackground=C["border"],
                              highlightcolor=C["accent"])
            widget.pack(side="left", fill="x", expand=True, ipady=3)
        self.settings_fields.append((path, value, var, widget))

    def _settings_search_matches(self, path, query):
        searchable = [" ".join(path), *path, self._setting_description(path)]
        for depth in range(1, len(path) + 1):
            section_path = path[:depth]
            title = SETTINGS_SECTION_TITLES.get(section_path)
            if title:
                searchable.append(title)
        return query.casefold() in " ".join(searchable).casefold()

    def _filter_settings(self, *_):
        query = self.settings_search_var.get().strip()
        self.settings_search_text = query
        matching_paths = {
            path for path, _, is_section, _ in self.settings_items
            if not is_section and self._settings_search_matches(path, query)
        }
        for _, widget, _, _ in self.settings_items:
            widget.pack_forget()
        for path, widget, is_section, options in self.settings_items:
            visible = (
                any(setting_path[:len(path)] == path for setting_path in matching_paths)
                if is_section else path in matching_paths
            )
            if visible:
                widget.pack(**options)
        canvas = getattr(self, "settings_canvas", None)
        if canvas is not None:
            canvas.yview_moveto(0)

    def _setting_description(self, path):
        description = getattr(self, "setting_descriptions", {})
        for key in path:
            if not isinstance(description, dict):
                return ""
            description = description.get(key, description.get("*"))
        return description if isinstance(description, str) else ""

    def _setting_label_motion(self, event, path, text_width):
        if event.x <= text_width + 4:
            self._show_setting_description(event, path)
        else:
            self._hide_setting_description()

    def _show_setting_description(self, event, path):
        description = self._setting_description(path)
        if not description:
            return
        window = getattr(self, "setting_description_window", None)
        if window is None:
            window = tk.Toplevel(self.root)
            window.withdraw()
            window.transient(self.root)
            window.overrideredirect(True)
            window.configure(bg=C["field"])
            self.setting_description_label = tk.Label(
                window, text="", bg=C["field"], fg=C["text"], font=f(9),
                justify="left", wraplength=280, padx=9, pady=6,
            )
            self.setting_description_label.pack()
            self.setting_description_window = window
        self.setting_description_label.config(text=description)
        window.attributes("-topmost", self.root.attributes("-topmost"))
        window.geometry(f"+{event.x_root + 12}+{event.y_root + 18}")
        window.deiconify()
        window.lift()

    def _hide_setting_description(self, _event=None):
        window = getattr(self, "setting_description_window", None)
        if window is not None:
            window.withdraw()

    @staticmethod
    def _keybind_label(key):
        return key.upper() if key else "Not set (click to bind)"

    def _begin_key_capture(self, var, widget):
        if self.key_capture_widget is not None:
            self._cancel_key_capture(self.key_capture_var, self.key_capture_widget)
        self.key_capture_widget = widget
        self.key_capture_var = var
        widget.config(text="Press a key...", fg=C["accent_hi"], highlightbackground=C["accent"])
        widget.focus_set()
        return "break"

    def _sync_hotkeys(self, config=None):
        config = config if config is not None else load_config()
        old_listener = getattr(self, "hotkey_listener", None)
        if old_listener is not None:
            old_listener.stop()
            old_listener.join(timeout=0.5)
            self.hotkey_listener = None

        stop_key = config.get("stop_hotkey", "f8")
        try:
            stop_spec = _hotkey_spec(stop_key) or _hotkey_spec("f8")
        except ValueError as exc:
            self.log(f"Invalid stop hotkey {stop_key!r}; using F8: {exc}", tag="warn")
            stop_spec = _hotkey_spec("f8")
            stop_key = "f8"

        hotkeys = {stop_spec: lambda: self.events.put("stop")}
        pause_key = config.get("raid_pause_hotkey", "f9")
        pause_spec = None
        if pause_key:
            try:
                pause_spec = _hotkey_spec(pause_key)
            except ValueError as exc:
                self.log(f"Invalid pause hotkey {pause_key!r}; pause shortcut disabled: {exc}", tag="warn")
            else:
                if pause_spec == stop_spec:
                    self.log("Pause hotkey matches the stop hotkey; pause shortcut is disabled.", tag="warn")
                elif pause_spec:
                    hotkeys[pause_spec] = self._request_pause

        try:
            self.hotkey_listener = keyboard.GlobalHotKeys(hotkeys)
            self.hotkey_listener.start()
        except (OSError, RuntimeError, ValueError) as exc:
            self.hotkey_listener = None
            self.log(f"Couldn't start keyboard shortcuts: {exc}", tag="bad")

        hint = getattr(self, "hotkey_hint", None)
        if hint is not None:
            shown_stop = str(stop_key or "f8").upper()
            shown_pause = str(pause_key or "").upper()
            pause_text = (f"{shown_pause} to pause/resume active automation"
                          if shown_pause and pause_spec and pause_spec != stop_spec
                          else "pause shortcut disabled")
            hint.config(text=f"Press {shown_stop} to stop at any time; {pause_text}")

    def _capture_setting_key(self, event, var, widget):
        if self.key_capture_widget is not widget:
            return
        key = KEYSYM_ALIASES.get(event.keysym.lower(), event.keysym.lower())
        var.set(key)
        self.key_capture_widget = None
        self.key_capture_var = None
        widget.config(text=self._keybind_label(key), fg=C["text"], highlightbackground=C["border"])
        return "break"

    def _cancel_key_capture(self, var, widget):
        if self.key_capture_widget is widget:
            self.key_capture_widget = None
            self.key_capture_var = None
            widget.config(text=self._keybind_label(var.get()), fg=C["text"],
                          highlightbackground=C["border"])

    def _clear_keybind(self, var, widget):
        var.set("")
        widget.config(text=self._keybind_label(""), fg=C["text"], highlightbackground=C["border"])
        return "break"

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
        if original is None:
            return text.strip() or None
        return json.loads(text)  # lists and other structured values are entered as JSON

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
        for path, _original, var, widget in self.settings_fields:
            if path not in KEYBIND_SETTINGS:
                continue
            value = var.get()
            if path == ("stop_hotkey",) and not value.strip():
                bad.append(".".join(path))
                widget.config(highlightbackground=C["red"])
                continue
            if value.strip():
                try:
                    _hotkey_spec(value)
                except ValueError:
                    bad.append(".".join(path))
                    widget.config(highlightbackground=C["red"])
        if bad:
            hint = (" Hotkeys must be supported key names; lists use JSON like [\"a\", \"b\"]."
                    if any(tuple(path.split(".")) in KEYBIND_SETTINGS for path in bad)
                    else " Lists use JSON like [\"a\", \"b\"].")
            msg = f"Not saved: {', '.join(bad)} {'isn' if len(bad) == 1 else 'aren'}'t valid.{hint}"
            self.log(msg, tag="warn")
            self.settings_msg.config(text=msg, fg=C["orange"])
            return
        try:
            webhook = new.pop("monitor", None)
            out = save_config(new)
            webhook_out = save_webhook_config(webhook) if webhook is not None else out
        except Exception as e:
            self.log(f"Couldn't save settings: {e}", tag="bad")
            self.settings_msg.config(text=f"Couldn't save settings: {e}", fg=C["red"])
            return
        try:
            pinned = bool(new.get("always_on_top", True))
            self.root.attributes("-topmost", pinned)
            self._update_pin_button(pinned)
        except tk.TclError as e:
            msg = f"Saved settings, but couldn't apply always-on-top: {e}"
            self.log(msg, tag="bad")
            self._build_settings(msg, C["red"])
            return
        destinations = {out.relative_to(ROOT).as_posix()}
        destinations.add(webhook_out.relative_to(ROOT).as_posix())
        msg = (f"✓ Saved to {', '.join(sorted(destinations))}. Always-on-top and hotkeys apply now; "
               "other settings take effect on the next Start.")
        self.log(msg, tag="good")
        self._sync_hotkeys(load_config())
        self._sync_monitor(load_config())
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
        mode = self._active_mode()
        inner = tk.Frame(self.card, bg=C["panel"])
        inner.pack(fill="x", padx=16, pady=14)
        tk.Label(inner, text=mode.name, bg=C["panel"], fg=C["text"], font=f(13, "bold")).pack(anchor="w")
        description = mode.description
        if self.current is self.raid_mode:
            description = {
                "home": "Moves to the saved home position for the selected route.",
                "reset_home": "Captures this location as the route's home position, then returns to it.",
            }.get(self.raid_action, description)
        tk.Label(inner, text=description, bg=C["panel"], fg=C["muted"], font=f(10),
                 wraplength=520, justify="left").pack(anchor="w", pady=(4, 0))
        self.raid_action_btns = {}
        self.raid_home_menu_btn = None
        self.raid_wandering_var = None
        self.raid_wandering_checkbutton = None
        self.raid_wandering_enabled = True
        if self.current is self.raid_mode:
            row = tk.Frame(inner, bg=C["panel"])
            row.pack(fill="x", pady=(12, 0))
            tk.Label(row, text="Task", bg=C["panel"], fg=C["text"], font=f(10, "bold"),
                     width=10, anchor="w").pack(side="left")
            seg = tk.Frame(row, bg=C["field"], highlightthickness=1, highlightbackground=C["border"])
            seg.pack(side="left")
            for value, label in (("play", "Run Raid"), ("record", "Record Route")):
                button = tk.Label(seg, text=label, font=f(10, "bold"), padx=12, pady=5, cursor="hand2")
                button.pack(side="left")
                button.bind("<Button-1>", lambda e, v=value: self._set_raid_action(v))
                on = value == self.raid_action
                button.config(bg=C["accent"] if on else C["field"], fg="#ffffff" if on else C["muted"])
                self.raid_action_btns[value] = button
            self.raid_home_menu_btn = tk.Label(
                seg, text="▾", font=f(10, "bold"), padx=12, pady=5, cursor="hand2",
                bg=C["accent"] if self.raid_action in ("home", "reset_home") else C["field"],
                fg="#ffffff" if self.raid_action in ("home", "reset_home") else C["muted"],
            )
            self.raid_home_menu_btn.pack(side="left")
            home_menu = tk.Menu(
                self.raid_home_menu_btn, tearoff=False, bg=C["field"], fg=C["text"],
                activebackground=C["accent"], activeforeground="#ffffff",
            )
            for value, label in (("home", "Perform Homing"), ("reset_home", "Reset Home")):
                marker = "✓ " if value == self.raid_action else ""
                home_menu.add_command(
                    label=marker + label,
                    command=lambda v=value: self.root.after_idle(self._set_raid_action, v),
                )
            self.raid_home_menu_btn.bind(
                "<Button-1>", lambda e, menu=home_menu: self._show_raid_home_menu(e, menu)
            )
            self.raid_action_btns["home_menu"] = self.raid_home_menu_btn
            if self.raid_action == "record":
                home_row = tk.Frame(inner, bg=C["panel"])
                home_row.pack(fill="x", pady=(10, 0))
                tk.Label(home_row, text="Starting position", bg=C["panel"], fg=C["text"],
                         font=f(10, "bold"), width=14, anchor="w").pack(side="left")
                self.record_home_var = tk.BooleanVar(value=self.record_use_home)
                tk.Checkbutton(
                    home_row, text="Use and record a home position",
                    variable=self.record_home_var,
                    command=lambda: setattr(self, "record_use_home", bool(self.record_home_var.get())),
                    bg=C["panel"], activebackground=C["panel"], fg=C["text"],
                    selectcolor=C["field"], highlightthickness=0, bd=0,
                ).pack(side="left")
            elif self.raid_action == "play":
                fight_settings = load_config().get("raid", {}).get("fight", {})
                self.raid_wandering_enabled = bool(fight_settings.get("wander_when_stalled", True))
                self.raid_wandering_var = tk.BooleanVar(value=self.raid_wandering_enabled)
                wander_row = tk.Frame(inner, bg=C["panel"])
                wander_row.pack(fill="x", pady=(10, 0))
                self.raid_wandering_checkbutton = tk.Checkbutton(
                    wander_row, text="Wander to search when enemies stall",
                    variable=self.raid_wandering_var,
                    command=self._save_raid_wandering_setting,
                    bg=C["panel"], activebackground=C["panel"], fg=C["text"],
                    selectcolor=C["field"], highlightthickness=0, bd=0,
                )
                self.raid_wandering_checkbutton.pack(side="left")
        try:
            extra = ("" if mode.name == "Mob Farm" and self.farm_type == TIMED
                     else mode().info(load_config()))
        except Exception:
            extra = ""
        self.autoclicker_info_label = None
        if extra:
            self.autoclicker_info_label = tk.Label(
                inner, text=extra, bg=C["panel"], fg=C["faint"], font=f(9)
            )
            self.autoclicker_info_label.pack(anchor="w", pady=(6, 0))
        self.autoclicker_message = None
        self.autoclicker_message_visible = False
        self.autoclicker_pick_btn = None
        self.autoclicker_save_btn = None
        self.autoclicker_saved_state = None
        self.autoclicker_location_label = None
        self.autoclicker_show_widget = None
        if mode.name == "Auto-clicker":
            self._build_autoclicker_controls(inner)

        self.option_var = tk.StringVar(value=self._initial_option_value(mode))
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
                editable = mode.name == "Record Route"
                self.option_widget = ttk.Combobox(row, textvariable=self.option_var,
                                                  state="normal" if editable else "readonly",
                                                  style="Dark.TCombobox", font=f(10))
                self.option_widget.pack(side="left", fill="x", expand=True)
                refresh = FlatButton(row, "↻", self._load_options, C["field"], C["border"], fg=C["text"],
                                     size=11, padx=10, pady=4)
                refresh.pack(side="left", padx=(6, 0))
                self._load_options()
                if mode.name == "Raid":
                    self.option_widget.bind("<<ComboboxSelected>>", self._raid_route_selected)
                if mode.option_kind == "farms":
                    self.option_widget.bind("<<ComboboxSelected>>", lambda e: self._refresh_clicks())
                    self.clicks_btn = FlatButton(row, "◎ Show clicks", self._toggle_clicks, C["field"],
                                                 C["border"], fg=C["text"], size=10, padx=10, pady=5)
                    self.clicks_btn.pack(side="left", padx=(6, 0))
        self._set_action(self.action_var.get())
        if mode.name == "Mob Farm":
            self._set_farm_type(self.farm_type_var.get(), refresh=False)

    def _build_autoclicker_controls(self, parent):
        settings = load_config().get("afk", {})
        self.autoclicker_rate_var = tk.StringVar(value=str(settings.get("rate_value", 1)))
        unit = settings.get("rate_unit", "cps")
        if unit not in ("cps", "ms"):
            unit = "cps"
        self._last_autoclicker_rate_unit = unit
        self.autoclicker_unit_var = tk.StringVar(
            value="Interval (ms)" if unit == "ms" else "Clicks per second"
        )
        self.autoclicker_target_var = tk.StringVar(value=settings.get("location_mode", "cursor"))
        raw_position = settings.get("location")
        self.autoclicker_position = None
        if isinstance(raw_position, (list, tuple)) and len(raw_position) == 2:
            try:
                coordinates = tuple(float(v) for v in raw_position)
                if all(math.isfinite(v) for v in coordinates):
                    self.autoclicker_position = tuple(round(v) for v in coordinates)
            except (OverflowError, TypeError, ValueError):
                pass
        if self.autoclicker_target_var.get() not in ("cursor", "fixed"):
            self.autoclicker_target_var.set("cursor")
        self.autoclicker_show_var = tk.BooleanVar(value=bool(settings.get("show_location", False)))

        rate_row = tk.Frame(parent, bg=C["panel"])
        rate_row.pack(fill="x", pady=(12, 0))
        tk.Label(rate_row, text="Click rate", bg=C["panel"], fg=C["text"], font=f(10, "bold"),
                 width=12, anchor="w").pack(side="left")
        rate_entry = tk.Entry(rate_row, textvariable=self.autoclicker_rate_var, width=10, bg=C["field"],
                              fg=C["text"], insertbackground=C["text"], relief="flat", font=f(10),
                              highlightthickness=1, highlightbackground=C["border"],
                              highlightcolor=C["accent"])
        rate_entry.pack(side="left", ipady=5)
        rate_entry.bind("<FocusOut>", self._normalize_autoclicker_rate_input)
        rate_unit_widget = ttk.Combobox(
            rate_row, textvariable=self.autoclicker_unit_var, state="readonly",
            values=("Clicks per second", "Interval (ms)"), style="Dark.TCombobox",
            font=f(10), width=23
        )
        rate_unit_widget.pack(side="left", padx=(8, 0))
        rate_unit_widget.bind("<<ComboboxSelected>>", self._convert_autoclicker_rate)

        target_row = tk.Frame(parent, bg=C["panel"])
        target_row.pack(fill="x", pady=(10, 0))
        tk.Label(target_row, text="Click at", bg=C["panel"], fg=C["text"], font=f(10, "bold"),
                 width=12, anchor="w").pack(side="left")
        for label, value in (("Current mouse position", "cursor"), ("Picked location", "fixed")):
            tk.Radiobutton(target_row, text=label, variable=self.autoclicker_target_var, value=value,
                           command=self._update_autoclicker_location_controls, bg=C["panel"],
                           activebackground=C["panel"], fg=C["text"], selectcolor=C["field"],
                           highlightthickness=0, bd=0).pack(side="left", padx=(0, 10))

        location_row = tk.Frame(parent, bg=C["panel"])
        location_row.pack(fill="x", pady=(8, 0))
        tk.Label(location_row, text="Location", bg=C["panel"], fg=C["muted"], font=f(9),
                 width=12, anchor="w").pack(side="left")
        self.autoclicker_location_label = tk.Label(
            location_row, text="Not set", bg=C["panel"], fg=C["text"], font=f(9), anchor="w"
        )
        self.autoclicker_location_label.pack(side="left")
        self.autoclicker_pick_btn = FlatButton(
            location_row, "Pick location", self._toggle_location_pick,
            C["field"], C["border"], fg=C["text"], size=9, padx=10, pady=4
        )
        self.autoclicker_pick_btn.pack(side="left", padx=(8, 0))
        self.autoclicker_show_widget = tk.Checkbutton(
            location_row, text="Show location", variable=self.autoclicker_show_var,
            command=self._toggle_autoclicker_marker, bg=C["panel"], activebackground=C["panel"],
            fg=C["text"], selectcolor=C["field"], highlightthickness=0, bd=0
        )
        self.autoclicker_show_widget.pack(side="left", padx=(8, 0))

        footer = tk.Frame(parent, bg=C["panel"])
        footer.pack(fill="x", pady=(8, 0))
        self.autoclicker_save_btn = FlatButton(
            footer, "Save", self._save_autoclicker_settings, C["accent"], C["accent_hi"],
            size=11, padx=18, pady=8
        )
        self.autoclicker_save_btn.pack(fill="x", padx=40)
        self.autoclicker_message = tk.Label(parent, text="", bg=C["panel"], fg=C["muted"],
                                            font=f(9), anchor="w")
        self.autoclicker_message_visible = False
        self.autoclicker_saved_state = self._autoclicker_form_state()
        for var in (self.autoclicker_rate_var, self.autoclicker_unit_var,
                    self.autoclicker_target_var, self.autoclicker_show_var):
            var.trace_add("write", self._autoclicker_settings_changed)
        self._update_autoclicker_save_button()
        self._update_autoclicker_location_controls()

    def _autoclicker_form_state(self):
        return (
            self.autoclicker_rate_var.get(),
            self.autoclicker_unit_var.get(),
            self.autoclicker_target_var.get(),
            self.autoclicker_position,
            self.autoclicker_show_var.get(),
        )

    def _autoclicker_settings_changed(self, *_):
        self._update_autoclicker_save_button()

    def _update_autoclicker_save_button(self):
        if self.autoclicker_save_btn is not None and self.autoclicker_saved_state is not None:
            self.autoclicker_save_btn.set_enabled(
                self._autoclicker_form_state() != self.autoclicker_saved_state
            )

    def _show_autoclicker_message(self, text, colour):
        if self.autoclicker_message is None:
            return
        self.autoclicker_message.config(text=text, fg=colour)
        if not getattr(self, "autoclicker_message_visible", False):
            self.autoclicker_message.pack(fill="x", pady=(3, 0))
            self.autoclicker_message_visible = True

    def _selected_autoclicker_rate_unit(self):
        return "ms" if self.autoclicker_unit_var.get() == "Interval (ms)" else "cps"

    def _normalize_autoclicker_rate_input(self, event=None):
        unit = self._selected_autoclicker_rate_unit()
        try:
            value = normalize_click_rate(self.autoclicker_rate_var.get().strip(), unit)
        except ValueError:
            return
        self.autoclicker_rate_var.set(f"{value:.12g}")

    def _convert_autoclicker_rate(self, event=None):
        old_unit = self._last_autoclicker_rate_unit
        new_unit = self._selected_autoclicker_rate_unit()
        if old_unit == new_unit:
            return
        try:
            old_value = normalize_click_rate(self.autoclicker_rate_var.get().strip(), old_unit)
            interval_ms = old_value if old_unit == "ms" else 1000 / old_value
            new_value = interval_ms if new_unit == "ms" else 1000 / interval_ms
            new_value = normalize_click_rate(new_value, new_unit)
            self.autoclicker_rate_var.set(f"{new_value:.12g}")
        except ValueError as exc:
            self.autoclicker_unit_var.set(
                "Interval (ms)" if old_unit == "ms" else "Clicks per second"
            )
            self._show_autoclicker_message(f"Can't convert invalid click rate: {exc}", C["red"])
            return
        self._last_autoclicker_rate_unit = new_unit
        self._show_autoclicker_message("Rate converted; save to keep the change.", C["muted"])

    def _update_autoclicker_location_controls(self):
        if self.autoclicker_location_label is None:
            return
        position = self.autoclicker_position
        fixed = self.autoclicker_target_var.get() == "fixed"
        self.autoclicker_location_label.config(
            text=f"{position[0]}, {position[1]}" if position else "Not set",
            fg=C["text"] if fixed else C["faint"]
        )
        if not fixed and self.location_listener is not None:
            self._stop_location_pick()
        if self.autoclicker_pick_btn is not None:
            self.autoclicker_pick_btn.set_enabled(fixed)
            self.autoclicker_pick_btn.config(
                text="Cancel pick" if fixed and self.location_listener is not None else "Pick location"
            )
        has_position = position is not None
        if self.autoclicker_show_widget is not None:
            self.autoclicker_show_widget.config(state="normal" if fixed and has_position else "disabled")
        if not fixed or not has_position or not self.autoclicker_show_var.get():
            self.overlay.hide()
        else:
            self.overlay.show([(position[0], position[1], "")])

    def _toggle_autoclicker_marker(self):
        if (self.autoclicker_show_var.get()
                and (self.autoclicker_target_var.get() != "fixed" or self.autoclicker_position is None)):
            self.autoclicker_show_var.set(False)
            self.log("Pick a location before showing its marker.", tag="warn")
        self._update_autoclicker_location_controls()

    def _toggle_location_pick(self):
        if self.running():
            self.log("Stop the auto-clicker before picking a location.", tag="warn")
            return
        if self.location_listener is not None:
            self._stop_location_pick()
            return

        self._show_autoclicker_message(
            "Click the desired screen location; click this button again to cancel.", C["orange"]
        )

        def on_click(x, y, button, pressed):
            if pressed and button == mouse.Button.left:
                self.events.put(("autoclicker_location", (x, y)))
                return False

        try:
            self.location_listener = mouse.Listener(on_click=on_click)
            self.location_listener.start()
        except (OSError, RuntimeError) as exc:
            self.location_listener = None
            msg = f"Couldn't start location picker: {exc}"
            self.log(msg, tag="bad")
            self._show_autoclicker_message(msg, C["red"])
            return
        if self.autoclicker_pick_btn is not None:
            self.autoclicker_pick_btn.config(text="Cancel pick")

    def _stop_location_pick(self):
        listener, self.location_listener = self.location_listener, None
        if listener is not None:
            listener.stop()
            if self.autoclicker_pick_btn is not None:
                self.autoclicker_pick_btn.config(text="Pick location")

    def _set_autoclicker_location(self, x, y):
        self.location_listener = None
        if self.current.name != "Auto-clicker":
            return
        self.autoclicker_position = (round(x), round(y))
        self.autoclicker_target_var.set("fixed")
        self._update_autoclicker_location_controls()
        if self.autoclicker_pick_btn is not None:
            self.autoclicker_pick_btn.config(text="Pick location")
        self._show_autoclicker_message(
            f"Selected {self.autoclicker_position[0]}, {self.autoclicker_position[1]}. Save to keep it.",
            C["green"],
        )
        self._update_autoclicker_save_button()

    def _save_autoclicker_settings(self):
        if self.running():
            msg = "Stop the auto-clicker before saving setting changes."
            self.log(msg, tag="warn")
            self._show_autoclicker_message(msg, C["orange"])
            return False
        try:
            unit = self._selected_autoclicker_rate_unit()
            value = normalize_click_rate(self.autoclicker_rate_var.get().strip(), unit)
            self.autoclicker_rate_var.set(f"{value:.12g}")
        except (TypeError, ValueError) as exc:
            msg = f"Invalid click rate: {exc}"
            self.log(msg, tag="warn")
            self._show_autoclicker_message(msg, C["red"])
            return False

        location_mode = self.autoclicker_target_var.get()
        if location_mode == "fixed" and self.autoclicker_position is None:
            msg = "Pick a screen location before selecting Picked location."
            self.log(msg, tag="warn")
            self._show_autoclicker_message(msg, C["red"])
            return False

        config = load_config()
        settings = config.setdefault("afk", {})
        settings.update({
            "rate_unit": unit,
            "rate_value": value,
            "location_mode": location_mode,
            "location": list(self.autoclicker_position) if self.autoclicker_position else None,
            "show_location": bool(self.autoclicker_show_var.get()),
        })
        try:
            out = save_config(config)
        except Exception as exc:
            msg = f"Couldn't save auto-clicker settings: {exc}"
            self.log(msg, tag="bad")
            self._show_autoclicker_message(msg, C["red"])
            return False
        msg = f"Saved auto-clicker settings to {out.relative_to(ROOT).as_posix()}."
        self.log(msg, tag="good")
        self._show_autoclicker_message(msg, C["green"])
        if self.autoclicker_info_label is not None:
            self.autoclicker_info_label.config(text=MODES["Auto-clicker"]().info(load_config()))
        self._update_autoclicker_location_controls()
        self.autoclicker_saved_state = self._autoclicker_form_state()
        self._update_autoclicker_save_button()
        return True

    def _set_action(self, action):
        """Play/Record switch (only on tabs that have one)."""
        if self.running() or not self.action_btns:
            return
        self.action_var.set(action)
        mode = self._active_mode()
        self.action_values[mode.name] = action
        for a, b in self.action_btns.items():
            on = a == action
            b.config(bg=C["accent"] if on else C["field"], fg="#ffffff" if on else C["muted"])
        if mode.option_kind == "farms" and self.option_widget is not None:
            recording = action == "Record"
            # Record: type a new name (or pick one to replace). Play: pick from the list.
            self.option_widget.config(state="normal" if recording else "readonly")
            self.option_label.config(text="New name" if recording else (mode.option_label or "Option"))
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
        if self.clicks_btn is not None and not self.clicks_btn.winfo_manager():
            self.clicks_btn.pack(side="left", padx=(6, 0))
        if refresh:
            self._load_options()

    def _set_raid_action(self, action):
        if (self.running() or self.current is not self.raid_mode
                or action not in ("play", "record", "home", "reset_home")):
            return
        if action == self.raid_action:
            return
        self._remember_option()
        self._hide_clicks()
        self.raid_action = action
        self._build_card()

    def _save_raid_wandering_setting(self):
        enabled = bool(self.raid_wandering_var.get())
        if enabled == self.raid_wandering_enabled:
            return
        try:
            config = load_config()
            config.setdefault("raid", {}).setdefault("fight", {})["wander_when_stalled"] = enabled
            config.pop("monitor", None)
            save_config(config)
        except (OSError, ValueError) as exc:
            self.log(f"Couldn't save Raid wandering setting: {exc}", tag="bad")
            self.raid_wandering_var.set(self.raid_wandering_enabled)
            return
        self.raid_wandering_enabled = enabled

    @staticmethod
    def _show_raid_home_menu(event, menu):
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    # ---- Mob Farm placement helper: red circles where the recording clicks -------------------
    def _toggle_clicks(self):
        if self.overlay.visible:
            self._hide_clicks()
        else:
            self._show_clicks()

    def _show_clicks(self):
        name = self.option_var.get().strip()
        if self.current.name != "Mob Farm":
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
        mode = self._active_mode()
        kind = mode.option_kind
        if kind not in ("routes", "farms") or not isinstance(self.option_widget, ttk.Combobox):
            return
        if mode.name == "Mob Farm":
            names = farm_names(self.farm_type)
        elif mode.name == "Record Route":
            names = profile_route_names()
        else:
            names = route_names()
        self.option_widget["values"] = names
        recording = mode.actions and self.action_var.get() == "Record"
        if not recording and self.option_var.get() not in names:
            self.option_var.set(names[0] if names else "")
        if not names and kind == "routes":
            self.log("No recorded routes yet: switch the Raid task to Record Route first.")

    def _initial_option_value(self, mode):
        value = self.option_values.get(mode.name, "")
        if mode is self.raid_mode and active_profile():
            selected = load_config().get(SELECTED_RAID_ROUTE)
            if isinstance(selected, str):
                return selected
        return value

    def _reset_raid_route_for_profile(self):
        self.option_values.pop(self.raid_mode.name, None)
        if self.current is self.raid_mode and self.raid_action != "record":
            self.option_var.set("")

    def _raid_route_selected(self, _event=None):
        self._remember_option()
        self._save_selected_raid_route()

    def _save_selected_raid_route(self):
        if self.current is not self.raid_mode or self.raid_action == "record":
            return
        route = self.option_var.get().strip()
        if not route or not active_profile():
            return
        try:
            config = load_config()
            if config.get(SELECTED_RAID_ROUTE) == route:
                return
            config[SELECTED_RAID_ROUTE] = route
            config.pop("monitor", None)
            save_config(config)
        except (OSError, ValueError) as exc:
            self.log(f"Couldn't save selected Raid route: {exc}", tag="bad")

    def _remember_option(self):
        if getattr(self, "option_var", None) is not None:
            self.option_values[self._active_mode().name] = self.option_var.get()

    # ---- run / stop -----------------------------------------------------------------------
    def running(self):
        return self.worker is not None

    def start(self):
        if self.running() or self.settings_open:
            return
        mode_cls = self._active_mode()
        if mode_cls.name == "Auto-clicker":
            self._stop_location_pick()
            if not self._save_autoclicker_settings():
                return
        option = self.option_var.get().strip() if self.option_widget is not None else ""
        if mode_cls.option_kind == "routes" and not option:
            if mode_cls.name == "Record Route":
                self.log("Choose an existing route or enter a new route name first.", tag="warn")
            else:
                self.log("Pick a route first (or switch the Raid task to Record Route).", tag="warn")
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
        if self.current is self.raid_mode and self.raid_action == "reset_home" and not active_profile():
            self.log("Select a profile before using Reset Home.", tag="warn")
            return
        action = self.action_var.get() if mode_cls.actions else ""
        if mode_cls is self.raid_mode:
            action = self.raid_action
        if mode_cls.option_kind == "farms":
            farm_type = self.farm_type if mode_cls.name == "Mob Farm" else TARGETED
            farm_name = safe_name(option)
            if action == "Record" and not farm_name:
                self.log("Type a name for the new recording first.", tag="warn")
                return
            if action == "Record" and (save_dir("farms") / farm_type / f"{farm_name}.json").exists():
                self.log(f"'{farm_name}' already exists - it will be replaced when you press F8.", tag="warn")
            if action == "Play" and not option:
                self.log("Pick a recording first (switch to Record to make one).", tag="warn")
                return
        self._remember_option()
        if mode_cls is self.raid_mode:
            self._save_selected_raid_route()
        if mode_cls.name != "Auto-clicker":
            self._hide_clicks()
        try:
            cfg = load_config()
        except Exception as e:
            self.log(f"Couldn't load config.json: {e}", tag="bad")
            return
        self.ctx = Context(cfg, self.log, option)  # config is re-read every start
        ctx = self.ctx
        x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
        ctx.excluded_click_region = (x, y, self.root.winfo_width(), self.root.winfo_height())
        ctx.action = action
        ctx.record_use_home = self.record_use_home
        ctx.farm_type = self.farm_type if mode_cls.name == "Mob Farm" else TARGETED
        start_delay = ctx.config.get("start_delay", 5)
        self.completed_lbl.config(text="")
        self.failed_lbl.config(text="")
        self.average_lbl.config(text="")
        self.failed_lbl.pack_forget()
        self.average_lbl.pack_forget()
        self._set_running_ui(True)
        self.countdown_until = time.time() + start_delay
        self.log(f"Starting {mode_cls.name}" + (f" {action.lower()}" if action else "") +
                 (f" ({option})" if option else "") +
                 f" in {start_delay:g}s - click into Roblox now")

        def work():
            mode = None
            try:
                if ctx.sleep(start_delay, exact=True):
                    self.countdown_until = None
                    mode = mode_cls()
                    mode.run(ctx)
            except Exception as e:
                self.log(f"Stopped: {type(e).__name__}: {e}", tag="bad")
                if mode is not None and mode_cls is self.raid_mode and action == "play" and not ctx.stopped:
                    mode.stop_reason = f"Automation error ({type(e).__name__})."
                if ctx is not None:
                    try:
                        for line in traceback.format_exc().rstrip().splitlines():
                            ctx.log(f"Traceback: {line}")
                    except OSError as log_error:
                        self.log(f"Couldn't write exception traceback to the activity log: {log_error}", tag="bad")
            finally:
                if (
                    mode is not None
                    and mode_cls is self.raid_mode
                    and action == "play"
                    and self._should_notify_raid_stop(ctx, mode)
                ):
                    self._send_raid_stop_notification(ctx, mode)

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    def stop(self):
        if self.ctx and self.running():
            self.ctx.stop()
            self._set_status("Stopping…", C["orange"])

    def _request_pause(self):
        ctx = self.ctx
        if ctx is None or not self.running() or ctx.stopped:
            return
        mode = self._active_mode()
        if mode is self.raid_mode:
            if self.raid_action != "play":
                return
        elif mode.name == "Mob Farm":
            if getattr(ctx, "action", "") != "Play":
                return
        elif mode.name != "Auto-clicker":
            return
        self.events.put(("pause", ctx, ctx.toggle_pause(), mode.name))

    @staticmethod
    def _should_notify_raid_stop(ctx, mode):
        return not ctx.stopped and bool(getattr(mode, "stop_reason", None))

    @staticmethod
    def _send_raid_stop_notification(ctx, mode):
        settings = ctx.config.get("monitor", {})
        webhook = settings.get("discord_webhook", "")
        user_id = settings.get("discord_user_id", "")
        if not webhook or not user_id:
            ctx.log("Raid stop notification skipped: configure Discord User ID and Webhook in Settings.")
            return

        message = (
            f"Raid mode stopped because {mode.stop_reason}\n"
            f"Raids completed: {getattr(mode, 'raids', 0)}; "
            f"raids failed: {getattr(mode, 'failed_raids', 0)}."
        )
        try:
            send_discord(webhook, user_id, message, username="ACX-Tool")
        except urllib.error.HTTPError as error:
            ctx.log(f"Raid stop notification failed: Discord returned HTTP {error.code}.")
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            ctx.log(f"Raid stop notification failed: {type(error).__name__}.")
        except ValueError as error:
            ctx.log(f"Raid stop notification failed: {error}")
        else:
            ctx.log("Raid stop notification sent to Discord.")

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
        if getattr(self, "raid_wandering_checkbutton", None) is not None:
            self.raid_wandering_checkbutton.config(state="disabled" if on else "normal")
        for name, (lbl, _) in self.tab_widgets.items():
            lbl.config(cursor="arrow" if on else "hand2")
            if name != self.current.name:
                lbl.config(fg=C["faint"] if on else C["muted"])
        for b in self.action_btns.values():
            b.config(cursor="arrow" if on else "hand2")
        for b in self.raid_action_btns.values():
            b.config(cursor="arrow" if on else "hand2")
        if self.clicks_btn is not None:
            self.clicks_btn.set_enabled(not on)
        if self.autoclicker_pick_btn is not None:
            self.autoclicker_pick_btn.set_enabled(not on)
        if self.option_widget is not None:
            if on:
                self.option_widget.config(state="disabled")
            elif isinstance(self.option_widget, ttk.Combobox):
                mode = self._active_mode()
                editable = mode.name == "Record Route" or (
                    mode.option_kind == "farms" and self.action_var.get() == "Record"
                )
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
            if "failed raid" in low:
                tag = "bad"
            elif any(k in low for k in ("raids completed", "confirmed retry", "saved ", "loop ")):
                tag = "good"
            elif any(k in low for k in ("stopped:", "error", "gave up", "couldn't")):
                tag = "bad"
            elif any(k in low for k in ("didn't register", "warning", "timed out", "not found", "searching")):
                tag = "warn"
        self.text.config(state="normal")
        self.text.insert("end", stamp + "  ", "time")
        self.text.insert("end", msg + "\n", tag or ())
        idx = self.text.index("end-1c")
        if isinstance(idx, str) and int(idx.split(".")[0]) > 1000:
            self.text.delete("1.0", "end-1000l")
        self.text.see("end")
        self.text.config(state="disabled")
        loop = re.search(r"Loop (\d+) done", msg)
        if loop:
            self.completed_lbl.config(
                text=f"✓ {loop.group(1)} loop{'s' if loop.group(1) != '1' else ''}"
            )
        done = re.search(r"Raids completed: (\d+); raids failed: (\d+)", msg)
        if done:
            completed, failed = done.groups()
            self.completed_lbl.config(text=f"✓ {completed} completed")
            if int(failed) > 0:
                self.failed_lbl.config(text=f"✗ {failed} failed")
                if not self.failed_lbl.winfo_manager():
                    self.failed_lbl.pack(side="left", padx=(8, 0))
            else:
                self.failed_lbl.config(text="")
                self.failed_lbl.pack_forget()
        average = re.search(r"Average completed raid time: (\d+:\d{2}(?::\d{2})?)", msg)
        if average:
            self.average_lbl.config(text=f"Avg {average.group(1)}")
            if not self.average_lbl.winfo_manager():
                self.average_lbl.pack(side="left", padx=(8, 0))

    def _clear_log(self):
        self.text.config(state="normal")
        self.text.delete("1.0", "end")
        self.text.config(state="disabled")

    # ---- main loop ----------------------------------------------------------------------------
    def tick(self):
        while not self.events.empty():
            event = self.events.get()
            if event == "stop":
                self.stop()
            elif isinstance(event, tuple) and event[0] == "pause":
                _, ctx, result, mode_name = event
                message = {
                    "queued": (
                        f"{mode_name} pause queued; it will pause before Next Stage or Retry."
                        if mode_name == "Raid"
                        else f"{mode_name} pause queued; it will pause at a safe point."
                    ),
                    "cancelled": f"Queued {mode_name} pause cancelled.",
                    "resume": f"{mode_name} resume requested.",
                }[result]
                ctx.log(message)
            elif isinstance(event, tuple) and event[0] == "autoclicker_location":
                self._set_autoclicker_location(*event[1])
        while not self.logq.empty():
            self._write(*self.logq.get())
        if self.running():
            if not self.worker.is_alive():
                self.finished()
            elif self.ctx.stopped:
                self._set_status("Stopping…", C["orange"])
            elif getattr(self.ctx, "pause_state", "idle") == "paused":
                self._set_status("Paused (pause hotkey to resume)", C["orange"])
            elif getattr(self.ctx, "pause_state", "idle") == "pending":
                self._set_status("Pause queued", C["orange"])
            elif self.countdown_until:
                left = max(0, int(self.countdown_until - time.time() + 0.99))
                self._set_status(f"Starting in {left}s…", C["orange"])
            else:
                self._set_status(f"Running {self._active_mode().name}", C["green"])
        self.root.after(100, self.tick)

    def _on_close(self):
        self.stop()
        worker = getattr(self, "worker", None)
        if worker is not None and worker.is_alive():
            worker.join(timeout=2)
            if worker.is_alive():
                print("[warn] Automation worker did not stop before the window closed.")
        listener = getattr(self, "hotkey_listener", None)
        if listener is not None:
            listener.stop()
            listener.join(timeout=0.5)
        self._stop_location_pick()
        self._stop_monitor()
        try:
            state = "zoomed" if self.root.state() == "zoomed" else "normal"
            bounds = _current_window_bounds(self.root)
            save_window_geometry(self.root.geometry(), state, bounds)
        except (OSError, ValueError) as exc:
            print(f"[warn] Could not save window geometry: {exc}")
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()

"""Images tab: walks you through capturing your own copy of each template image the tool looks for.

Templates only match at the size they were captured at, so someone with a different screen or game window
size captures their own. Each capture is saved into the active profile (profiles/<name>/images/), and the
shared image in shared/images/ keeps being used for anything you haven't captured.

Capture: get the game showing the thing, press Capture, switch to the game. After a countdown the screen
is frozen full-screen; drag a box around the thing and press Enter.
Test: same countdown, then reports whether the image (yours, or the shared one) is found on screen.
"""

from pathlib import Path
import tkinter as tk
from tkinter import ttk

import numpy as np
import pyautogui
from PIL import Image, ImageTk

from core import ROOT, SHARED_DIR, Context, active_profile, load_config, profile_dir
from icon import IconMatcher
from modes.mob_farm import DEFAULTS as MOB_FARM_DEFAULTS
from modes.mob_farm import attack_icon_min_score, attack_icon_paths

DELAY = 5  # seconds to switch to the game after pressing Capture / Test

# (config path of the image's file name, title, where to find it in the game).
STEPS = [
    (("hud", "enemies_icon"), "Enemies skull",
     "In a raid: the skull icon next to the enemies-left number. Crop just the skull."),
    (("hud", "room_icon"), "Room pin",
     "In a raid: the map-pin icon next to the room number (e.g. 1/4). Crop just the pin."),
    (("hud", "enemies_zero"), "Enemies \"0\"",
     "In a cleared room: the 0 next to the skull. Crop just the number."),
    (("raid", "auto_attack", "off_image"), "Auto attack (off)",
     "In a raid with auto attack off: the round auto-attack button."),
    (("raid", "auto_attack", "on_image"), "Auto attack (on)",
     "The same button with auto attack on."),
    (("raid", "cards", "title_image"), "Card pick title",
     "When the cards appear after a stage: the title above them."),
    (("raid", "cards", "confirm_image"), "Next Stage button",
     "After picking a card: the Next Stage button."),
    (("raid", "images", "results_button"), "Results button",
     "When the raid ends: the Results button."),
    (("raid", "images", "items_obtained"), "Items Obtained",
     "After Results: the Items Obtained title."),
    (("raid", "images", "click_continue"), "Click to continue",
     "Under Items Obtained: the click-to-continue text."),
    (("raid", "images", "retry_title"), "Retry screen title",
     "On the end screen with the Retry button: the title, like the example."),
    (("raid", "images", "retry"), "Yellow Retry",
     "On the end screen: the yellow Retry button."),
    (("raid", "images", "retry_confirm"), "Green Retry",
     "After pressing the yellow Retry: the green Retry button."),
    (("mob_farm", "image"), "Leaving combat",
     "After a mob is defeated: crop the leaving-combat banner used to advance to the next mob."),
    (("mob_farm", "enemy_image"), "Mob target icon",
     "Near a mob: crop the attack icon used to check whether the mob has respawned. Capture multiple "
     "variants if the icon changes; Mob Farm checks every PNG in images/attack_icons/."),
]


def _get(cfg, path):
    for k in path:
        if not isinstance(cfg, dict):
            return None
        cfg = cfg.get(k)
    return cfg


def guide_steps(cfg):
    """[{file, title, hint}] for the images this config uses."""
    out = []
    for path, title, hint in STEPS:
        name = _get(cfg, path)
        if isinstance(name, str) and name:
            out.append({
                "file": name,
                "title": title,
                "hint": hint,
                "kind": "attack_icons" if path == ("mob_farm", "enemy_image") else "image",
            })
    return out


def own_path(file):
    p = profile_dir()
    return p / "images" / file if p is not None else None


def profile_attack_icons(file=None):
    p = profile_dir()
    if p is None:
        return []
    return [path for path in attack_icon_paths(file) if p == path or p in path.parents]


def has_profile_capture(step):
    if step.get("kind") == "attack_icons":
        return bool(profile_attack_icons(step["file"])) or has_own(step["file"])
    return has_own(step["file"])


def next_attack_icon_path(file):
    p = profile_dir()
    if p is None:
        return None
    base = p / "images" / "attack_icons" / Path(file).name
    if not base.exists():
        return base
    index = 2
    while True:
        candidate = base.with_name(f"{base.stem}_{index}{base.suffix}")
        if not candidate.exists():
            return candidate
        index += 1


def has_own(file):
    p = own_path(file)
    return p is not None and p.is_file()


def thumbnail(path, max_w=230, max_h=80):
    """A PhotoImage that fits the box (small icons are scaled up so they're visible), or None."""
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            scale = min(max_w / im.width, max_h / im.height, 3.0)
            size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
            return ImageTk.PhotoImage(im.resize(size, Image.NEAREST if scale > 1 else Image.LANCZOS))
    except Exception:
        return None


class Cropper(tk.Toplevel):
    """The frozen screenshot, full screen. Drag a box, Enter saves, Esc cancels."""

    def __init__(self, root, shot, title, done):
        super().__init__(root)
        self.shot, self.done = shot, done
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        self.k = shot.width / sw  # screenshot pixels per window pixel (1 unless display scaling is off)
        shown = shot if shot.size == (sw, sh) else shot.resize((sw, sh), Image.LANCZOS)
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.geometry(f"{sw}x{sh}+0+0")
        self.photo = ImageTk.PhotoImage(shown)
        c = self.canvas = tk.Canvas(self, width=sw, height=sh, highlightthickness=0, cursor="crosshair")
        c.pack()
        c.create_image(0, 0, anchor="nw", image=self.photo)
        self.box = None
        self.start = None
        text = f"Drag a box around:  {title}     Enter = save   ·   Esc = cancel   ·   drag again to redo"
        self.banner_bg = c.create_rectangle(0, 0, 0, 0, fill="#101219", outline="#7c5cff", width=2)
        self.banner = c.create_text(sw // 2, 0, text=text, fill="#e9eaf2", font=("Segoe UI", 13, "bold"))
        self.banner_top = True
        self._place_banner()
        c.bind("<ButtonPress-1>", self._press)
        c.bind("<B1-Motion>", self._drag)
        c.bind("<Motion>", self._dodge)
        self.bind("<Return>", lambda e: self._finish(True))
        self.bind("<KP_Enter>", lambda e: self._finish(True))
        self.bind("<Escape>", lambda e: self._finish(False))
        self.focus_force()
        self.grab_set()

    def _place_banner(self):
        sh = self.winfo_screenheight()
        y = 34 if self.banner_top else sh - 34
        self.canvas.coords(self.banner, self.winfo_screenwidth() // 2, y)
        x0, y0, x1, y1 = self.canvas.bbox(self.banner)
        self.canvas.coords(self.banner_bg, x0 - 16, y0 - 8, x1 + 16, y1 + 8)

    def _dodge(self, e):
        """The banner moves to the other edge when the mouse comes near it, so it never hides anything."""
        x0, y0, x1, y1 = self.canvas.coords(self.banner_bg)
        if x0 - 40 <= e.x <= x1 + 40 and y0 - 40 <= e.y <= y1 + 40:
            self.banner_top = not self.banner_top
            self._place_banner()

    def _press(self, e):
        self.start = (e.x, e.y)
        if self.box:
            self.canvas.delete(self.box)
        self.box = self.canvas.create_rectangle(e.x, e.y, e.x, e.y, outline="#ff5c6c", width=2)

    def _drag(self, e):
        self._dodge(e)
        if self.start:
            self.canvas.coords(self.box, *self.start, e.x, e.y)

    def _finish(self, save):
        crop = None
        if save:
            if not self.box:
                return
            x0, y0, x1, y1 = self.canvas.coords(self.box)
            x0, x1 = sorted((x0, x1))
            y0, y1 = sorted((y0, y1))
            if x1 - x0 < 4 or y1 - y0 < 4:
                return  # too small: probably a stray click; keep cropping
            # The box line is drawn on the edge: keep only what's inside it.
            crop = self.shot.crop(tuple(int(round(v * self.k)) for v in (x0 + 1, y0 + 1, x1 - 1, y1 - 1)))
        self.grab_release()
        self.destroy()
        self.done(crop)


class ImageGuide:
    """Builds the Images tab inside `parent`. `ui` gives the app's colours, font and button class."""

    def __init__(self, app, parent, C, f, Button):
        self.app, self.C, self.f, self.Button = app, C, f, Button
        self.root = app.root
        self.cfg = load_config()
        self.steps = guide_steps(self.cfg)
        self.i = min(getattr(app, "image_step", 0), max(0, len(self.steps) - 1))
        self.photos = []
        self.frame = tk.Frame(parent, bg=C["panel"])
        self.frame.pack(fill="x", padx=16, pady=14)
        self.render()

    # ---- drawing ---------------------------------------------------------------------------
    def render(self, msg="", colour=None):
        C, f = self.C, self.f
        for w in self.frame.winfo_children():
            w.destroy()
        self.photos = []
        top = tk.Frame(self.frame, bg=C["panel"])
        top.pack(fill="x")
        tk.Label(top, text="Your images", bg=C["panel"], fg=C["text"], font=f(13, "bold")).pack(side="left")
        if not self.steps:
            tk.Label(self.frame, text="No template images are set in shared/config.json.", bg=C["panel"],
                     fg=C["muted"], font=f(10)).pack(anchor="w", pady=(6, 0))
            return
        own = sum(has_profile_capture(s) for s in self.steps)
        prof = active_profile()
        self.jump = ttk.Combobox(top, state="readonly", style="Dark.TCombobox", font=f(10), width=24,
                                 values=[("✓ " if has_profile_capture(s) else "    ") +
                                         f"{n + 1}. {s['title']}"
                                         for n, s in enumerate(self.steps)])
        self.jump.current(self.i)
        self.jump.pack(side="right")
        self.jump.bind("<<ComboboxSelected>>", lambda e: self.go(self.jump.current()))
        if prof:
            note = (f"Profile '{prof}': {own} of {len(self.steps)} captured. Anything not captured uses the "
                    f"shared image. Test first: you only need to capture the ones that aren't found.")
        else:
            note = ("Pick a profile (or press + New) to capture images: they're saved into it, so the shared "
                    "images never get overwritten. You can still Test the shared ones.")
        tk.Label(self.frame, text=note, bg=C["panel"], fg=C["muted"], font=f(9), wraplength=520,
                 justify="left").pack(anchor="w", pady=(4, 8))

        s = self.steps[self.i]
        tk.Label(self.frame, text=f"{self.i + 1}. {s['title']}", bg=C["panel"], fg=C["accent_hi"],
                 font=f(11, "bold")).pack(anchor="w")
        tk.Label(self.frame, text=s["hint"], bg=C["panel"], fg=C["text"], font=f(10), wraplength=520,
                 justify="left").pack(anchor="w", pady=(2, 8))
        if s.get("kind") == "attack_icons":
            icons = profile_attack_icons(s["file"])
            label = ", ".join(path.name for path in icons) if icons else "none captured yet"
            tk.Label(
                self.frame, text=f"Your attack-icon variants: {label}", bg=C["panel"], fg=C["muted"],
                font=f(9), wraplength=520, justify="left",
            ).pack(anchor="w", pady=(0, 6))

        pics = tk.Frame(self.frame, bg=C["panel"])
        pics.pack(fill="x")
        mine = own_path(s["file"])
        if s.get("kind") == "attack_icons":
            icons = profile_attack_icons(s["file"])
            shared_icons = [
                path for path in attack_icon_paths(s["file"])
                if SHARED_DIR == path or SHARED_DIR in path.parents
            ]
            self._picture(
                pics, "Shared example", shared_icons[0] if shared_icons else None,
                "no shared icon variants",
            )
            self._picture(
                pics, f"Your icons ({len(icons)})",
                icons[0] if icons else (mine if has_own(s["file"]) else None),
                "not captured: shared icons are used" if prof else "no profile picked",
            )
        else:
            self._picture(pics, "Shared example", SHARED_DIR / "images" / s["file"], "none")
            self._picture(pics, "Yours", mine if has_own(s["file"]) else None,
                          "not captured: the shared one is used" if prof else "no profile picked")

        self.msg_lbl = tk.Label(self.frame, text=msg, bg=C["panel"], fg=colour or C["muted"],
                                font=f(9, "bold"), wraplength=520, justify="left", anchor="w")
        self.msg_lbl.pack(fill="x", pady=(8, 6))

        row = tk.Frame(self.frame, bg=C["panel"])
        row.pack(fill="x")
        cap = self.Button(row, "⦿ Capture", self.capture, C["accent"], C["accent_hi"], size=10, padx=14, pady=5)
        cap.pack(side="left")
        cap.set_enabled(bool(prof))
        if s.get("kind") == "attack_icons":
            add_icon = self.Button(
                row, "+ Add variant", lambda: self.capture(add_attack_icon=True),
                C["field"], C["border"], fg=C["text"], size=10, padx=12, pady=5,
            )
            add_icon.pack(side="left", padx=(6, 0))
            add_icon.set_enabled(bool(prof))
        self.Button(row, "Test", self.test, C["field"], C["border"], fg=C["text"], size=10, padx=14,
                    pady=5).pack(side="left", padx=(6, 0))
        nxt = self.Button(row, "Next ▶", lambda: self.go(self.i + 1), C["field"], C["border"], fg=C["text"],
                          size=10, padx=12, pady=5)
        nxt.pack(side="right")
        nxt.set_enabled(self.i < len(self.steps) - 1)
        back = self.Button(row, "◀ Back", lambda: self.go(self.i - 1), C["field"], C["border"], fg=C["text"],
                           size=10, padx=12, pady=5)
        back.pack(side="right", padx=(0, 6))
        back.set_enabled(self.i > 0)

    def _picture(self, parent, label, path, empty):
        C, f = self.C, self.f
        box = tk.Frame(parent, bg=C["field"], highlightthickness=1, highlightbackground=C["border"])
        box.pack(side="left", padx=(0, 10))
        tk.Label(box, text=label, bg=C["field"], fg=C["muted"], font=f(9, "bold")).pack(anchor="w", padx=8,
                                                                                     pady=(6, 2))
        photo = thumbnail(path) if path is not None else None
        if photo is not None:
            self.photos.append(photo)
            tk.Label(box, image=photo, bg=C["field"], width=236, height=84).pack(padx=8, pady=(0, 8))
        else:
            tk.Label(box, text=empty, bg=C["field"], fg=C["faint"], font=f(9), width=34, height=5,
                     wraplength=220).pack(padx=8, pady=(0, 8))

    def go(self, i):
        if self.app.busy_capturing:
            return
        self.i = max(0, min(i, len(self.steps) - 1))
        self.app.image_step = self.i
        self.render()

    def say(self, text, colour=None):
        try:
            if self.msg_lbl.winfo_exists():
                self.msg_lbl.config(text=text, fg=colour or self.C["muted"])
        except Exception:
            pass

    # ---- capture / test ----------------------------------------------------------------------------
    def _countdown(self, n, then):
        if n <= 0:
            self.say("")
            self.root.withdraw()  # keep this window out of the screenshot
            self.root.after(350, then)
            return
        self.say(f"Switch to the game now: {n}…", self.C["orange"])
        self.root.after(1000, lambda: self._countdown(n - 1, then))

    def capture(self, add_attack_icon=False):
        if self.app.busy_capturing or not active_profile():
            return
        step = self.steps[self.i]
        out = (next_attack_icon_path(step["file"]) if add_attack_icon
               else own_path(step["file"]))
        if out is None:
            return
        self.app.busy_capturing = True

        def grab():
            shot = pyautogui.screenshot()
            title = f"{step['title']} variant" if add_attack_icon else step["title"]
            Cropper(self.root, shot, title, lambda img: self._captured(step, img, out))

        self._countdown(DELAY, grab)

    def _captured(self, step, img, out):
        self.root.deiconify()
        self.app.busy_capturing = False
        if img is None:
            self.render("Capture cancelled.")
            return
        out.parent.mkdir(parents=True, exist_ok=True)
        img.save(out)
        self.app.log(f"Saved your {step['title']} image ({img.width}x{img.height}) to "
                     f"{out.relative_to(ROOT).as_posix()}", tag="good")
        self.render(f"✓ Saved ({img.width}x{img.height}). Press Test with the game showing it to check it's found.",
                    self.C["green"])

    def test(self):
        if self.app.busy_capturing:
            return
        self.app.busy_capturing = True
        step = self.steps[self.i]

        def look():
            is_attack_icon_set = step.get("kind") == "attack_icons"
            which = "the configured image"
            try:
                cfg = load_config()
                if is_attack_icon_set:
                    paths = attack_icon_paths(step["file"])
                    need = attack_icon_min_score(
                        cfg.get("mob_farm", {}).get("enemy_min_score", MOB_FARM_DEFAULTS["enemy_min_score"])
                    )
                    matcher = IconMatcher(paths, min_score=need)
                    screen = np.array(pyautogui.screenshot().convert("L"))
                    score, box = matcher.find(screen)
                    which = f"an icon in the active set ({len(paths)} templates)"
                else:
                    ctx = Context(cfg)
                    score, box = ctx.locate_multiscale([step["file"]], scales=(1.0,), min_conf=0.0)
                    need = cfg.get("match_confidence", 0.8)
            except Exception as e:
                score, box, need = 0.0, None, 0.8
                self.app.log(f"Test failed: {type(e).__name__}: {e}", tag="bad")
            self.root.deiconify()
            self.app.busy_capturing = False
            if not is_attack_icon_set:
                which = "your" if has_own(step["file"]) else "the shared"
            if box is None:
                if is_attack_icon_set:
                    result = f"Couldn't test: no match in {which}."
                else:
                    result = f"Couldn't test: {which} image is missing, unreadable, or not found."
                self.render(result, self.C["red"])
            elif score >= need:
                if is_attack_icon_set:
                    result = f"✓ Found {which} (match {score:.2f}, needs {need})."
                else:
                    result = f"✓ Found {which} {step['title']} image (match {score:.2f}, needs {need})."
                self.render(result, self.C["green"])
            else:
                hint = " Capture your own." if which == "the shared" else " Capture it again."
                self.render(f"Not found: {which} best match is {score:.2f}, needs {need}. Make sure "
                            f"the game was showing it.{hint}", self.C["orange"])
            self.app.log(f"Image test, {step['title']}: match {score:.2f} ({which})")

        self._countdown(DELAY, look)

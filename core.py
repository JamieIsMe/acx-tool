"""Shared helpers every mode can use: input, screen matching, timing, logging, stopping."""

import json
import math
import os
import platform
import random
import re
import tempfile
import threading
import time
from io import BytesIO
from pathlib import Path

# Windows display scaling (125%, 150%...) breaks screen coordinates unless we opt in to DPI awareness.
if platform.system() == "Windows":
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

import numpy as np
import pyautogui

import sys

# Where shared/ and profiles/ live: next to the .exe when packaged with PyInstaller
# (a one-file .exe runs from a temporary folder that's deleted on exit), otherwise next to this file.
ROOT = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).parent
SHARED_DIR = ROOT / "shared"
CONFIG_PATH = SHARED_DIR / "config.json"
ROUTES_DIR = SHARED_DIR / "routes"
PROFILES_DIR = ROOT / "profiles"
LOCAL_PATH = ROOT / "local.json"  # this computer's own choices (which profile), not shared through git
OPPOSITE = {"w": "s", "s": "w", "a": "d", "d": "a"}

pyautogui.FAILSAFE = False  # stopping is done with F8 / the Stop button, not the screen corners

# Roblox on Windows often ignores normal simulated keys; pydirectinput fixes that.
inp = pyautogui
if platform.system() == "Windows":
    try:
        import pydirectinput as inp  # type: ignore
        inp.PAUSE = 0.02
        inp.FAILSAFE = False
    except ImportError:
        print("[warn] pydirectinput not installed - keys may not register in Roblox.")

# Retina / HiDPI: screenshots are bigger than click coordinates.
_shot_w = pyautogui.screenshot().size[0]
SCALE = _shot_w / pyautogui.size()[0]


# ---- profiles ----------------------------------------------------------------------------------------
# Each person can have profiles/<name>/ with their own config.json, images/, routes/ and farms/.
# Images and routes fall back to shared/ when absent from a profile. Farms are always profile-specific.
# No profile ("") can use shared images/routes but cannot record or play Mob Farm sequences.

def _read_local():
    try:
        return json.loads(LOCAL_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def list_profiles():
    if not PROFILES_DIR.is_dir():
        return []
    return sorted(p.name for p in PROFILES_DIR.iterdir() if p.is_dir() and not p.name.startswith("."))


_profile = _read_local().get("profile", "")
if _profile not in list_profiles():
    _profile = ""


def active_profile():
    return _profile


def set_profile(name):
    """Switch profile ("" = none) and remember it in local.json."""
    global _profile
    _profile = name if name in list_profiles() else ""
    local = _read_local()
    local["profile"] = _profile
    try:
        _write_json(LOCAL_PATH, local)
    except Exception:
        pass
    return _profile


def window_geometry():
    """Return this computer's saved Tk window geometry, if available."""
    geometry = _read_local().get("window_geometry")
    return geometry if isinstance(geometry, str) else None


def window_state():
    """Return the saved normal or maximized window state."""
    state = _read_local().get("window_state")
    return state if state in ("normal", "zoomed") else "normal"


def window_bounds():
    """Return saved absolute window bounds (left, top, width, height), if available."""
    bounds = _read_local().get("window_bounds")
    if (isinstance(bounds, list) and len(bounds) == 4
            and all(type(value) is int for value in bounds)):
        return tuple(bounds)
    return None


def window_bounds_fits_screen(bounds, screen, min_width=520, min_height=440):
    """Check that saved absolute bounds fit fully within the current virtual screen."""
    left, top, width, height = bounds
    screen_left, screen_top, screen_width, screen_height = screen
    frame_margin = 16  # GetWindowRect includes invisible Windows resize borders.
    return (
        width >= min_width
        and height >= min_height
        and left >= screen_left - frame_margin
        and top >= screen_top - frame_margin
        and left + width <= screen_left + screen_width + frame_margin
        and top + height <= screen_top + screen_height + frame_margin
    )


def window_size_fits_screen(size, screen_size, min_width=520, min_height=440):
    """Check that saved window dimensions fit on the default display."""
    width, height = size
    screen_width, screen_height = screen_size
    return min_width <= width <= screen_width and min_height <= height <= screen_height


def _rect_from_window_geometry(geometry, screen):
    match = re.fullmatch(r"(\d+)x(\d+)([+-])([+-]?\d+)([+-])([+-]?\d+)", geometry or "")
    if not match:
        return None
    width, height = map(int, match.groups()[:2])
    x_sign, x_value, y_sign, y_value = match.groups()[2:]
    screen_left, screen_top, screen_width, screen_height = screen
    x_value, y_value = int(x_value), int(y_value)
    left = x_value if x_sign == "+" else screen_left + screen_width - width - x_value
    top = y_value if y_sign == "+" else screen_top + screen_height - height - y_value
    return left, top, width, height


def window_geometry_fits_screen(geometry, bounds, min_width=520, min_height=440):
    """Check that saved window geometry fits fully within the current virtual screen."""
    rect = _rect_from_window_geometry(geometry, bounds)
    if rect is None:
        return False
    return window_bounds_fits_screen(rect, bounds, min_width, min_height)


def window_geometry_for_restore(geometry, screen):
    """Translate saved absolute coordinates into Tk's signed-offset geometry syntax."""
    rect = _rect_from_window_geometry(geometry, screen)
    if rect is None:
        return None
    left, top, width, height = rect
    screen_left, screen_top, screen_width, screen_height = screen
    right, bottom = screen_left + screen_width, screen_top + screen_height
    x = f"+{left}" if left >= 0 else f"-{right - left - width}"
    y = f"+{top}" if top >= 0 else f"-{bottom - top - height}"
    return f"{width}x{height}{x}{y}"


def window_geometry_size(geometry):
    """Return saved geometry dimensions even when its position is off-screen."""
    match = re.match(r"(\d+)x(\d+)", geometry or "")
    return tuple(map(int, match.groups())) if match else None


def save_window_geometry(geometry, state="normal", bounds=None):
    """Save window geometry in local.json without discarding other local preferences."""
    if state not in ("normal", "zoomed"):
        raise ValueError("Window state must be normal or zoomed")
    if bounds is not None and (len(bounds) != 4 or any(type(value) is not int for value in bounds)):
        raise ValueError("Window bounds must be four integer values")
    if LOCAL_PATH.is_file():
        local = json.loads(LOCAL_PATH.read_text(encoding="utf-8"))
        if not isinstance(local, dict):
            raise ValueError("local.json must contain a JSON object")
    else:
        local = {}
    local["window_geometry"] = geometry
    local["window_state"] = state
    if bounds is not None:
        local["window_bounds"] = list(bounds)
    _write_json(LOCAL_PATH, local)


def create_profile(name):
    """Make profiles/<name>/ and switch to it. Returns the name used, or "" if it isn't a usable name."""
    import re

    name = re.sub(r'[<>:"/\\|?*]', "", name or "").strip().strip(".")
    if not name:
        return ""
    profile = PROFILES_DIR / name
    (profile / "images" / "attack_icons").mkdir(parents=True, exist_ok=True)
    return set_profile(name)


def profile_dir():
    return PROFILES_DIR / _profile if _profile else None


def data_path(kind, name):
    """Resolve a profile image/route first, then its shared counterpart."""
    if kind not in ("images", "routes"):
        raise ValueError(f"{kind!r} is not shared profile data")
    p = profile_dir()
    if p is not None and name:
        own = p / kind / name
        if own.is_file():
            return own
    return SHARED_DIR / kind / (name or "")


def save_dir(kind):
    """Return a profile-only recording directory."""
    if kind not in ("routes", "farms"):
        raise ValueError(f"{kind!r} is not a recording directory")
    p = profile_dir()
    if p is None:
        raise RuntimeError("Select a profile before recording.")
    d = p / kind
    d.mkdir(parents=True, exist_ok=True)
    return d


def route_path(route_name):
    """Resolve a route name (or legacy filename) to its route-folder JSON."""
    name = Path(route_name).stem
    return data_path("routes", str(Path(name) / f"{name}.json"))


def route_names():
    """List route folders containing their matching route JSON, profile first then shared."""
    roots = [SHARED_DIR / "routes"]
    p = profile_dir()
    if p is not None:
        roots.insert(0, p / "routes")
    return _route_names(roots)


def profile_route_names():
    """List only routes owned by the active profile."""
    p = profile_dir()
    return _route_names([p / "routes"]) if p is not None else []


def _route_names(roots):
    return sorted({
        folder.name
        for root in roots if root.is_dir()
        for folder in root.iterdir()
        if folder.is_dir() and (folder / f"{folder.name}.json").is_file()
    })


def _merge(base, over):
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def shared_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def shared_webhook_config():
    try:
        with open(SHARED_DIR / "webhook_config.json", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def load_webhook_config():
    """Load shared webhook settings, overridden by the active profile."""
    cfg = shared_webhook_config()
    p = profile_dir()
    if p is not None:
        path = p / "webhook_config.json"
        if path.is_file():
            with open(path, encoding="utf-8") as f:
                own = json.load(f)
            if isinstance(own, dict):
                cfg = _merge(cfg, own)
    return cfg


def save_webhook_config(new):
    """Save monitor webhook settings in shared or the active profile."""
    path = SHARED_DIR / "webhook_config.json"
    p = profile_dir()
    if p is None:
        _write_json(path, new)
        return path
    shared = shared_webhook_config()
    out = p / "webhook_config.json"
    own = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}
    own = own if isinstance(own, dict) else {}
    for path, value in _leaves(new):
        if _get(shared, path) == value:
            _drop(own, path)
        else:
            _set(own, path, value)
    p.mkdir(parents=True, exist_ok=True)
    _write_json(out, own)
    return out


def _migrate_legacy_monitor(config_path, webhook_path, profile=False):
    if not config_path.is_file():
        return
    with open(config_path, encoding="utf-8") as f:
        config = json.load(f)
    if not isinstance(config, dict) or "monitor" not in config:
        return

    monitor = config.pop("monitor")
    if not webhook_path.is_file() and monitor is not None:
        if not isinstance(monitor, dict):
            raise ValueError(f"monitor settings in {config_path} must be an object")
        if profile:
            save_webhook_config(monitor)
        else:
            _write_json(webhook_path, monitor)
    _write_json(config_path, config)


def load_config():
    _migrate_legacy_monitor(CONFIG_PATH, SHARED_DIR / "webhook_config.json")
    p = profile_dir()
    if p is not None:
        _migrate_legacy_monitor(p / "config.json", p / "webhook_config.json", profile=True)

    cfg = shared_config()
    if p is not None and (p / "config.json").is_file():
        with open(p / "config.json", encoding="utf-8") as f:
            cfg = _merge(cfg, json.load(f))
    webhook_path = SHARED_DIR / "webhook_config.json"
    profile_webhook = p / "webhook_config.json" if p is not None else None
    if webhook_path.is_file() or (profile_webhook is not None and profile_webhook.is_file()):
        cfg["monitor"] = load_webhook_config()
    return cfg


_MISSING = object()


def _leaves(d, path=()):
    for k, v in d.items():
        if isinstance(v, dict) and v:
            yield from _leaves(v, path + (k,))
        else:
            yield path + (k,), v


def _get(d, path):
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return _MISSING
        d = d[k]
    return d


def _set(d, path, value):
    for k in path[:-1]:
        if not isinstance(d.get(k), dict):
            d[k] = {}
        d = d[k]
    d[path[-1]] = value


def _drop(d, path):
    """Remove a value, and any sections it leaves empty."""
    if len(path) == 1:
        d.pop(path[0], None)
        return
    sub = d.get(path[0])
    if isinstance(sub, dict):
        _drop(sub, path[1:])
        if not sub:
            d.pop(path[0])


def _write_json(path, data):
    atomic_write_bytes(path, (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


def atomic_write_bytes(path, data):
    """Replace a file only after its full contents have been written successfully."""
    atomic_write_many({path: data})


def atomic_write_many(files):
    """Write related files together, restoring their previous versions if replacement fails."""
    prepared, backups, installed = [], [], []
    try:
        for path, data in files.items():
            path = Path(path)
            path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
            )
            prepared.append((path, temporary))
            with os.fdopen(descriptor, "wb") as output:
                output.write(data)

        for path, _ in prepared:
            if path.exists():
                descriptor, backup = tempfile.mkstemp(
                    prefix=f".{path.name}.", suffix=".bak", dir=path.parent
                )
                os.close(descriptor)
                os.unlink(backup)
                os.replace(path, backup)
                backups.append((path, backup))

        for path, temporary in prepared:
            os.replace(temporary, path)
            installed.append(path)
    except BaseException as error:
        rollback_errors = []
        for path in reversed(installed):
            try:
                path.unlink(missing_ok=True)
            except OSError as rollback_error:
                rollback_errors.append(rollback_error)
        for path, backup in reversed(backups):
            try:
                if Path(backup).exists():
                    os.replace(backup, path)
            except OSError as rollback_error:
                rollback_errors.append(rollback_error)
        for _, temporary in prepared:
            try:
                Path(temporary).unlink(missing_ok=True)
            except OSError as rollback_error:
                rollback_errors.append(rollback_error)
        if rollback_errors:
            raise OSError(
                f"Atomic file replacement failed and rollback was incomplete: {rollback_errors[0]}"
            ) from error
        raise
    for _, backup in backups:
        Path(backup).unlink()


def save_config(new):
    """Save an edited copy of the whole (merged) config. With no profile it becomes the shared config.json.
    With a profile, only the values that differ from the shared config.json go in the profile's config.json,
    so later changes to the shared file still reach the profile. Returns the file written."""
    new = dict(new)
    monitor = new.pop("monitor", None)
    p = profile_dir()
    if p is None:
        own = shared_config()
        webhook_path = SHARED_DIR / "webhook_config.json"
    else:
        out = p / "config.json"
        own = json.loads(out.read_text(encoding="utf-8")) if out.is_file() else {}
        webhook_path = p / "webhook_config.json"

    legacy_monitor = own.pop("monitor", None)
    if monitor is not None and not isinstance(monitor, dict):
        raise ValueError("monitor settings must be an object")
    if legacy_monitor is not None and not isinstance(legacy_monitor, dict) and not webhook_path.is_file():
        raise ValueError("legacy monitor settings must be an object")

    if legacy_monitor is not None and not webhook_path.is_file():
        save_webhook_config(legacy_monitor)
    elif monitor is not None:
        save_webhook_config(monitor)

    if p is None:
        _write_json(CONFIG_PATH, new)
        return CONFIG_PATH
    shared = shared_config()
    for path, value in _leaves(new):
        if _get(shared, path) == value:
            _drop(own, path)
        else:
            _set(own, path, value)
    p.mkdir(parents=True, exist_ok=True)
    _write_json(out, own)
    return out


def overridden_paths():
    """Setting paths (tuples of keys) the active profile changes."""
    p = profile_dir()
    out = set()
    if p is not None and (p / "config.json").is_file():
        with open(p / "config.json", encoding="utf-8") as f:
            own = json.load(f)
        shared = shared_config()
        out.update({path for path, value in _leaves(own) if _get(shared, path) != value})
    if p is not None and (p / "webhook_config.json").is_file():
        with open(p / "webhook_config.json", encoding="utf-8") as f:
            own = json.load(f)
        shared = shared_webhook_config()
        out.update({("monitor",) + path for path, value in _leaves(own) if _get(shared, path) != value})
    return out


class Context:
    """Handed to each mode. Wraps the stop signal, config and logging."""

    def __init__(self, config, log_callback=None, option=""):
        self.config = config
        self.option = option.strip()  # text from the app's "Option" box (e.g. a map name)
        self.stop_event = threading.Event()
        self._pause_lock = threading.Lock()
        self._pause_state = "idle"
        self._pause_resume = threading.Event()
        self._pause_seconds = 0.0
        self._log_cb = log_callback
        self.jitter_amount = config.get("human_jitter", 0.25)

    # ---- control -------------------------------------------------------
    @property
    def stopped(self):
        return self.stop_event.is_set()

    def stop(self):
        self.stop_event.set()

    @property
    def pause_state(self):
        with self._pause_lock:
            return self._pause_state

    @property
    def pause_seconds(self):
        with self._pause_lock:
            return self._pause_seconds

    def toggle_pause(self):
        with self._pause_lock:
            if self._pause_state == "paused":
                self._pause_resume.set()
                return "resume"
            if self._pause_state == "pending":
                self._pause_state = "idle"
                return "cancelled"
            self._pause_state = "pending"
            return "queued"

    def pause_at_safe_point(self, point, mode="Raid"):
        with self._pause_lock:
            if self._pause_state != "pending":
                return not self.stopped
            self._pause_state = "paused"
            self._pause_resume.clear()
        paused_at = time.monotonic()
        self.log(f"{mode} paused before {point}; press the pause hotkey again to resume.")
        while not self.stopped and not self._pause_resume.wait(0.1):
            pass
        with self._pause_lock:
            self._pause_seconds += time.monotonic() - paused_at
            self._pause_state = "idle"
        if self.stopped:
            return False
        self.log(f"{mode} resumed before {point}.")
        return True

    def pause_aware_sleep(self, seconds, point, mode, exact=False):
        duration = seconds if exact else self.jitter(seconds)
        deadline = time.monotonic() + max(0.0, duration)
        while not self.stopped:
            paused_before = self.pause_seconds
            if not self.pause_at_safe_point(point, mode):
                return False
            deadline += self.pause_seconds - paused_before
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return True
            if self.stop_event.wait(min(remaining, 0.1)):
                return False
        return False

    def log(self, msg):
        line = f"{time.strftime('%H:%M:%S')}  {msg}"
        print(line)
        with open(ROOT / self.config.get("log_file", "helper_log.txt"), "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d')} {line}\n")
        if self._log_cb:
            self._log_cb(line)

    # ---- timing --------------------------------------------------------
    def jitter(self, t):
        j = self.jitter_amount
        return max(0.0, t * random.uniform(1 - j, 1 + j))

    def sleep(self, t, exact=False):
        """Interruptible sleep; returns False if stopped during it."""
        return not self.stop_event.wait(t if exact else self.jitter(t))

    # ---- input ---------------------------------------------------------
    def _nudge(self, dx, dy):
        """A *real* relative mouse movement. Roblox only notices hover from relative movement;
        pydirectinput's moveRel is absolute unless relative=True."""
        if inp is pyautogui:
            pyautogui.moveRel(dx, dy)
        else:
            try:
                inp.moveRel(dx, dy, relative=True)
            except TypeError:  # older pydirectinput without relative movement
                import ctypes
                ctypes.windll.user32.mouse_event(0x0001, int(dx), int(dy), 0, 0)

    def click(self, x=None, y=None, method=0, hold_sec=0.1, roblox_movement=True):
        """Roblox-friendly click. method 0: glide in with real relative movement then click
        (pydirectinput). method 1: same idea through pyautogui's different Windows API.
        Set roblox_movement=False to move directly to the target before clicking."""
        use = inp if method % 2 == 0 else pyautogui
        if x is not None:
            if roblox_movement:
                use.moveTo(x - 24, y)
                for _ in range(4):  # glide the last bit so the button sees the cursor arrive
                    if method % 2 == 0:
                        self._nudge(6, 0)
                    else:
                        pyautogui.moveRel(6, 0)
                use.moveTo(x, y)
                self._nudge(1, 1)
                self._nudge(-1, -1)
            else:
                use.moveTo(x, y)
        use.mouseDown()
        self.sleep(hold_sec, exact=True)
        use.mouseUp()

    def press(self, key):
        inp.press(key)

    def hold(self, key, seconds):
        self.hold_many([key], seconds)

    def hold_many(self, keys, seconds, exact=True):
        for k in keys:
            inp.keyDown(k)
        try:
            self.sleep(seconds, exact=exact)
        finally:
            for k in keys:
                inp.keyUp(k)

    def key_down(self, key):
        inp.keyDown(key)

    def key_up(self, key):
        inp.keyUp(key)

    # ---- screen --------------------------------------------------------
    def find(self, image_name, confidence=None):
        """Return (x, y) of a profile/shared image on screen, or None."""
        if not image_name:
            return None
        path = data_path("images", image_name)
        if not path.is_file():
            return None
        try:
            pt = pyautogui.locateCenterOnScreen(
                str(path),
                confidence=confidence or self.config.get("match_confidence", 0.8),
                grayscale=True,
            )
        except Exception:
            pt = None
        return (int(pt.x / SCALE), int(pt.y / SCALE)) if pt else None

    def locate_box(self, image_name, confidence=None, region=None):
        """Return (x, y, w, h) of an image on screen in click coordinates, or None."""
        path = data_path("images", image_name)
        if not image_name or not path.is_file():
            return None
        try:
            options = {}
            if region is not None:
                options["region"] = tuple(int(value * SCALE) for value in region)
            b = pyautogui.locateOnScreen(
                str(path), confidence=confidence or self.config.get("match_confidence", 0.8),
                grayscale=True, **options
            )
        except Exception:
            b = None
        return tuple(int(v / SCALE) for v in (b.left, b.top, b.width, b.height)) if b else None

    def grab(self, region, colour=False):
        """Numpy image of a screen region (x, y, w, h) in click coordinates (greyscale by default)."""
        s = SCALE
        x, y, w, h = region
        shot = pyautogui.screenshot(region=(int(x * s), int(y * s), int(w * s), int(h * s)))
        return np.array(shot.convert("RGB" if colour else "L"))

    def locate_multiscale(self, image_names, scales=(0.75, 0.85, 1.0, 1.15, 1.3), min_conf=0.8):
        """Find any of several templates at several sizes. Returns (score, (x, y, w, h)) or (best_score, None).
        Box is in click coordinates."""
        import cv2

        screen = cv2.cvtColor(np.array(pyautogui.screenshot()), cv2.COLOR_RGB2GRAY)
        best = (0.0, None)
        for name in image_names:
            t0 = cv2.imread(str(data_path("images", name)), cv2.IMREAD_GRAYSCALE)
            if t0 is None:
                continue
            for sc in scales:
                t = cv2.resize(t0, None, fx=sc * SCALE, fy=sc * SCALE)
                if t.shape[0] > screen.shape[0] or t.shape[1] > screen.shape[1]:
                    continue
                _, mx, _, loc = cv2.minMaxLoc(cv2.matchTemplate(screen, t, cv2.TM_CCOEFF_NORMED))
                if mx > best[0]:
                    box = tuple(int(v / SCALE) for v in (loc[0], loc[1], t.shape[1], t.shape[0]))
                    best = (float(mx), box)
        return best if best[0] >= min_conf else (best[0], None)

    def click_image(self, image_name):
        """Click an image once (no check). Prefer click_until_gone for buttons."""
        pt = self.find(image_name)
        if not pt:
            return False
        self.click(pt[0] + random.randint(-3, 3), pt[1] + random.randint(-3, 3))
        return True

    def find_button(self, image_name, hue=None, hue_tol=10, confidence=None):
        """Find a button by shape, then (if hue is given) check its colour. Needed where buttons
        share the same lettering (yellow Retry vs green Retry). OpenCV hue: yellow ~25, green ~50.
        Returns (x, y) centre in click coordinates, or None."""
        import cv2

        box = self.locate_box(image_name, confidence)
        if not box:
            return None
        if hue is not None:
            hsv = cv2.cvtColor(self.grab(box, colour=True), cv2.COLOR_RGB2HSV)
            vivid = (hsv[..., 1] > 120) & (hsv[..., 2] > 120)
            if not vivid.any() or abs(float(np.median(hsv[..., 0][vivid])) - hue) > hue_tol:
                return None
        x, y, w, h = box
        return x + w // 2, y + h // 2

    def click_until_gone(self, image_name, tries=4, wait=2.0, gone_image=None):
        """Click a button and confirm it worked (the button - or gone_image - disappears).
        Retries with alternating click methods. Returns True if it worked."""
        check = gone_image or image_name
        for i in range(tries):
            pt = self.find(image_name)
            if not pt:
                return i > 0  # gone after an earlier click (or never there)
            self.click(pt[0] + random.randint(-3, 3), pt[1] + random.randint(-3, 3), method=i)
            end = time.time() + wait
            while time.time() < end and not self.stopped:
                self.sleep(0.25, exact=True)
                if not self.find(check):
                    return True
            self.log(f"Click on {image_name} didn't register; retrying (method {(i + 1) % 2})")
        self.log(f"Gave up clicking {image_name} after {tries} tries")
        return False


class HUD:
    """Reads the raid HUD: enemies-left number and room number (e.g. 1/4).

    The skull and map-pin icons are found on screen; the number next to each one is
    watched for changes. No text reading needed:
      - enemies number changed  -> something died (or spawned): fighting is happening
      - enemies number == 0     -> compared against the HUD zero template
      - room number changed     -> we walked into the next room
    """

    def __init__(self, ctx):
        self.ctx = ctx
        self.cfg = ctx.config["hud"]
        self.enemies_region = None
        self.room_region = None
        self._zero = None

    def setup(self):
        c = self.cfg
        sk = self.ctx.locate_box(c["enemies_icon"])
        pin = self.ctx.locate_box(c["room_icon"])
        if not sk or not pin:
            return False
        self.enemies_region = self._number_region(sk, c["enemies_width"])
        self.room_region = self._number_region(pin, c["room_width"])
        zero = data_path("images", c["enemies_zero"])
        if zero.is_file():
            from PIL import Image
            self._zero = np.array(Image.open(zero).convert("L"))
        return True

    @staticmethod
    def _number_region(icon, width_mult):
        x, y, w, h = icon
        return (x + w + 3, y - 3, int(w * width_mult), h + 6)

    def enemies_img(self):
        return self.ctx.grab(self.enemies_region)

    def room_img(self):
        return self.ctx.grab(self.room_region)

    def changed(self, a, b):
        if a is None or b is None or a.shape != b.shape:
            return True
        return float(np.abs(a.astype(np.int16) - b).mean()) > self.cfg["change_threshold"]

    def enemies_zero(self, img=None):
        if self._zero is None:
            return False
        import cv2

        img = self.enemies_img() if img is None else img
        z = self._zero
        for scale in (0.8, 0.9, 1.0, 1.1, 1.2):
            width, height = round(z.shape[1] * scale), round(z.shape[0] * scale)
            if width > img.shape[1] or height > img.shape[0]:
                continue
            template = z if scale == 1.0 else cv2.resize(z, (width, height))
            score = cv2.matchTemplate(img, template, cv2.TM_CCOEFF_NORMED).max()
            if score >= self.cfg["zero_confidence"]:
                return True
        return False


# ---- homing (raids spawn you at random spots) ---------------------------------------------------------
# Routes start from a "home" spot. Recording saves a picture taken there
# (routes/<route>/<route>_home.png) and how much the view moves per second of D and W
# (routes/<route>/<route>_home.json). To get home, the screen is compared
# with that picture: matching scenery points show whether the view is shifted sideways (you're left/right
# of home) or smaller/bigger (behind/in front). Small moves, re-checking after each, so it never walks blind.

HOME_DEFAULTS = {
    "tolerance_x": 0.006,          # close enough sideways (fraction of screen width)
    "tolerance_s": 0.015,          # forward deadband; legacy calibrations measure scale instead
    "max_moves": 30,
    "settle_sec": 0.45,            # wait after a move before looking
    "min_tap_sec": 0.06,           # shorter taps sometimes don't register
    "max_tap_sec": 0.6,
    "damping": 0.7,                # move this fraction of the estimated distance each time
    "min_points": 30,              # fewer matching points than this = can't see home
    "calibration_step_sec": 0.35,
    "zoom_out_duration_sec": 1.0,
    "pan_view_distance_px": 2000,
    "pan_view_duration_sec": 0.2,
}
_WORK_W = 960


def home_paths(route_name, saving=False):
    """Resolve home files, allowing a profile override for shared routes."""
    name = Path(route_name).stem
    home_name = f"{name}_home"
    if saving:
        d = save_dir("routes") / name
    else:
        profile = profile_dir()
        profile_home = profile / "routes" / name if profile is not None else None
        if profile_home is not None and all(
            (profile_home / f"{home_name}.{extension}").is_file() for extension in ("png", "json")
        ):
            d = profile_home
        else:
            d = route_path(name).parent
    return d / f"{home_name}.png", d / f"{home_name}.json"


def _hud_ui_unit(img, hud):
    """Estimate the current HUD scale in the normalized screenshot from its saved icon templates."""
    import cv2

    h, w = img.shape
    search = img[:int(h * 0.45), :int(w * 0.45)]
    scales = tuple(round(0.3 + i * 0.1, 2) for i in range(20)) + (2.25, 2.5)
    units = []
    for key in ("enemies_icon", "room_icon"):
        name = hud.get(key)
        path = data_path("images", name) if name else None
        if path is None or not path.is_file():
            continue
        template = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if template is None:
            continue
        best_score, best_size = 0.0, None
        tried_sizes = set()
        for scale in scales:
            tw = max(1, int(round(template.shape[1] * scale)))
            th = max(1, int(round(template.shape[0] * scale)))
            if (tw, th) in tried_sizes or tw > search.shape[1] or th > search.shape[0]:
                continue
            tried_sizes.add((tw, th))
            resized = cv2.resize(
                template, (tw, th),
                interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC,
            )
            result = cv2.matchTemplate(search, resized, cv2.TM_CCOEFF_NORMED)
            _, score, _, _ = cv2.minMaxLoc(result)
            if score > best_score:
                best_score, best_size = float(score), max(tw, th)
        if best_score >= 0.78 and best_size is not None:
            units.append((best_score, best_size))
    if not units:
        return None
    units.sort(reverse=True)
    if len(units) > 1 and max(units[0][1], units[1][1]) <= min(units[0][1], units[1][1]) * 1.5:
        return max(units[0][1], units[1][1])
    return units[0][1]


def _scenery_mask(shape, ui_unit=None):
    """Keep stable scenery, scaling UI exclusions to the observed HUD size."""
    h, w = shape
    m = np.full((h, w), 255, np.uint8)
    unit = max(0, int(round(ui_unit or 0)))
    top = min(int(h * 0.4), max(int(h * 0.18), unit * 8))
    bottom = min(int(h * 0.18), max(int(h * 0.03), unit * 4))
    left = min(int(w * 0.28), max(int(w * 0.15), unit * 10))
    right = min(int(w * 0.28), max(int(w * 0.10), unit * 10))
    m[:top, :] = 0
    m[h - bottom:, :] = 0
    m[:, :left] = 0
    m[:, w - right:] = 0
    m[int(h * 0.38):int(h * 0.68), int(w * 0.38):int(w * 0.62)] = 0
    bar_h = min(int(h * 0.4), max(int(h * 0.28), unit * 8))
    bar_w = min(int(w * 0.75), max(int(w * 0.4), unit * 22))
    bar_x1 = max(0, w // 2 - bar_w // 2)
    bar_x2 = min(w, bar_x1 + bar_w)
    m[h - bar_h:, bar_x1:bar_x2] = 0
    m[int(h * 0.82):int(h * 0.96), int(w * 0.86):] = 0
    return m


def _work_image(img):
    """PIL image or RGB array -> greyscale, shrunk to _WORK_W wide."""
    import cv2

    arr = np.array(img.convert("RGB")) if hasattr(img, "convert") else img
    g = cv2.cvtColor(arr, cv2.COLOR_RGB2GRAY)
    h, w = g.shape
    return cv2.resize(g, (_WORK_W, int(h * _WORK_W / w)), interpolation=cv2.INTER_AREA)


class Homing:
    def __init__(self, ctx, settings=None):
        import cv2

        self.ctx = ctx
        self.cfg = {**HOME_DEFAULTS, **(settings or {})}
        self.orb = cv2.ORB_create(nfeatures=2500, scaleFactor=1.2, nlevels=8, fastThreshold=12)
        self.matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
        self.ref = None
        self.cal = None
        self.ref_image = None
        self.ref_ui_unit = None
        self.mask_ui_unit = None
        self.mask_ui_unit_ready = False
        self.pending_capture = None

    def prepare_view(self):
        """Zoom out and set the camera to the top-down homing view."""
        from pynput.mouse import Controller

        mouse = Controller()
        original_position = mouse.position
        zoom_out_duration = max(0.0, float(self.cfg["zoom_out_duration_sec"]))
        deadline = time.monotonic() + zoom_out_duration
        while not self.ctx.stopped:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            mouse.scroll(0, -1)
            if not self.ctx.sleep(min(0.1, remaining), exact=True):
                return False
        if self.ctx.stopped:
            return False
        screen_width, screen_height = pyautogui.size()
        target_x = screen_width // 2
        target_y = min(max(0, round(screen_height * 0.35)), max(0, screen_height - 1))
        mouse.position = (target_x, target_y)
        if not self.ctx.sleep(0.5, exact=True):
            return False

        input_pause = inp.PAUSE
        inp.PAUSE = 0
        try:
            pan_distance_px = max(0.0, float(self.cfg["pan_view_distance_px"]))
            pan_duration_sec = max(0.0, float(self.cfg["pan_view_duration_sec"]))
            pan_steps = math.ceil(pan_distance_px / 100)
            step_duration = pan_duration_sec / pan_steps if pan_steps else 0
            inp.mouseDown(button="right")
            try:
                if not self.ctx.sleep(0.05, exact=True):
                    return False
                for _ in range(pan_steps):
                    self.ctx._nudge(0, 100)
                    if step_duration and not self.ctx.sleep(step_duration, exact=True):
                        return False
            finally:
                inp.mouseUp(button="right")
        finally:
            try:
                inp.PAUSE = input_pause
            finally:
                mouse.position = original_position
        return True

    # ---- home picture + calibration ----------------------------------------------------------------
    def _features(self, img, ui_unit=None):
        return self.orb.detectAndCompute(img, _scenery_mask(img.shape, ui_unit))

    def _set_reference(self, img):
        self.ref_image = img
        config = getattr(self.ctx, "config", {})
        self.ref_ui_unit = _hud_ui_unit(img, config.get("hud", {}))
        self.ref = self._features(img, self.ref_ui_unit)
        self.mask_ui_unit = self.ref_ui_unit
        self.mask_ui_unit_ready = False

    def load(self, route_name):
        """Load a route's home. False if it is missing."""
        png, js = home_paths(route_name)
        if not (png.is_file() and js.is_file()):
            return False
        from PIL import Image

        with Image.open(png) as im:
            self._set_reference(_work_image(im))
        self.cal = json.loads(js.read_text(encoding="utf-8"))
        return True

    def capture(self, route_name, defer_save=False):
        """Capture a route's home and calibrate how the view moves per second of D and W."""
        shot = pyautogui.screenshot()
        self._set_reference(_work_image(shot))
        step = self.cfg["calibration_step_sec"]
        base = self.look()
        self._hold({"d": step}); self.ctx.sleep(self.cfg["settle_sec"], exact=True)
        right = self.look()
        self._hold({"a": step}); self.ctx.sleep(self.cfg["settle_sec"], exact=True)
        self._hold({"w": step}); self.ctx.sleep(self.cfg["settle_sec"], exact=True)
        fwd = self.look()
        self._hold({"s": step}); self.ctx.sleep(self.cfg["settle_sec"], exact=True)
        if not all(self._reliable_measurement(m) for m in (base, right, fwd)):
            self.ctx.log("Couldn't see enough scenery to calibrate. Pick a home spot with more of the street in view.")
            return False
        self.cal = {
            "x_per_sec_D": (right["x"] - base["x"]) / step,
            "y_per_sec_W": (fwd["y"] - base["y"]) / step,
            "s_per_sec_W": (fwd["s"] - base["s"]) / step,
        }
        if abs(self.cal["x_per_sec_D"]) < 0.005 or abs(self.cal["y_per_sec_W"]) < 0.005:
            self.ctx.log("Calibration: the view barely changed when moving. Pick a home spot with closer scenery.")
            return False
        image = BytesIO()
        shot.save(image, format="PNG")
        self.pending_capture = (Path(route_name).stem, image.getvalue(), dict(self.cal))
        if not defer_save:
            self.save_capture(route_name)
        return True

    def save_capture(self, route_name, additional_files=None):
        """Persist a successful capture, optionally deferred until route recording completes."""
        if self.pending_capture is None:
            return False
        captured_name, image, calibration = self.pending_capture
        if captured_name != Path(route_name).stem:
            raise ValueError("The pending home capture belongs to a different route.")
        png, js = home_paths(route_name, saving=True)
        files = {
            png: image,
            js: (json.dumps(calibration, indent=1) + "\n").encode("utf-8"),
        }
        files.update(additional_files or {})
        atomic_write_many(files)
        self.pending_capture = None
        return True

    # ---- seeing --------------------------------------------------------------------------------------
    def measure(self, img):
        import cv2

        if not getattr(self, "mask_ui_unit_ready", False):
            hud = getattr(self.ctx, "config", {}).get("hud", {})
            live_unit = _hud_ui_unit(img, hud)
            units = [unit for unit in (getattr(self, "ref_ui_unit", None), live_unit) if unit is not None]
            self.mask_ui_unit = max(units) if units else None
            ref_image = getattr(self, "ref_image", None)
            if ref_image is not None:
                self.ref = self._features(ref_image, self.mask_ui_unit)
            self.mask_ui_unit_ready = True
        kr, dr = self.ref
        kc, dc = self._features(img, getattr(self, "mask_ui_unit", None))
        if dr is None or dc is None or len(kc) < 10:
            return {"n": 0, "matches": 0, "x": 0.0, "y": 0.0, "s": 0.0,
                    "spread_x": 0.0, "spread_y": 0.0}
        good = [p[0] for p in self.matcher.knnMatch(dr, dc, k=2)
                if len(p) == 2 and p[0].distance < 0.75 * p[1].distance]
        if len(good) < 12:
            return {"n": 0, "matches": len(good), "x": 0.0, "y": 0.0, "s": 0.0,
                    "spread_x": 0.0, "spread_y": 0.0}
        src = np.float32([kr[m.queryIdx].pt for m in good])
        dst = np.float32([kc[m.trainIdx].pt for m in good])
        M, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0,
                                             maxIters=3000, confidence=0.995)
        if M is None or inl is None:
            return {"n": 0, "matches": len(good), "x": 0.0, "y": 0.0, "s": 0.0,
                    "spread_x": 0.0, "spread_y": 0.0}
        inliers = inl.ravel().astype(bool)
        points = src[inliers]
        h, w = img.shape
        c = np.array([w * 0.5, h * 0.55, 1.0])  # roughly where your character stands
        moved = M @ c
        spread = np.ptp(points, axis=0) / [w, h] if len(points) else (0.0, 0.0)
        return {
            "x": float((moved[0] - c[0]) / w),
            "y": float((moved[1] - c[1]) / h),
            "s": float(np.log(np.hypot(M[0, 0], M[1, 0]))),
            "n": int(inliers.sum()),
            "matches": len(good),
            "spread_x": float(spread[0]),
            "spread_y": float(spread[1]),
        }

    def _reliable_measurement(self, measure):
        inliers = measure.get("n", 0)
        matches = measure.get("matches", inliers)
        return (
            inliers >= self.cfg["min_points"]
            and matches >= inliers
            and inliers / max(matches, 1) >= 0.5
            and measure.get("spread_x", 0.0) >= 0.08
            and measure.get("spread_y", 0.0) >= 0.08
        )

    def look(self, tries=3):
        m = {"n": 0}
        for _ in range(tries):
            m = self.measure(_work_image(pyautogui.screenshot()))
            if self._reliable_measurement(m):
                break
            self.ctx.sleep(0.25, exact=True)
        return m

    # ---- moving --------------------------------------------------------------------------------------
    def _hold(self, key_times):
        """Hold several keys at once, each for its own time: {"d": 0.2, "w": 0.4}."""
        key_times = {k: t for k, t in key_times.items() if t > 0}
        start = time.time()
        try:
            for k in key_times:
                inp.keyDown(k)
                time.sleep(0.03)
            for k, t in sorted(key_times.items(), key=lambda kv: kv[1]):
                left = start + t - time.time()
                if left > 0 and not self.ctx.sleep(left, exact=True):
                    break
                inp.keyUp(k)
        finally:
            for k in key_times:
                inp.keyUp(k)

    def go_home(self):
        """Walk home. Returns True when there."""
        c = self.cfg
        stuck, prev, start, confirmations = 0, None, time.time(), 0
        forward_calibration_attempted = False
        last_measure = None
        unreliable_measurements = 0
        jump_forward_attempts = 0
        for move in range(1, c["max_moves"] + 1):
            if self.ctx.stopped:
                return False
            m = self.look()
            last_measure = m
            self.ctx.log(
                f"Homing {move}/{c['max_moves']}: matches={m.get('matches', m.get('n', 0))}, "
                f"inliers={m.get('n', 0)}, spread={m.get('spread_x', 0):.2f}x{m.get('spread_y', 0):.2f}, "
                f"x={m.get('x', 0):+.4f}, y={m.get('y', 0):+.4f}, scale={m.get('s', 0):+.4f}"
            )
            if not self._reliable_measurement(m):
                confirmations = 0
                unreliable_measurements += 1
                self.ctx.log(
                    f"Homing: scenery match is unreliable ({unreliable_measurements}/3); "
                    "not moving without a valid measurement."
                )
                if unreliable_measurements >= 3:
                    if jump_forward_attempts < 5:
                        jump_forward_attempts += 1
                        jump_duration = max(c["min_tap_sec"], min(0.3, c["max_tap_sec"]))
                        self.ctx.log(
                            f"Homing: trying short jump-forward recovery "
                            f"{jump_forward_attempts}/5 to recover scenery tracking."
                        )
                        self._hold({"w": jump_duration, "space": jump_duration})
                        if not self.ctx.sleep(c["settle_sec"], exact=True):
                            return False
                        unreliable_measurements = 0
                        confirmations, stuck, prev = 0, 0, None
                        continue
                    self.ctx.log("WARNING: homing stopped because scenery could not be tracked safely.")
                    return False
                self.ctx.sleep(c["settle_sec"], exact=True)
                continue
            unreliable_measurements = 0
            if "y_per_sec_W" not in self.cal and not forward_calibration_attempted:
                forward_calibration_attempted = True
                if self._calibrate_forward_y(m):
                    continue
                self.ctx.log("Homing: using legacy scale-based forward calibration")
            forward_rate = self.cal.get("y_per_sec_W")
            if forward_rate is None:
                forward_rate = self.cal.get("s_per_sec_W")
                depth = m["s"]
                depth_name = "scale"
            else:
                depth = m["y"]
                depth_name = "y"
            if forward_rate is None or abs(forward_rate) < 0.005:
                self.ctx.log("WARNING: no valid forward calibration; can't safely correct depth")
                return False
            if abs(m["x"]) < c["tolerance_x"] and abs(depth) < c["tolerance_s"]:
                confirmations += 1
                if confirmations >= 2:
                    debug_path = None
                    if getattr(self.ctx, "config", {}).get("debug_images", False):
                        debug_dir = ROOT / "tests"
                        debug_dir.mkdir(parents=True, exist_ok=True)
                        debug_path = debug_dir / "debug_home.png"
                        pyautogui.screenshot().save(debug_path)
                    saved = f", saved {debug_path.name}" if debug_path else ""
                    self.ctx.log(
                        f"Home confirmed ({move - 1} moves, {time.time() - start:.1f}s); "
                        f"x={m['x']:+.4f}, {depth_name}={depth:+.4f}{saved}"
                    )
                    return True
                self.ctx.sleep(c["settle_sec"], exact=True)
                continue
            confirmations = 0
            need_d = -m["x"] / self.cal["x_per_sec_D"] * c["damping"]
            need_w = -depth / forward_rate * c["damping"]
            clamp = lambda v: min(max(abs(v), c["min_tap_sec"]), c["max_tap_sec"])  # noqa: E731
            plan = {}
            if abs(m["x"]) >= c["tolerance_x"]:
                plan["d" if need_d > 0 else "a"] = clamp(need_d)
            if abs(depth) >= c["tolerance_s"]:
                plan["w" if need_w > 0 else "s"] = clamp(need_w)
            err = abs(m["x"]) / c["tolerance_x"] + abs(depth) / c["tolerance_s"]
            stuck = stuck + 1 if prev is not None and err > prev * 0.9 else 0
            prev = err
            fine = err <= 3
            if stuck >= 2 and not fine:  # only jump when still far from home
                plan = {k: max(v, 0.3) for k, v in plan.items()}
                plan["space"] = max(plan.values())
            elif fine and plan:
                plan["shift"] = max(plan.values())
            if plan:
                self.ctx.log(
                    "Homing movement: " + ", ".join(f"{key}={seconds:.2f}s" for key, seconds in plan.items())
                )
            self._hold(plan)
            self.ctx.sleep(c["settle_sec"], exact=True)
        if last_measure is None:
            self.ctx.log("WARNING: homing stopped before obtaining a scenery measurement")
        else:
            self.ctx.log(
                "WARNING: couldn't get home; final measurement "
                f"x={last_measure.get('x', 0):+.4f}, y={last_measure.get('y', 0):+.4f}, "
                f"scale={last_measure.get('s', 0):+.4f}, inliers={last_measure.get('n', 0)}"
            )
        return False

    def _calibrate_forward_y(self, base):
        step = self.cfg["calibration_step_sec"]
        self.ctx.log(f"Homing calibration probe: W then S for {step:.2f}s each")
        self._hold({"w": step})
        if not self.ctx.sleep(self.cfg["settle_sec"], exact=True):
            return False
        forward = self.look()
        if self.ctx.stopped:
            return False
        self._hold({"s": step})
        if not self.ctx.sleep(self.cfg["settle_sec"], exact=True):
            return False
        if not self._reliable_measurement(forward):
            self.ctx.log("Homing calibration probe failed: scenery was not reliably matched after W")
            return False
        rate = (forward["y"] - base["y"]) / step
        self.ctx.log(
            f"Homing calibration probe: y {base['y']:+.4f} -> {forward['y']:+.4f}, "
            f"y_per_sec_W={rate:+.4f}"
        )
        if abs(rate) < 0.005:
            return False
        self.cal["y_per_sec_W"] = rate
        return True

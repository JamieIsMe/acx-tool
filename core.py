"""Shared helpers every mode can use: input, screen matching, timing, logging, stopping."""

import json
import platform
import random
import threading
import time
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

ROOT = Path(__file__).parent
CONFIG_PATH = ROOT / "config.json"
ROUTES_DIR = ROOT / "routes"
OPPOSITE = {"w": "s", "s": "w", "a": "d", "d": "a"}

pyautogui.FAILSAFE = True  # slam the mouse into a screen corner to abort

# Roblox on Windows often ignores normal simulated keys; pydirectinput fixes that.
inp = pyautogui
if platform.system() == "Windows":
    try:
        import pydirectinput as inp  # type: ignore
        inp.PAUSE = 0.02
    except ImportError:
        print("[warn] pydirectinput not installed - keys may not register in Roblox.")

# Retina / HiDPI: screenshots are bigger than click coordinates.
_shot_w = pyautogui.screenshot().size[0]
SCALE = _shot_w / pyautogui.size()[0]


def load_config():
    with open(CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


class Context:
    """Handed to each mode. Wraps the stop signal, config and logging."""

    def __init__(self, config, log_callback=None, option=""):
        self.config = config
        self.option = option.strip()  # text from the app's "Option" box (e.g. a map name)
        self.stop_event = threading.Event()
        self._log_cb = log_callback
        self.jitter_amount = config.get("human_jitter", 0.25)

    # ---- control -------------------------------------------------------
    @property
    def stopped(self):
        return self.stop_event.is_set()

    def stop(self):
        self.stop_event.set()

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
            except TypeError:  # older pydirectinput without the relative option
                inp.moveRel(dx, dy)

    def click(self, x=None, y=None, method=0):
        """Roblox-friendly click. method 0: glide in with real relative movement then click
        (pydirectinput). method 1: same idea through pyautogui's different Windows API.
        Callers that verify clicks alternate the method on retries."""
        use = inp if method % 2 == 0 else pyautogui
        if x is not None:
            use.moveTo(x - 24, y)
            self.sleep(0.05, exact=True)
            for _ in range(4):  # glide the last bit so the button sees the cursor arrive
                if method % 2 == 0:
                    self._nudge(6, 0)
                else:
                    pyautogui.moveRel(6, 0)
                self.sleep(0.02, exact=True)
            use.moveTo(x, y)
            self._nudge(1, 1)
            self._nudge(-1, -1)
            self.sleep(0.2, exact=True)
        use.mouseDown()
        self.sleep(0.1, exact=True)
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
        """Return (x, y) of an image from images/ on screen, or None."""
        if not image_name:
            return None
        path = ROOT / "images" / image_name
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

    def locate_box(self, image_name, confidence=None):
        """Return (x, y, w, h) of an image on screen in click coordinates, or None."""
        path = ROOT / "images" / (image_name or "")
        if not image_name or not path.is_file():
            return None
        try:
            b = pyautogui.locateOnScreen(
                str(path), confidence=confidence or self.config.get("match_confidence", 0.8), grayscale=True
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
            t0 = cv2.imread(str(ROOT / "images" / name), cv2.IMREAD_GRAYSCALE)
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


def find_white_chest(min_purple=40, min_cream=0.3):
    """The small raid chest: cream body with several bright purple studs. Found by colour,
    because it looks very different from different angles. Returns (x, y) in click coords or None.
    (The big key chest is gold, so it's never picked.)"""
    import cv2

    rgb = np.array(pyautogui.screenshot())
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    H, S, V = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    purple = ((H >= 135) & (H <= 165) & (S > 120) & (V > 120)).astype(np.uint8)
    cream = ((S < 70) & (V > 200)).astype(np.uint8)
    k = max(15, int(rgb.shape[1] * 0.06))  # group studs belonging to one chest
    n, lab, stats, _ = cv2.connectedComponentsWithStats(cv2.dilate(purple, np.ones((k, k), np.uint8)))
    best = None
    for i in range(1, n):
        x, y, w, h, _ = stats[i]
        mask = lab[y:y + h, x:x + w] == i
        p = int(purple[y:y + h, x:x + w][mask].sum())
        if p < min_purple * SCALE * SCALE:
            continue
        cr = float(cream[y:y + h, x:x + w][mask].mean())
        if cr < min_cream:
            continue
        parts = cv2.connectedComponents(purple[y:y + h, x:x + w] * mask.astype(np.uint8))[0] - 1
        if parts < 3:
            continue
        if not best or p * cr > best[0]:
            best = (p * cr, (int((x + w / 2) / SCALE), int((y + h / 2) / SCALE)))
    return best[1] if best else None


def capture_screenshot(name, delay=3):
    (ROOT / "images").mkdir(exist_ok=True)
    time.sleep(delay)
    out = ROOT / "images" / f"{name}_full.png"
    pyautogui.screenshot(str(out))
    return out


class HUD:
    """Reads the raid HUD: enemies-left number and room number (e.g. 1/4).

    The skull and map-pin icons are found on screen; the number next to each one is
    watched for changes. No text reading needed:
      - enemies number changed  -> something died (or spawned): fighting is happening
      - enemies number == 0     -> compared against images/hud_enemies_zero.png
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
        zero = ROOT / "images" / c["enemies_zero"]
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
        if z.shape[0] > img.shape[0] or z.shape[1] > img.shape[1]:
            z = cv2.resize(z, (min(z.shape[1], img.shape[1]), min(z.shape[0], img.shape[0])))
        score = cv2.matchTemplate(img, z, cv2.TM_CCOEFF_NORMED).max()
        return score >= self.cfg["zero_confidence"]

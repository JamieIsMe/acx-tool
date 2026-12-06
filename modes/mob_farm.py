"""Mob Farm offers timed input replay and enemy-detection farming.

Timed recordings save keys, mouse clicks, and timing under the active profile's farms/timed/. Enemy
recordings save click positions under the active profile's farms/targeted/ and advance after the
leaving-combat image appears. Compatible legacy recordings inside the active profile remain readable.
"""

import json
import re
import time

import pyautogui
from pynput import keyboard, mouse

from core import SHARED_DIR, data_path, inp, profile_dir, save_dir
from icon import IconMatcher
from . import Mode, register
from .raid import RaidMode

TIMED = "timed"
TARGETED = "targeted"
LEGACY_TARGETED = "enemy"
DEFAULT_ATTACK_ICON_SCORE = 0.7


def _pause_duration(ctx):
    return getattr(ctx, "pause_seconds", 0.0)


def _pause_at_safe_point(ctx, point):
    pause = getattr(ctx, "pause_at_safe_point", None)
    if not pause:
        return not ctx.stopped, 0.0
    before = _pause_duration(ctx)
    result = pause(point, "Mob Farm")
    return result, _pause_duration(ctx) - before


def _pause_aware_sleep(ctx, seconds, point):
    sleep = getattr(ctx, "pause_aware_sleep", None)
    before = _pause_duration(ctx)
    if sleep:
        result = sleep(seconds, point, "Mob Farm", exact=True)
    else:
        result = ctx.sleep(seconds, exact=True)
    return result, _pause_duration(ctx) - before


class _LeavingCombatSearch:
    """Find the banner full-screen once, then track it inside a padded local region."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.region = None

    def find(self, image_name):
        box = self.ctx.locate_box(image_name, region=self.region)
        if box is None:
            return None

        x, y, width, height = box
        screen_width, screen_height = pyautogui.size()
        padding = 100
        left, top = max(0, x - padding), max(0, y - padding)
        right = min(screen_width, x + width + padding)
        bottom = min(screen_height, y + height + padding)
        self.region = (left, top, right - left, bottom - top)
        return x + width // 2, y + height // 2


DEFAULTS = {
    "image": "leaving_combat.png",   # appears when the champions have killed the mob
    "combat_timeout_sec": 30,        # give up waiting for a kill after this long and move on
    "clear_wait_sec": 6,             # wait for the previous banner to disappear before watching for a new one
    "after_kill_delay_sec": 0.5,     # pause after the image appears, before the next click
    "post_click_wait_sec": 3,        # let the previous combat banner clear before checking for another kill
    "enemy_check": True,             # hover each mob spot and look for enemy_image before clicking
    "enemy_image": "attack_icons/attack.png",
    "enemy_search_radius": 200,
    "enemy_min_score": DEFAULT_ATTACK_ICON_SCORE,
    "respawn_wait_sec": 1,
    "hover_settle_sec": 0.1,
}

SPECIAL = {
    "space": "space", "enter": "enter", "tab": "tab", "esc": "esc", "backspace": "backspace",
    "shift": "shift", "shift_l": "shift", "shift_r": "shiftright",
    "ctrl": "ctrl", "ctrl_l": "ctrl", "ctrl_r": "ctrlright",
    "alt": "alt", "alt_l": "alt", "alt_r": "altright", "alt_gr": "altright",
    "up": "up", "down": "down", "left": "left", "right": "right",
    "caps_lock": "capslock", "page_up": "pageup", "page_down": "pagedown",
    "home": "home", "end": "end", "insert": "insert", "delete": "delete",
    **{f"f{i}": f"f{i}" for i in range(1, 13)},
}


def key_name(key):
    """Return a pynput key name understood by the replay input library, if supported."""
    vk = getattr(key, "vk", None)
    if vk is not None and (0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39):
        return chr(vk).lower()
    char = getattr(key, "char", None)
    if char and char.isprintable() and len(char) == 1:
        return char.lower()
    name = getattr(key, "name", None)
    return SPECIAL.get(name) if name else None


def search_region(x, y, radius):
    """Return a clamped (left, top, width, height) region of +/- radius px around (x, y)."""
    sw, sh = pyautogui.size()
    r = max(1, int(radius))
    x0 = max(0, int(x) - r)
    y0 = max(0, int(y) - r)
    x1 = min(sw, int(x) + r)
    y1 = min(sh, int(y) + r)
    return (x0, y0, max(1, x1 - x0), max(1, y1 - y0))


def safe_name(name):
    return re.sub(r'[<>:"/\\|?*]', "", name).strip()


def farm_dirs():
    """Return only the active profile's recording folder."""
    profile = profile_dir()
    return [profile / "farms"] if profile is not None else []


def attack_icon_paths(legacy_image=None):
    """Return profile-first templates sorted by filename, then configured and legacy paths."""
    roots = []
    profile = profile_dir()
    if profile is not None:
        roots.append(profile / "images" / "attack_icons")
    roots.append(SHARED_DIR / "images" / "attack_icons")

    paths = []
    seen = set()
    for root in roots:
        if root.is_dir():
            for path in sorted(root.glob("*.png"), key=lambda item: item.name.casefold()):
                if path.is_file() and path not in seen:
                    paths.append(path)
                    seen.add(path)

    for name in dict.fromkeys((legacy_image, "attack.png")):
        if name:
            path = data_path("images", name)
            if path.is_file() and path not in seen:
                paths.append(path)
                seen.add(path)
    return paths


def attack_icon_min_score(configured):
    """Return a valid configured image-match threshold."""
    return max(0.0, min(1.0, float(configured)))


def _click_is_in_app(x, y, region):
    if not isinstance(region, (tuple, list)) or len(region) != 4:
        return False
    left, top, width, height = region
    return left <= x < left + width and top <= y < top + height


def recording_path(name, farm_type):
    """Find a mode-specific or legacy recording inside the active profile only."""
    dirs = farm_dirs()
    if not dirs:
        return None
    mode_folders = [folder / farm_type for folder in dirs]
    if farm_type == TARGETED:
        mode_folders.extend(folder / LEGACY_TARGETED for folder in dirs)
    for mode_folder in mode_folders:
        specific = mode_folder / f"{name}.json"
        if specific.exists():
            return specific
    for folder in dirs:
        legacy = folder / f"{name}.json"
        if legacy.exists():
            return legacy
    return dirs[0] / farm_type / f"{name}.json"


def farm_names(farm_type):
    """List this profile's recordings for a mode, including legacy flat files."""
    names = set()
    for folder in farm_dirs():
        mode_folders = [folder / farm_type]
        if farm_type == TARGETED:
            mode_folders.append(folder / LEGACY_TARGETED)
        for mode_folder in mode_folders:
            if mode_folder.exists():
                names.update(p.stem for p in mode_folder.glob("*.json"))
        if not folder.exists():
            continue
        for path in folder.glob("*.json"):
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError):
                names.add(path.stem)
                continue
            if farm_type == TIMED and "events" in data and "clicks" not in data:
                names.add(path.stem)
            elif farm_type == TARGETED and "clicks" in data:
                names.add(path.stem)
    return sorted(names)


def click_points(name, farm_type=TARGETED):
    """Where a recording clicks, in order: [(x, y, label)]. Right clicks are labelled e.g. '2 R'.
    Empty list if the recording doesn't exist."""
    path = recording_path(name, farm_type)
    if not name or path is None or not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if "clicks" in data:
        return [(x, y, f"{n} R" if b == "right" else str(n)) for n, (x, y, b) in enumerate(data["clicks"], 1)]
    points, n = [], 0  # older recording: pick the clicks out of the timed events
    for a in MobFarmMode.to_actions(data.get("events", [])):
        if a[1] in ("click", "press"):
            n += 1
            points.append((a[3], a[4], f"{n} R" if a[2] == "right" else str(n)))
    return points


@register
class MobFarmMode(Mode):
    name = "Mob Farm"
    description = ("Choose Timed Replay to record and repeat mouse clicks, key presses, and their timing, or "
                   "Enemy Detection to record mob positions and advance as enemies die. Stop with F8.")
    config_key = "mob_farm"
    order = 2
    option_kind = "farms"
    option_label = "Recording"
    actions = ("Play", "Record")

    def info(self, config):
        return f"Moves on to the next mob when images/{config.get('mob_farm', {}).get('image', DEFAULTS['image'])} appears"

    def run(self, ctx):
        if getattr(ctx, "action", "Play") == "Record":
            self.record(ctx, getattr(ctx, "farm_type", TARGETED))
        else:
            self.play(ctx, getattr(ctx, "farm_type", TARGETED))

    # ---- recording -----------------------------------------------------------------
    def record(self, ctx, farm_type=TARGETED):
        if farm_type == TIMED:
            self.record_timed(ctx)
        else:
            self.record_enemies(ctx)

    def record_enemies(self, ctx):
        name = safe_name(ctx.option)
        if not name:
            ctx.log("Enter a name for the recording first.")
            return
        stop_key = ctx.config.get("stop_hotkey", "f8").upper()
        clicks = []
        excluded_region = getattr(ctx, "excluded_click_region", None)

        def on_click(x, y, button, pressed):
            b = {mouse.Button.left: "left", mouse.Button.right: "right"}.get(button)
            if (b and pressed and not ctx.stopped
                    and not _click_is_in_app(x, y, excluded_region)):  # a new click = the button going down
                clicks.append([int(x), int(y), b])
                ctx.log(f"Click #{len(clicks)} detected{' (right)' if b == 'right' else ''} at x={int(x)}, y={int(y)}")

        ctx.log(f"Recording '{name}'. Click each mob in the order to farm them; press {stop_key} when done.")
        ml = mouse.Listener(on_click=on_click)
        ml.start()
        while not ctx.stopped:
            ctx.sleep(0.1, exact=True)
        ml.stop()

        if not clicks:
            ctx.log("No clicks were recorded; not saving.")
            return
        out = save_dir("farms") / TARGETED / f"{name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"name": name, "recorded": time.strftime("%Y-%m-%d %H:%M"), "clicks": clicks}, f, indent=1)
        ctx.log(f"Saved {out.name}: {len(clicks)} click{'s' if len(clicks) != 1 else ''}.")

    def record_timed(self, ctx):
        name = safe_name(ctx.option)
        if not name:
            ctx.log("Enter a name for the recording first.")
            return
        stop_key = ctx.config.get("stop_hotkey", "f8").lower()
        ignored = {stop_key, "f6", "f7"}
        events, held = [], set()
        excluded_region = getattr(ctx, "excluded_click_region", None)
        ignored_mouse_buttons, mouse_down_events = set(), {}
        started = {"at": None}

        def now():
            if started["at"] is None:
                started["at"] = time.time()
                ctx.log("Recording started (first input)")
            return round(time.time() - started["at"], 3)

        def on_press(key):
            key_str = key_name(key)
            if key_str and key_str not in ignored and key_str not in held:
                held.add(key_str)
                events.append([now(), "key_down", key_str])

        def on_release(key):
            key_str = key_name(key)
            if key_str in held:
                held.discard(key_str)
                events.append([now(), "key_up", key_str])

        def on_click(x, y, button, pressed):
            button_name = {mouse.Button.left: "left", mouse.Button.right: "right"}.get(button)
            if not button_name:
                return
            in_app = _click_is_in_app(x, y, excluded_region)
            if pressed:
                if in_app:
                    ignored_mouse_buttons.add(button_name)
                    return
                event = [now(), "mouse_down", button_name, int(x), int(y)]
                events.append(event)
                mouse_down_events[button_name] = event
            elif button_name in ignored_mouse_buttons:
                ignored_mouse_buttons.discard(button_name)
            elif in_app:
                down_event = mouse_down_events.pop(button_name, None)
                if down_event is not None:
                    events[:] = [event for event in events if event is not down_event]
            else:
                events.append([now(), "mouse_up", button_name, int(x), int(y)])
                mouse_down_events.pop(button_name, None)

        ctx.log(f"Recording '{name}'. Play normally; press {stop_key.upper()} when the loop should repeat.")
        kl = keyboard.Listener(on_press=on_press, on_release=on_release)
        ml = mouse.Listener(on_click=on_click)
        kl.start()
        ml.start()
        while not ctx.stopped:
            ctx.sleep(0.1, exact=True)
        kl.stop()
        ml.stop()

        if not events:
            ctx.log("Nothing was recorded; not saving.")
            return
        length = round(time.time() - started["at"], 3)
        for key_str in sorted(held):
            events.append([length, "key_up", key_str])
        out = save_dir("farms") / TIMED / f"{name}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"name": name, "recorded": time.strftime("%Y-%m-%d %H:%M"),
                       "length": length, "events": events}, f, indent=1)
        keys = sum(event[1] == "key_down" for event in events)
        clicks = sum(event[1] == "mouse_down" for event in events)
        ctx.log(f"Saved {out.name}: {length:.1f}s loop, {keys} key presses, {clicks} clicks.")

    # ---- playback ------------------------------------------------------------------
    def play(self, ctx, farm_type=TARGETED):
        name = ctx.option
        path = recording_path(name, farm_type)
        if path is None:
            ctx.log("Select a profile before playing Mob Farm recordings.")
            return
        if not path.exists():
            ctx.log(f"No recording called '{name}'.")
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if farm_type == TIMED:
            if "events" not in data or "clicks" in data:
                ctx.log(f"'{name}' is not a timed replay recording.")
                return
            if not self._ensure_auto_attack(ctx):
                return
            self.play_timed(ctx, name, data)
            return
        if "clicks" not in data:
            ctx.log(f"'{name}' is not an enemy detection recording.")
            return

        s = {**DEFAULTS, **self.settings(ctx)}
        image = s["image"]
        if not data_path("images", image).is_file():
            ctx.log(f"Error: images/{image} is missing. Crop it from a screenshot of the 'leaving combat' text.")
            return
        if not self._ensure_auto_attack(ctx):
            return
        matcher = self._load_enemy_matcher(ctx, s)
        leaving_combat_search = _LeavingCombatSearch(ctx)
        clicks = data["clicks"]
        ctx.log(f"Playing '{name}' on a loop: {len(clicks)} mob{'s' if len(clicks) != 1 else ''}, "
                f"moving on when {image} appears.")
        loops = 0
        while not ctx.stopped:
            for i, (x, y, button) in enumerate(clicks, 1):
                if ctx.stopped:
                    break
                if matcher is not None and not self._wait_for_mob(ctx, matcher, x, y, s, i, len(clicks)):
                    if ctx.stopped:
                        break
                    continue
                if not _pause_at_safe_point(ctx, "next mob click")[0]:
                    break
                ctx.log(f"Mob {i}/{len(clicks)}: clicking x={x}, y={y}")
                self._click(ctx, x, y, button)
                if not _pause_aware_sleep(ctx, s["post_click_wait_sec"], "next mob action")[0]:
                    break
                if not self._wait_for(
                        ctx, image, present=False, timeout=s["clear_wait_sec"], locator=leaving_combat_search):
                    if ctx.stopped:
                        break
                    ctx.log(f"WARNING: {image} still visible after {s['clear_wait_sec']}s; moving on to the next mob")
                    continue
                if self._wait_for(
                        ctx, image, present=True, timeout=s["combat_timeout_sec"], locator=leaving_combat_search):
                    ctx.log(f"Mob {i} down")
                    if not _pause_aware_sleep(
                            ctx, s["after_kill_delay_sec"], "next mob action")[0]:
                        break
                elif not ctx.stopped:
                    ctx.log(f"WARNING: {image} not seen within {s['combat_timeout_sec']}s; moving on to the next mob")
            if ctx.stopped:
                break
            loops += 1
            ctx.log(f"Loop {loops} done")
        ctx.log(f"Mob Farm stopped after {loops} loop{'s' if loops != 1 else ''}.")

    @staticmethod
    def _ensure_auto_attack(ctx):
        raid = RaidMode()
        raid._auto_checked = 0.0
        raid._auto_last = "unchecked"
        raid._auto_box = None
        if not raid.ensure_auto_attack(ctx, ctx.config.get("raid", {})):
            ctx.log("Cannot confirm auto-attack is on; Mob Farm stopped.")
            return False
        return True

    @staticmethod
    def _load_enemy_matcher(ctx, s):
        if not s.get("enemy_check"):
            return None
        icon_paths = attack_icon_paths(s.get("enemy_image"))
        if not icon_paths:
            ctx.log("Enemy check off: no attack icon PNGs found in images/attack_icons or images/attack.png.")
            return None
        try:
            return IconMatcher(icon_paths, min_score=attack_icon_min_score(s["enemy_min_score"]))
        except Exception as e:
            ctx.log(f"Enemy check off: couldn't load attack icon images ({e}).")
            return None

    def _wait_for_mob(self, ctx, matcher, x, y, s, idx, total):
        """Hover the mob spot and search for the enemy icon until found or respawn_wait_sec elapses."""
        end = time.time() + s["respawn_wait_sec"]
        logged = False
        while not ctx.stopped:
            continued, paused = _pause_at_safe_point(ctx, "enemy search")
            end += paused
            if not continued:
                return False
            if time.time() >= end:
                break
            self._move(ctx, x, y)
            if s["hover_settle_sec"] > 0:
                continued, paused = _pause_aware_sleep(
                    ctx, s["hover_settle_sec"], "enemy search"
                )
                end += paused
                if not continued:
                    return False
            if time.time() >= end:
                break
            gray = ctx.grab(search_region(x, y, s["enemy_search_radius"]))
            score, box = matcher.find(gray)
            if box is not None:
                return True
            if not logged:
                ctx.log(f"Mob {idx}/{total}: waiting for respawn (score {score:.2f})")
                logged = True
            if time.time() >= end:
                break
        if not ctx.stopped:
            ctx.log(f"WARNING: Mob {idx}/{total} didn't respawn within {s['respawn_wait_sec']}s; skipping")
        return False

    @staticmethod
    def _wait_for(ctx, image, present, timeout, locator=None):
        """Wait until the image is on screen (present=True) or gone (present=False).
        Returns True if that happened in time, False on timeout or stop."""
        end = time.time() + timeout
        while not ctx.stopped:
            continued, paused = _pause_at_safe_point(ctx, "combat image search")
            end += paused
            if not continued:
                return False
            find = locator.find if locator is not None else ctx.find
            if (find(image) is not None) == present:
                return True
            if time.time() >= end:
                return False
            continued, paused = _pause_aware_sleep(ctx, 0.1, "combat image search")
            end += paused
            if not continued:
                return False
        return False

    def _click(self, ctx, x, y, button="left"):
        self._move(ctx, x, y)
        inp.mouseDown(button=button)
        ctx.sleep(0.06, exact=True)
        inp.mouseUp(button=button)

    @staticmethod
    def _move(ctx, x, y):
        """Move to x, y with a tiny real movement so Roblox registers the hover before the click."""
        inp.moveTo(x, y)
        ctx._nudge(1, 0)
        ctx._nudge(-1, 0)

    # ---- older timed recordings (key presses + clicks with timing) ------------------------
    @staticmethod
    def to_actions(events):
        """Pair mouse down/up into quick clicks; anything else (e.g. a drag) stays press/release."""
        actions, used = [], set()
        for i, e in enumerate(events):
            if i in used:
                continue
            if e[1] == "mouse_down":
                t, _, b, x, y = e
                j = next((k for k in range(i + 1, len(events))
                          if events[k][1] == "mouse_up" and events[k][2] == b and k not in used), None)
                if j is not None:
                    t2, _, _, x2, y2 = events[j]
                    if t2 - t <= 0.4 and abs(x2 - x) <= 6 and abs(y2 - y) <= 6:
                        actions.append((t, "click", b, x, y))
                        used.add(j)
                        continue
                actions.append((t, "press", b, x, y))
            elif e[1] == "mouse_up":
                t, _, b, x, y = e
                actions.append((t, "release", b, x, y))
            else:
                actions.append((e[0], e[1], e[2]))
        return sorted(actions, key=lambda a: a[0])

    def play_timed(self, ctx, name, data):
        actions = self.to_actions(data["events"])
        length = data.get("length", actions[-1][0] if actions else 0)
        ctx.log(f"Playing timed recording '{name}' on a loop ({length:.1f}s each, {len(actions)} actions).")
        loops = 0
        while not ctx.stopped:
            self.play_once(ctx, actions, length)
            if ctx.stopped:
                break
            loops += 1
            ctx.log(f"Loop {loops} done")
        ctx.log(f"Mob Farm stopped after {loops} loop{'s' if loops != 1 else ''}.")

    def play_once(self, ctx, actions, length):
        start = time.time()
        keys, buttons = set(), set()
        try:
            for a in actions:
                while not ctx.stopped:
                    if not keys and not buttons:
                        continued, paused = _pause_at_safe_point(ctx, "next recorded input")
                        start += paused
                        if not continued:
                            return
                    wait = start + a[0] - time.time()
                    if wait <= 0:
                        break
                    if not keys and not buttons:
                        continued, paused = _pause_aware_sleep(
                            ctx, min(wait, 0.1), "next recorded input"
                        )
                        start += paused
                        if not continued:
                            return
                    elif not ctx.sleep(min(wait, 0.1), exact=True):
                        return
                if ctx.stopped:
                    return
                kind = a[1]
                if kind == "key_down":
                    inp.keyDown(a[2])
                    keys.add(a[2])
                elif kind == "key_up":
                    inp.keyUp(a[2])
                    keys.discard(a[2])
                elif kind == "click":
                    self._click(ctx, a[3], a[4], a[2])
                elif kind == "press":
                    self._move(ctx, a[3], a[4])
                    inp.mouseDown(button=a[2])
                    buttons.add(a[2])
                elif kind == "release":
                    inp.moveTo(a[3], a[4])
                    inp.mouseUp(button=a[2])
                    buttons.discard(a[2])
            while not ctx.stopped:
                rest = start + length - time.time()
                if rest <= 0:
                    break
                if not keys and not buttons:
                    continued, paused = _pause_at_safe_point(ctx, "next recorded loop")
                    start += paused
                    if not continued:
                        break
                    continued, paused = _pause_aware_sleep(
                        ctx, min(rest, 0.1), "next recorded loop"
                    )
                    start += paused
                    if not continued:
                        break
                elif not ctx.sleep(min(rest, 0.1), exact=True):
                    break
        finally:  # never leave a key or mouse button stuck down
            for k in keys:
                inp.keyUp(k)
            for b in buttons:
                inp.mouseUp(button=b)

"""Mob Farm: record your own clicks and key presses once, then replay them on a loop.

Record: type a name, press Start, click into Roblox (you have 5 seconds), then play normally.
        Key presses (with how long they're held) and left/right clicks (with where they happened)
        are recorded. Press F8 when the next loop should start: the gap between your last action
        and F8 becomes the wait at the end of every loop. Saved to farms/<name>.json.
Play:   pick a recording, press Start, click into Roblox. It repeats until F8.

Clicks are replayed at the same screen position, so keep the Roblox window where it was when
you recorded.
"""

import json
import re
import time

from pynput import keyboard, mouse

from core import ROOT, inp
from . import Mode, register

FARMS_DIR = ROOT / "farms"

# pynput special keys -> names that pydirectinput / pyautogui understand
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
    """A pynput key as a name the replay side can press, or None if we can't replay it."""
    vk = getattr(key, "vk", None)
    if vk is not None and (0x41 <= vk <= 0x5A or 0x30 <= vk <= 0x39):
        return chr(vk).lower()  # letters/digits by key, so Shift+1 is still "1"
    ch = getattr(key, "char", None)
    if ch and ch.isprintable() and len(ch) == 1:
        return ch.lower()
    name = getattr(key, "name", None)
    return SPECIAL.get(name) if name else None


def safe_name(name):
    return re.sub(r'[<>:"/\\|?*]', "", name).strip()


def click_points(name):
    """Where a recording clicks, in order: [(x, y, label)]. Right clicks are labelled e.g. '2 R'.
    A drag shows where it starts. Empty list if the recording doesn't exist."""
    path = FARMS_DIR / f"{name}.json"
    if not name or not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        events = json.load(f).get("events", [])
    points, n = [], 0
    for a in MobFarmMode.to_actions(events):
        if a[1] in ("click", "press"):
            n += 1
            points.append((a[3], a[4], f"{n} R" if a[2] == "right" else str(n)))
    return points


def farm_names():
    return sorted(p.stem for p in FARMS_DIR.glob("*.json")) if FARMS_DIR.exists() else []


@register
class MobFarmMode(Mode):
    name = "Mob Farm"
    description = ("Record your own key presses and clicks once, then replay them on a loop. "
                   "Record: play normally, press F8 when the loop should repeat. Play: repeats until F8.")
    order = 2
    option_kind = "farms"
    option_label = "Recording"
    actions = ("Play", "Record")

    def run(self, ctx):
        if getattr(ctx, "action", "Play") == "Record":
            self.record(ctx)
        else:
            self.play(ctx)

    # ---- recording -----------------------------------------------------------------
    def record(self, ctx):
        name = safe_name(ctx.option)
        if not name:
            ctx.log("Enter a name for the recording first.")
            return
        stop_key = ctx.config.get("stop_hotkey", "f8").lower()
        ignored = {stop_key, "f6", "f7"}
        events, held = [], set()
        st = {"t0": None}

        def now():
            if st["t0"] is None:
                st["t0"] = time.time()
                ctx.log("Recording started (first input)")
            return round(time.time() - st["t0"], 3)

        def on_press(key):
            n = key_name(key)
            if n and n not in ignored and n not in held:  # ignore key auto-repeat
                t = now()
                held.add(n)
                events.append([t, "key_down", n])

        def on_release(key):
            n = key_name(key)
            if n in held:
                held.discard(n)
                events.append([now(), "key_up", n])

        def on_click(x, y, button, pressed):
            b = {mouse.Button.left: "left", mouse.Button.right: "right"}.get(button)
            if b:
                events.append([now(), "mouse_down" if pressed else "mouse_up", b, int(x), int(y)])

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
        length = round(time.time() - st["t0"], 3)
        for n in sorted(held):  # anything still held when F8 was pressed gets released
            events.append([length, "key_up", n])
        FARMS_DIR.mkdir(exist_ok=True)
        out = FARMS_DIR / f"{name}.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"name": name, "recorded": time.strftime("%Y-%m-%d %H:%M"),
                       "length": length, "events": events}, f, indent=1)
        keys = sum(e[1] == "key_down" for e in events)
        clicks = sum(e[1] == "mouse_down" for e in events)
        ctx.log(f"Saved {out.name}: {length:.1f}s loop, {keys} key presses, {clicks} clicks.")

    # ---- playback ------------------------------------------------------------------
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

    def play(self, ctx):
        name = ctx.option
        path = FARMS_DIR / f"{name}.json"
        if not path.exists():
            ctx.log(f"No recording called '{name}'.")
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        actions = self.to_actions(data["events"])
        length = data.get("length", actions[-1][0] if actions else 0)
        ctx.log(f"Playing '{name}' on a loop ({length:.1f}s each, {len(actions)} actions).")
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
                wait = start + a[0] - time.time()
                if wait > 0 and not ctx.sleep(wait, exact=True):
                    return
                kind = a[1]
                if kind == "key_down":
                    inp.keyDown(a[2])
                    keys.add(a[2])
                elif kind == "key_up":
                    inp.keyUp(a[2])
                    keys.discard(a[2])
                elif kind == "click":
                    self._move(ctx, a[3], a[4])
                    inp.mouseDown(button=a[2])
                    time.sleep(0.06)
                    inp.mouseUp(button=a[2])
                elif kind == "press":
                    self._move(ctx, a[3], a[4])
                    inp.mouseDown(button=a[2])
                    buttons.add(a[2])
                elif kind == "release":
                    inp.moveTo(a[3], a[4])
                    inp.mouseUp(button=a[2])
                    buttons.discard(a[2])
            rest = start + length - time.time()
            if rest > 0:
                ctx.sleep(rest, exact=True)
        finally:  # never leave a key or mouse button stuck down
            for k in keys:
                inp.keyUp(k)
            for b in buttons:
                inp.mouseUp(button=b)

    @staticmethod
    def _move(ctx, x, y):
        """Move to x, y with a tiny real movement so Roblox registers the hover before the click."""
        inp.moveTo(x, y)
        ctx._nudge(1, 0)
        ctx._nudge(-1, 0)
        time.sleep(0.05)

"""Mob Farm: record where the mobs are once (click positions, in order), then farm them on a loop.

Record: type a name, press Start, click into Roblox (you have 5 seconds), then click each mob in the
        order you want them farmed. Every click is logged with its x, y position. Press F8 when you're
        done. Only the positions are saved (no timing), to farms/<name>.json.
Play:   pick a recording, press Start, click into Roblox. It clicks the first mob, waits for
        images/leaving_combat.png to appear (the champions killed it), clicks the next one, and so on.
        After the last mob it starts again from the first, until F8.

Clicks are replayed at the same screen position, so keep the Roblox window and camera where they
were when you recorded.

Recordings made by older versions (full timed key/click replays) still play the old way.
"""

import json
import re
import time

import pyautogui
from pynput import mouse

from core import ROOT, inp
from icon import IconMatcher
from . import Mode, register

FARMS_DIR = ROOT / "farms"

DEFAULTS = {
    "image": "leaving_combat.png",   # appears when the champions have killed the mob
    "combat_timeout_sec": 30,        # give up waiting for a kill after this long and move on
    "clear_wait_sec": 6,             # after post_click_wait_sec, wait up to this long for the previous banner to go
    "after_kill_delay_sec": 0.5,     # pause after the image appears, before the next click
    "post_click_wait_sec": 4,        # pause right after clicking so the previous kill's ~3.5s banner clears
    "enemy_check": True,             # hover each mob spot and look for enemy_image before clicking
    "enemy_image": "attack.png",
    "enemy_search_radius": 150,
    "enemy_min_score": 0.5,
    "respawn_wait_sec": 30,
    "hover_settle_sec": 0.25,
}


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


def click_points(name):
    """Where a recording clicks, in order: [(x, y, label)]. Right clicks are labelled e.g. '2 R'.
    Empty list if the recording doesn't exist."""
    path = FARMS_DIR / f"{name}.json"
    if not name or not path.exists():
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
    description = ("Record where the mobs are (click each one, in order), then farm them on a loop: click a mob, "
                   "wait for 'leaving combat' to show, click the next. Record: press F8 when done. Play: repeats until F8.")
    config_key = "mob_farm"
    order = 2
    option_kind = "farms"
    option_label = "Recording"
    actions = ("Play", "Record")

    def info(self, config):
        return f"Moves on to the next mob when images/{config.get('mob_farm', {}).get('image', DEFAULTS['image'])} appears"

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
        stop_key = ctx.config.get("stop_hotkey", "f8").upper()
        clicks = []

        def on_click(x, y, button, pressed):
            b = {mouse.Button.left: "left", mouse.Button.right: "right"}.get(button)
            if b and pressed and not ctx.stopped:  # a new click = the button going down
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
        FARMS_DIR.mkdir(exist_ok=True)
        out = FARMS_DIR / f"{name}.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"name": name, "recorded": time.strftime("%Y-%m-%d %H:%M"), "clicks": clicks}, f, indent=1)
        ctx.log(f"Saved {out.name}: {len(clicks)} click{'s' if len(clicks) != 1 else ''}.")

    # ---- playback ------------------------------------------------------------------
    def play(self, ctx):
        name = ctx.option
        path = FARMS_DIR / f"{name}.json"
        if not path.exists():
            ctx.log(f"No recording called '{name}'.")
            return
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if "clicks" not in data:
            self.play_timed(ctx, name, data)
            return

        s = {**DEFAULTS, **self.settings(ctx)}
        image = s["image"]
        if not (ROOT / "images" / image).is_file():
            ctx.log(f"Error: images/{image} is missing. Crop it from a screenshot of the 'leaving combat' text.")
            return
        matcher = self._load_enemy_matcher(ctx, s)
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
                ctx.log(f"Mob {i}/{len(clicks)}: clicking x={x}, y={y}")
                self._click(ctx, x, y, button)
                if s["post_click_wait_sec"] > 0 and not ctx.sleep(s["post_click_wait_sec"], exact=True):
                    break
                if not self._wait_for(ctx, image, present=False, timeout=s["clear_wait_sec"]):
                    if ctx.stopped:
                        break
                    ctx.log(f"WARNING: {image} still visible after {s['clear_wait_sec']}s; moving on to the next mob")
                    continue
                if self._wait_for(ctx, image, present=True, timeout=s["combat_timeout_sec"]):
                    ctx.log(f"Mob {i} down")
                    ctx.sleep(s["after_kill_delay_sec"])
                elif not ctx.stopped:
                    ctx.log(f"WARNING: {image} not seen within {s['combat_timeout_sec']}s; moving on to the next mob")
            if ctx.stopped:
                break
            loops += 1
            ctx.log(f"Loop {loops} done")
        ctx.log(f"Mob Farm stopped after {loops} loop{'s' if loops != 1 else ''}.")

    @staticmethod
    def _load_enemy_matcher(ctx, s):
        if not s.get("enemy_check"):
            return None
        enemy_image = s["enemy_image"]
        enemy_path = ROOT / "images" / enemy_image
        if not enemy_path.is_file():
            ctx.log(f"Enemy check off: images/{enemy_image} not found.")
            return None
        try:
            return IconMatcher(enemy_path, min_score=s["enemy_min_score"])
        except Exception as e:
            ctx.log(f"Enemy check off: couldn't load images/{enemy_image} ({e}).")
            return None

    def _wait_for_mob(self, ctx, matcher, x, y, s, idx, total):
        """Hover the mob spot and search for the enemy icon until found or respawn_wait_sec elapses."""
        end = time.time() + s["respawn_wait_sec"]
        logged = False
        while not ctx.stopped:
            self._move(ctx, x, y)
            if s["hover_settle_sec"] > 0 and not ctx.sleep(s["hover_settle_sec"], exact=True):
                return False
            gray = ctx.grab(search_region(x, y, s["enemy_search_radius"]))
            score, box = matcher.find(gray)
            if box is not None:
                return True
            if not logged:
                ctx.log(f"Mob {idx}/{total}: not detected yet (score {score:.2f}); continuing to next click")
                logged = True
                return False
            if time.time() >= end or not ctx.sleep(1.0, exact=True):
                break
        if not ctx.stopped:
            ctx.log(f"WARNING: Mob {idx}/{total} didn't respawn within {s['respawn_wait_sec']}s; skipping")
        return False

    @staticmethod
    def _wait_for(ctx, image, present, timeout):
        """Wait until the image is on screen (present=True) or gone (present=False).
        Returns True if that happened in time, False on timeout or stop."""
        end = time.time() + timeout
        while not ctx.stopped:
            if (ctx.find(image) is not None) == present:
                return True
            if time.time() >= end or not ctx.sleep(0.3, exact=True):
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
        ctx.sleep(0.05, exact=True)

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
        ctx.log(f"'{name}' is an older timed recording; replaying it the old way "
                f"({length:.1f}s each, {len(actions)} actions). Re-record it for image-based farming.")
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
                    self._click(ctx, a[3], a[4], a[2])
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

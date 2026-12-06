"""Raid mode.

Lobby:   click the first available map (in config priority order) and start it.
Raid:    random spawn -> walk to the route's home spot by watching the screen (compared with the
         home picture saved when recording), then replay that map's recorded route. At every fight stop,
         stand still so auto-attack works, watching the HUD's enemies-left counter:
           - counter reaches 0          -> room clear, walk back to the route spot, continue
           - counter stops changing     -> enemies are probably out of range: walk a small
                                           expanding square to find them, then walk back
         After each stage a "Choose a card" menu appears: pick a card (raid.cards.priority, else random), wait for the
         next stage to load, and continue the route (F7 markers in the recording).
         After the route ends (boss room), keep fighting the same way until the boss is beaten.
End:     walk to the small chest, press E, click through "Items Obtained", click Retry, confirm
         Retry, and the same raid starts again from Stage 1.

You can press Start in the lobby, at the start of a raid (type the map name in Option),
or on the end screen.
"""

import json
import random
import time
from pathlib import Path

import numpy as np
import pyautogui

import cards
from core import HUD, OPPOSITE, ROOT, Homing, data_path, route_path
from . import Mode, register


def _split(events):
    """Events -> segments: ("walk", [(t, action, key)...]) / ("fight", None) / ("stage", None)."""
    segments, cur, seg_start = [], [], 0.0
    for ev in events:
        if ev[1] in ("fight", "stage"):
            segments.append(("walk", [(t - seg_start, a, k) for t, a, k in cur]))
            segments.append((ev[1], None))
            cur, seg_start = [], None
        else:
            if seg_start is None:  # start walking right after a fight, no leftover pause
                seg_start = ev[0]
            cur.append(ev)
    if cur:
        segments.append(("walk", [(t - seg_start, a, k) for t, a, k in cur]))
    return segments


def load_route(file, reuse_first_stage=False, stages=3):
    """Load a recorded route. With reuse_first_stage, every stage replays Stage 1's path
    (all stages share the same rooms) and only the boss part is taken from after the last stage marker."""
    with open(route_path(file), encoding="utf-8") as f:
        segments = _split(json.load(f)["events"])
    if not reuse_first_stage:
        return segments
    groups, cur = [], []
    for seg in segments:
        if seg[0] == "stage":
            groups.append(cur)
            cur = []
        else:
            cur.append(seg)
    groups.append(cur)
    if len(groups) < 2:
        return segments  # no stage markers: nothing to reuse
    first, boss = groups[0], groups[-1]
    out = []
    for _ in range(stages):
        out += first + [("stage", None)]
    return out + boss


def route_uses_home(file):
    """Whether a route explicitly enables homing. Existing routes default to using a home."""
    with open(route_path(file), encoding="utf-8") as f:
        data = json.load(f)
    return data.get("use_home", True) if isinstance(data, dict) else True


def search_pattern(step_sec, n):
    """Expanding square: up, right, down down, left left, up up up, ..."""
    dirs = ["w", "d", "s", "a"]
    return [(dirs[i % 4], step_sec * (1 + i // 2)) for i in range(n)]


@register
class RaidMode(Mode):
    name = "Raid"
    description = ("Replays a recorded route: clears every room, picks cards, beats the boss, "
                   "then hits Retry and goes again. Join the desired raid first; start at spawn or on the results "
                   "screen. Lobby selection needs matching map images.")
    config_key = "raid"
    order = 1
    option_kind = "routes"
    option_label = "Route"

    def run(self, ctx):
        s = self.settings(ctx)
        if ctx.action in ("home", "reset_home"):
            self.run_home_action(ctx, s)
            return
        img = s["images"]
        maps = s["maps"]
        if ctx.option:
            # The route picked in the app. Routes not listed in config.json still work
            # (they just can't be picked from the raid lobby menu).
            maps = {ctx.option: maps.get(ctx.option, {"route": ctx.option, "select_image": None})}
        self.hud = HUD(ctx)
        self.raids = 0
        self.failed_raids = 0
        self.stop_reason = None
        self.raid_started_at = None
        self.completed_raid_seconds = 0.0
        self.completed_raid_count = 0
        self._auto_checked = 0.0
        self._auto_last = "unchecked"
        self._auto_box = None
        self.in_boss_stage = self.boss_seen = self.boss_dead = False
        self.boss_room_reached = self.route_completed = False
        self.in_boss_fight = False
        current = ctx.option if ctx.option in maps else None
        if current is None:
            recorded = [n for n, m in maps.items() if route_path(m["route"]).is_file()]
            current = recorded[0] if len(recorded) == 1 else None
        ctx.log(f"Raid mode on. Maps: {', '.join(maps)}")

        # Work out where we are so Start can be pressed from anywhere.
        if self.raid_over(ctx, img):
            state = "END"
        elif self.hud.setup():
            if current:
                ctx.log(f"Already in a raid; assuming spawn of Stage 1 on '{current}'")
                state = "RAID"
            else:
                ctx.log("In a raid but no map given: type the map name in Option to follow its route")
                state = "BOSS_ONLY"
        else:
            state = "LOBBY"
        while not ctx.stopped:
            if state == "LOBBY":
                current = self.pick_map(ctx, maps, img)
                state = "WAIT" if current else "RECOVER_SOON"
            elif state == "WAIT":
                state = self.wait_for_raid(ctx, img)
            elif state == "RAID":
                state = self.play_raid(ctx, s, img, current, maps[current]) if current else "BOSS_ONLY"
            elif state == "BOSS_ONLY":
                state = self.fight_until_results(ctx, s, img)
            elif state in ("AUTO_ATTACK_ERROR", "HOMING_ERROR"):
                if state == "AUTO_ATTACK_ERROR":
                    self.stop_reason = "Auto-attack could not be verified in the required state."
                    ctx.log(f"Raid stopped because {self.stop_reason.lower()}")
                else:
                    self.stop_reason = "Homing did not complete safely."
                    ctx.log(f"Raid stopped because {self.stop_reason.lower()}")
                break
            elif state == "STOP":
                break
            elif state in ("NO_PROGRESS", "TIMEOUT"):
                if self.raid_over(ctx, img):
                    state = "END"
                    continue
                if self.wait_for_raid_end(ctx, s, img):
                    state = "END"
                    continue
                self.stop_reason = "A fight could not be confirmed clear."
                ctx.log(
                    "Raid stopped because a fight could not be confirmed clear; "
                    "correct the position or HUD and restart."
                )
                break
            elif state == "END":
                state = self.end_sequence(ctx, s, img)
            elif state == "RECOVER_SOON":
                ctx.sleep(3)
                state = self.recover(ctx, img)
            else:
                state = self.recover(ctx, img)

        if self.raid_started_at is not None:
            self._finish_raid_timer(ctx, completed=False)
        ctx.log(f"Raid mode stopped. Raids completed: {self.raids}; raids failed: {self.failed_raids}")

    @staticmethod
    def _format_duration(seconds):
        total = max(0, int(seconds))
        minutes, seconds = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        return f"{hours}:{minutes:02d}:{seconds:02d}" if hours else f"{minutes}:{seconds:02d}"

    def _start_raid_timer(self):
        self.raid_started_at = time.monotonic()

    def _finish_raid_timer(self, ctx, completed, elapsed=None):
        started_at = getattr(self, "raid_started_at", None)
        if started_at is None:
            return

        elapsed = max(0.0, time.monotonic() - started_at) if elapsed is None else max(0.0, elapsed)
        self.raid_started_at = None
        if completed:
            self.completed_raid_seconds = getattr(self, "completed_raid_seconds", 0.0) + elapsed
            self.completed_raid_count = getattr(self, "completed_raid_count", 0) + 1
            average = self.completed_raid_seconds / self.completed_raid_count
            ctx.log(f"Raid completed in {self._format_duration(elapsed)}")
            ctx.log(f"Average completed raid time: {self._format_duration(average)}")
        else:
            ctx.log(
                f"Raid attempt ended in {self._format_duration(elapsed)}; "
                "excluded from the completed average."
            )

    def run_home_action(self, ctx, settings):
        route = settings["maps"].get(ctx.option, {"route": ctx.option})["route"]
        route_name = Path(route).stem
        homing = Homing(ctx, settings.get("home"))
        if ctx.action == "home":
            if not homing.load(route_name):
                ctx.log(f"No saved home for '{route_name}'. Use Reset Home while at the desired spot first.")
                return
            ctx.log(f"Trying to home to '{route_name}'")
            if not homing.prepare_view():
                return
            if not homing.go_home():
                ctx.log(f"Could not reach the saved home for '{route_name}'.")
        else:
            ctx.log(f"Preparing camera for Reset Home on '{route_name}'; keep hands off.")
            if not homing.prepare_view():
                return
            if homing.capture(route_name):
                if homing.go_home():
                    ctx.log(f"Reset Home completed for '{route_name}'.")
                else:
                    ctx.log(f"New home saved for '{route_name}', but the character did not return to it.")
            else:
                ctx.log(f"Couldn't complete Reset Home for '{route_name}'; the existing home was left unchanged.")

    # ---- lobby -------------------------------------------------------------
    def pick_map(self, ctx, maps, img):
        if img.get("open_raids") and ctx.click_image(img["open_raids"]):
            ctx.sleep(1.0)
        for name, m in maps.items():  # dict order = priority
            if not route_path(m["route"]).is_file():
                continue
            if ctx.click_image(m["select_image"]):
                ctx.log(f"Selected map: {name}")
                ctx.sleep(0.8)
                if ctx.click_image(img["start_raid"]):
                    ctx.log("Clicked Start Raid")
                    ctx.sleep(1.0)
                    ctx.click_image(img.get("confirm"))
                    return name
        ctx.log("No available map with a recorded route found on screen")
        return None

    def wait_for_raid(self, ctx, img, timeout=90):
        start = time.time()
        while not ctx.stopped and time.time() - start < timeout:
            if self.hud.setup():  # HUD icons visible = we're in the raid
                ctx.log("Raid loaded")
                ctx.sleep(1.0)  # let spawn settle before the route starts
                return "RAID"
            ctx.sleep(1.0)
        return "RECOVER"

    def wait_for_raid_end(self, ctx, s, img):
        timeout = s.get("end", {}).get("max_seconds", 120)
        ctx.log(f"Waiting up to {timeout:g}s for a delayed Results or Retry screen")
        deadline = time.monotonic() + timeout
        while not ctx.stopped and time.monotonic() < deadline:
            if self.raid_over(ctx, img):
                return True
            ctx.sleep(min(1.0, max(0.0, deadline - time.monotonic())), exact=True)
        return False

    # ---- in raid -----------------------------------------------------------
    def play_raid(self, ctx, s, img, name, m):
        reuse = s.get("reuse_first_stage", True)
        segments = load_route(m["route"], reuse, s.get("stages_per_raid", 3))
        if reuse:
            ctx.log("Using Stage 1's path for every stage (reuse_first_stage)")
        stops = sum(k == "fight" for k, _ in segments)
        stages = sum(k == "stage" for k, _ in segments)
        ctx.log(f"Playing route '{name}' ({stops} fight stops, {stages} stage changes)")
        if stages != s.get("stages_per_raid", 3):
            ctx.log(f"WARNING: route has {stages} stage changes, expected {s.get('stages_per_raid', 3)}. Re-record it.")
        start, stop_no = time.time(), 0
        self._start_raid_timer()
        self.card_picked = False
        self.in_boss_stage = self.boss_seen = self.boss_dead = False
        self.boss_room_reached = self.route_completed = False
        self.in_boss_fight = False
        stages_seen = 0
        floor_number = 1
        cards = s["cards"]
        homing = Homing(ctx, s.get("home"))
        home_name = Path(m["route"]).stem
        use_home = route_uses_home(m["route"])
        has_home = False
        if use_home:
            ctx.log("Preparing camera view before homing")
            if not self.ensure_auto_attack(ctx, s, enabled=False):
                ctx.log("Cannot confirm auto-attack is off; stopping before homing.")
                return "AUTO_ATTACK_ERROR"
            if not homing.prepare_view():
                if not ctx.stopped and not self.ensure_auto_attack(ctx, s):
                    return "AUTO_ATTACK_ERROR"
                return "HOMING_ERROR"
            has_home = homing.load(home_name)
            if not has_home:
                ctx.log("This route has no home spot, so starting from where you spawned.")
            else:
                ctx.log("Walking home")
                if not homing.go_home():
                    return "HOMING_ERROR"
            if not self.ensure_auto_attack(ctx, s):
                ctx.log("Cannot confirm auto-attack is on after homing; stopping the raid.")
                return "AUTO_ATTACK_ERROR"
        else:
            ctx.log("Route has no home: starting recorded moves directly without camera setup.")
            if not self.ensure_auto_attack(ctx, s):
                ctx.log("Cannot confirm auto-attack is on; stopping the raid.")
                return "AUTO_ATTACK_ERROR"
        for idx, (kind, data) in enumerate(segments):
            if ctx.stopped:
                return None
            if kind != "walk" and self.raid_results_visible(ctx, img):
                return "END"
            if kind == "walk":
                if not data:
                    continue
                # Never walk while a card menu / Next Stage is up: that walk belongs to the next stage.
                if ctx.locate_box(cards["title_image"]) or ctx.find(cards.get("confirm_image")):
                    ctx.log("Card menu showing before a walk; handling the stage change first")
                    stage_result = self.wait_for_stage(ctx, s, img)
                    if stage_result != "OK":
                        return stage_result
                before = self.hud.room_img() if 2 <= floor_number <= 4 and not self.in_boss_stage else None
                self.walk(ctx, data)
                if before is not None:
                    after = self.hud.room_img()
                    if after is not None and np.array_equal(before, after):
                        ctx.log("Note: room counter image remained unchanged during this walk")
            elif kind == "stage":
                stage_result = self.wait_for_stage(ctx, s, img)
                if stage_result != "OK":
                    return stage_result
                stages_seen += 1
                entering_boss = stages_seen == stages
                if entering_boss:  # this was the change into the boss stage
                    self.in_boss_stage, self.boss_seen = True, False
                    ctx.log("Boss stage; continuing without camera setup or homing.")
                floor_number = 1
                if entering_boss:
                    continue
                if use_home:
                    ctx.log("Preparing camera view for the new stage")
                    if not self.ensure_auto_attack(ctx, s, enabled=False):
                        ctx.log("Cannot confirm auto-attack is off; stopping before homing.")
                        return "AUTO_ATTACK_ERROR"
                    if not homing.prepare_view():
                        if not ctx.stopped and not self.ensure_auto_attack(ctx, s):
                            return "AUTO_ATTACK_ERROR"
                        return "HOMING_ERROR"
                    if has_home:
                        ctx.log("Walking home")
                        if not homing.go_home():
                            return "HOMING_ERROR"
                    if not self.ensure_auto_attack(ctx, s):
                        ctx.log("Cannot confirm auto-attack is on after homing; stopping the raid.")
                        return "AUTO_ATTACK_ERROR"
                elif not self.ensure_auto_attack(ctx, s):
                    ctx.log("Cannot confirm auto-attack is on after stage transition.")
                    return "AUTO_ATTACK_ERROR"
            else:
                stop_no += 1
                ctx.log(f"Fight stop {stop_no}/{stops}")
                upcoming = [k for k, d in segments[idx + 1:] if k != "walk" or d]
                return_home = not (self.in_boss_stage or upcoming[:1] == ["stage"])
                final_boss_stop = self.in_boss_stage and not upcoming
                if final_boss_stop:
                    self.boss_room_reached = True
                    self.boss_seen = self.boss_dead = False
                    self.in_boss_fight = True
                try:
                    result = self.fight(ctx, s["fight"], return_home=return_home)
                finally:
                    if final_boss_stop:
                        self.in_boss_fight = False
                if result:
                    if final_boss_stop and self.boss_dead:
                        self.route_completed = True
                    return result
                if not self.in_boss_stage:
                    floor_number += 1
                if upcoming[:1] != ["stage"]:
                    if self.pick_card(ctx, s):
                        stage_result = self.wait_for_stage(ctx, s, img)
                        if stage_result != "OK":
                            return stage_result

        if ctx.stopped:
            return None
        self.route_completed = True
        if self.boss_room_reached and self.boss_dead:
            ctx.log("Route done; boss defeated")
            return "END"
        ctx.log("Route done; fighting the boss")
        return self.fight_until_results(ctx, s, img, start)

    def auto_attack_state(self, ctx, a):
        """Returns ("on"|"off"|None, box, info). Finds the button by shape (any size),
        then judges by colour: when ON the sword is bright white; when OFF it's grey (~140).
        Once found confidently, the button's spot is remembered and only that spot is checked,
        so other dark round things on screen can't be mistaken for it."""
        import cv2

        if self._auto_box is None:
            score, box = ctx.locate_multiscale([a["off_image"], a["on_image"]], min_conf=a.get("match_confidence", 0.85))
            if not box:
                return None, None, f"best match {score:.2f}"
        else:
            # Re-confirm the button is really at the remembered spot (a menu may be covering it).
            box = self._auto_box
            grey = ctx.grab(box)
            score = 0.0
            for name in (a["off_image"], a["on_image"]):
                t = cv2.imread(str(data_path("images", name)), cv2.IMREAD_GRAYSCALE)
                if t is None:
                    continue
                t = cv2.resize(t, (grey.shape[1], grey.shape[0]))
                score = max(score, float(cv2.matchTemplate(grey, t, cv2.TM_CCOEFF_NORMED).max()))
            if score < 0.7:
                return None, None, f"button hidden at remembered spot (match {score:.2f})"
        x, y, w, h = box
        pad = w // 2  # include the ring around the disc
        region = (max(0, x - pad), max(0, y - pad), w + 2 * pad, h + 2 * pad)
        rgb = ctx.grab(region, colour=True)
        hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
        H, W = hsv.shape[:2]
        yy, xx = np.mgrid[:H, :W]
        d = np.hypot(xx - W / 2, yy - H / 2) / (w / 2)  # 1.0 = edge of the template disc
        inner, ring = d < 0.9, (d > 1.05) & (d < 1.6)
        sword = float(np.percentile(hsv[..., 2][inner], 95)) if inner.any() else 0.0
        blue = ((hsv[..., 0] > 85) & (hsv[..., 0] < 115) & (hsv[..., 1] > 120) & (hsv[..., 2] > 150))
        glow = float(blue[ring].mean()) if ring.any() else 0.0
        info = f"match {score:.2f}, sword brightness {sword:.0f}, ring glow {glow:.2f}"
        if getattr(ctx, "config", {}).get("debug_images", False):
            try:
                from PIL import Image
                debug_dir = ROOT / "tests"
                debug_dir.mkdir(parents=True, exist_ok=True)
                Image.fromarray(rgb).save(debug_dir / "debug_auto.png")
            except Exception as exc:
                ctx.log(f"Couldn't save auto-attack debug image: {exc}")

        # Sanity check: the real sword is never this dark (off ~140, on ~255).
        if sword < a.get("min_sword_brightness", 110):
            if self._auto_box is not None:
                return None, None, info + " - hidden (menu/loading?)"
            return None, None, info + " - not the button, ignored"
        if self._auto_box is None and score >= 0.9:
            self._auto_box = box  # lock on to this spot
        state = "on" if (sword >= a.get("sword_brightness_on", 205) or glow >= a.get("ring_glow_on", 0.15)) and sword >= 180 else "off"
        return state, box, info

    def ensure_auto_attack(self, ctx, s, enabled=True):
        """Set the Auto attack toggle (press its key, fall back to clicking it)."""
        a = s.get("auto_attack")
        if not a:
            ctx.log("Auto attack is not configured; cannot verify its state.")
            return False
        desired = "on" if enabled else "off"
        self._auto_checked = time.time()
        last_info = None
        for attempt in range(3):
            state, box, info = self.auto_attack_state(ctx, a)
            if state != self._auto_last or attempt > 0:
                ctx.log(f"Auto attack: {state or 'button not found'} ({info})")
                self._auto_last = state
            if state == desired:
                return True
            if state is None:
                ctx.log(f"Cannot verify auto-attack is {desired}; leaving this step incomplete.")
                return False
            if attempt > 0 and info == last_info:
                ctx.log("Auto attack looks unchanged after pressing; not pressing again")
                return False
            last_info = info
            ctx.log(f"Turning Auto attack {desired}")
            if attempt == 0 and a.get("key"):
                ctx.press(a["key"])
            else:
                ctx.click(box[0] + box[2] // 2, box[1] + box[3] // 2)
            ctx.sleep(0.8, exact=True)
        ctx.log(f"Couldn't turn Auto attack {desired}")
        return False

    def wait_for_stage(self, ctx, s, img):
        """Wait for the card and Next Stage UI to clear and the raid HUD to be available.

        The room counter can show the same first-room value before and after a stage change.
        """
        c = s["cards"]
        timeout = s.get("stage_timeout_sec", 30)
        ctx.log("Waiting for card menu / Next Stage / new stage")
        start = time.time()
        while not ctx.stopped and time.time() - start < timeout:
            if self.raid_results_visible(ctx, img):
                return "END"
            if ctx.locate_box(c["title_image"]):
                self.pick_card(ctx, s)
                continue
            if c.get("confirm_image") and ctx.find(c["confirm_image"]):
                if self.press_next_stage(ctx, s):
                    self.card_picked = True
                continue
            if self.card_picked and self.hud.setup():
                ctx.log(f"Next stage loaded ({time.time() - start:.0f}s)")
                ctx.sleep(1.5)  # let spawn and camera settle
                self.card_picked = False
                return "OK"
            ctx.sleep(0.15, exact=True)
        ctx.log("Next stage not detected in time")
        self.card_picked = False
        return "TIMEOUT"

    def play_recorded_stage(self, ctx, s, img, events):
        """Replay a recorded stage's inputs, then handle its card and next-stage UI."""
        segments = _split(events) + [("stage", None)]
        self.card_picked = False
        for idx, (kind, data) in enumerate(segments):
            if ctx.stopped:
                return "STOP"
            if kind != "walk" and self.raid_results_visible(ctx, img):
                return "END"
            if kind == "walk":
                if not data:
                    continue
                cards = s["cards"]
                if ctx.locate_box(cards["title_image"]) or ctx.find(cards.get("confirm_image")):
                    result = self.wait_for_stage(ctx, s, img)
                    if result != "OK":
                        return result
                self.walk(ctx, data)
            elif kind == "fight":
                upcoming = [k for k, d in segments[idx + 1:] if k != "walk" or d]
                result = self.fight(
                    ctx, s["fight"],
                    return_home=upcoming[:1] != ["stage"],
                    end_check=lambda: self.raid_over(ctx, img, quick=True)
                )
                if result:
                    return result
                if upcoming[:1] != ["stage"]:
                    if self.pick_card(ctx, s):
                        result = self.wait_for_stage(ctx, s, img)
                        if result != "OK":
                            return result
            else:
                return self.wait_for_stage(ctx, s, img)
        return "OK"

    def press_next_stage(self, ctx, s):
        c = s["cards"]
        if not self._pause_at_safe_point(ctx, "Next Stage"):
            return False
        a = s.get("auto_attack", {})
        if a.get("off_before_next_stage", True) and a.get("key"):
            # Toggle auto attack (it is on during fights) without checking the button: the
            # card / Next Stage screen hides it.
            ctx.log(f"Pressing {a['key'].upper()} to turn auto attack off")
            ctx.press(a["key"])
            ctx.sleep(0.3, exact=True)
        ctx.log("Clicking Next Stage")
        if ctx.click_until_gone(c["confirm_image"], tries=6, wait=2.5):
            ctx.log("Next Stage clicked")
            return True
        return False

    @staticmethod
    def _pause_at_safe_point(ctx, point):
        pause = getattr(ctx, "pause_at_safe_point", None)
        return pause(point) if pause else not ctx.stopped

    def pick_card(self, ctx, s):
        """If the 'Choose a card' menu is open, pick a card and press Next Stage.
        Each click is checked (Next Stage should appear); up to 3 attempts."""
        c = s["cards"]
        title = ctx.locate_box(c["title_image"])
        if not title:
            return False
        self.move_mouse_to_side(ctx)
        ctx.sleep(0.8)  # let the cards finish animating in

        # Where each card is, by position relative to the "Choose a card" title (raid.cards.slot_dx: one
        # entry per card, left to right, in title widths).
        tx, ty, tw, th = title
        slot_centres = [(int(tx + tw / 2 + dx * tw), int(ty + th / 2 + c["slot_dy"] * tw)) for dx in c["slot_dx"]]

        # The card highest on raid.cards.priority, else any card at random (clicking the middle of the card).
        n = len(slot_centres)
        slots = [['left', 'right'][i] if n == 2 else f"card {i + 1}" for i in range(n)]
        i, name = self.choose_card(ctx, c, title, slots)
        if i is None:
            i = random.randint(0, n - 1)
        target, label = slot_centres[i], f"{slots[i]} card ({name or 'random'})"

        for attempt in range(1, 4):
            ctx.log(f"Picking card: {label}" + (f" (attempt {attempt})" if attempt > 1 else ""))
            ctx.click(*target, method=attempt - 1)
            # Success = the Next Stage button shows up. The card menu may close a moment before it does.
            menu_closed_at = None
            for _ in range(40):
                ctx.sleep(0.2, exact=True)
                if c.get("confirm_image") and ctx.find(c["confirm_image"]):
                    ctx.log("Card picked")
                    self.card_picked = True
                    self.press_next_stage(ctx, s)
                    ctx.sleep(2.0)  # teleport to the next stage
                    return True
                if not ctx.locate_box(c["title_image"]):
                    menu_closed_at = menu_closed_at or time.time()
                    if time.time() - menu_closed_at > 5:
                        ctx.log("Card menu closed but no Next Stage button seen")
                        self.card_picked = True
                        return True
                elif menu_closed_at is None and _ >= 15:
                    break  # menu still open after ~3s: the click didn't register
            ctx.log("Card click didn't register; retrying")
        ctx.log("Couldn't pick a card after 3 tries; check images/card_title.png and next_stage.png")
        return False

    def choose_card(self, ctx, c, title, slots):
        """Read the offered cards' names. Returns (index, name) of the card highest on raid.cards.priority,
        or (None, None). Cards that aren't known yet are saved for naming in the Cards tab."""
        try:
            seen = cards.read_cards(ctx, title, c)
        except Exception as e:  # reading the cards must never stop a raid
            ctx.log(f"Couldn't read the cards ({type(e).__name__}: {e}); picking at random")
            return None, None
        parts = []
        for slot, card in zip(slots, seen):
            if card["name"]:
                parts.append(f"{slot} {card['name']} ({card['score']:.2f})")
            elif card["guess"]:
                parts.append(f"{slot} unknown (closest {card['guess']} {card['score']:.2f})")
            else:
                parts.append(f"{slot} unknown")
        ctx.log("Cards offered: " + ", ".join(parts))
        if cards.setting(c, "collect"):
            for card in seen:
                if card["name"] is None:
                    try:
                        saved = cards.save_capture(card, cards.setting(c, "min_score"))
                    except Exception as e:
                        ctx.log(f"Couldn't save a new card: {type(e).__name__}: {e}")
                        continue
                    if saved:
                        ctx.log(f"New card saved for naming in the Cards tab ({saved.name})")
        i = cards.choose(seen, c.get("priority", []))
        return (i, seen[i]["name"]) if i is not None else (None, None)

    def fight_until_results(self, ctx, s, img, start=None):
        start = start or time.time()
        if getattr(self, "raid_started_at", None) is None:
            self._start_raid_timer()
        if self.hud.enemies_region is None and not self.hud.setup():
            ctx.log("Can't see the raid HUD")
            return "RECOVER"
        self.in_boss_stage = True  # route finished: whatever is left is the boss
        self.boss_room_reached = True
        self.boss_seen = False
        self.boss_dead = False
        self.in_boss_fight = True
        deadline = self.raid_started_at + s.get("raid_timeout_sec", 900)
        ctx.log("Boss phase: fighting until the boss is defeated")
        last_note = time.time()
        try:
            while not ctx.stopped and time.monotonic() < deadline:
                if time.time() - last_note > 20:
                    ctx.log(f"Boss phase: still fighting ({time.time() - start:.0f}s into raid)")
                    last_note = time.time()
                c = s["cards"]
                if ctx.locate_box(c["title_image"]) or ctx.find(c.get("confirm_image")):
                    stage_result = self.wait_for_stage(ctx, s, img)
                    if stage_result == "END":
                        return "END"
                    if stage_result != "OK":
                        return stage_result
                r = self.fight(ctx, s["fight"], return_home=False)
                if r == "END":
                    if self.boss_dead:
                        ctx.log(f"Boss defeated after {time.time() - start:.0f}s")
                    else:
                        ctx.log(
                            f"Raid end screen detected before boss defeat was confirmed "
                            f"after {time.time() - start:.0f}s"
                        )
                    return "END"
                if r:
                    return r
                ctx.sleep(1.0)
        finally:
            self.in_boss_fight = False
        if not ctx.stopped:
            ctx.log("Raid timed out")
            return "TIMEOUT"
        return "STOP"

    def walk(self, ctx, events):
        """Replay recorded key events at their recorded times (W/A/S/D, Space, and Q for dash).
        Quick taps can be missed by Roblox, so a tapped Q is held for at least raid.dash_min_hold_sec."""
        t0, held = time.time(), set()
        min_hold = self.settings(ctx).get("dash_min_hold_sec", 0.08)
        down_at = {}
        try:
            for t, action, key in events:
                wait = t0 + t - time.time()
                while wait > 0:
                    if not ctx.sleep(min(wait, 0.5), exact=True):
                        return None
                    wait = t0 + t - time.time()
                if action == "down":
                    ctx.key_down(key)
                    held.add(key)
                    down_at[key] = time.time()
                else:
                    if key == "q" and key in down_at:  # make sure the dash tap registers
                        short = down_at[key] + min_hold - time.time()
                        if short > 0 and not ctx.sleep(short, exact=True):
                            break
                    ctx.key_up(key)
                    held.discard(key)
        finally:
            for k in held:
                ctx.key_up(k)

    def _search_move_with_retry_checks(self, ctx, key, seconds, images, last_retry_check):
        if not images:
            ctx.hold(key, seconds)
            return False, last_retry_check
        remaining = seconds
        while remaining > 0 and not ctx.stopped:
            until_check = 5 - (time.time() - last_retry_check)
            if until_check <= 0:
                if self.raid_failed(ctx, images):
                    ctx.log("Retry screen detected during raid; handing off to Retry handling.")
                    return True, last_retry_check
                last_retry_check = time.time()
                continue

            duration = min(remaining, until_check)
            ctx.hold(key, duration)
            remaining -= duration
            now = time.time()
            if now - last_retry_check >= 5:
                if self.raid_failed(ctx, images):
                    ctx.log("Retry screen detected during raid; handing off to Retry handling.")
                    return True, last_retry_check
                last_retry_check = time.time()
        return False, last_retry_check

    def fight(self, ctx, f, return_home=True, end_check=None):
        """Stand still for auto-attack; search if the enemies counter stalls; walk back after."""
        hud = self.hud
        raid_s = self.settings(ctx)
        self.ensure_auto_attack(ctx, raid_s)
        start = last_change = time.time()
        last_retry_check = start - 5
        last_end_check = start - 5
        prev = hud.enemies_img()
        wandering_enabled = f.get("wander_when_stalled", True)
        pattern = search_pattern(f["search_step_sec"], f["max_search_steps"]) if wandering_enabled else []
        moves, si = [], 0
        stall_logged = False
        result = None

        while not ctx.stopped:
            now = time.time()
            boss_fight = getattr(self, "in_boss_fight", False)
            if now - last_retry_check >= 5 and raid_s.get("images"):
                if self.raid_failed(ctx, raid_s["images"]):
                    ctx.log("Retry screen detected during raid; handing off to Retry handling.")
                    result = "END"
                    break
                last_retry_check = time.time()
            cards_cfg = self.settings(ctx)["cards"]
            if end_check and (ctx.find(cards_cfg["title_image"]) or ctx.find(cards_cfg.get("confirm_image"))):
                break  # card menu / Next Stage: let the caller handle it
            if wandering_enabled and now - start > f["max_seconds"]:
                ctx.log("WARNING: fight stop timed out before confirming the room clear.")
                result = "TIMEOUT"
                break
            if not boss_fight and now - self._auto_checked > raid_s.get("auto_attack", {}).get("check_every_sec", 10):
                self.ensure_auto_attack(ctx, raid_s)
            cur = hud.enemies_img()
            zero = hud.enemies_zero(cur)
            if boss_fight and not zero:
                self.boss_seen = True  # the boss (or its adds) is on the counter
            end_check_due = now - last_end_check >= 5 and bool(raid_s.get("images"))
            if end_check_due:
                last_end_check = now
            boss_counter_waiting = boss_fight and now - start > f["min_seconds"] and zero
            boss_spawn_wait = f.get("boss_spawn_wait_sec", 20)
            if boss_counter_waiting and (
                self.boss_seen or now - start > boss_spawn_wait
            ):
                self.boss_dead = True
                if self.boss_seen:
                    ctx.log(f"Enemies counter is 0: boss defeated ({now - start:.0f}s)")
                else:
                    ctx.log(f"Boss counter stayed at 0 past spawn wait ({now - start:.0f}s)")
                result = "END"
                break
            if boss_counter_waiting:
                last_change = now

            if end_check_due:
                if end_check and not boss_fight and end_check():
                    ctx.log("Raid end screen detected during fight; handing off to Results/Retry handling.")
                    result = "END"
                    break
                if self.raid_results_visible(ctx, raid_s["images"]):
                    if boss_fight and hud.enemies_zero(hud.enemies_img()):
                        self.boss_dead = True
                        ctx.log(f"Enemies counter is 0 with Raid end screen: boss defeated ({now - start:.0f}s)")
                    else:
                        ctx.log("Raid end screen detected during fight; handing off to Results/Retry handling.")
                    result = "END"
                    break

            if boss_fight:
                if now - self._auto_checked > raid_s.get("auto_attack", {}).get("check_every_sec", 10):
                    self.ensure_auto_attack(ctx, raid_s)

            if not boss_fight and now - start > f["min_seconds"] and zero:
                self.move_mouse_to_side(ctx)
                ctx.log(f"Room clear: all enemies defeated ({now - start:.0f}s)")
                break
            elif not boss_counter_waiting and hud.changed(prev, cur):
                prev, last_change = cur, now  # a kill (or spawn) happened
                stall_logged = False
            elif not boss_counter_waiting and now - last_change > f["stall_seconds"]:
                if not wandering_enabled:
                    if not stall_logged:
                        ctx.log("Enemy counter stalled; staying at the fight stop without wandering.")
                        stall_logged = True
                    last_change = now
                else:
                    if si >= len(pattern):
                        if raid_s.get("images") and self.raid_results_visible(ctx, raid_s["images"]):
                            ctx.log("Raid end screen detected during fight; handing off to Results/Retry handling.")
                            result = "END"
                        else:
                            ctx.log("WARNING: enemies counter didn't change after a full search; stopping to avoid wandering.")
                            result = "NO_PROGRESS"
                        break
                    key, secs = pattern[si]
                    si += 1
                    retry_detected, last_retry_check = self._search_move_with_retry_checks(
                        ctx, key, secs, raid_s.get("images", {}), last_retry_check
                    )
                    if retry_detected:
                        result = "END"
                        break
                    moves.append((key, secs))
                    last_change = now + secs - f["stall_seconds"] + f["search_pause_sec"]
            ctx.sleep(0.3, exact=True)

        if return_home and moves and result != "END":
            self.walk_back(ctx, moves)
        return result

    @staticmethod
    def move_mouse_to_side(ctx):
        x, y = pyautogui.position()
        width, height = pyautogui.size()
        dx, dy = width - 5 - x, height // 4 - y
        steps = (max(abs(dx), abs(dy)) + 99) // 100
        moved_x = moved_y = 0
        for step in range(steps):
            next_x = round(dx * (step + 1) / steps)
            next_y = round(dy * (step + 1) / steps)
            ctx._nudge(next_x - moved_x, next_y - moved_y)
            moved_x, moved_y = next_x, next_y

    def walk_back(self, ctx, moves):
        if moves:
            ctx.log(f"Walking back ({len(moves)} search steps)")
        for key, secs in reversed(moves):
            ctx.hold(OPPOSITE[key], secs)

    # ---- end of raid -------------------------------------------------------
    @staticmethod
    def raid_results_visible(ctx, img):
        if not img:
            return False
        return any(
            ctx.find(img[key])
            for key in ("results_button", "items_obtained")
            if img.get(key)
        )

    def raid_over(self, ctx, img, quick=False):
        """True when a Results screen or a retry/loss screen is showing."""
        if self.raid_results_visible(ctx, img):
            return True
        if quick:
            return False
        return self.raid_failed(ctx, img)

    def raid_failed(self, ctx, img):
        """True only when a Retry/loss screen is visible."""
        if self._yellow_retry(ctx, img) or self._green_retry(ctx, img):
            return True
        retry_images = [img.get(key) for key in ("retry_title", "retry", "retry_confirm")]
        retry_images = [image for image in retry_images if image]
        return bool(retry_images and ctx.locate_multiscale(retry_images)[1])

    def _yellow_retry(self, ctx, img):
        return ctx.find_button(img["retry"], hue=self.settings(ctx)["end"]["yellow_hue"])

    def _green_retry(self, ctx, img):
        return ctx.find_button(img["retry_confirm"], hue=self.settings(ctx)["end"]["green_hue"])

    @staticmethod
    def _retry_template_point(ctx, image_name):
        if not image_name:
            return None
        _, box = ctx.locate_multiscale([image_name])
        if not box:
            return None
        x, y, width, height = box
        return x + width // 2, y + height // 2

    @staticmethod
    def _retry_title_visible(ctx, img):
        title = img.get("retry_title")
        return bool(title and ctx.locate_multiscale([title])[1])

    def _click_until(self, ctx, pt, done, label, tries=5, wait=2.5):
        """Click pt until done() is true, alternating click methods. Returns True on success."""
        for i in range(tries):
            ctx.click(*pt, method=i)
            end = time.time() + wait
            while time.time() < end and not ctx.stopped:
                ctx.sleep(0.25, exact=True)
                if done():
                    return True
            ctx.log(f"Click on {label} didn't register; retrying (method {(i + 1) % 2})")
        return False

    def _click_retry(self, ctx, pt, done, label):
        if not self._pause_at_safe_point(ctx, "Retry"):
            return False
        return self._click_until(ctx, pt, done, label)

    def end_sequence(self, ctx, s, img):
        """Handle Retry screens; count a win only when the boss was confirmed defeated."""
        e = s["end"]
        ctx.log("Raid ended: handling Results/Retry")
        won = getattr(self, "boss_dead", False)
        started_at = getattr(self, "raid_started_at", None)
        completed_duration = None
        self.in_boss_stage = self.boss_seen = self.boss_dead = False  # fresh for the next raid
        self.boss_room_reached = self.route_completed = False
        self.in_boss_fight = False
        self.hud.enemies_region = None
        start = time.time()
        retry_wait_done = False

        def wait_before_retry():
            nonlocal completed_duration, retry_wait_done
            if retry_wait_done:
                return True
            retry_wait_done = True
            if not won or started_at is None:
                return True
            completed_duration = max(0.0, time.monotonic() - started_at)
            minimum = max(0.0, float(s.get("min_raid_duration_sec", 240)))
            remaining = minimum - completed_duration
            if remaining <= 0:
                return True
            ctx.log(
                f"Raid completed in {self._format_duration(completed_duration)}; "
                f"waiting {self._format_duration(remaining)} before Retry "
                f"(minimum {self._format_duration(minimum)})."
            )
            return ctx.sleep(remaining, exact=True)

        def confirmed_retry():
            self._finish_raid_timer(ctx, completed=won, elapsed=completed_duration)
            if won:
                self.raids += 1
                outcome = "completed raid"
            else:
                self.failed_raids += 1
                outcome = "failed raid"
            ctx.log(
                f"Confirmed Retry after {outcome}. Raids completed: {self.raids}; "
                f"raids failed: {self.failed_raids}"
            )
            return "WAIT"

        while not ctx.stopped and time.time() - start < e["max_seconds"]:
            # 3. Green Retry (confirmation) -> raid restarts
            pt = self._green_retry(ctx, img)
            if pt:
                if not wait_before_retry():
                    break
                if self._click_retry(ctx, pt, lambda: not self._green_retry(ctx, img), "green Retry"):
                    return confirmed_retry()
                continue
            # 2. Yellow Retry in the Results menu
            pt = self._yellow_retry(ctx, img)
            if pt:
                if not wait_before_retry():
                    break
                if self._click_retry(ctx, pt, lambda: self._green_retry(ctx, img), "yellow Retry"):
                    ctx.log("Clicked Retry")
                continue
            # Use grayscale templates if a UI tint or overlay defeats the hue check.
            if self._retry_title_visible(ctx, img):
                pt = self._retry_template_point(ctx, img.get("retry_confirm"))
                if pt and wait_before_retry() and self._click_retry(
                    ctx, pt, lambda: self._retry_template_point(ctx, img.get("retry_confirm")) is None,
                    "green Retry",
                ):
                    return confirmed_retry()
                continue
            pt = self._retry_template_point(ctx, img.get("retry"))
            if pt:
                if not wait_before_retry():
                    break
                if self._click_retry(
                    ctx, pt,
                    lambda: (
                        self._retry_title_visible(ctx, img)
                        or self._green_retry(ctx, img)
                        or self._retry_template_point(ctx, img.get("retry_confirm"))
                    ),
                    "yellow Retry",
                ):
                    ctx.log("Clicked Retry")
                continue
            # Boss rewards popup can show up first
            if ctx.find(img["items_obtained"]):
                if ctx.find(img["click_continue"]):
                    ctx.click_until_gone(img["click_continue"], gone_image=img["items_obtained"])
                else:
                    w, h = __import__("pyautogui").size()
                    ctx.click(w // 2, h // 2)
                ctx.log("Collected rewards")
                continue
            # 1. Results button on the left
            pt = ctx.find(img["results_button"])
            if pt:
                if self._click_until(ctx, pt, lambda: self._yellow_retry(ctx, img), "Results"):
                    ctx.log("Opened Results")
                continue
            ctx.sleep(0.5, exact=True)  # waiting for the Results button to appear

        if not ctx.stopped:
            ctx.log("End-of-raid sequence timed out")
        return "RECOVER"

    def recover(self, ctx, img):
        if self.raid_over(ctx, img):
            return "END"
        cards = self.settings(ctx)["cards"]
        if ctx.locate_box(cards["title_image"]) or ctx.find(cards.get("confirm_image")):
            ctx.log("Raid stage is uncertain after recovery; stopping instead of assuming the boss stage.")
            return "STOP"
        if self.hud.setup():
            ctx.log("Raid stage is uncertain after recovery; stopping instead of assuming the boss stage.")
            return "STOP"
        ctx.sleep(2.0)
        return "LOBBY"

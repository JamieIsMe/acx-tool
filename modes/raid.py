"""Raid mode.

Lobby:   click the first available map (in config priority order) and start it.
Raid:    replay that map's recorded route. At every fight stop, stand still so auto-attack works,
         watching the HUD's enemies-left counter:
           - counter reaches 0          -> room clear, walk back to the route spot, continue
           - counter stops changing     -> enemies are probably out of range: walk a small
                                           expanding square to find them, then walk back
         After each stage a "Choose a card" menu appears: pick a card (by priority), wait for the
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

import numpy as np

from core import HUD, OPPOSITE, ROOT, ROUTES_DIR, find_white_chest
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
    with open(ROUTES_DIR / file, encoding="utf-8") as f:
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


def search_pattern(step_sec, n):
    """Expanding square: up, right, down down, left left, up up up, ..."""
    dirs = ["w", "d", "s", "a"]
    return [(dirs[i % 4], step_sec * (1 + i // 2)) for i in range(n)]


@register
class RaidMode(Mode):
    name = "Raid"
    description = "Pick an available map, replay its recorded route, fight using the HUD counter, replay."
    config_key = "raid"

    def run(self, ctx):
        s = self.settings(ctx)
        img = s["images"]
        maps = s["maps"]
        if ctx.option and ctx.option in maps:
            maps = {ctx.option: maps[ctx.option]}
        self.hud = HUD(ctx)
        self.raids = 0
        self._auto_checked = 0.0
        self._auto_last = "unchecked"
        self._auto_box = None
        self.in_boss_stage = self.boss_seen = self.boss_dead = False
        current = ctx.option if ctx.option in maps else None
        if current is None:
            recorded = [n for n, m in maps.items() if (ROUTES_DIR / m["route"]).exists()]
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
            elif state == "END":
                state = self.end_sequence(ctx, s, img)
            elif state == "RECOVER_SOON":
                ctx.sleep(3)
                state = self.recover(ctx, img)
            else:
                state = self.recover(ctx, img)

        ctx.log(f"Raid mode stopped. Raids this session: {self.raids}")

    # ---- lobby -------------------------------------------------------------
    def pick_map(self, ctx, maps, img):
        if img.get("open_raids") and ctx.click_image(img["open_raids"]):
            ctx.sleep(1.0)
        for name, m in maps.items():  # dict order = priority
            if not (ROUTES_DIR / m["route"]).exists():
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
                self.ensure_auto_attack(ctx, self.settings(ctx))
                return "RAID"
            ctx.sleep(1.0)
        return "RECOVER"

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
        self.card_picked = False
        self.old_stage_room = None
        self.in_boss_stage = self.boss_seen = self.boss_dead = False
        stages_seen = 0
        self.ensure_auto_attack(ctx, s)
        cards = s["cards"]
        for idx, (kind, data) in enumerate(segments):
            if ctx.stopped:
                return None
            if self.raid_over(ctx, img):
                return "END"
            if kind == "walk":
                if not data:
                    continue
                # Never walk while a card menu / Next Stage is up: that walk belongs to the next stage.
                if ctx.locate_box(cards["title_image"]) or ctx.find(cards.get("confirm_image")):
                    ctx.log("Card menu showing before a walk; handling the stage change first")
                    if self.wait_for_stage(ctx, s, img) == "END":
                        return "END"
                before = self.hud.room_img()
                self.walk(ctx, data)
                if not self.hud.changed(before, self.hud.room_img()):
                    ctx.log("Note: room counter didn't change during this walk")
            elif kind == "stage":
                if self.wait_for_stage(ctx, s, img) == "END":
                    return "END"
                stages_seen += 1
                if stages_seen == stages:  # this was the change into the boss stage
                    self.in_boss_stage, self.boss_seen = True, False
                    ctx.log("Boss stage")
            else:
                stop_no += 1
                ctx.log(f"Fight stop {stop_no}/{stops}")
                self.fight(ctx, s["fight"])
                self.old_stage_room = self.hud.room_img()  # e.g. "4/4" of the stage we're finishing
                upcoming = [k for k, d in segments[idx + 1:] if k != "walk" or d]
                if upcoming[:1] != ["stage"]:
                    ctx.sleep(1.5)  # quick look in case a card menu appears anyway
                    if self.pick_card(ctx, s):
                        self.wait_for_stage(ctx, s, img)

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
                t = cv2.imread(str(ROOT / "images" / name), cv2.IMREAD_GRAYSCALE)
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
        sword = float(np.percentile(hsv[..., 2][inner], 95))
        blue = ((hsv[..., 0] > 85) & (hsv[..., 0] < 115) & (hsv[..., 1] > 120) & (hsv[..., 2] > 150))
        glow = float(blue[ring].mean())
        info = f"match {score:.2f}, sword brightness {sword:.0f}, ring glow {glow:.2f}"
        try:
            from PIL import Image
            Image.fromarray(rgb).save(ROOT / "images" / "debug_auto.png")
        except Exception:
            pass

        # Sanity check: the real sword is never this dark (off ~140, on ~255).
        if sword < a.get("min_sword_brightness", 110):
            if self._auto_box is not None:
                return None, None, info + " - hidden (menu/loading?)"
            return None, None, info + " - not the button, ignored"
        if self._auto_box is None and score >= 0.9:
            self._auto_box = box  # lock on to this spot
        state = "on" if (sword >= a.get("sword_brightness_on", 205) or glow >= a.get("ring_glow_on", 0.15)) and sword >= 180 else "off"
        return state, box, info

    def ensure_auto_attack(self, ctx, s):
        """Make sure the Auto attack toggle is on (press its key, fall back to clicking it)."""
        a = s.get("auto_attack")
        if not a:
            return
        self._auto_checked = time.time()
        last_info = None
        for attempt in range(3):
            state, box, info = self.auto_attack_state(ctx, a)
            if state != self._auto_last or attempt > 0:
                ctx.log(f"Auto attack: {state or 'button not found'} ({info})")
                self._auto_last = state
            if state != "off":
                return
            if attempt > 0 and info == last_info:
                ctx.log("Auto attack looks unchanged after pressing; not pressing again")
                return
            last_info = info
            ctx.log("Turning Auto attack on")
            if attempt == 0 and a.get("key"):
                ctx.press(a["key"])
            else:
                ctx.click(box[0] + box[2] // 2, box[1] + box[3] // 2)
            ctx.sleep(0.8, exact=True)
        ctx.log("Couldn't turn Auto attack on")

    def wait_for_stage(self, ctx, s, img):
        """Stage marker: card picked -> Next Stage clicked -> new stage's HUD showing a different
        room counter (e.g. 4/4 -> 1/4). The HUD stays visible behind the Next Stage button, so
        'HUD visible' alone doesn't mean the stage changed."""
        c = s["cards"]
        timeout = s.get("stage_timeout_sec", 30)
        ctx.log("Waiting for card menu / Next Stage / new stage")
        start = time.time()
        while not ctx.stopped and time.time() - start < timeout:
            if self.raid_over(ctx, img):
                return "END"
            if ctx.locate_box(c["title_image"]):
                self.pick_card(ctx, s)
                continue
            if c.get("confirm_image") and ctx.find(c["confirm_image"]):
                self.press_next_stage(ctx, c)
                continue
            if self.card_picked and self.hud.setup():
                room = self.hud.room_img()
                if self.old_stage_room is None or self.hud.changed(self.old_stage_room, room):
                    ctx.log(f"Next stage loaded ({time.time() - start:.0f}s)")
                    ctx.sleep(1.5)  # let spawn and camera settle
                    self.ensure_auto_attack(ctx, s)
                    self.card_picked = False
                    self.old_stage_room = None
                    return "OK"
            ctx.sleep(0.5, exact=True)
        ctx.log("Next stage not detected in time; continuing anyway")
        self.card_picked = False
        self.old_stage_room = None
        return "TIMEOUT"

    def press_next_stage(self, ctx, c):
        ctx.log("Clicking Next Stage")
        if ctx.click_until_gone(c["confirm_image"], tries=6, wait=2.5):
            ctx.log("Next Stage clicked")
            return True
        return False

    def pick_card(self, ctx, s):
        """If the 'Choose a card' menu is open, pick a card and press Next Stage.
        Each click is checked (Next Stage should appear); up to 3 attempts."""
        c = s["cards"]
        title = ctx.locate_box(c["title_image"])
        if not title:
            return False
        ctx.sleep(0.8)  # let the cards finish animating in

        # Where each card is, by position relative to the "Choose a card" title.
        tx, ty, tw, th = title
        slot_centres = [(int(tx + tw / 2 + dx * tw), int(ty + th / 2 + c["slot_dy"] * tw)) for dx in c["slot_dx"]]

        target, label = None, None
        for name in c.get("priority", []):
            pt = ctx.find(f"cards/{name}.png")
            if pt:
                # Click the middle of that card, not the title text (more reliable).
                target = min(slot_centres, key=lambda sc: abs(sc[0] - pt[0]))
                label = name
                break
        if not target:
            slots = {"left": 0, "middle": 1, "right": 2}
            i = slots.get(c.get("fallback", "middle"), random.randint(0, 2))
            target, label = slot_centres[i], f"{['left', 'middle', 'right'][i]} card (fallback)"

        for attempt in range(1, 4):
            ctx.log(f"Picking card: {label}" + (f" (attempt {attempt})" if attempt > 1 else ""))
            ctx.click(*target, method=attempt - 1)
            # Success = the Next Stage button shows up. The card menu may close a moment before it does.
            menu_closed_at = None
            for _ in range(16):
                ctx.sleep(0.5, exact=True)
                if c.get("confirm_image") and ctx.find(c["confirm_image"]):
                    ctx.log("Card picked")
                    self.card_picked = True
                    self.press_next_stage(ctx, c)
                    ctx.sleep(2.0)  # teleport to the next stage
                    return True
                if not ctx.locate_box(c["title_image"]):
                    menu_closed_at = menu_closed_at or time.time()
                    if time.time() - menu_closed_at > 5:
                        ctx.log("Card menu closed but no Next Stage button seen")
                        self.card_picked = True
                        return True
                elif menu_closed_at is None and _ >= 7:
                    break  # menu still open after ~4s: the click didn't register
            ctx.log("Card click didn't register; retrying")
        ctx.log("Couldn't pick a card after 3 tries; check images/card_title.png and next_stage.png")
        return False

    def fight_until_results(self, ctx, s, img, start=None):
        start = start or time.time()
        if getattr(self, "boss_dead", False):
            ctx.log("Boss already defeated")
            return "END"
        if self.hud.enemies_region is None and not self.hud.setup():
            ctx.log("Can't see the raid HUD")
            return "RECOVER"
        self.in_boss_stage = True  # route finished: whatever is left is the boss
        self.boss_seen = getattr(self, "boss_seen", False)
        deadline = start + s.get("raid_timeout_sec", 900)
        ctx.log("Boss phase: fighting until the boss is defeated")
        last_note = time.time()
        while not ctx.stopped and time.time() < deadline:
            if time.time() - last_note > 20:
                ctx.log(f"Boss phase: still fighting ({time.time() - start:.0f}s into raid)")
                last_note = time.time()
            c = s["cards"]
            if ctx.locate_box(c["title_image"]) or ctx.find(c.get("confirm_image")):
                if self.wait_for_stage(ctx, s, img) == "END":
                    return "END"
            r = self.fight(ctx, s["fight"], return_home=False, end_check=lambda: self.raid_over(ctx, img, quick=True))
            if r == "END":
                ctx.log(f"Boss beaten after {time.time() - start:.0f}s")
                return "END"
            ctx.sleep(1.0)
        if not ctx.stopped:
            ctx.log("Raid timed out")
        return "RECOVER"

    def walk(self, ctx, events):
        t0, held = time.time(), set()
        try:
            for t, action, key in events:
                wait = t0 + t - time.time()
                if wait > 0 and not ctx.sleep(wait, exact=True):
                    break
                if action == "down":
                    ctx.key_down(key)
                    held.add(key)
                else:
                    ctx.key_up(key)
                    held.discard(key)
        finally:
            for k in held:
                ctx.key_up(k)

    def fight(self, ctx, f, return_home=True, end_check=None):
        """Stand still for auto-attack; search if the enemies counter stalls; walk back after."""
        hud = self.hud
        raid_s = self.settings(ctx)
        self.ensure_auto_attack(ctx, raid_s)
        start = last_change = time.time()
        prev = hud.enemies_img()
        pattern = search_pattern(f["search_step_sec"], f["max_search_steps"])
        moves, si = [], 0
        result = None

        while not ctx.stopped:
            now = time.time()
            if end_check and end_check():
                result = "END"
                break
            cards_cfg = self.settings(ctx)["cards"]
            if end_check and (ctx.find(cards_cfg["title_image"]) or ctx.find(cards_cfg.get("confirm_image"))):
                break  # card menu / Next Stage: let the caller handle it
            if now - start > f["max_seconds"]:
                ctx.log("Fight stop hit max time; moving on")
                break
            if now - self._auto_checked > raid_s.get("auto_attack", {}).get("check_every_sec", 10):
                self.ensure_auto_attack(ctx, raid_s)
            cur = hud.enemies_img()
            zero = hud.enemies_zero(cur)
            if self.in_boss_stage and not zero:
                self.boss_seen = True  # the boss (or its adds) is on the counter
            if now - start > f["min_seconds"] and zero:
                if self.in_boss_stage or end_check:
                    # 0 before the boss has appeared isn't a win: wait for it to show up first
                    if self.boss_seen or now - start > f.get("boss_spawn_wait_sec", 20):
                        self.boss_dead = True
                        ctx.log(f"Enemies counter is 0: boss defeated ({now - start:.0f}s)")
                        result = "END" if end_check else None
                        break
                    last_change = now
                else:
                    ctx.log(f"Room clear ({now - start:.0f}s)")
                    break
            elif hud.changed(prev, cur):
                prev, last_change = cur, now  # a kill (or spawn) happened
            elif now - last_change > f["stall_seconds"]:
                if si >= len(pattern):  # searched everywhere nearby: go back and start over
                    self.walk_back(ctx, moves)
                    moves, si = [], 0
                key, secs = pattern[si]
                si += 1
                ctx.hold(key, secs)
                moves.append((key, secs))
                last_change = now + secs - f["stall_seconds"] + f["search_pause_sec"]
            ctx.sleep(0.3, exact=True)

        if return_home and moves:
            self.walk_back(ctx, moves)
        return result

    def walk_back(self, ctx, moves):
        if moves:
            ctx.log(f"Walking back ({len(moves)} search steps)")
        for key, secs in reversed(moves):
            ctx.hold(OPPOSITE[key], secs)

    # ---- end of raid -------------------------------------------------------
    def raid_over(self, ctx, img, quick=False):
        """True once the boss is beaten (chest prompt / end screens visible)."""
        names = ["chest_prompt", "key_prompt", "items_obtained"] if quick else \
            ["chest_prompt", "key_prompt", "items_obtained", "raid_completed", "retry"]
        if any(ctx.find(img.get(n)) for n in names):
            return True
        if quick:
            return self.in_boss_stage and find_white_chest() is not None
        return ctx.locate_multiscale([img["retry_title"]])[1] is not None

    def _retry_dialog(self, ctx, img):
        return ctx.locate_multiscale([img["retry_title"]], min_conf=0.8)[1]

    def _confirm_retry(self, ctx, img, title, e):
        """Click the green Retry in the 'Retry Raid?' dialog until the dialog closes."""
        for i in range(5):
            pt = ctx.find(img["retry_confirm"])
            if not pt:  # fall back to its position relative to the dialog title
                tx, ty, tw, th = title
                pt = (int(tx + tw / 2 + e["confirm_dx"] * tw), int(ty + th / 2 + e["confirm_dy"] * tw))
            ctx.click(*pt, method=i)
            for _ in range(10):
                ctx.sleep(0.25, exact=True)
                if not self._retry_dialog(ctx, img):
                    return True
            ctx.log(f"Retry confirmation didn't register; retrying (method {(i + 1) % 2})")
        return False

    def end_sequence(self, ctx, s, img):
        """Boss rewards -> walk to the small WHITE chest -> E -> Items Obtained -> Retry -> Retry (confirm).
        Never presses E on the big gold chest (\"Needs a Raid Key\")."""
        e = s["end"]
        ctx.log("Boss beaten: looking for the small (white) chest")
        self.in_boss_stage = self.boss_seen = self.boss_dead = False  # fresh for the next raid
        self.hud.enemies_region = None
        px, py = self.screen_centre(ctx, e)
        start = time.time()
        opened_at = retry_clicked_at = None
        chest_done = False
        pattern, si, last_seen = search_pattern(e["search_step_sec"], 12), 0, time.time()

        while not ctx.stopped and time.time() - start < e["max_seconds"]:
            # 1. "Retry Raid?" confirmation dialog
            title = self._retry_dialog(ctx, img)
            if title:
                if self._confirm_retry(ctx, img, title, e):
                    self.raids += 1
                    ctx.log(f"Confirmed Retry. Raids completed: {self.raids}")
                    return "WAIT"
                continue
            # 2. Just clicked the yellow Retry: wait for the dialog, never walk off meanwhile
            if retry_clicked_at and time.time() - retry_clicked_at < 6:
                ctx.sleep(0.3, exact=True)
                continue
            # 3. Yellow Retry on the RAID COMPLETED panel
            pt = ctx.find(img["retry"])
            if pt:
                ctx.click(*pt, method=0 if not retry_clicked_at else 1)
                ctx.log("Clicked Retry; waiting for confirmation")
                retry_clicked_at = time.time()
                continue
            # 4. Items Obtained (boss rewards, then chest rewards)
            if ctx.find(img["items_obtained"]):
                if ctx.find(img["click_continue"]):
                    ctx.click_until_gone(img["click_continue"], gone_image=img["items_obtained"])
                else:
                    ctx.click(px, py)
                ctx.log("Collected rewards")
                if opened_at:
                    chest_done = True
                ctx.sleep(1.0)
                continue
            if opened_at and time.time() - opened_at < e["open_wait_sec"]:
                ctx.sleep(0.4, exact=True)  # chest opening animation
                continue
            if chest_done:
                ctx.sleep(0.5, exact=True)  # waiting for the RAID COMPLETED panel
                continue
            # 5. "Chest / Open" prompt for the small chest -> E
            if ctx.find(img["chest_prompt"]):
                ctx.press("e")
                ctx.log("Opening small chest (E)")
                opened_at = time.time()
                continue
            # 6. Walk to the white chest. Near the big key chest, step away from it.
            near_key_chest = bool(ctx.find(img["key_prompt"]))
            chest = find_white_chest()
            if chest:
                last_seen = time.time()
                dx, dy = chest[0] - px, chest[1] - py
                keys = []
                if abs(dy) > e["deadzone_px"]:
                    keys.append("w" if dy < 0 else "s")
                if abs(dx) > e["deadzone_px"]:
                    keys.append("d" if dx > 0 else "a")
                if not keys:  # on top of it but no prompt yet: shuffle toward it
                    keys = ["s"] if dy > 0 else ["w"]
                ctx.hold_many(keys, e["step_sec"])
                continue
            if near_key_chest:
                ctx.log("Next to the big key chest (not opening it); stepping away")
                ctx.hold(e["away_from_big_chest"], e["step_sec"] * 2)
                continue
            if time.time() - last_seen > 4:  # chest off screen: look around
                if si == 0:
                    ctx.log("Small chest not on screen; walking around to find it")
                key, secs = pattern[si % len(pattern)]
                si += 1
                ctx.hold(key, secs)
            ctx.sleep(0.4, exact=True)

        if not ctx.stopped:
            ctx.log("End-of-raid sequence timed out")
        return "RECOVER"

    @staticmethod
    def screen_centre(ctx, e):
        import pyautogui
        w, h = pyautogui.size()
        ox, oy = e.get("player_offset", [0, 0])
        return w // 2 + ox, h // 2 + oy

    def recover(self, ctx, img):
        if self.raid_over(ctx, img):
            return "END"
        if self.pick_card(ctx, self.settings(ctx)):
            return "BOSS_ONLY"
        if self.hud.setup():
            # Mid-raid but lost on the route: fight/search in place until the boss is done.
            ctx.log("Recovered mid-raid; fighting in place")
            return "BOSS_ONLY"
        ctx.sleep(2.0)
        return "LOBBY"

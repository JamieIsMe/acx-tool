"""Record Route: play a raid yourself once and save your movement for Raid mode to replay.

Raids spawn you at random spots, so routes start from a "home" spot you choose. Walk there, then
press Start: the tool saves a picture of the view (routes/<Map>/<Map>_home.png) and takes a few short steps
to learn how the view moves (routes/<Map>/<Map>_home.json). With reuse_first_stage enabled, you record
Stage 1 and the boss; the tool advances through Stages 2 and 3, homing and replaying Stage 1's inputs.
When the boss stage is confirmed, record your movement normally; press F6 once to save the route.
With reuse_first_stage disabled, you play every stage yourself and the tool homes between them.
Keep your hands off the keyboard during homing and automatic playback.

Controls while recording:
  W A S D / Space  -> recorded
  Q                -> recorded (dash); replayed at the same moment in Raid mode
  F6               -> "fight stop": mark that you've reached a room and are stopping to fight.
                      The waiting time after F6 is cut out; Raid mode fights there instead.
  F7               -> "next stage" marker. Usually NOT needed: when the recorder sees the
                      Next Stage button, it adds this marker automatically at your next move.
  F8 / Stop        -> cancel without replacing the existing route or home.
  Boss-stage F6    -> finish and save the complete route
"""

import json
import re
import time

from pynput import keyboard

from core import HUD, Homing, atomic_write_bytes, home_paths, save_dir
from . import Mode, register
from .raid import RaidMode

TRACKED = {"w", "a", "s", "d", "space", "q"}  # q = dash


def _name(key):
    if key == keyboard.Key.space:
        return "space"
    if key == keyboard.Key.f6:
        return "F6"
    if key == keyboard.Key.f7:
        return "F7"
    ch = getattr(key, "char", None)
    return ch.lower() if ch else None


@register
class RecordRouteMode(Mode):
    name = "Record Route"
    description = ("Choose an existing route to re-record, or type a new route name. Start at the home position "
                   "you want to set. Record Stage 1 and the boss yourself; with reuse_first_stage enabled, "
                   "Stages 2 and 3 replay Stage 1 automatically.")
    order = 4
    option_kind = "routes"
    option_label = "Route"

    def run(self, ctx):
        map_name = re.sub(r'[<>:"/\\|?*]', "", ctx.option or "unnamed_map").strip().strip(".")
        if not map_name:
            ctx.log("Enter a valid map name before recording.")
            return
        events, held = [], set()
        st = {"start": None, "offset": 0.0, "paused_at": None, "stage_pending": False, "cooldown": 0.0,
              "auto": False, "old_room": None, "pending_since": 0.0, "finish_requested": False,
              "fight_watch": False, "fight_saw_enemies": False, "fight_number": 0, "last_fight_check": 0.0}
        raid_cfg = ctx.config["raid"]
        next_stage_img = raid_cfg["cards"].get("confirm_image")
        card_title_img = raid_cfg["cards"].get("title_image")
        reuse_first_stage = raid_cfg.get("reuse_first_stage", True)
        use_home = getattr(ctx, "record_use_home", True)
        homing = Homing(ctx, raid_cfg.get("home"))
        stages_per_raid = raid_cfg.get("stages_per_raid", 3)
        hud = HUD(ctx)
        hud_ok = hud.setup()
        raid = RaidMode()
        raid.hud = hud
        raid.card_picked = False
        raid.in_boss_stage = raid.boss_seen = raid.boss_dead = False
        raid._auto_checked = 0.0
        raid._auto_last = "unchecked"
        raid._auto_box = None
        if use_home:
            ctx.log("Preparing top-down camera view for homing.")
            if not raid.ensure_auto_attack(ctx, raid_cfg, enabled=False):
                ctx.log("Cannot confirm auto-attack is off; stopping before homing.")
                return
            if not homing.prepare_view():
                if not ctx.stopped and not raid.ensure_auto_attack(ctx, raid_cfg):
                    ctx.log("Cannot confirm auto-attack is on after camera setup failed.")
                return
        elif not raid.ensure_auto_attack(ctx, raid_cfg):
            ctx.log("Cannot confirm auto-attack is on; route recording stopped.")
            return

        def now_t():
            now = time.time()
            paused = now - st["paused_at"] if st["paused_at"] is not None else 0
            return now - st["start"] - st["offset"] - paused

        def release_held():
            timestamp = round(now_t(), 3)
            for h in list(held):
                events.append([timestamp, "up", h])
            held.clear()

        def add_stage_marker(force=False):
            release_held()
            if force or not events or events[-1][1] != "stage":
                events.append([round(now_t(), 3), "stage"])
                ctx.log(f"Stage change #{sum(e[1] == 'stage' for e in events)} marked")
            st["fight_watch"] = False
            st["stage_pending"] = False
            st["cooldown"] = time.time() + 15  # the button can linger briefly; don't mark twice

        def prepare_and_home(stage_number):
            if not use_home:
                ctx.log(f"No home mode: continuing directly to Stage {stage_number}.")
                if not raid.ensure_auto_attack(ctx, raid_cfg):
                    ctx.log("Cannot confirm auto-attack is on after stage transition.")
                    return False
                return True
            ctx.log(f"Preparing camera and homing for Stage {stage_number}.")
            if not raid.ensure_auto_attack(ctx, raid_cfg, enabled=False):
                ctx.log("Cannot confirm auto-attack is off; skipping homing.")
                return False
            home_ok = False
            try:
                home_ok = homing.prepare_view() and homing.go_home()
            finally:
                attack_on = not ctx.stopped and raid.ensure_auto_attack(ctx, raid_cfg)
            if not home_ok:
                ctx.log("Homing did not complete.")
            if not attack_on:
                ctx.log("Cannot confirm auto-attack is on after homing.")
            return home_ok and attack_on

        def stage_menu_visible():
            return bool(
                (card_title_img and ctx.locate_box(card_title_img))
                or (next_stage_img and ctx.find(next_stage_img))
            )

        def replay_reused_stages(stage1_events):
            for stage_number in range(2, stages_per_raid + 1):
                st["auto"] = True
                try:
                    if not prepare_and_home(stage_number):
                        ctx.log(f"WARNING: homing failed for Stage {stage_number}; handing control back to you.")
                        return False
                    ctx.log(f"Automatically replaying Stage 1 inputs on Stage {stage_number}.")
                    result = raid.play_recorded_stage(ctx, raid_cfg, raid_cfg["images"], stage1_events)
                finally:
                    st["auto"] = False
                if result != "OK":
                    ctx.log(f"WARNING: automatic Stage {stage_number} playback stopped ({result}); "
                            "handing control back to you.")
                    return False
                add_stage_marker(force=True)

            ctx.log("Boss stage confirmed. Record your movement; press F6 once at the end to save the route.")
            return True

        def on_press(key):
            if st["auto"]:  # the tool's own homing key presses
                return
            k = _name(key)
            if k in ("F6", "F7"):
                if st["start"] is None:
                    return
                marker = "fight" if k == "F6" else "stage"
                if marker == "stage":
                    add_stage_marker()
                    st["paused_at"] = st["paused_at"] or time.time()
                    return
                release_held()
                events.append([round(now_t(), 3), marker])
                st["paused_at"] = time.time()
                if marker == "fight":
                    st["fight_number"] = sum(e[1] == "fight" for e in events)
                    st["fight_watch"] = hud_ok
                    st["fight_saw_enemies"] = False
                    st["last_fight_check"] = 0.0
                    ctx.log(f"Fight stop #{st['fight_number']} marked")
                    if not hud_ok:
                        ctx.log("Cannot monitor this fight stop: raid HUD wasn't found.")
                    if sum(e[1] == "stage" for e in events) >= stages_per_raid:
                        st["finish_requested"] = True
                        ctx.log("Boss route recorded; saving the route.")
                        return False
                else:
                    ctx.log("Next-stage marker added")
            elif k in TRACKED and k not in held:  # ignore key auto-repeat
                if st["start"] is None:
                    st["start"] = time.time()
                    ctx.log("Recording started (first key press)")
                if st["paused_at"]:
                    st["offset"] += time.time() - st["paused_at"]
                    st["paused_at"] = None
                if st["stage_pending"]:  # moved before the stage-load check saw the new stage
                    add_stage_marker()
                    ctx.log("WARNING: you moved before homing. Leave the keys alone after Next Stage "
                            "until the tool says go (or re-record).")
                held.add(k)
                events.append([round(now_t(), 3), "down", k])

        def on_release(key):
            if st["auto"]:
                return
            k = _name(key)
            if k in held and st["start"] is not None:
                held.discard(k)
                events.append([round(now_t(), 3), "up", k])

        if use_home:
            ctx.log(f"Recording route for '{map_name}'. Hands off the keyboard: saving this spot as home "
                    "and taking a few short steps to calibrate...")
            if not homing.capture(map_name, defer_save=True):
                ctx.log("Not recording. Move to a spot with more of the street in view and press Start again.")
                if not ctx.stopped and not raid.ensure_auto_attack(ctx, raid_cfg):
                    ctx.log("Cannot confirm auto-attack is on after home capture failed.")
                return
            ctx.log("Calibrated; walking back to home")
            if not homing.go_home():
                ctx.log("Could not return to home safely; the existing route and home were left unchanged.")
                if not ctx.stopped and not raid.ensure_auto_attack(ctx, raid_cfg):
                    ctx.log("Cannot confirm auto-attack is on after homing failed.")
                return
            if not raid.ensure_auto_attack(ctx, raid_cfg):
                ctx.log("Cannot confirm auto-attack is on after homing; route recording stopped.")
                return
            if reuse_first_stage:
                ctx.log(f"Home saved ({home_paths(map_name, saving=True)[0].name}). Go! Record Stage 1 with F6 "
                        "checkpoints; Stages 2 and 3 will replay automatically. Once the boss stage is confirmed, "
                        "record your movement and press F6 once to save the route.")
            else:
                ctx.log(f"Home saved ({home_paths(map_name, saving=True)[0].name}). Go! Record every stage; "
                        "F6 at each checkpoint. Once the boss stage is confirmed, record your movement and press "
                        "F6 once to save the route.")
        else:
            ctx.log(f"Recording route for '{map_name}' without a home position. "
                    "Go! Record Stage 1 normally; the route will start directly from each spawn.")
            if reuse_first_stage:
                ctx.log("Stages 2 and 3 will replay Stage 1 automatically without homing.")
        if not hud_ok:
            ctx.log("WARNING: HUD not found, so stage loads can't be detected for homing.")

        listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        listener.start()
        last_check = 0.0
        while not ctx.stopped and not st["finish_requested"]:
            ctx.sleep(0.1, exact=True)
            if (st["fight_watch"] and hud_ok
                    and time.time() - st["last_fight_check"] >= 0.5):
                st["last_fight_check"] = time.time()
                enemies = hud.enemies_img()
                if hud.enemies_zero(enemies):
                    if st["fight_saw_enemies"]:
                        raid.move_mouse_to_side(ctx)
                        ctx.log(f"Room clear: all enemies defeated after fight stop #{st['fight_number']}.")
                        st["fight_watch"] = False
                else:
                    st["fight_saw_enemies"] = True
            if not (next_stage_img or card_title_img) or st["start"] is None or time.time() - last_check < 0.15:
                continue
            last_check = time.time()
            if not st["stage_pending"]:
                if time.time() > st["cooldown"] and stage_menu_visible():
                    st["stage_pending"] = True
                    st["pending_since"] = time.time()
                    st["old_room"] = hud.room_img() if hud_ok else None
                    if st["paused_at"] is None:  # stop the clock like a fight stop
                        st["paused_at"] = time.time()
                    if reuse_first_stage and not any(e[1] == "stage" for e in events):
                        release_held()
                        stage1_events = [event[:] for event in events]
                        ctx.log("Card menu detected; taking over card selection and advancing to Stage 2.")
                        st["auto"] = True
                        try:
                            result = raid.wait_for_stage(ctx, raid_cfg, raid_cfg["images"])
                        finally:
                            st["auto"] = False
                        if result == "OK":
                            add_stage_marker()
                            if not replay_reused_stages(stage1_events):
                                st["stage_pending"] = False
                            continue
                        ctx.log(f"WARNING: automatic transition failed ({result}); "
                                "continuing with manual stage detection.")
                    else:
                        ctx.log("Card menu detected. Pick a card if needed, then leave the keys alone until the tool says go.")
                continue
            # Waiting for the new stage: Next Stage gone and the room counter changed (e.g. 4/4 -> 1/4).
            if not hud_ok or st["old_room"] is None or ctx.find(next_stage_img):
                continue
            if not hud.setup() or not hud.changed(st["old_room"], hud.room_img()):
                if time.time() - st["pending_since"] > 60:
                    ctx.log("WARNING: new stage not detected; the marker will be added when you move.")
                    st["old_room"] = None
                continue
            add_stage_marker()
            stage_count = sum(e[1] == "stage" for e in events)
            stage_number = stage_count + 1
            if stage_count >= stages_per_raid:
                ctx.log("Boss stage confirmed. Record your movement; press F6 once at the end to save the route.")
                continue
            ctx.sleep(1.5, exact=True)  # let spawn and camera settle
            st["auto"] = True
            try:
                ok = prepare_and_home(stage_number)
            finally:
                st["auto"] = False
            if ok:
                ctx.log("Go!")
            else:
                ctx.log("WARNING: homing did not converge. You can take over manually.")
        listener.stop()

        if not st["finish_requested"]:
            ctx.log("Recording cancelled before the boss checkpoint; existing route and home were left unchanged.")
            return
        if not events:
            ctx.log("Nothing recorded; not saving.")
            return
        expected = ctx.config["raid"].get("stages_per_raid", 3)
        stages = sum(e[1] == "stage" for e in events)
        if stages != expected:
            ctx.log(
                f"Route not saved: expected {expected} stage changes but recorded {stages}; "
                "the existing route and home were left unchanged."
            )
            return
        route_dir = save_dir("routes") / map_name
        route_dir.mkdir(parents=True, exist_ok=True)
        out = route_dir / f"{map_name}.json"
        route_data = {
            "map": map_name,
            "recorded": time.strftime("%Y-%m-%d %H:%M"),
            "use_home": use_home,
            "events": events,
        }
        route_bytes = (json.dumps(route_data, indent=1) + "\n").encode("utf-8")
        try:
            if use_home:
                if not homing.save_capture(map_name, {out: route_bytes}):
                    raise ValueError("the new home capture is missing")
            else:
                atomic_write_bytes(out, route_bytes)
        except (OSError, ValueError) as error:
            ctx.log(f"Couldn't save route; existing route and home were left unchanged: {error}")
            return
        stops = sum(e[1] == "fight" for e in events)
        ctx.log(f"Saved {out.name}: {len(events)} events, {stops} fight stops, {stages} stage changes.")

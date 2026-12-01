"""Record Route: play a raid yourself once and save your movement for Raid mode to replay.

Raids spawn you at random spots, so routes start from a "home" spot you choose. Walk there, then
press Start: the tool saves a picture of the view (routes/<Map>/<Map>_home.png) and takes a few short steps
to learn how the view moves (routes/<Map>/<Map>_home.json). After Stages 2 and 3 load it walks you back home
by watching the screen. The boss stage always spawns you in the same place, so no homing there.
Keep your hands off the keyboard until it says go.

Controls while recording:
  W A S D / Space  -> recorded
  Q                -> recorded (dash); replayed at the same moment in Raid mode
  F6               -> "fight stop": mark that you've reached a room and are stopping to fight.
                      The waiting time after F6 is cut out; Raid mode fights there instead.
  F7               -> "next stage" marker. Usually NOT needed: when the recorder sees the
                      Next Stage button, it adds this marker automatically at your next move.
  F8 / Stop        -> finish and save to profiles/<name>/routes/<Option>/<Option>.json
"""

import json
import re
import time

from pynput import keyboard

from core import HUD, Homing, home_paths, save_dir
from . import Mode, register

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
    description = ("Play a raid yourself to record the route. Walk to your home spot (open ground, castle "
                   "street in view), press Start, and wait for Go. F6 when you stop in each room, F8 to save.")
    order = 4
    option_kind = "text"
    option_label = "Map name"

    def run(self, ctx):
        map_name = re.sub(r'[<>:"/\\|?*]', "", ctx.option or "unnamed_map").strip().strip(".")
        if not map_name:
            ctx.log("Enter a valid map name before recording.")
            return
        events, held = [], set()
        st = {"start": None, "offset": 0.0, "paused_at": None, "stage_pending": False, "cooldown": 0.0,
              "auto": False, "old_room": None, "pending_since": 0.0}
        raid_cfg = ctx.config["raid"]
        next_stage_img = raid_cfg["cards"].get("confirm_image")
        homing = Homing(ctx, raid_cfg.get("home"))
        stages_per_raid = raid_cfg.get("stages_per_raid", 3)
        ctx.log("Preparing top-down camera view for homing.")
        if not homing.prepare_view():
            return
        hud = HUD(ctx)
        hud_ok = hud.setup()

        def add_stage_marker():
            if not events or events[-1][1] != "stage":
                events.append([round(now_t(), 3), "stage"])
                ctx.log(f"Stage change #{sum(e[1] == 'stage' for e in events)} marked")
            st["stage_pending"] = False
            st["cooldown"] = time.time() + 15  # the button can linger briefly; don't mark twice

        def now_t():
            return time.time() - st["start"] - st["offset"]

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
                for h in list(held):  # release anything held so playback stops cleanly
                    events.append([round(now_t(), 3), "up", h])
                held.clear()
                events.append([round(now_t(), 3), marker])
                st["paused_at"] = time.time()
                if marker == "fight":
                    ctx.log(f"Fight stop #{sum(e[1] == 'fight' for e in events)} marked")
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

        ctx.log(f"Recording route for '{map_name}'. Hands off the keyboard: saving this spot as home "
                "and taking a few short steps to calibrate...")
        if not homing.capture(map_name):
            ctx.log("Not recording. Move to a spot with more of the street in view and press Start again.")
            return
        ctx.log("Calibrated; walking back to home")
        homing.go_home()
        if ctx.stopped:
            return
        ctx.log(f"Home saved ({home_paths(map_name, saving=True)[0].name}). Go! Walk the route; F6 at each room; F8 to save.")
        if not hud_ok:
            ctx.log("WARNING: HUD not found, so stage loads can't be detected for homing.")

        listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        listener.start()
        last_check = 0.0
        while not ctx.stopped:
            ctx.sleep(0.2, exact=True)
            if not next_stage_img or st["start"] is None or time.time() - last_check < 0.5:
                continue
            last_check = time.time()
            if not st["stage_pending"]:
                if time.time() > st["cooldown"] and ctx.find(next_stage_img):
                    st["stage_pending"] = True
                    st["pending_since"] = time.time()
                    st["old_room"] = hud.room_img() if hud_ok else None
                    if st["paused_at"] is None:  # stop the clock like a fight stop
                        st["paused_at"] = time.time()
                    ctx.log("Next Stage button seen. Click it, then leave the keys alone until the tool says go.")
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
            if sum(e[1] == "stage" for e in events) >= stages_per_raid:
                ctx.log("Boss stage: the spawn is always the same, so no homing. Go!")
                continue
            ctx.sleep(1.5, exact=True)  # let spawn and camera settle
            ctx.log("Walking home")
            st["auto"] = True
            try:
                ok = homing.go_home()
            finally:
                st["auto"] = False
            ctx.log("Go!" if ok else "Go! (Stage 2/3 movement isn't used for playback, so this is fine.)")
        listener.stop()

        if not events:
            ctx.log("Nothing recorded; not saving.")
            return
        route_dir = save_dir("routes") / map_name
        route_dir.mkdir(parents=True, exist_ok=True)
        out = route_dir / f"{map_name}.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"map": map_name, "recorded": time.strftime("%Y-%m-%d %H:%M"), "events": events}, f, indent=1)
        stops = sum(e[1] == "fight" for e in events)
        stages = sum(e[1] == "stage" for e in events)
        ctx.log(f"Saved {out.name}: {len(events)} events, {stops} fight stops, {stages} stage changes.")
        expected = ctx.config["raid"].get("stages_per_raid", 3)
        if stages != expected:
            ctx.log(f"WARNING: expected {expected} stage changes (Stage 1->2->3->Boss). Re-record or add F7 presses.")

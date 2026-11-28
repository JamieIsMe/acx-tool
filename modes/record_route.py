"""Record Route: play a raid yourself once and save your movement for Raid mode to replay.

Controls while recording:
  W A S D / Space  -> recorded
  F6               -> "fight stop": mark that you've reached a room and are stopping to fight.
                      The waiting time after F6 is cut out; Raid mode fights there instead.
  F7               -> "next stage" marker. Usually NOT needed: when the recorder sees the
                      Next Stage button, it adds this marker automatically at your next move.
  F8 / Stop        -> finish and save to routes/<Option>.json
"""

import json
import time

from pynput import keyboard

from core import ROUTES_DIR
from . import Mode, register

TRACKED = {"w", "a", "s", "d", "space"}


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
    description = ("Play a raid yourself to record the route. Press Start once you've spawned, "
                   "F6 when you stop in each room, F8 to save. Stage changes are marked automatically.")
    order = 4
    option_kind = "text"
    option_label = "Map name"

    def run(self, ctx):
        map_name = ctx.option or "unnamed_map"
        events, held = [], set()
        st = {"start": None, "offset": 0.0, "paused_at": None, "stage_pending": False, "cooldown": 0.0}
        next_stage_img = ctx.config["raid"]["cards"].get("confirm_image")

        def add_stage_marker():
            if not events or events[-1][1] != "stage":
                events.append([round(now_t(), 3), "stage"])
                ctx.log(f"Stage change #{sum(e[1] == 'stage' for e in events)} marked")
            st["stage_pending"] = False
            st["cooldown"] = time.time() + 15  # the button can linger briefly; don't mark twice

        def now_t():
            return time.time() - st["start"] - st["offset"]

        def on_press(key):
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
                if st["stage_pending"]:  # first move after clicking Next Stage = new stage
                    add_stage_marker()
                held.add(k)
                events.append([round(now_t(), 3), "down", k])

        def on_release(key):
            k = _name(key)
            if k in held and st["start"] is not None:
                held.discard(k)
                events.append([round(now_t(), 3), "up", k])

        ctx.log(f"Recording route for '{map_name}'. Move to begin; F6 at each room; F8 to save.")
        listener = keyboard.Listener(on_press=on_press, on_release=on_release)
        listener.start()
        last_check = 0.0
        while not ctx.stopped:
            ctx.sleep(0.2, exact=True)
            if next_stage_img and st["start"] is not None and not st["stage_pending"] \
                    and time.time() > st["cooldown"] and time.time() - last_check > 0.5:
                last_check = time.time()
                if ctx.find(next_stage_img):
                    st["stage_pending"] = True
                    if st["paused_at"] is None:  # stop the clock like a fight stop
                        st["paused_at"] = time.time()
                    ctx.log("Next Stage button seen - stage marker will be added when you next move")
        listener.stop()

        if not events:
            ctx.log("Nothing recorded; not saving.")
            return
        ROUTES_DIR.mkdir(exist_ok=True)
        out = ROUTES_DIR / f"{map_name}.json"
        with open(out, "w", encoding="utf-8") as f:
            json.dump({"map": map_name, "recorded": time.strftime("%Y-%m-%d %H:%M"), "events": events}, f, indent=1)
        stops = sum(e[1] == "fight" for e in events)
        stages = sum(e[1] == "stage" for e in events)
        ctx.log(f"Saved {out.name}: {len(events)} events, {stops} fight stops, {stages} stage changes.")
        expected = ctx.config["raid"].get("stages_per_raid", 3)
        if stages != expected:
            ctx.log(f"WARNING: expected {expected} stage changes (Stage 1->2->3->Boss). Re-record or add F7 presses.")

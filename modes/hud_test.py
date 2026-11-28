"""HUD Test: check the raid HUD is being read, and capture the 'enemies = 0' image.

Run it during a raid. Every time the enemies number changes it saves a crop to
images/hud_samples/. When a room is cleared, find the crop that shows 0 and copy it to
images/hud_enemies_zero.png. That's what Raid mode uses to know a room is clear.
"""

import time

from core import HUD, ROOT
from . import Mode, register


@register
class HUDTestMode(Mode):
    name = "HUD Test"
    description = "Run in a raid. Saves enemy-counter crops to images/hud_samples/ so you can pick the '0' one."

    def run(self, ctx):
        from PIL import Image

        hud = HUD(ctx)
        out = ROOT / "images" / "hud_samples"
        out.mkdir(parents=True, exist_ok=True)
        while not ctx.stopped and not hud.setup():
            ctx.log("Can't find the skull / pin icons yet - are you in a raid?")
            ctx.sleep(3, exact=True)
        if ctx.stopped:
            return
        ctx.log(f"HUD found. Enemies region {hud.enemies_region}, room region {hud.room_region}")
        Image.fromarray(hud.room_img()).save(out / "room_first.png")

        prev_e, prev_r, n = None, hud.room_img(), 0
        while not ctx.stopped:
            e, r = hud.enemies_img(), hud.room_img()
            if hud.changed(prev_e, e):
                n += 1
                name = f"enemies_{n:03d}_{time.strftime('%H%M%S')}.png"
                Image.fromarray(e).save(out / name)
                zero = " (matches zero image)" if hud.enemies_zero(e) else ""
                ctx.log(f"Enemies counter changed -> saved {name}{zero}")
                prev_e = e
            if hud.changed(prev_r, r):
                ctx.log("Room counter changed")
                prev_r = r
            ctx.sleep(0.5, exact=True)

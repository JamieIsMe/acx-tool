"""AFK mode: clicks the game every few minutes so Roblox doesn't kick you for idling."""

import random

import pyautogui

from . import Mode, register


@register
class AFKMode(Mode):
    name = "AFK"
    description = "Clicks the game every so often so Roblox doesn't kick you for being idle."
    config_key = "afk"
    order = 3

    def info(self, config):
        a = config.get("afk", {})
        return f"Clicks every {a.get('interval_min_sec', 60)}-{a.get('interval_max_sec', 300)} seconds (change in shared/config.json)"

    def run(self, ctx):
        s = self.settings(ctx)
        lo, hi = s.get("interval_min_sec", 60), s.get("interval_max_sec", 300)
        pos = s.get("click_position", "current")  # "current", "center", or [x, y]
        key = s.get("extra_key")                   # e.g. "space" to jump too, or null

        ctx.log(f"AFK mode on: a click every {lo}-{hi}s. Keep Roblox focused.")
        actions = 0
        while not ctx.stopped:
            if pos == "center":
                w, h = pyautogui.size()
                ctx.click(w // 2 + random.randint(-20, 20), h // 2 + random.randint(-20, 20))
            elif isinstance(pos, list):
                ctx.click(pos[0], pos[1])
            else:
                ctx.click()
            if key:
                ctx.press(key)
            actions += 1
            wait = random.uniform(lo, hi)
            ctx.log(f"Anti-AFK click #{actions}; next in {wait:.0f}s")
            if not ctx.sleep(wait, exact=True):
                break

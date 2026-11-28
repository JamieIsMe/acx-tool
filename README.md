# acx-tool

A small always-on-top window for automating Anime Champions X: pick a mode, then press Start or Stop.

## Install (Windows)
```
pip install -r requirements.txt
python main.py
```
Pick a mode and press **Start**. You then have 5 seconds to click into Roblox.
To stop: press **F8**, press the Stop button, or move the mouse into a screen corner.

## Modes
| Mode | What it does |
|---|---|
| **AFK** | Clicks every 1–5 min (random) so Roblox doesn't kick you for idling. |
| **Record Route** | You play a raid once; it records your W/A/S/D movement for that map. |
| **Raid** | Picks an available map, replays its route, fights at each room, chases enemies, then replays. |
| **HUD Test** | Checks that the raid HUD (enemies left, room 1/4) is being read and saves samples of the counter. |

## Setting up Raid mode (one-time)

### 1. Template images
Almost everything is already cropped from your screenshots and included in `images/`:
- **Raid HUD:** `hud_skull.png`, `hud_room_icon.png`, `hud_enemies_zero.png`
- **Cards:** `card_title.png`, `next_stage.png`, and `cards/*.png`
- **End of raid:** `chest_prompt.png` ("Chest Open"), `key_prompt.png` ("Needs a Raid Key": never pressed),
  `items_obtained.png`, `click_continue.png`, `raid_completed.png`, `retry.png`, `retry_title.png`,
  `retry_confirm.png`, `return.png`. The small white chest is found by its colours (cream with purple studs), so
  it needs no image.

These match only if the game is the same size on screen as in those screenshots. If one isn't detected,
take a full screenshot with the app's **Screenshot** button and re-crop that image.

**Not needed yet:** the lobby images (`open_raids.png`, `start_raid.png`, `map*_button.png`). Because Raid mode
loops with **Retry**, you can start the first raid yourself. Type the map name in Option and press Start
once you've spawned, or press Start on the end screen.

### 2. Record a route for each map
A raid is **Stage 1 → card → Stage 2 → card → Stage 3 → card → Boss**. You record the whole thing in one go:

1. Select **Record Route** and type the map name exactly as in config (e.g. `Marines` or `Curse City`) into **Option**.
2. Join that raid. Once you've spawned, press **Start** and click back into Roblox.
3. Play normally with **W A S D** only. **Don't rotate the camera**, because the replay depends on the camera
   facing the same way it did when you recorded.
4. When you reach a room and stop to fight, **stop moving and press F6**. The waiting time is cut out of the
   recording; during playback, Raid mode fights there until the enemies counter hits 0.
5. After a stage's last room, pick a card and click **Next Stage** yourself (clicks aren't recorded). The
   recorder sees the Next Stage button and marks the stage change automatically at your next move. The log
   says "Stage change #N marked". F7 does the same by hand if it's ever missed.
6. Repeat for each stage. In the boss room press **F6**, then **F8** to save to `routes/<map>.json`.

All stages share the same 4 rooms, so by default (`raid.reuse_first_stage`) Raid mode replays your
**Stage 1** path for all three stages and only uses the boss part from the end of the recording. You still
play the whole raid while recording, but only Stage 1 and the walk to the boss need to be clean.

When you save, the log should show **3 stage changes**. If it shows a different number, it warns you to
re-record.

### Cards
`config.json` → `raid.cards.priority` is your card preference list, best first. Each name needs a cropped image of
the card's title text at `images/cards/<name>.png`. Steady Footing, Elemental Fury and Shackles are included;
crop more as you see them. If none of your listed cards is offered, it picks by `fallback` (`left`,
`middle`, `right` or `random`). `card_title.png` and `next_stage.png` are already included.

### 3. The "0 enemies" image
`images/hud_enemies_zero.png` is already included, cropped from your boss-stage screenshot. If rooms aren't
being detected as clear, run **HUD Test** in a raid: it saves a crop to `images/hud_samples/` each time
the number changes. Copy the one showing 0 over `hud_enemies_zero.png`.

Raid mode uses that image to know a room is clear. If the enemies number stops changing for 6 seconds
(`stall_seconds`), it assumes enemies are out of range. It then walks a small expanding square to pull them
in, and walks back once the room is clear. You can tune all of this in `config.json` → `raid.fight`.

### 4. Run
Select **Raid**, type the map name in **Option**, and press **Start** when you've just spawned in Stage 1, or
while the end screen is showing. Each run then goes:

Stage 1 → card → Stage 2 → card → Stage 3 → card → Boss → walk to the small chest, E →
Items Obtained, click → Retry → Retry (confirm) → back to Stage 1.

When the boss dies, it finds the small **white** chest (cream with purple studs) and walks toward it until the
"Chest Open" prompt appears. It never presses E at the big gold chest ("Needs a Raid Key"); if it ends up
next to that one, it steps away to the right (`raid.end.away_from_big_chest`). It assumes your character is in the middle of the screen; if it's not, adjust
`raid.end.player_offset` (pixels, `[x, y]`).

## Adding a new mode
Create `modes/my_mode.py`:
```python
from . import Mode, register

@register
class MyMode(Mode):
    name = "My Mode"
    description = "What it does."
    config_key = "my_mode"          # optional section in config.json

    def run(self, ctx):
        while not ctx.stopped:
            ctx.click_image("some_button.png")
            ctx.sleep(2)
```
Available helpers are `ctx.click()`, `ctx.press()`, `ctx.hold()`, `ctx.hold_many()`, `ctx.find()`,
`ctx.click_image()`, `ctx.locate_box()`, `ctx.grab()`, `HUD(ctx)`, `ctx.sleep()`, `ctx.log()` and `ctx.option`.

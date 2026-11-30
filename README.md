# acx-tool

A small always-on-top window for automating Anime Champions X. Pick a mode tab, set its option, then press Start.

## Download (no Python needed)
Grab the latest `ACX-Tool-vX.Y.Z.zip` from the [Releases](../../releases) page, unzip it anywhere and run
**ACX-Tool.exe**. Keep `config.json`, `images/` and `routes/` next to the `.exe`: that's where it reads its
settings and saves your recorded routes.

Windows may show "Windows protected your PC" the first time, because the `.exe` isn't code-signed. Click
**More info -> Run anyway**. Some antivirus tools also flag apps that simulate key presses; that's a false positive.

### Making a release (maintainers)
Push a version tag and GitHub builds the `.exe` and publishes the release automatically:
```
git tag v1.0.0
git push origin v1.0.0
```
To build it on your own PC instead, run `build.bat` (output in `dist\ACX-Tool\`).

## Running it in the background
Roblox ignores input while it's behind other windows, so the tool needs Roblox in front. To raid while
you use your PC for something else, there's an experimental Remote Desktop setup in
[`rdp-setup/`](rdp-setup/README.md): Roblox and the tool run in a second Windows session.

## Run from source (Windows)
```
pip install -r requirements.txt
python main.py
```
Pick a mode from the **tabs** at the top and press **Start**. You then have 5 seconds to click into Roblox (the
status shows a countdown). The activity log shows what it's doing: green for wins, orange for retries and
warnings, red for errors.
To stop: press **F8** or the Stop button.

## Modes
| Mode | What it does |
|---|---|
| **AFK** | Clicks every 1–5 min (random) so Roblox doesn't kick you for idling. |
| **Mob Farm** | Records where the mobs are (your clicks, in order), then clicks each one and waits for `leaving_combat.png` before moving to the next. |
| **Record Route** | You play a raid once; it records your W/A/S/D movement for that map. |
| **Raid** | Picks an available map, replays its route, fights at each room, chases enemies, then replays. |

## Mob Farm
1. Take a screenshot while the champions are leaving combat and crop that text/icon to
   `images/leaving_combat.png`. It appearing means the mob is dead and it's time for the next one.
2. Open the **Mob Farm** tab and switch to **Record**. Type a name, press **Start**, and click into Roblox
   (you have 5 seconds).
3. Click each mob once, in the order you want them farmed. The activity log shows every click as it's
   detected, e.g. `Click #2 detected at x=1650, y=272`. Only the positions are saved, not the timing.
4. Press **F8** when you've clicked them all (use F8, not the Stop button, so that click isn't recorded).
5. Switch to **Play**, pick the recording, press **Start**, and click into Roblox. It clicks mob 1, waits
   for `leaving_combat.png`, clicks mob 2, and so on; after the last mob it starts again from the first,
   until F8.

Recordings are saved in `farms/<name>.json`. Clicks are replayed at the same screen position, so keep the
Roblox window in the same place (and the camera the same) as when you recorded.

If the banner from the previous kill is still showing after a click, the tool waits `post_click_wait_sec` (default 4s), then waits up to `clear_wait_sec` (default 6s) for it to disappear before waiting up to `combat_timeout_sec` (default 30s) for the new kill's banner and pausing `after_kill_delay_sec` (default 0.5s).

**Respawn check (optional):** when `enemy_check` is `true` (default) and `images/attack.png` (`enemy_image`) exists, Mob Farm hovers each mob's position (`hover_settle_sec` 0.25s) and uses edge-based icon matching (`icon.py`) in a `+/- enemy_search_radius` px (default 150) box to verify the mob is there before clicking. If it hasn't respawned yet, it re-checks about once a second up to `respawn_wait_sec` (default 30s), then skips that mob if it still hasn't appeared. If `enemy_image` is missing, the check is turned off automatically and farming continues normally. You can tune `enemy_min_score` (default 0.5) or test detection on your screen by running `python check_icon.py`.

All Mob Farm settings live under `mob_farm` in `config.json`. Recordings from older versions (timed key presses and clicks) still play the old way.

**Lining up:** press **◎ Show clicks** to draw red circles (numbered in click order, "R" = right click) where
the selected recording clicks. Move the camera until each mob sits in its circle, then hide them and press
Start. The circles don't block the mouse, and they disappear when you press Start or switch tab.

## Setting up Raid mode (one-time)

### 1. Template images
Almost everything is already cropped from your screenshots and included in `images/`:
- **Raid HUD:** `hud_skull.png`, `hud_room_icon.png`, `hud_enemies_zero.png`
- **Cards:** `card_title.png`, `next_stage.png`, and `cards/*.png`
- **End of raid:** `results_button.png`, `retry.png` (yellow), `retry_confirm.png` (green), `retry_title.png`,
  `items_obtained.png`, `click_continue.png`

These match only if the game is the same size on screen as in those screenshots. If one isn't detected,
take a full screenshot of the game (e.g. **Win+Shift+S**) and re-crop that image from it.

**Not needed yet:** the lobby images (`open_raids.png`, `start_raid.png`, `map*_button.png`). Because Raid mode
loops with **Retry**, you can start the first raid yourself. Pick the route in the Raid tab and press Start
once you've spawned, or press Start on the end screen.

### 2. Record a route for each map
A raid is **Stage 1 → card → Stage 2 → card → Stage 3 → card → Boss**. You record the whole thing in one go:

1. Open the **Record Route** tab and type the map name (e.g. `Marines` or `Curse City`) into **Map name**.
   It's saved as `routes/<name>.json` and then appears in the Raid tab's **Route** dropdown.
2. Join that raid. Raids spawn you at random spots, so routes start from a **home spot** you choose: open
   ground in the square, with the castle street in view, that every spawn can walk to without going near
   water. Walk there, press **Start** and click back into Roblox. Keep your hands off the keyboard: the tool
   saves a picture of the view (`routes/<name>_home.png`), takes a few short steps to learn how the view moves
   (`routes/<name>_home.json`), and walks back home. Start walking when the log says **Go!**
3. Play normally with **W A S D** only. **Don't rotate the camera**, because the replay depends on the camera
   facing the same way it did when you recorded.
4. When you reach a room and stop to fight, **stop moving and press F6**. The waiting time is cut out of the
   recording; during playback, Raid mode fights there until the enemies counter hits 0.
5. After a stage's last room, pick a card and click **Next Stage** yourself (clicks aren't recorded). The
   recorder sees the Next Stage button and marks the stage change once the new stage loads. The log says
   "Stage change #N marked". F7 does the same by hand if it's ever missed. Leave the keys alone after
   Next Stage: for Stages 2 and 3 the tool walks you home again, then says **Go!** The boss stage
   always spawns you in the same place, so there's no homing there.
6. Repeat for each stage. In the boss room press **F6**, then **F8** to save to `routes/<map>.json`.

All stages share the same 4 rooms, so by default (`raid.reuse_first_stage`) Raid mode replays your
**Stage 1** path for all three stages and only uses the boss part from the end of the recording. You still
play the whole raid while recording, but only Stage 1 and the walk to the boss need to be clean.

During playback, Raid mode walks home at the start of Stages 1–3 by comparing the screen with the home
picture: scenery shifted sideways means you're left or right of home, smaller or bigger means behind or in
front. It takes small steps and checks after each one (it jumps if it gets caught on something), so it never
walks blind. The log shows "Home (5 moves, 4.6s)". Settings are under `raid.home` in `config.json`. A route
recorded without a home spot plays from wherever you spawned.

When you save, the log should show **3 stage changes**. If it shows a different number, it warns you to
re-record.

### Cards
`config.json` → `raid.cards.priority` is your card preference list, best first. Each name needs a cropped image of
the card's title text at `images/cards/<name>.png`. Steady Footing, Elemental Fury and Shackles are included;
crop more as you see them. Raids offer 2 cards; their positions are `slot_dx` (one entry per card, left to right,
measured in widths of the "Choose a card" title). If none of your listed cards is offered, it picks by
`fallback` (`left`, `right` or `random`). `card_title.png` and `next_stage.png` are already included.

### 3. The "0 enemies" image
`images/hud_enemies_zero.png` is already included, cropped from your boss-stage screenshot. If rooms aren't
being detected as clear, take a screenshot in a cleared room (e.g. **Win+Shift+S**), crop the "0" next to the
skull, and save it over `hud_enemies_zero.png`.

Raid mode uses that image to know a room is clear. If the enemies number stops changing for 6 seconds
(`stall_seconds`), it assumes enemies are out of range. It then walks a small expanding square to pull them
in, and walks back once the room is clear. You can tune all of this in `config.json` → `raid.fight`.

### 4. Run
Open the **Raid** tab, pick your route from the **Route** dropdown (↻ refreshes the list after recording a
new one), and press **Start** when you've just spawned in Stage 1, or
while the end screen is showing. Each run then goes:

Stage 1 → card → Stage 2 → card → Stage 3 → card → Boss → **Results** (button on the left) →
yellow **Retry** → green **Retry** → back to Stage 1. No chest needs opening.

When the enemies counter hits 0 in the boss stage, it clicks the **Results** button, then the yellow and green
Retry buttons. The two Retry buttons have the same lettering, so each one is also checked by colour
(`raid.end.yellow_hue` / `green_hue`).

## Adding a new mode
Create `modes/my_mode.py`:
```python
from . import Mode, register

@register
class MyMode(Mode):
    name = "My Mode"
    description = "What it does."
    config_key = "my_mode"          # optional section in config.json
    order = 4                       # tab position
    option_kind = "text"            # None, "text" (text box) or "routes" (route dropdown)
    option_label = "Target"         # label next to the box; the value arrives as ctx.option

    def run(self, ctx):
        while not ctx.stopped:
            ctx.click_image("some_button.png")
            ctx.sleep(2)
```
Available helpers are `ctx.click()`, `ctx.press()`, `ctx.hold()`, `ctx.hold_many()`, `ctx.find()`,
`ctx.click_image()`, `ctx.locate_box()`, `ctx.grab()`, `HUD(ctx)`, `ctx.sleep()`, `ctx.log()` and `ctx.option`.

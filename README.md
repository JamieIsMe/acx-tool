# acx-tool

A small always-on-top window for automating Anime Champions X. Pick a mode tab, set its option, then press Start.

## Download (no Python needed)
Grab the latest `ACX-Tool-vX.Y.Z.zip` from the [Releases](../../releases) page, unzip it anywhere and run
**ACX-Tool.exe**. Keep the `shared/` and `profiles/` folders next to the `.exe`. Shared settings, templates,
and routes live in `shared/`; each person's recordings and overrides live under `profiles/<name>/`.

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

## Roblox game monitor

The header **Monitor** button enables background monitoring independently of the automation modes.
In **Settings**, set the Roblox Game ID (Place ID), Discord user ID, and Discord webhook URL.
When enabled, ACX Tool watches the Roblox logs and sends a Discord mention if the target game session
appears to end or Roblox disconnects. The monitor setting is profile-aware, so each profile can use its
own Discord and game settings.
Profiles store these values in `profiles/<name>/webhook_config.json`; the shared defaults live in
`shared/webhook_config.json`.

## Modes
| Mode | What it does |
|---|---|
| **AFK** | Clicks every 1–5 min (random) so Roblox doesn't kick you for idling. |
| **Mob Farm** | Choose timed key/click replay or enemy-detection farming from saved mob positions. |
| **Record Route** | You play a raid once; it records your W/A/S/D movement for that map. |
| **Raid** | Picks an available map, replays its route, fights at each room, chases enemies, then replays. |

## Profiles (several people, different screens)
Template images only match at the screen size they were captured at, and everyone tunes settings differently.
So each person can have their own folder, `profiles/<name>/`, and pick it from the **Profile** dropdown at the
top of the window (the choice is remembered in `local.json`, which isn't shared). Everything in it is optional:

| In `profiles/<name>/` | What it does |
|---|---|
| `config.json` | Your settings, merged over `shared/config.json`. |
| `images/` | Your own captures of any template. Ones you don't have come from `shared/images/`. |
| `routes/<name>/` | Your route JSON and home-calibration files. Missing routes come from `shared/routes/<name>/`. |
| `farms/` | Your Mob Farm recordings. Farms are profile-only; there is no shared farms folder. |

The **⚙ Settings** tab edits all of these values. With a profile picked, it saves only what you change
into that profile's `config.json`; with **Shared** it edits `shared/config.json`. New recordings are saved
into the active profile. **Shared** means no profile: shared images and routes are available, but Mob Farm
recording/playback and route recording require a selected profile. To make a profile, press **+ New** next to the dropdown and type a name (or create the folder,
e.g. `profiles/bob/`, yourself).
Commit your profile folder to share it; keep personal values in it rather than in the shared `config.json`.

## Mob Farm
Choose **Timed Replay** or **Enemy Detection** in the Mob Farm tab, then choose **Record** or **Play**:

- **Timed Replay** captures key presses and mouse clicks with their timing. Press **F8** when the next loop
  should begin; the interval from your last input to F8 is included at the end of each loop.
- **Enemy Detection** records click positions in mob order. Playback waits for `leaving_combat.png` after
  each click before moving on, and can check for a respawned enemy using attack icon templates.

Recordings are kept separate in `profiles/<name>/farms/timed/` and
`profiles/<name>/farms/targeted/`. Older `farms/enemy/` recordings inside a profile remain readable and new
recordings are saved under `targeted/`. Older flat recordings inside a profile remain available in the mode matching
their format. Clicks replay at the recorded screen positions, so keep the Roblox window and camera aligned
with where they were recorded.

Enemy Detection uses `mob_farm` settings in `shared/config.json`. If `enemy_check` is enabled (default) and
an attack icon template exists, the tool checks each mob's position and waits up to `respawn_wait_sec`
(default 30s) for an enemy to return. It waits for the previous `leaving_combat.png` banner to clear
before watching for the next kill. The minimum attack icon match score is 0.7. PNGs in
`profiles/<name>/images/attack_icons/` are checked first, followed by `shared/images/attack_icons/`.
Files are checked alphabetically within each folder, and the first template that meets the threshold wins;
use numeric prefixes such as `01_primary.png` and `02_alternate.png` to set priority. Select your profile
and use the **Images** tab to capture `leaving_combat.png` and `attack_icons/attack.png`; add alternate
attack icon PNGs to your profile's `images/attack_icons/` folder. Older `images/attack.png` templates remain
supported after the folders. The icon search area is 400x400 pixels around each mob position, clamped at
the screen edges.
To manually test the target icon near your cursor, run `python tests/check_icon.py` from the project root.

**Lining up:** press **◎ Show clicks** to draw red circles (numbered in click order, "R" = right click) where
the selected recording clicks. Move the camera until each mob sits in its circle, then hide them and press
Start. The circles don't block the mouse, and they disappear when you press Start or switch tab.

**Lining up:** press **◎ Show clicks** to draw red circles (numbered in click order, "R" = right click) where
the selected recording clicks. Move the camera until each mob sits in its circle, then hide them and press
Start. The circles don't block the mouse, and they disappear when you press Start or switch tab.

## Setting up Raid mode (one-time)

### 1. Template images
Almost everything is already cropped from your screenshots and included in `shared/images/`:
- **Raid HUD:** `hud_skull.png`, `hud_room_icon.png`, `hud_enemies_zero.png`
- **Cards:** `card_title.png`, `next_stage.png`
- **End of raid:** `results_button.png`, `retry.png` (yellow), `retry_confirm.png` (green), `retry_title.png`,
  `items_obtained.png`, `click_continue.png`

These match only if the game is the same size on screen as in those screenshots. The **Images** tab walks
you through them one by one: get the game showing the thing, press **Test** to see whether it's found, and if
not, press **Capture**, switch to the game, then drag a box around it on the frozen screenshot and press Enter.
Captures are saved into your profile (`profiles/<name>/images/`), so pick or make a profile first.

**Not needed yet:** the lobby images (`open_raids.png`, `start_raid.png`, `map*_button.png`). Because Raid mode
loops with **Retry**, you can start the first raid yourself. Pick the route in the Raid tab and press Start
once you've spawned, or press Start on the end screen.

### 2. Record a route for each map
A raid is **Stage 1 → card → Stage 2 → card → Stage 3 → card → Boss**. You record the whole thing in one go:

1. Open the **Record Route** tab and type the map name (e.g. `Marines` or `Curse City`) into **Map name**.
   It's saved under `profiles/<name>/routes/<name>/` with the route JSON and home-calibration files, then
   appears in the Raid tab's **Route** dropdown. Routes also fall back to `shared/routes/<name>/`.
2. Choose **Use and record a home position** if the map can return to a reliable start position. Raids spawn
   you at random spots, so routes with a home start from an open ground spot you choose: open
   ground in the square, with the castle street in view, that every spawn can walk to without going near
   water. Walk there, press **Start** and click back into Roblox. Keep your hands off the keyboard: the tool
   saves a picture of the view (`<name>_home.png`), takes a few short steps to learn how the view moves
   (`<name>_home.json`), and walks back home. Start walking when the log says **Go!**
3. Play normally with **W A S D** only. **Don't rotate the camera**, because the replay depends on the camera
   facing the same way it did when you recorded.
4. When you reach a room and stop to fight, **stop moving and press F6**. The waiting time is cut out of the
   recording; during playback, Raid mode fights there until the enemies counter hits 0.
5. After a stage's last room, pick a card and click **Next Stage** yourself (clicks aren't recorded). The
   recorder sees the Next Stage button and marks the stage change once the new stage loads. The log says
   "Stage change #N marked". F7 does the same by hand if it's ever missed. Leave the keys alone after
   Next Stage: for Stages 2 and 3 the tool walks you home again, then says **Go!** The boss stage
   always spawns you in the same place, so there's no homing there.
6. Repeat for each stage. Once the boss stage is confirmed, record your movement normally; press **F6** once
   at the end to save the complete route in your profile folder.

All stages share the same 4 rooms, so by default (`raid.reuse_first_stage`) Raid mode replays your
**Stage 1** path for all three stages and only uses the boss part from the end of the recording. You still
play the whole raid while recording, but only Stage 1 and the walk to the boss need to be clean.

During playback, Raid mode walks home at the start of Stages 1–3 by comparing the screen with the home
picture: scenery shifted sideways means you're left or right of home, smaller or bigger means behind or in
front. It takes small steps and checks after each one (it jumps if it gets caught on something), so it never
walks blind. The log shows "Home (5 moves, 4.6s)". Settings are under `raid.home` in `shared/config.json`. A route
recorded without a home spot plays from wherever you spawned.

When you save, the log should show **3 stage changes**. If it shows a different number, it warns you to
re-record.

### Cards
Raid mode reads each offered card's name and picks the one highest on your priority list (the **Cards** tab).
If none of the offered cards is ranked, it picks one at random. Raids offer 2 cards; their positions are
`slot_dx` (one entry per card, left to right, measured in widths of the "Choose a card" title).
`card_title.png` and `next_stage.png` are already included.

Cards are recognised by their name text, cut out and resized to a standard height, so the card pictures in
`shared/cards/` work at any screen size and nobody needs to capture their own. Cards the tool doesn't know yet
are saved during raids to `profiles/<name>/card_captures/` (not committed). In the Cards tab, type each one's
name and press **Save name** to add it to `shared/cards/`, then rank it. **Test** (with the card screen showing)
says which cards it reads. If names aren't found, `name_top` / `name_bottom` set the band searched for the name.

### 3. The "0 enemies" image
`shared/images/hud_enemies_zero.png` is already included, cropped from your boss-stage screenshot. If rooms aren't
being detected as clear, take a screenshot in a cleared room (e.g. **Win+Shift+S**), crop the "0" next to the
skull, and save it over `hud_enemies_zero.png`.

Raid mode uses that image to know a room is clear. If the enemies number stops changing for 6 seconds
(`stall_seconds`), it assumes enemies are out of range. It then walks a small expanding square to pull them
in, and walks back once the room is clear. You can tune all of this in `shared/config.json` → `raid.fight`.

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
    config_key = "my_mode"          # optional section in shared/config.json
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

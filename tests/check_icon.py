"""Diagnostic script: after a 5s countdown, searches around the mouse for the Mob Farm enemy icon."""

import sys
import time
from pathlib import Path
import cv2
import pyautogui

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import ROOT, Context, load_config
from icon import IconMatcher
from modes.mob_farm import (
    DEFAULTS,
    attack_icon_min_score,
    attack_icon_paths,
    search_region,
)


def main():
    cfg = load_config()
    s = {**DEFAULTS, **cfg.get("mob_farm", {})}
    icon_paths = attack_icon_paths(s.get("enemy_image"))
    if not icon_paths:
        print("Error: no attack icon PNGs found in images/attack_icons or images/attack.png.")
        return

    min_score = attack_icon_min_score(s["enemy_min_score"])
    matcher = IconMatcher(icon_paths, min_score=min_score)
    print(f"Hover over a mob within 5s to test {len(icon_paths)} attack icon image(s) (minimum score {min_score:.2f})...")
    for remaining in range(5, 0, -1):
        print(f"  {remaining}...")
        time.sleep(1)

    mx, my = pyautogui.position()
    region = search_region(mx, my, s["enemy_search_radius"])
    ctx = Context(cfg)
    rgb = ctx.grab(region, colour=True)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    score, box = matcher.find(gray)
    bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
    if box is not None:
        x, y, w, h = box
        cv2.rectangle(bgr, (x, y), (x + w, y + h), (0, 255, 0), 2)
        print(f"FOUND at {box} in region {region} — score: {score:.3f} (min {min_score})")
    else:
        print(f"NOT FOUND in region {region} — best score: {score:.3f} (min {min_score})")

    if cfg.get("debug_images", False):
        out = ROOT / "tests" / "debug_icon.png"
        cv2.imwrite(str(out), bgr)
        print(f"Saved {out}")
    else:
        print("Image debugging is disabled; the diagnostic image was not saved.")


if __name__ == "__main__":
    main()

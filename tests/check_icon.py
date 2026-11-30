"""Diagnostic script: after a 5s countdown, searches around the mouse for the Mob Farm enemy icon."""

import sys
import time
from pathlib import Path

import cv2
import pyautogui

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core import ROOT, Context, data_path, load_config
from icon import IconMatcher
from modes.mob_farm import DEFAULTS, search_region


def main():
    cfg = load_config()
    s = {**DEFAULTS, **cfg.get("mob_farm", {})}
    icon_path = data_path("images", s["enemy_image"])
    if not icon_path.is_file():
        print(f"Error: {icon_path} not found.")
        return

    matcher = IconMatcher(icon_path, min_score=s["enemy_min_score"])
    print(f"Hover over a mob within 5s to test images/{s['enemy_image']}...")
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
        print(f"FOUND at {box} in region {region} — score: {score:.3f} (min {s['enemy_min_score']})")
    else:
        print(f"NOT FOUND in region {region} — best score: {score:.3f} (min {s['enemy_min_score']})")

    out = ROOT / "debug_icon.png"
    cv2.imwrite(str(out), bgr)
    print(f"Saved {out}")


if __name__ == "__main__":
    main()

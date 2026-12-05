"""Raid cards: recognise the offered cards by their name, so a priority list can pick the best one.

Cards are recognised by the picture of their name text, not by a full-screen template. The name is cut out
tightly and resized to NORM_H pixels tall, so the same picture matches at any screen or window size. That is
why the card library lives in shared/cards/ (one set for everyone); profiles/<name>/cards/ can add more.

    shared/cards/<Card Name>.png         a known card (a second picture of the same card: "<Card Name> (2).png")
    shared/cards/full/<Card Name>.png    the whole card, shown in the Cards tab (not used for matching)
    profiles/<name>/card_captures/       cards seen in raids that aren't known yet (not committed;
                                         card_captures/ next to the app with no profile picked):
        <stamp>.png                      the cut-out name, ready to become a library picture
        <stamp>_full.png                 the whole card, so you can see which card it is

Where things are on the card screen is measured in widths of the "Choose a card" title (raid.cards.*), from
the title's centre, the same way slot_dx / slot_dy are.
"""

import re
import time
import uuid
from pathlib import Path

import numpy as np

from core import ROOT, SHARED_DIR, profile_dir

NORM_H = 32  # height of a normalised name picture
LIBRARY_DIR = SHARED_DIR / "cards"
CAPTURE_DIR_NAME = "card_captures"

DEFAULTS = {
    "card_w": 1.44,          # card width
    "card_top": 0.24,        # top of the cards, below the title centre
    "card_h": 1.9,           # card height
    "name_top": 1.12,        # band searched for the name: from here...
    "name_bottom": 1.55,     # ...to here below the title centre
    "min_score": 0.85,       # a name picture must match at least this well
    "collect": True,         # save cards that aren't known yet into the profile's card_captures/
}


def setting(c, key):
    return c.get(key, DEFAULTS[key])


# ---- cutting out the name -------------------------------------------------------------------------
def text_mask(rgb):
    """True where a pixel looks like card name text: bright and pale (white / light lavender).
    The blue card background and the coloured card art are too saturated or too dark."""
    import cv2

    hsv = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2HSV)
    return (hsv[..., 2] >= 165) & (hsv[..., 1] <= 110)


def _runs(flags, gap):
    """(start, end) of runs of True, joining runs separated by at most `gap` False values."""
    runs, start, last = [], None, None
    for i, on in enumerate(flags):
        if not on:
            continue
        if start is None:
            start = i
        elif i - last - 1 > gap:
            runs.append((start, last + 1))
            start = i
        last = i
    if start is not None:
        runs.append((start, last + 1))
    return runs


def name_box(rgb):
    """(x, y, w, h) of the card name inside `rgb`: the tallest line of pale text. None if there's none."""
    mask = text_mask(rgb)
    h, w = mask.shape
    if not mask.any():
        return None
    rows = mask.sum(axis=1) >= max(2, int(w * 0.01))
    lines = [(a, b) for a, b in _runs(rows, gap=max(1, h // 60)) if b - a >= 4]
    if not lines:
        return None
    top, bottom = max(lines, key=lambda r: r[1] - r[0])
    line_h = bottom - top
    cols = mask[top:bottom].sum(axis=0) >= 1
    # Words are separated by less than a letter height; specks far off to the side aren't part of the name.
    groups = _runs(cols, gap=max(2, int(line_h * 0.9)))
    left, right = max(groups, key=lambda r: int(mask[top:bottom, r[0]:r[1]].sum()))
    if right - left < line_h:  # one or two letters: not a name
        return None
    return left, top, right - left, line_h


def normalise(rgb):
    """The card name in `rgb` cut out and resized to NORM_H tall (greyscale), or None."""
    import cv2

    box = name_box(rgb)
    if box is None:
        return None
    x, y, w, h = box
    grey = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY)[y:y + h, x:x + w]
    width = max(1, round(w * NORM_H / h))
    return cv2.resize(grey, (width, NORM_H), interpolation=cv2.INTER_AREA if h > NORM_H else cv2.INTER_CUBIC)


# ---- comparing ------------------------------------------------------------------------------------
def similarity(a, b):
    """0..1: how alike two normalised name pictures are. Names of a clearly different length score 0."""
    import cv2

    if a is None or b is None:
        return 0.0
    if abs(a.shape[1] - b.shape[1]) > 0.2 * max(a.shape[1], b.shape[1]):
        return 0.0
    q = a if a.shape == b.shape else cv2.resize(a, (b.shape[1], b.shape[0]), interpolation=cv2.INTER_AREA)
    score = float(cv2.matchTemplate(q.astype(np.float32), b.astype(np.float32), cv2.TM_CCOEFF_NORMED)[0][0])
    return max(0.0, score) if np.isfinite(score) else 0.0


def card_name(path):
    """Card name from a library file name: "Double Dose (2).png" -> "Double Dose"."""
    return re.sub(r"\s*\(\d+\)$", "", Path(path).stem).strip()


def library_dirs():
    p = profile_dir()
    return ([p / "cards"] if p is not None else []) + [LIBRARY_DIR]


def _read_grey(path):
    import cv2

    try:
        data = np.fromfile(str(path), dtype=np.uint8)  # works with non-ASCII paths on Windows
        return cv2.imdecode(data, cv2.IMREAD_GRAYSCALE) if data.size else None
    except OSError:
        return None


def load_library():
    """[(card name, picture)] for every known card picture (profile first, then shared)."""
    out = []
    for d in library_dirs():
        if d.is_dir():
            for f in sorted(d.glob("*.png")):
                img = _read_grey(f)
                if img is not None:
                    out.append((card_name(f), img))
    return out


def known_names():
    """Every card name in the library, sorted."""
    names = {}
    for d in library_dirs():
        if d.is_dir():
            for f in d.glob("*.png"):
                n = card_name(f)
                names.setdefault(n.lower(), n)
    return sorted(names.values(), key=str.lower)


FULL_W = 264  # width of the whole-card pictures kept in <library>/full/ (to see what a card does)


def card_picture(name):
    """Path of the whole-card picture for a card name, or None."""
    want = (name or "").lower()
    for d in library_dirs():
        if (d / "full").is_dir():
            for f in d.glob("full/*.png"):
                if f.stem.lower() == want:
                    return f
    return None


def delete_card(name):
    """Delete every name-picture and whole-card picture for a card name."""
    name = clean_name(name)
    if not name:
        return 0
    want = name.lower()
    removed = 0
    for d in library_dirs():
        if d.is_dir():
            for f in list(d.glob("*.png")):
                if card_name(f).lower() == want:
                    f.unlink(missing_ok=True)
                    removed += 1
        full_dir = d / "full"
        if full_dir.is_dir():
            for f in list(full_dir.glob("*.png")):
                if f.stem.lower() == want:
                    f.unlink(missing_ok=True)
                    removed += 1
    return removed


def rename_card(old_name, new_name):
    """Rename every library image for a card without overwriting another card."""
    old_name = clean_name(old_name)
    new_name = clean_name(new_name)
    if not old_name:
        raise ValueError("The current card name is empty.")
    if not new_name:
        raise ValueError("Type the card's new name first.")

    old_key = old_name.casefold()
    new_key = new_name.casefold()
    known = {name.casefold() for name in known_names()}
    if old_key not in known:
        raise ValueError(f"Card '{old_name}' was not found.")
    if old_key != new_key and new_key in known:
        raise ValueError(f"A card named '{new_name}' already exists.")

    plan = []
    has_name_images = False
    for directory in library_dirs():
        if directory.is_dir():
            for source in directory.glob("*.png"):
                if card_name(source).casefold() == old_key:
                    variant = re.search(r"\s*\(\d+\)$", source.stem)
                    suffix = variant.group(0) if variant else ""
                    plan.append((source, source.with_name(f"{new_name}{suffix}{source.suffix}")))
                    has_name_images = True
        full_dir = directory / "full"
        if full_dir.is_dir():
            for source in full_dir.glob("*.png"):
                if source.stem.casefold() == old_key:
                    plan.append((source, source.with_name(f"{new_name}{source.suffix}")))

    if not has_name_images:
        raise ValueError(f"No name images were found for '{old_name}'.")

    def path_key(path):
        return str(path.absolute()).casefold()

    source_keys = {path_key(source) for source, _ in plan}
    destination_keys = set()
    for source, destination in plan:
        key = path_key(destination)
        if key in destination_keys:
            raise ValueError(f"Renaming would create duplicate file '{destination.name}'.")
        destination_keys.add(key)
        if destination.exists() and key not in source_keys:
            raise ValueError(f"File '{destination.name}' already exists.")

    moves = []
    try:
        for source, destination in plan:
            temporary = source.with_name(f".{source.name}.{uuid.uuid4().hex}.tmp")
            source.rename(temporary)
            moves.append([source, temporary, destination])
        for move in moves:
            move[1].rename(move[2])
            move[1] = move[2]
    except OSError as error:
        rollback_errors = []
        for source, current, _ in reversed(moves):
            if current.exists():
                try:
                    current.rename(source)
                except OSError as rollback_error:
                    rollback_errors.append(rollback_error)
        if rollback_errors:
            raise OSError(
                f"Could not finish renaming '{old_name}' and rollback was incomplete: "
                f"{rollback_errors[0]}"
            ) from error
        raise

    return new_name


def save_card_picture(name, source):
    """Keep a (smaller) copy of a whole-card picture as shared/cards/full/<name>.png, unless there is one."""
    from PIL import Image

    if card_picture(name) is not None:
        return None
    out = LIBRARY_DIR / "full" / f"{name}.png"
    out.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as im:
        im = im.convert("RGB")
        if im.width > FULL_W:
            im = im.resize((FULL_W, round(im.height * FULL_W / im.width)), Image.LANCZOS)
        im.save(out)
    return out


def identify(norm, library, min_score):
    """(name or None, best score, best name) for a normalised name picture."""
    best_score, best_name = 0.0, None
    for name, img in library:
        s = similarity(norm, img)
        if s > best_score:
            best_score, best_name = s, name
    return (best_name if best_score >= min_score else None), best_score, best_name


# ---- the card screen ------------------------------------------------------------------------------
def read_cards(ctx, title, c, library=None):
    """Look at each offered card. `title` is the "Choose a card" title box (x, y, w, h).
    Returns one dict per card, left to right: centre (click point), name (None if unknown), score,
    guess (closest known name), norm (normalised name picture or None) and full (RGB picture of the card)."""
    library = load_library() if library is None else library
    tx, ty, tw, th = title
    cx0, cy0 = tx + tw / 2, ty + th / 2
    card_w, card_h = setting(c, "card_w") * tw, setting(c, "card_h") * tw
    card_y = cy0 + setting(c, "card_top") * tw
    band = (setting(c, "name_top") * tw, setting(c, "name_bottom") * tw)
    min_score = setting(c, "min_score")
    out = []
    for dx in c["slot_dx"]:
        cx = cx0 + dx * tw
        centre = (int(cx), int(cy0 + c["slot_dy"] * tw))
        left, top = max(0, int(cx - card_w / 2)), max(0, int(card_y))
        full = ctx.grab((left, top, int(card_w), int(card_h)), colour=True)
        a = max(0, int(cy0 + band[0] - top))
        b = max(a + 1, int(cy0 + band[1] - top))
        norm = normalise(full[a:b])
        name, score, guess = identify(norm, library, min_score) if norm is not None else (None, 0.0, None)
        out.append({"centre": centre, "name": name, "score": score, "guess": guess, "norm": norm, "full": full})
    return out


def choose(cards, priority):
    """Index of the card to pick: the one highest on the priority list, else None."""
    rank = {n.strip().lower(): i for i, n in enumerate(priority or []) if isinstance(n, str)}
    ranked = [(rank[c["name"].lower()], i) for i, c in enumerate(cards) if c["name"] and c["name"].lower() in rank]
    return min(ranked)[1] if ranked else None


# ---- collecting new cards -------------------------------------------------------------------------
def capture_dir():
    p = profile_dir()
    return (p if p is not None else ROOT) / CAPTURE_DIR_NAME


def list_captures():
    """Paths of the saved name pictures waiting to be named, oldest first."""
    d = capture_dir()
    if not d.is_dir():
        return []
    return sorted(f for f in d.glob("*.png") if not f.stem.endswith("_full"))


def full_picture(capture):
    return capture.with_name(capture.stem + "_full.png")


def _write_png(path, array):
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(array).save(path)


def save_capture(card, min_score):
    """Save an unknown card into card_captures/ unless the same card is already waiting there.
    Returns the saved path or None."""
    if card.get("norm") is None:
        return None
    for f in list_captures():
        if similarity(card["norm"], _read_grey(f)) >= min_score:
            return None
    path = capture_dir() / time.strftime("card_%Y%m%d_%H%M%S.png")
    n = 2
    while path.exists():
        path = path.with_name(time.strftime("card_%Y%m%d_%H%M%S") + f"_{n}.png")
        n += 1
    _write_png(path, card["norm"])
    if card.get("full") is not None:
        _write_png(full_picture(path), card["full"])
    return path


def clean_name(name):
    return re.sub(r'[<>:"/\\|?*]', "", name or "").strip().strip(".")


def add_to_library(capture, name):
    """Name a captured card: its name picture goes into shared/cards/ and the capture is removed.
    Uses the spelling of a card that already exists with the same name. Returns (name, saved path)."""
    name = clean_name(name)
    if not name:
        raise ValueError("Type the card's name first.")
    existing = {n.lower(): n for n in known_names()}
    name = existing.get(name.lower(), name)
    LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    out, n = LIBRARY_DIR / f"{name}.png", 2
    while out.exists():
        out, n = LIBRARY_DIR / f"{name} ({n}).png", n + 1
    out.write_bytes(Path(capture).read_bytes())
    if full_picture(Path(capture)).is_file():
        save_card_picture(name, full_picture(Path(capture)))
    discard_capture(capture)
    return name, out


def discard_capture(capture):
    capture = Path(capture)
    for f in (capture, full_picture(capture)):
        try:
            f.unlink()
        except FileNotFoundError:
            pass

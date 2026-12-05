"""Cards tab: name the cards collected during raids and put them in priority order.

Top: the priority list (picked first = top) and the known cards that aren't ranked. Selecting a card shows a
picture of the whole card in the bottom section, where the new cards are. Changes are saved straight
away to raid.cards.priority (in the active profile when one is picked).
Bottom: cards seen in raids that aren't known yet, one at a time with a picture of the whole card. Type its
name and press Save to add it to the shared card library (shared/cards/).
Test: after a countdown, reads the card screen that's showing and says which cards it sees.
"""

import tkinter as tk
from tkinter import simpledialog, ttk
from tkinter import messagebox

from PIL import Image, ImageTk

import cards
from core import Context, active_profile, load_config, save_config

DELAY = 5  # seconds to switch to the game after pressing Test


def _photo(path, max_w, max_h, crop=None):
    """A PhotoImage of the picture at `path` that fits max_w x max_h. `crop` = (top, bottom) as fractions
    of the height keeps only that band."""
    try:
        with Image.open(path) as opened:
            im = opened.convert("RGB")
        if crop:
            im = im.crop((0, int(im.height * crop[0]), im.width, int(im.height * crop[1])))
        scale = min(max_w / im.width, max_h / im.height)
        size = (max(1, int(im.width * scale)), max(1, int(im.height * scale)))
        return ImageTk.PhotoImage(im.resize(size, Image.LANCZOS))
    except Exception:
        return None


class CardsTab:
    def __init__(self, app, parent, C, f, Button):
        self.app, self.C, self.f, self.Button = app, C, f, Button
        self.root = app.root
        self.photos = []
        self.capture_i = getattr(app, "card_capture_step", 0)
        self.frame = tk.Frame(parent, bg=C["panel"])
        self.frame.pack(fill="x", padx=16, pady=14)
        self.render()

    # ---- data ----------------------------------------------------------------------------------
    @staticmethod
    def priority():
        return [n for n in load_config().get("raid", {}).get("cards", {}).get("priority", []) if isinstance(n, str)]

    def save_priority(self, names):
        cfg = load_config()
        cfg.setdefault("raid", {}).setdefault("cards", {})["priority"] = list(names)
        out = save_config(cfg)
        self.app.log(f"Card priority saved to {out.parent.name}/{out.name}: " + (", ".join(names) or "(empty)"))

    # ---- drawing -------------------------------------------------------------------------------
    def render(self, msg="", colour=None):
        C, f = self.C, self.f
        for w in self.frame.winfo_children():
            w.destroy()
        self.photos = []

        top = tk.Frame(self.frame, bg=C["panel"])
        top.pack(fill="x")
        tk.Label(top, text="Card priority", bg=C["panel"], fg=C["text"], font=f(13, "bold")).pack(side="left")
        self.Button(top, "Test", self.test, C["field"], C["border"], fg=C["text"], size=10, padx=14,
                    pady=5).pack(side="right")
        prof = active_profile()
        where = f"profile '{prof}'" if prof else "shared/config.json"
        tk.Label(self.frame, text=(f"The top card is picked first. If no ranked card is offered, a random one is "
                                   f"picked. Saved to {where}. Test reads the card screen that's showing."),
                 bg=C["panel"], fg=C["muted"], font=f(9), wraplength=540, justify="left").pack(anchor="w",
                                                                                              pady=(4, 6))

        lists = tk.Frame(self.frame, bg=C["panel"])
        lists.pack(fill="x")
        ranked = self.priority()
        unranked = [n for n in cards.known_names() if n.lower() not in {r.lower() for r in ranked}]

        left = tk.Frame(lists, bg=C["panel"])
        left.pack(side="left", fill="x", expand=True)
        tk.Label(left, text="Ranked", bg=C["panel"], fg=C["accent_hi"], font=f(10, "bold")).pack(anchor="w")
        row = tk.Frame(left, bg=C["panel"])
        row.pack(fill="x")
        self.ranked_names = ranked
        self.ranked_box = self._listbox(row, [f"{i + 1}. {n}" for i, n in enumerate(ranked)])
        btns = tk.Frame(row, bg=C["panel"])
        btns.pack(side="left", padx=(6, 0), anchor="n")
        for text, cmd in (("▲", lambda: self.move(-1)), ("▼", lambda: self.move(1)), ("✕", self.unrank)):
            self.Button(btns, text, cmd, C["field"], C["border"], fg=C["text"], size=10, padx=8,
                        pady=2).pack(pady=(0, 4))

        right = tk.Frame(lists, bg=C["panel"])
        right.pack(side="left", fill="x", expand=True, padx=(12, 0))
        tk.Label(right, text="Not ranked", bg=C["panel"], fg=C["muted"], font=f(10, "bold")).pack(anchor="w")
        row = tk.Frame(right, bg=C["panel"])
        row.pack(fill="x")
        self.unranked_box = self._listbox(row, unranked)
        self.unranked_names = unranked
        self.Button(row, "◀ Rank", self.rank, C["accent"], C["accent_hi"], size=10, padx=8,
                    pady=2).pack(side="left", padx=(6, 0), anchor="n")
        self.ranked_box.bind("<Double-Button-1>", lambda e: self.unrank())
        self.unranked_box.bind("<Double-Button-1>", lambda e: self.rank())
        # Selecting a card shows a picture of the whole card in the bottom section.
        self.ranked_box.bind("<<ListboxSelect>>", lambda e: self._preview_selected(self.ranked_box, self.ranked_names))
        self.unranked_box.bind("<<ListboxSelect>>",
                               lambda e: self._preview_selected(self.unranked_box, self.unranked_names))

        # Bottom section: the new cards from raids, or the selected card's picture.
        self.bottom = tk.Frame(self.frame, bg=C["panel"])
        self.bottom.pack(fill="x")
        self._new_cards()

        self.msg_lbl = tk.Label(self.frame, text=msg, bg=C["panel"], fg=colour or C["muted"], font=f(9, "bold"),
                                wraplength=540, justify="left", anchor="w")
        self.msg_lbl.pack(fill="x", pady=(6, 0))

    def _listbox(self, parent, items):
        C = self.C
        box = tk.Listbox(parent, height=6, bg=C["field"], fg=C["text"], selectbackground=C["accent"],
                         selectforeground="#ffffff", highlightthickness=1, highlightbackground=C["border"],
                         relief="flat", font=self.f(10), activestyle="none", exportselection=False)
        for item in items:
            box.insert("end", item)
        box.pack(side="left", fill="x", expand=True)
        return box

    def _clear_bottom(self):
        for w in self.bottom.winfo_children():
            w.destroy()
        self.photos = []

    def _new_cards(self):
        C, f = self.C, self.f
        self._clear_bottom()
        caps = cards.list_captures()
        head = tk.Frame(self.bottom, bg=C["panel"])
        head.pack(fill="x", pady=(10, 4))
        tk.Label(head, text=f"New cards from raids ({len(caps)})", bg=C["panel"], fg=C["accent_hi"],
                 font=f(10, "bold")).pack(side="left")
        if not caps:
            tk.Label(self.bottom, text="None waiting. Cards the tool doesn't know yet are saved here during "
                                      "raids (and by Test).", bg=C["panel"], fg=C["faint"], font=f(9),
                     wraplength=540, justify="left").pack(anchor="w")
            return
        self.capture_i = max(0, min(self.capture_i, len(caps) - 1))
        cap = caps[self.capture_i]
        nxt = self.Button(head, "▶", lambda: self.go(1), C["field"], C["border"], fg=C["text"], size=9, padx=8,
                          pady=1)
        nxt.pack(side="right")
        nxt.set_enabled(self.capture_i < len(caps) - 1)
        tk.Label(head, text=f"{self.capture_i + 1} of {len(caps)}", bg=C["panel"], fg=C["muted"],
                 font=f(9)).pack(side="right", padx=6)
        back = self.Button(head, "◀", lambda: self.go(-1), C["field"], C["border"], fg=C["text"], size=9, padx=8,
                           pady=1)
        back.pack(side="right")
        back.set_enabled(self.capture_i > 0)

        body = tk.Frame(self.bottom, bg=C["panel"])
        body.pack(fill="x")
        full = cards.full_picture(cap)
        photo = _photo(str(full), 120, 158) if full.is_file() else None
        if photo is not None:
            self.photos.append(photo)
            tk.Label(body, image=photo, bg=C["panel"]).pack(side="left", padx=(0, 10))
        side = tk.Frame(body, bg=C["panel"])
        side.pack(side="left", fill="x", expand=True, anchor="n")
        strip = _photo(str(cap), 300, 32)
        if strip is not None:
            self.photos.append(strip)
            tk.Label(side, image=strip, bg=C["field"]).pack(anchor="w", pady=(0, 6))
        tk.Label(side, text="Card name:", bg=C["panel"], fg=C["text"], font=f(10)).pack(anchor="w")
        entry_row = tk.Frame(side, bg=C["panel"])
        entry_row.pack(fill="x", pady=(2, 6))
        self.name_var = tk.StringVar()
        entry = ttk.Combobox(entry_row, textvariable=self.name_var, values=cards.known_names(),
                             style="Dark.TCombobox", font=f(10), width=26)
        entry.pack(side="left")
        entry.bind("<Return>", lambda e: self.name_capture(cap))
        btns = tk.Frame(side, bg=C["panel"])
        btns.pack(anchor="w")
        self.Button(btns, "Save name", lambda: self.name_capture(cap), C["accent"], C["accent_hi"], size=10,
                    padx=12, pady=4).pack(side="left")
        self.Button(btns, "Discard", lambda: self.discard(cap), C["field"], C["border"], fg=C["text"], size=10,
                    padx=12, pady=4).pack(side="left", padx=(6, 0))

    # ---- card preview ----------------------------------------------------------------------------
    def _preview_selected(self, box, names):
        i = self._selected(box)
        if i is None or i >= len(names):
            return
        other = self.unranked_box if box is self.ranked_box else self.ranked_box
        other.selection_clear(0, "end")
        self.show_card(names[i], ranked=box is self.ranked_box)

    def show_card(self, name, ranked):
        """Show the selected card's picture where the new cards are; "Back" returns to them."""
        C, f = self.C, self.f
        self._clear_bottom()
        head = tk.Frame(self.bottom, bg=C["panel"])
        head.pack(fill="x", pady=(10, 4))
        tk.Label(head, text=name, bg=C["panel"], fg=C["accent_hi"], font=f(10, "bold")).pack(side="left")
        n = len(cards.list_captures())
        self.Button(head, f"New cards ({n}) ▶", self._new_cards, C["field"], C["border"], fg=C["text"], size=9,
                    padx=8, pady=1).pack(side="right")
        body = tk.Frame(self.bottom, bg=C["panel"])
        body.pack(fill="x")
        path = cards.card_picture(name)
        photo = _photo(str(path), 100, 132) if path is not None else None
        if photo is not None:
            # The whole card small, and its name + what it does at full size so the text is readable.
            text = _photo(str(path), cards.FULL_W, 400, crop=(0.5, 0.9))
            for picture in (photo, text):
                if picture is not None:
                    self.photos.append(picture)
                    tk.Label(body, image=picture, bg=C["panel"]).pack(side="left", padx=(0, 10), anchor="n")
        else:
            tk.Label(body, text="No picture of this card yet. One is kept when a card from a raid is named.",
                     bg=C["panel"], fg=C["faint"], font=f(9), wraplength=300, justify="left").pack(side="left",
                                                                                                  anchor="n")
        side = tk.Frame(body, bg=C["panel"])
        side.pack(side="left", anchor="n")
        self.Button(side, "Rename card", lambda: self.rename_card(name), C["field"], C["border"], fg=C["text"],
                    size=10, padx=12, pady=4).pack(anchor="w", pady=(0, 6))
        self.Button(side, "Delete card", lambda: self.delete_card(name), C["red"], C["red_hi"],
                    size=10, padx=12, pady=4).pack(anchor="w", pady=(0, 6))
        if ranked:
            self.Button(side, "✕ Unrank", self.unrank, C["field"], C["border"], fg=C["text"], size=10, padx=12,
                        pady=4).pack(anchor="w")
        else:
            self.Button(side, "◀ Rank", self.rank, C["accent"], C["accent_hi"], size=10, padx=12,
                        pady=4).pack(anchor="w")

    # ---- actions -------------------------------------------------------------------------------
    def go(self, step):
        self.capture_i += step
        self.app.card_capture_step = self.capture_i
        self.render()

    def _selected(self, box):
        sel = box.curselection()
        return sel[0] if sel else None

    def move(self, step):
        i = self._selected(self.ranked_box)
        names = self.priority()
        if i is None or not 0 <= i + step < len(names):
            return
        names[i], names[i + step] = names[i + step], names[i]
        self.save_priority(names)
        self.render()
        self.ranked_box.selection_set(i + step)
        self.ranked_box.see(i + step)

    def unrank(self):
        i = self._selected(self.ranked_box)
        names = self.priority()
        if i is None or i >= len(names):
            return
        del names[i]
        self.save_priority(names)
        self.render()

    def rank(self):
        i = self._selected(self.unranked_box)
        if i is None:
            return
        names = self.priority() + [self.unranked_names[i]]
        self.save_priority(names)
        self.render()
        self.ranked_box.selection_set(len(names) - 1)
        self.ranked_box.see(len(names) - 1)

    def rename_card(self, name):
        requested = simpledialog.askstring(
            "Rename card",
            "New card name:",
            initialvalue=name,
            parent=self.root,
        )
        if requested is None:
            return
        requested = cards.clean_name(requested)
        if requested == name:
            return

        cfg = load_config()
        card_settings = cfg.setdefault("raid", {}).setdefault("cards", {})
        priority = card_settings.get("priority", [])
        if (requested and requested.casefold() != name.casefold()
                and isinstance(priority, list)
                and any(isinstance(item, str) and item.casefold() == requested.casefold() for item in priority)):
            messagebox.showerror(
                "Rename card",
                f"'{requested}' is already in the card priority list.",
                parent=self.root,
            )
            return

        try:
            renamed = cards.rename_card(name, requested)
        except (ValueError, OSError) as error:
            messagebox.showerror("Rename card", str(error), parent=self.root)
            return

        renamed_priority = [
            renamed if isinstance(item, str) and item.casefold() == name.casefold() else item
            for item in priority
        ] if isinstance(priority, list) else priority
        if renamed_priority != priority:
            card_settings["priority"] = renamed_priority
            try:
                out = save_config(cfg)
            except (OSError, ValueError) as error:
                try:
                    cards.rename_card(renamed, name)
                except (ValueError, OSError) as rollback_error:
                    messagebox.showerror(
                        "Rename card",
                        f"Could not save the updated priority ({error}), and the card files could not be "
                        f"restored ({rollback_error}).",
                        parent=self.root,
                    )
                else:
                    messagebox.showerror(
                        "Rename card",
                        f"Could not save the updated priority; the card rename was rolled back. {error}",
                        parent=self.root,
                    )
                return
            self.app.log(
                f"Renamed card '{name}' to '{renamed}'; priority saved to {out.parent.name}/{out.name}",
                tag="good",
            )
        else:
            self.app.log(f"Renamed card '{name}' to '{renamed}'.", tag="good")
        self.render(f"✓ Renamed '{name}' to '{renamed}'.", self.C["green"])

    def delete_card(self, name):
        if not messagebox.askyesno(
            "Delete card",
            f"Permanently delete '{name}' and remove it from card priority?",
            parent=self.root,
            icon="warning",
        ):
            return
        removed = cards.delete_card(name)
        cfg = load_config()
        card_settings = cfg.setdefault("raid", {}).setdefault("cards", {})
        priority = card_settings.get("priority", [])
        card_settings["priority"] = [
            item for item in priority
            if not isinstance(item, str) or item.lower() != name.lower()
        ]
        out = save_config(cfg)
        self.app.log(
            f"Deleted card '{name}' ({removed} image file{'s' if removed != 1 else ''}); "
            f"priority saved to {out.parent.name}/{out.name}",
            tag="good",
        )
        self.render(f"✓ Deleted '{name}'.", self.C["green"])

    def name_capture(self, cap):
        try:
            name, out = cards.add_to_library(cap, self.name_var.get())
        except (ValueError, OSError) as e:
            self.render(str(e), self.C["red"])
            return
        self.app.log(f"Card saved: {name} -> shared/cards/{out.name}", tag="good")
        self.render(f"✓ Saved {name}. Rank it with ◀ Rank.", self.C["green"])

    def discard(self, cap):
        cards.discard_capture(cap)
        self.render("Discarded.")

    # ---- test ----------------------------------------------------------------------------------
    def say(self, text, colour=None):
        try:
            if self.msg_lbl.winfo_exists():
                self.msg_lbl.config(text=text, fg=colour or self.C["muted"])
        except Exception:
            pass

    def _countdown(self, n, then):
        if n <= 0:
            self.say("")
            self.root.withdraw()  # keep this window out of the screenshot
            self.root.after(350, then)
            return
        self.say(f"Switch to the game now (card screen showing): {n}…", self.C["orange"])
        self.root.after(1000, lambda: self._countdown(n - 1, then))

    def test(self):
        if self.app.busy_capturing:
            return
        self.app.busy_capturing = True

        def look():
            msg, colour = "", self.C["muted"]
            try:
                cfg = load_config()
                c = cfg["raid"]["cards"]
                ctx = Context(cfg)
                title = ctx.locate_box(c["title_image"])
                if not title:
                    msg, colour = "Card screen not found (the 'Choose a card' title isn't showing).", self.C["red"]
                else:
                    seen = cards.read_cards(ctx, title, c)
                    parts, new = [], 0
                    for i, card in enumerate(seen):
                        slot = ["Left", "Right"][i] if len(seen) == 2 else f"Card {i + 1}"
                        if card["name"]:
                            parts.append(f"{slot}: {card['name']} ({card['score']:.2f})")
                        elif card["norm"] is None:
                            parts.append(f"{slot}: no name text found")
                        else:
                            guess = f", closest {card['guess']} {card['score']:.2f}" if card["guess"] else ""
                            parts.append(f"{slot}: unknown{guess}")
                            new += cards.save_capture(card, cards.setting(c, "min_score")) is not None
                    pick = cards.choose(seen, c.get("priority", []))
                    msg = " · ".join(parts)
                    msg += (f". Would pick: {seen[pick]['name']}." if pick is not None
                            else ". No ranked card: would pick at random.")
                    if new:
                        msg += f" Saved {new} new card(s) below."
                    colour = self.C["green"]
                    self.app.log("Card test: " + msg)
            except Exception as e:
                msg, colour = f"Test failed: {type(e).__name__}: {e}", self.C["red"]
                self.app.log(msg, tag="bad")
            self.root.deiconify()
            self.app.busy_capturing = False
            self.render(msg, colour)

        self._countdown(DELAY, look)

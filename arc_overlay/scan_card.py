"""The Alt+X result card, shown beside the cursor for a few seconds."""
from gi.repository import Gdk, GLib, Gtk

from . import overlay
from .model import en
from .overlay import label

SECONDS = 9
WIDTH = 360
RARITY = {"Common": "#b8bcc4", "Uncommon": "#7bd88f", "Rare": "#5fb3ff",
          "Epic": "#c77dff", "Legendary": "#f2c14e"}


def _short(data, d, limit=3):
    if not d:
        return "-"
    parts = [f"{q}× {data.name(i)}" for i, q in list(d.items())[:limit]]
    return ", ".join(parts) + (" …" if len(d) > limit else "")


def _worth(data, d):
    return sum(q * data.items.get(i, {}).get("value", 0) for i, q in (d or {}).items())


class ScanCard(overlay.Translucent):
    def __init__(self, data, res, mon_geom, cursor, sync_age=None):
        super().__init__("arc-toast")
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("button-press-event", lambda *_: self.destroy())
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=12)
        box.set_size_request(WIDTH, -1)
        self.add(box)
        if res.item_id:
            self._item(box, data, data.items[res.item_id], sync_age)
            foot = f"read “{res.text}” · {res.score:.0%} · {res.ms.get('ocr', 0)} ms"
        else:
            if res.box:
                box.pack_start(label("Couldn't read the item name", "arc-toast-title"), False, False, 0)
                box.pack_start(label("Found the tooltip but the name didn't match any item.",
                                     "arc-dim", wrap=True, max_width_chars=44), False, False, 0)
            else:
                box.pack_start(label("No tooltip found", "arc-toast-title"), False, False, 0)
                box.pack_start(label("Hover the item until Arc's tooltip appears, then press Alt+X.",
                                     "arc-dim", wrap=True, max_width_chars=44), False, False, 0)
            guess = f"best guess “{res.text}” {res.score:.0%}" if res.text else "no text read"
            foot = f"{guess} · {res.ms.get('ocr', 0)} ms"
        box.pack_start(label(foot, "arc-dim", margin_top=6, wrap=True, max_width_chars=50), False, False, 0)
        box.show_all()
        self._place(mon_geom, cursor, res.box)
        GLib.timeout_add_seconds(SECONDS, self._expire)

    def _item(self, box, data, it, sync_age):
        rarity = it.get("rarity", "")
        title = label(en(it["name"]), "arc-toast-title", wrap=True, max_width_chars=34)
        if rarity in RARITY:
            title.set_markup(f'<span foreground="{RARITY[rarity]}">{GLib.markup_escape_text(en(it["name"]))}</span>')
        box.pack_start(title, False, False, 0)
        box.pack_start(label(f"{it.get('type', '')} · {rarity}", "arc-dim"), False, False, 0)

        need = data.needed().get(it["id"], [])
        have = data.stash.get(it["id"], 0)
        total = sum(n.qty for n in need)
        if need:
            verdict = f"KEEP — need {total}, have {have}" + (f" (short {total - have})" if total > have else "")
            box.pack_start(label(verdict, "arc-mine", margin_top=6), False, False, 0)
            for n in sorted(need, key=lambda n: not n.now)[:4]:
                box.pack_start(label(f"  {n.qty}× {n.kind}: {n.source}" + ("  ← now" if n.now else ""),
                                     "arc-live" if n.now else "arc-dim"), False, False, 0)
        else:
            box.pack_start(label("Not needed for quests, hideout or projects", "arc-live", margin_top=6),
                           False, False, 0)

        g = Gtk.Grid(column_spacing=10, row_spacing=2, margin_top=6)
        rows = [("Sell", f"{it.get('value', 0):,}")]
        if it.get("recyclesInto"):
            rows.append(("Recycle", f"{_short(data, it['recyclesInto'])}  (≈{_worth(data, it['recyclesInto']):,})"))
        if it.get("salvagesInto"):
            rows.append(("Salvage", f"{_short(data, it['salvagesInto'])}  (≈{_worth(data, it['salvagesInto']):,})"))
        rows.append(("In stash", str(have)))
        bp = next((b for b in data.blueprints
                   if b["id"] == it["id"] or b.get("targetItemId") == it["id"]), None)
        if bp:
            rows.append(("Blueprint", "learned" if bp["learned"] else "NOT learned"))
        for r, (k, v) in enumerate(rows):
            g.attach(label(k, "arc-dim"), 0, r, 1, 1)
            g.attach(label(v, wrap=True, max_width_chars=40), 1, r, 1, 1)
        box.pack_start(g, False, False, 0)
        if sync_age and sync_age > 3600:
            h = int(sync_age // 3600)
            box.pack_start(label(f"progress last synced {h}h ago — Sync now in ARC Tracker Link",
                                 "arc-warn", margin_top=4), False, False, 0)

    def _place(self, g, cursor, tip):
        """Beside Arc's tooltip (right of it if there is room, else left), never over it."""
        size = self.get_preferred_size()[1]
        w, h = size.width, size.height
        if tip:
            tx0, ty0, tx1, _ty1 = (tip[0] + g.x, tip[1] + g.y, tip[2] + g.x, tip[3] + g.y)
            x = tx1 + 12 if tx1 + 12 + w <= g.x + g.width else tx0 - 12 - w
            y = ty0
        else:
            cx, cy = cursor
            x = cx + 40 if cx + 40 + w <= g.x + g.width else cx - 40 - w
            y = cy - h // 2
        x = max(g.x + 10, min(x, g.x + g.width - w - 10))
        y = max(g.y + 10, min(y, g.y + g.height - h - 10))
        self.move(x, y)
        self.show_all()
        self.raise_top()

    def _expire(self):
        self.destroy()
        return False

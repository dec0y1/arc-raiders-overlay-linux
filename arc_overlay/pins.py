"""Your own map pins and loot routes.

Stored in prefs["map"]:
  pins:   [{id, map, layer, lat, lng, name, note, item, item_name}]
          lat/lng are MetaForge world coords (what markers use), so pins draw on
          the map window AND on Arc's own map through the same transforms.
          `item` is a MetaForge item id: a pin linked to an item counts as one
          of that item's spots in item search / Show on map.
  routes: [{id, map, name, stops: [{"pin": id} | {"marker": id, "lat", "lng", "name"}]}]
          an ordered run; drawn as a numbered dashed line. Marker stops keep a
          copy of their position so a route survives MetaForge data refreshes.
  route_on: {map: route id}   the route shown on each map (one at a time)
  show_pins: bool

Editing needs a keyboard, which the overlay panels never take, so the
dialogs here are small normal windows (like quest/item search).
"""
import time
import uuid

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402


def new_id(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def pins(p, mid=None):
    """A filtered COPY - append to p["pins"] itself to add one."""
    return [x for x in p.setdefault("pins", []) if mid is None or x["map"] == mid]


def routes(p, mid=None):
    """A filtered COPY - append to p["routes"] itself to add one."""
    return [r for r in p.setdefault("routes", []) if mid is None or r["map"] == mid]


def route(p, rid):
    return next((r for r in p.setdefault("routes", []) if r["id"] == rid), None)


def active_route(p, mid):
    return route(p, p.setdefault("route_on", {}).get(mid))


def stop_points(p, r):
    """[(lat, lng, label, stop)] for a route, skipping stops whose pin was deleted."""
    by_id = {x["id"]: x for x in p.get("pins", [])}
    out = []
    for s in r["stops"]:
        if "pin" in s:
            pin = by_id.get(s["pin"])
            if pin:
                out.append((pin["lat"], pin["lng"], pin.get("name") or "pin", s))
        else:
            out.append((s["lat"], s["lng"], s.get("name") or "stop", s))
    return out


def stop_key(d):
    """The route-stop dict for a shown marker or pin."""
    if d.get("mine"):
        return {"pin": d["id"]}
    return {"marker": d.get("id"), "lat": d["lat"], "lng": d["lng"], "name": d.get("_label", "")}


def same_stop(a, b):
    return (a.get("pin") and a.get("pin") == b.get("pin")) or \
           (a.get("marker") and a.get("marker") == b.get("marker"))


def as_marker(pin, m):
    """A pin in the shape the map window / in-game layer draw."""
    x0, y0 = m.to_px(pin["lat"], pin["lng"], 0)
    return {"id": pin["id"], "category": "mine", "subcategory": "pin", "mine": True,
            "lat": pin["lat"], "lng": pin["lng"], "x0": x0, "y0": y0,
            "zlayers": None if pin.get("layer") is None else 1 << pin["layer"],
            "name": pin.get("name", ""), "note": pin.get("note", ""),
            "item": pin.get("item"), "item_name": pin.get("item_name", "")}


def label_lines(d):
    """Hover text for a pin."""
    lines = [d.get("name") or "My pin"]
    if d.get("item_name"):
        lines.append("for " + d["item_name"])
    if d.get("note"):
        lines += [ln for ln in d["note"].splitlines() if ln.strip()][:3]
    return lines


def place_beside(win, panel, w=380):
    """Open a dialog beside the map window, never over it (override-redirect
    panels always stack above normal windows)."""
    x, y = panel.get_position()
    pw, _ph = panel.get_size()
    g = Gdk.Display.get_default().get_monitor_at_point(x + pw // 2, y + 10).get_geometry()
    left, right = x - g.x, g.x + g.width - (x + pw)
    sx = x - w - 10 if left >= right else x + pw + 10
    win.move(max(g.x, min(sx, g.x + g.width - w)), max(g.y, y))


class PinDialog(Gtk.Window):
    """Name / note / linked item for a pin. on_save(pin) or on_delete(pin)."""

    def __init__(self, pin, item_names, on_save, on_delete=None, title="Pin"):
        super().__init__(title=title)
        self.pin, self.on_save, self.on_delete = dict(pin), on_save, on_delete
        self.items = item_names                      # {display name: MetaForge item id}
        self.set_default_size(380, -1)
        self.set_keep_above(True)
        self.set_icon_name("mark-location")
        self.connect("key-press-event", self._key)

        g = Gtk.Grid(column_spacing=8, row_spacing=8, margin=12)
        self.add(g)
        g.attach(Gtk.Label(label="Name", xalign=1), 0, 0, 1, 1)
        self.name = Gtk.Entry(text=self.pin.get("name", ""), hexpand=True,
                              placeholder_text="e.g. hut with insulation, good loot room")
        self.name.connect("activate", lambda *_: self._save())
        g.attach(self.name, 1, 0, 1, 1)

        g.attach(Gtk.Label(label="For item", xalign=1), 0, 1, 1, 1)
        self.item = Gtk.Entry(text=self.pin.get("item_name", ""), placeholder_text="optional - type to search")
        comp = Gtk.EntryCompletion(model=self._model(), text_column=0, minimum_key_length=2,
                                   inline_completion=False, popup_completion=True)
        comp.set_match_func(lambda c, key, it_, _d: key.lower() in c.get_model()[it_][0].lower(), None)
        self.item.set_completion(comp)
        self.item.set_tooltip_text("Link the pin to an item: it then shows up in item search's "
                                   "Where to find, and with Show on map")
        g.attach(self.item, 1, 1, 1, 1)

        g.attach(Gtk.Label(label="Note", xalign=1, yalign=0), 0, 2, 1, 1)
        sw = Gtk.ScrolledWindow(min_content_height=70)
        self.note = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR)
        self.note.get_buffer().set_text(self.pin.get("note", ""))
        sw.add(self.note)
        g.attach(sw, 1, 2, 1, 1)

        self.warn = Gtk.Label(xalign=0)
        g.attach(self.warn, 1, 3, 1, 1)
        bb = Gtk.Box(spacing=6)
        if on_delete:
            d = Gtk.Button(label="Delete")
            d.get_style_context().add_class("destructive-action")
            d.connect("clicked", lambda *_: (self.on_delete(self.pin), self.destroy()))
            bb.pack_start(d, False, False, 0)
        c = Gtk.Button(label="Cancel")
        c.connect("clicked", lambda *_: self.destroy())
        bb.pack_end(c, False, False, 0)
        ok = Gtk.Button(label="Save")
        ok.get_style_context().add_class("suggested-action")
        ok.connect("clicked", lambda *_: self._save())
        bb.pack_end(ok, False, False, 0)
        g.attach(bb, 0, 4, 2, 1)

    def _model(self):
        m = Gtk.ListStore(str)
        for n in sorted(self.items):
            m.append([n])
        return m

    def _save(self):
        name = self.name.get_text().strip()
        item_txt = self.item.get_text().strip()
        item_id = None
        if item_txt:
            item_id = self.items.get(item_txt) or next(
                (v for k, v in self.items.items() if k.lower() == item_txt.lower()), None)
            if item_id is None:
                self.warn.set_markup("<span foreground='#ff8c69'>no item called that - "
                                     "pick one from the list, or leave it empty</span>")
                return
            item_txt = next(k for k, v in self.items.items() if v == item_id)
        b = self.note.get_buffer()
        note = b.get_text(b.get_start_iter(), b.get_end_iter(), False).strip()
        self.pin.update(name=name or item_txt or "My pin", note=note, item=item_id,
                        item_name=item_txt if item_id else "", updated=time.time())
        self.on_save(self.pin)
        self.destroy()

    def _key(self, w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.destroy()
            return True
        return False


class NameDialog(Gtk.Window):
    """One-line name prompt (new / renamed route)."""

    def __init__(self, title, text, on_ok, placeholder=""):
        super().__init__(title=title)
        self.set_default_size(320, -1)
        self.set_keep_above(True)
        box = Gtk.Box(spacing=6, margin=12)
        self.add(box)
        self.entry = Gtk.Entry(text=text, hexpand=True, placeholder_text=placeholder)
        self.entry.connect("activate", lambda *_: self._ok(on_ok))
        box.pack_start(self.entry, True, True, 0)
        b = Gtk.Button(label="OK")
        b.get_style_context().add_class("suggested-action")
        b.connect("clicked", lambda *_: self._ok(on_ok))
        box.pack_start(b, False, False, 0)
        self.connect("key-press-event",
                     lambda w, ev: (self.destroy(), True)[1] if ev.keyval == Gdk.KEY_Escape else False)

    def _ok(self, on_ok):
        t = self.entry.get_text().strip()
        if t:
            on_ok(t)
            self.destroy()


def present(win, panel):
    """Show a dialog beside the map window with keyboard focus in its first entry."""
    place_beside(win, panel)
    win.show_all()
    win.present()
    GLib.idle_add(lambda: (win.get_focus() or win.grab_focus(), False)[1])

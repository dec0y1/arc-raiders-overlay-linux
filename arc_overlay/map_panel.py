"""The map window: MetaForge tiles + markers for the map you pick.

Manual map choice (no auto-detection - see PLAN.md "Parked"). Filters are
category/subcategory keys from the marker data; "quests" can be limited to
quests you are on (ArcTracker progress); event-only spawns appear while that
event is live on the map (the overlay's event schedule).
"""
import math
import threading

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from . import markers, overlay, pins, store
from .maps import EVENT_BITS, MAPS, event_only_mask, visible_in
from .model import rows
from .overlay import button, hide_tip, label
from .tiles import TileCache

# re-exported: ingame_layer and tests import these from map_panel
from .map_draw import (BIG, EXIT_RGB, TARGET_LINE_GAP, draw_route, draw_route_numbers,  # noqa: F401
                       draw_target_line, hover_lines, pretty)
from .map_raid import (CLOCK_AMBER_S, CLOCK_RED_S, EXIT_KINDS, ME_HIDE_S, RAID_KNOWN_S,  # noqa: F401
                       TARGET_DEFAULT, TARGET_N, TARGET_SAME_SPOT, TARGET_STALE_S, TARGETS,
                       RaidStateMixin)
from .map_sidebar import CAT_ORDER, SidebarMixin  # noqa: F401

CAT_COLOR = {"locations": (0.30, 0.85, 0.95), "containers": (0.95, 0.76, 0.25), "arc": (0.95, 0.35, 0.35),
             "nature": (0.45, 0.85, 0.40), "quests": (0.78, 0.49, 1.0), "events": (1.0, 0.55, 0.25)}
SUB_COLOR = {"extraction": (0.15, 1.0, 0.45), "hatch": (0.55, 1.0, 0.75), "raider_cache": (0.85, 0.75, 0.35),
             "weapon_case": (1.0, 0.50, 0.15), "security_breach": (1.0, 0.30, 0.70), "med_crate": (1.0, 0.35, 0.35),
             "ammo_crate": (0.80, 0.60, 0.40), "breachable_container": (0.55, 0.55, 1.0),
             "hurricane_cache": (0.20, 0.85, 0.85), "field_crate": (0.70, 0.95, 0.45), "field_depot": (0.35, 0.80, 0.30),
             "locked_room": (1.0, 0.95, 0.40), "breach_room": (1.0, 0.70, 0.20)}
CONTENT_MARGIN = 0.12     # around the markers' bounding box
GRIP = 18                 # px square in the canvas corner that resizes the window
HOVER_PX = 9
MIN_W, MIN_H = 360, 280


class MapPanel(SidebarMixin, RaidStateMixin, overlay.Panel):
    def __init__(self, app):
        super().__init__("map", app.prefs["panels"]["map"], app.save_prefs)
        self.app = app
        self.p = app.prefs["map"]
        self.raw = []            # every marker of the current map, with x0/y0 (zoom-0 px)
        self.shown = []          # after floor / event / filter / quest rules
        self.avail, self.total = {}, {}
        self.hover = None
        self._drag = self._resize = None
        self._building = False
        self.tiles = TileCache(lambda: self.canvas.queue_draw())

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        self.add(outer)

        head = Gtk.Box(spacing=2)
        head.pack_start(label("MAP", "arc-title"), False, False, 6)
        # One dropdown instead of a button per map (seven buttons made the header
        # the widest thing in the window, so the map couldn't be made narrower).
        self.map_menu = Gtk.MenuButton()
        self.map_menu.get_style_context().add_class("arc-btn")
        self.map_menu.get_style_context().add_class("arc-mapsel")
        self.map_menu.set_relief(Gtk.ReliefStyle.NONE)
        self.map_menu.set_tooltip_text("Pick a map")
        self.map_menu_lb = label("")
        self.map_menu.add(self.map_menu_lb)
        self.map_menu.set_popover(self._map_popover())
        head.pack_start(self.map_menu, False, False, 0)
        # The item you're looking for (from item search), as a tab: click the name
        # to frame its spots again, ✕ to stop highlighting it.
        self.item_tab = Gtk.Box(spacing=0)
        self.item_tab.get_style_context().add_class("arc-tab")
        self.item_name_btn = button("", "Frame its spots again", lambda *_: self._refit_item())
        self.item_tab.pack_start(self.item_name_btn, False, False, 0)
        self.item_tab.pack_start(button("✕", "Stop highlighting this item", lambda *_: self.clear_item()),
                                 False, False, 0)
        self.item_tab.set_no_show_all(True)
        for c in self.item_tab.get_children():
            c.show()
        head.pack_start(self.item_tab, False, False, 6)
        self.hide_btn = button("✕", hide_tip(app.prefs["hotkeys"]["map"]), lambda *_: self.hide_panel())
        head.pack_end(self.hide_btn, False, False, 0)
        self.set_move_button(button("⇄", "Move to the other screen", self.to_other_monitor))
        head.pack_end(self.move_btn, False, False, 0)
        self.side_btn = button("☰", "Filters", self._toggle_side, toggle=True)
        head.pack_end(self.side_btn, False, False, 0)
        head.pack_end(button("🔍", "Search items", lambda *_: app.open_item_search()), False, False, 0)
        self.item_focus = None
        outer.pack_start(head, False, False, 0)

        self.floor_box = Gtk.Box(spacing=2)
        outer.pack_start(self.floor_box, False, False, 0)

        body = Gtk.Box(spacing=8)
        outer.pack_start(body, True, True, 0)
        self.canvas = Gtk.DrawingArea()
        self.canvas.set_size_request(self.state.get("w", 760), self.state.get("h", 600))
        self.canvas.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                               | Gdk.EventMask.POINTER_MOTION_MASK | Gdk.EventMask.SCROLL_MASK
                               | Gdk.EventMask.SMOOTH_SCROLL_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK)
        self.canvas.connect("draw", self._draw_canvas)
        self.canvas.connect("button-press-event", self._c_press)
        self.canvas.connect("button-release-event", self._c_release)
        self.canvas.connect("motion-notify-event", self._c_motion)
        self.canvas.connect("scroll-event", self._c_scroll)
        self.canvas.connect("leave-notify-event", lambda *_: self._set_hover(None))
        body.pack_start(self.canvas, True, True, 0)

        self.side = Gtk.ScrolledWindow()
        self.side.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.side.set_size_request(230, -1)
        self.side_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.side.add(self.side_box)
        body.pack_start(self.side, False, False, 0)

        self.status = label("", "arc-dim", wrap=True, max_width_chars=110)
        outer.pack_start(self.status, False, False, 0)

        self.targets = []                        # closest event caches, closest first
        self.target_kind = None                  # e.g. "snow piles" while targets are marked
        self.exits = []                          # nearest ways out: extraction points first, then the hatch
        self.raid_clock = None                   # (mid, end as time.time()) from Arc's map, counted down here
        self._clock_shown = False
        self._clock_rect = None                  # (x, y, w, h) of the clock box as last drawn
        self._clock_drawn_band = None
        self._data = {}                          # mid -> parsed marker JSON (skip re-reading 1-3 MB on every switch)
        self._save_src = None                    # pending debounced save_prefs (GLib source id)
        self.raid_events = {}                    # mid -> (event names Arc's map listed, time.time())
        self.me = {}             # mid -> (x0, y0, heading or None, time.time()): where Arc's map last showed you
        self.quest_maps = {}
        threading.Thread(target=self._scan_quest_maps, daemon=True).start()
        self._syncing = True
        self.side_btn.set_active(self.p.get("sidebar", True))
        self._syncing = False
        self.load_map(self.p.get("map", "dam"))
        GLib.timeout_add_seconds(60, self._minute)      # events start/stop -> spawns change
        GLib.timeout_add_seconds(1, self._clock_tick)

    # ---- map / floor --------------------------------------------------------
    @property
    def m(self):
        return MAPS[self.mid]

    def layer(self):
        return self.p.setdefault("layer", {}).get(self.mid, self.m.base_layer)

    def _map_popover(self):
        pop = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0, margin=4)
        self.map_items = {}
        for mid, m in MAPS.items():
            b = Gtk.ModelButton(text=m.name, role=Gtk.ButtonRole.RADIO)
            b.connect("clicked", lambda _b, mid=mid: self._pick_map(mid))
            self.map_items[mid] = b
            box.pack_start(b, False, False, 0)
        box.show_all()
        pop.add(box)
        return pop

    def _pick_map(self, mid):
        if not self._syncing and mid != self.mid:
            self.load_map(mid)

    def load_map(self, mid):
        self.mid = mid if mid in MAPS else "dam"
        self.p["map"] = self.mid
        self.app.save_prefs()
        self._syncing = True
        self.map_menu_lb.set_text(f"{self.m.name} ▾")
        for k, b in self.map_items.items():
            b.set_property("active", k == self.mid)
        self._syncing = False
        self._floors()
        try:
            data = self._data.get(self.mid)
            if data is None:
                data = self._data[self.mid] = store.get(f"map_{self.mid}", offline=True).data["allData"]
            self._set_raw(data)
        except store.Unavailable:
            self.raw, self.shown = [], []
            self.content = self.m.bounds_px(0)
        # refresh in the background (daily max-age; first view of a map fetches it)
        threading.Thread(target=self._fetch_markers, args=(self.mid,), daemon=True).start()
        if self.mid not in self.p.setdefault("view", {}):
            self._fit()
        self._build_side()
        self.rebuild()
        np_ = getattr(self.app, "needed_panel", None)     # its Map tab follows this map
        if np_ is not None and self.app.prefs["needed"]["tab"] == "map":
            np_.rebuild()
        rp = getattr(self.app, "raid_panel", None)        # so does the raid prep card
        if rp is not None and self.app.prefs["raid"]["tab"] == "prep":
            rp.rebuild()

    def _fetch_markers(self, mid):
        try:
            r = store.get(f"map_{mid}")
            GLib.idle_add(self._markers_arrived, mid, r.data["allData"])
        except Exception as e:
            GLib.idle_add(self._set_status_err, f"marker data unavailable: {e}")

    def _markers_arrived(self, mid, data):
        self._data[mid] = data                   # refetched: replaces the cached parse
        if mid == self.mid and len(data) != len(self.raw):
            first = not self.raw
            self._set_raw(data)
            if first:
                self._fit()
            self._build_side()
            self.rebuild()
        return False

    def _set_status_err(self, msg):
        self.status.set_text(msg)
        return False

    def _set_raw(self, data):
        m = MAPS[self.mid]
        resolve = self.quest_resolver()
        self.raw = []
        for d in data:
            x0, y0 = m.to_px(d["lat"], d["lng"], 0)
            e = {**d, "x0": x0, "y0": y0, "eventConditionMask": event_only_mask(self.mid, d)}
            if d["category"] == "quests":
                e["quest"] = resolve(d["subcategory"], self.mid)
                if e["quest"] is None:
                    continue                     # a stray spot on a map its quest doesn't use
            self.raw.append(e)
        self.content = self._content_box()

    def _content_box(self):
        """Zoom-0 box worth showing: the markers' extent plus a margin. Buried City
        and Riven Tides declare the whole padded tile square, whose edges are
        smeared filler that MetaForge never shows."""
        if not self.raw:
            return MAPS[self.mid].bounds_px(0)
        xs = [d["x0"] for d in self.raw]
        ys = [d["y0"] for d in self.raw]
        mx, my = (max(xs) - min(xs)) * CONTENT_MARGIN, (max(ys) - min(ys)) * CONTENT_MARGIN
        return min(xs) - mx, min(ys) - my, max(xs) + mx, max(ys) + my

    def _floors(self):
        for c in self.floor_box.get_children():
            self.floor_box.remove(c)
        if len(self.m.layers) < 2:
            self.floor_box.hide()
            return
        self.floor_btns = []
        for i, L in enumerate(self.m.layers):
            b = button(L.name, f"Show {L.name}", lambda w, i=i: self._pick_floor(w, i), toggle=True)
            self.floor_btns.append(b)
            self.floor_box.pack_start(b, False, False, 0)
        self._sync_floor_btns()
        self.floor_box.show_all()

    def _sync_floor_btns(self):
        self._syncing = True
        for i, b in enumerate(getattr(self, "floor_btns", [])):
            b.set_active(i == self.layer())
        self._syncing = False

    def _pick_floor(self, btn, i):
        if self._syncing:
            return
        self.p.setdefault("layer", {})[self.mid] = i
        self.app.save_prefs()
        self._sync_floor_btns()
        self.rebuild()

    def show_floor(self, mid, i):
        """Arc's own map shows floor i of this map: show the same one here (and so on
        Arc's map too, which draws this window's markers)."""
        layers = self.p.setdefault("layer", {})
        if not 0 <= i < len(MAPS[mid].layers) or layers.get(mid, MAPS[mid].base_layer) == i:
            return
        layers[mid] = i
        self.app.save_prefs()
        if mid == self.mid:
            self._sync_floor_btns()
            self.rebuild()

    # ---- filtering ----------------------------------------------------------
    def _enabled(self, cat, sub):
        f = self.p["filters"]
        return f"{cat}/{sub}" in f or f"{cat}/*" in f

    def _wanted(self, cat, sub):
        """Shown by the filters, or snow piles by their own Cold Snap tick."""
        return self._enabled(cat, sub) or (
            (cat, sub) == ("events", "snow_pile") and self.p.get("cold_snap_targets", False))

    def _my_quest_slugs(self):
        """Slugs of quests that are unlocked and not done, or None if progress is unavailable."""
        try:
            d = self.app.data
            done = {q["id"] for q in d._get("my_quests")["quests"] if q["completed"]}
            return {q.get("slug") for q in rows(d._get("quests")["quests"])
                    if q["id"] not in done and all(p in done for p in q.get("previousQuestIds", []))}
        except Exception:
            return None

    def _event_names(self, mask):
        """Events (other than No Event) a mask spawns in."""
        inv = {b: n for n, b in EVENT_BITS.get(self.mid, {}).items()}
        return [inv.get(b, f"event {b}") for b in range(1, 32) if mask >> b & 1]

    def rebuild(self):
        bit = 1 << self.layer()
        ev_bits, live = self._active_event_bits()
        self.targets = self._closest_caches()
        rank = {d["id"]: i + 1 for i, d in enumerate(self.targets)}
        self.exits = self._nearest_exits()
        exit_label = {d["id"]: lab for d, lab in self.exits}
        all_events = self.p.get("all_events", False)
        mine = self._my_quest_slugs() if self.p.get("quests_mine", True) else None
        tracked = set(self.p.get("tracked", []))
        item = self.item_focus
        out = []
        self.avail, self.total = {}, {}          # per (cat, sub) on this floor: on map now / in data
        for d in self.raw:
            d["target"] = rank.get(d["id"])
            d["exit"] = exit_label.get(d["id"])
            d["other_floor"] = not (d.get("zlayers") or bit) & bit
            if d["other_floor"]:
                if d["exit"]:                    # the way out is on another floor: still shown
                    d["tracked"], d["off_event"] = False, False
                    out.append(d)
                continue
            key = (d["category"], d["subcategory"])
            self.total[key] = self.total.get(key, 0) + 1
            live_now = visible_in(d.get("eventConditionMask"), ev_bits)
            d["off_event"] = not live_now        # drawn hollow when shown anyway
            if d["exit"]:                        # shown whatever the filters say; green ring
                self.avail[key] = self.avail.get(key, 0) + 1
                d["tracked"], d["off_event"] = False, False
                out.append(d)
                continue
            if d["target"]:
                self.avail[key] = self.avail.get(key, 0) + 1
                d["tracked"] = True              # gold ring
                out.append(d)
                continue
            if item:
                hit = self._item_hit(d, item)
                if hit:                          # added on top of your normal filters
                    self.avail[key] = self.avail.get(key, 0) + 1
                    d["tracked"] = hit == "exact"    # gold ring; area/ARC hits drawn plain
                    out.append(d)
                    continue
            if not live_now and not all_events:
                continue
            self.avail[key] = self.avail.get(key, 0) + 1
            d["tracked"] = d["category"] == "quests" and d.get("quest") in tracked
            if d["tracked"]:
                out.append(d)                    # tracked quest spots: always shown
                continue
            if d["category"] == "quests" and tracked:
                continue                         # while tracking, other quests' spots hide
            if not self._wanted(d["category"], d["subcategory"]):
                continue
            if d["category"] == "quests" and mine is not None and d.get("quest") not in mine:
                continue
            out.append(d)
        out += self._pin_markers(bit, item)
        self.shown = out
        self.hover = None
        bits = [f"{self.m.name}" + (f" · {self.m.layers[self.layer()].name}" if len(self.m.layers) > 1 else ""),
                f"{len(out)} of {len(self.raw)} markers"]
        if item:
            n = sum(1 for d in out if self._item_hit(d, item))
            elsewhere = ", ".join(f"{MAPS[m_].name} {c}" for m_, c in item["maps"].items()
                                  if m_ != self.mid and m_ in MAPS)
            bits.append(f"{item['name']}: {n} here" + (f" (also {elsewhere})" if elsewhere else ""))
        if self._raid_events() is not None:
            bits.append("your raid: " + (", ".join(live) or "no event") + " (from Arc's map)")
        elif live:
            bits.append("scheduled now: " + ", ".join(live) + (" (their spawns shown)" if ev_bits else ""))
        if self.targets:
            bits.append(f"closest {self.target_kind} marked 1-{len(self.targets)}")
        if self.exits:
            bits.append("nearest exits ringed in green")
        bits.append("scroll = zoom · drag = pan · right-click = pin / route · corner = resize")
        self.status.set_text("  ·  ".join(bits))
        self._sync_side()
        self.canvas.queue_draw()

    def _minute(self):
        if self.get_visible():
            self.rebuild()
        return True

    # ---- your pins and routes (pins.py) ----------------------------------------
    def _pin_markers(self, bit, item):
        """Your pins on this map/floor as markers. Hidden with "show my pins"
        off, except ones that are route stops or belong to the shown item."""
        show = self.p.get("show_pins", True)
        r = pins.active_route(self.p, self.mid)
        stops = {s["pin"] for s in r["stops"] if "pin" in s} if r else set()
        out = []
        for pin in pins.pins(self.p, self.mid):
            d = pins.as_marker(pin, self.m)
            if d["zlayers"] and not d["zlayers"] & bit:
                continue
            hit = item and self._item_hit(d, item)
            if not (show or hit or pin["id"] in stops):
                continue
            d["tracked"] = bool(hit)
            out.append(d)
        return out

    def _route_pts(self):
        r = pins.active_route(self.p, self.mid)
        return pins.stop_points(self.p, r) if r else []

    def _stop_number(self, d):
        r = pins.active_route(self.p, self.mid)
        if not r:
            return None
        key = pins.stop_key(d)
        return next((i + 1 for i, s in enumerate(r["stops"]) if pins.same_stop(s, key)), None)

    def _world_at(self, x, y):
        W, H = self.canvas.get_allocated_width(), self.canvas.get_allocated_height()
        zoom, cx, cy = self.view()
        k = 2 ** zoom
        return self.m.to_world((x - W / 2) / k + cx, (y - H / 2) / k + cy, 0)

    def _item_names(self):
        from .item_search import COSMETIC, shared_index
        try:
            return {it["name"]: it["id"] for it in shared_index().items if it.get("item_type") not in COSMETIC}
        except Exception:
            return {}

    def _context_menu(self, w, ev):
        hit = self._nearest(ev.x, ev.y, w.get_allocated_width(), w.get_allocated_height())
        d = hit[3] if hit else None
        menu = Gtk.Menu()

        def add(text, fn, sensitive=True):
            mi = Gtk.MenuItem(label=text)
            mi.set_sensitive(sensitive)
            mi.connect("activate", lambda *_: fn())
            menu.append(mi)

        if d is not None and d.get("mine"):
            add("Edit pin…", lambda: self.edit_pin(d["id"]))
            add("Delete pin", lambda: self.delete_pin(d["id"]))
            stop = pins.stop_key(d)
        elif d is not None:
            name = markers.style(d["category"], d["subcategory"])["name"] if d["category"] != "quests" \
                else "Quest: " + self.quest_name(d.get("quest") or d["subcategory"])
            d["_label"] = name
            add(f"Pin this {name}…", lambda: self.new_pin(d["lat"], d["lng"], name))
            stop = pins.stop_key(d)
        else:
            lat, lng = self._world_at(ev.x, ev.y)
            add("Drop a pin here…", lambda: self.new_pin(lat, lng))
            stop = None
        menu.append(Gtk.SeparatorMenuItem())
        r = pins.active_route(self.p, self.mid)
        if r and stop is not None:
            if any(pins.same_stop(s, stop) for s in r["stops"]):
                add(f"Remove from route “{r['name']}”", lambda: self.remove_stop(r["id"], stop))
            else:
                add(f"Add to route “{r['name']}” as stop {len(r['stops']) + 1}", lambda: self.add_stop(r["id"], stop))
        elif r and stop is None:
            lat, lng = self._world_at(ev.x, ev.y)
            add(f"Add this spot to route “{r['name']}”",
                lambda: self.add_stop(r["id"], {"marker": pins.new_id("spot"), "lat": lat, "lng": lng,
                                                "name": "spot"}))
        add("New route starting here…" if (stop or d is None) else "New route…",
            lambda: self.new_route(stop if stop is not None else
                                   (lambda ll: {"marker": pins.new_id("spot"), "lat": ll[0], "lng": ll[1],
                                                "name": "start"})(self._world_at(ev.x, ev.y))))
        menu.show_all()
        menu.attach_to_widget(w, None)
        menu.popup_at_pointer(ev)

    def _dialog(self, win):
        self.app.add_window(win)
        pins.present(win, self)

    def new_pin(self, lat, lng, name=""):
        pin = {"id": pins.new_id("pin"), "map": self.mid, "lat": lat, "lng": lng,
               "layer": self.layer() if len(self.m.layers) > 1 else None,
               "name": name, "note": "", "item": None, "item_name": ""}
        if self.item_focus:                          # looking for an item: suggest linking it
            pin.update(item=self.item_focus["id"], item_name=self.item_focus["name"])
        self._dialog(pins.PinDialog(pin, self._item_names(), self._save_pin, title="New pin"))

    def edit_pin(self, pid):
        pin = next((x for x in pins.pins(self.p) if x["id"] == pid), None)
        if pin:
            self._dialog(pins.PinDialog(pin, self._item_names(), self._save_pin,
                                        on_delete=lambda p_: self.delete_pin(p_["id"]), title="Edit pin"))

    def _save_pin(self, pin):
        lst = self.p.setdefault("pins", [])            # the real list (pins.pins() returns a filtered copy)
        i = next((k for k, x in enumerate(lst) if x["id"] == pin["id"]), None)
        if i is None:
            lst.append(pin)
        else:
            lst[i] = pin
        self._pins_changed(pin.get("item"))

    def delete_pin(self, pid):
        pin = next((x for x in pins.pins(self.p) if x["id"] == pid), {})
        self.p["pins"] = [x for x in pins.pins(self.p) if x["id"] != pid]
        for r in pins.routes(self.p):
            r["stops"] = [s for s in r["stops"] if s.get("pin") != pid]
        self._pins_changed(pin.get("item"))

    def _pins_changed(self, item_id=None):
        self.app.save_prefs()
        f = self.item_focus
        if f and item_id == f["id"]:                 # its pins changed: refresh the highlight
            f["pin_ids"] = {x["id"] for x in pins.pins(self.p) if x.get("item") == f["id"]}
        self.rebuild()
        GLib.idle_add(lambda: (self._build_side(), False)[1])
        win = getattr(self.app, "item_win", None)
        if win is not None and win.current is not None and win.current["id"] == item_id:
            win._show(win.current)

    def new_route(self, first=None):
        def ok(name):
            r = {"id": pins.new_id("route"), "map": self.mid, "name": name,
                 "stops": [first] if first else []}
            self.p.setdefault("routes", []).append(r)
            self.p.setdefault("route_on", {})[self.mid] = r["id"]
            self._pins_changed()
        n = len(pins.routes(self.p, self.mid)) + 1
        self._dialog(pins.NameDialog("New route", f"{self.m.name} run {n}", ok, "route name"))

    def add_stop(self, rid, stop):
        r = pins.route(self.p, rid)
        if r and not any(pins.same_stop(s, stop) for s in r["stops"]):
            r["stops"].append(stop)
            self._pins_changed()

    def remove_stop(self, rid, stop):
        r = pins.route(self.p, rid)
        if r:
            r["stops"] = [s for s in r["stops"] if not pins.same_stop(s, stop)]
            self._pins_changed()

    def move_stop(self, rid, i, step):
        r = pins.route(self.p, rid)
        j = i + step
        if r and 0 <= j < len(r["stops"]):
            r["stops"][i], r["stops"][j] = r["stops"][j], r["stops"][i]
            self._pins_changed()

    def show_route(self, rid):
        on = self.p.setdefault("route_on", {})
        if on.get(self.mid) == rid:
            on.pop(self.mid)                         # click the shown route again: hide it
        else:
            on[self.mid] = rid
        self._pins_changed()
        if on.get(self.mid):
            pts = [{"x0": x, "y0": y} for x, y in
                   (self.m.to_px(lat, lng, 0) for lat, lng, _l, _s in self._route_pts())]
            self._fit_to(pts)

    def rename_route(self, rid):
        r = pins.route(self.p, rid)
        if r:
            self._dialog(pins.NameDialog("Rename route", r["name"],
                                         lambda n: (r.update(name=n), self._pins_changed()), "route name"))

    def delete_route(self, rid):
        self.p["routes"] = [r for r in pins.routes(self.p) if r["id"] != rid]
        on = self.p.setdefault("route_on", {})
        for k in [k for k, v in on.items() if v == rid]:
            on.pop(k)
        self._pins_changed()

    def frame_pin(self, pid):
        d = next((d for d in self.shown if d.get("mine") and d["id"] == pid), None)
        if d is None:
            pin = next((x for x in pins.pins(self.p) if x["id"] == pid), None)
            if pin is None:
                return
            d = pins.as_marker(pin, self.m)
        self._fit_to([d])

    # ---- item highlight (from item search) ------------------------------------
    @staticmethod
    def _item_hit(d, f):
        if d.get("mine"):
            return "exact" if d["id"] in f.get("pin_ids", ()) else None
        sub = (d.get("subcategory") or "").strip()
        if d.get("id") in f["ids"] or (d["category"] in ("nature", "quests") and sub in f["subs"]) \
                or f"{d['category']}/{sub}" in f.get("hints", ()):
            return "exact"
        if d["category"] == "arc" and sub in f["arcs"]:
            return "arc"
        if f["areas"] and d.get("lootAreas") and f["areas"] & {a.strip() for a in d["lootAreas"].split(",")}:
            return "area"
        return None

    def show_item(self, focus):
        """Highlight an item's spots: jump to the map with the most of them
        (unless this one has some), show the window, frame them."""
        self.item_focus = focus
        self.item_name_btn.set_label(focus["name"])
        lb = self.item_name_btn.get_child()
        lb.set_ellipsize(Pango.EllipsizeMode.END)
        lb.set_max_width_chars(20)
        self.item_tab.show()
        maps = focus["maps"]
        if maps and self.mid not in maps:
            self.load_map(max(maps, key=maps.get))
        else:
            self.rebuild()
        if not self.get_visible():
            self.show_panel()
        self._refit_item()

    def _refit_item(self):
        f = self.item_focus
        if not f:
            return
        maps = f["maps"]
        if maps and self.mid not in maps:          # you switched away: go back to its best map
            self.load_map(max(maps, key=maps.get))
        pts = [d for d in self.shown if self._item_hit(d, f) == "exact"] or \
              [d for d in self.shown if self._item_hit(d, f)]
        self._fit_to(pts)

    def clear_item(self):
        self.item_focus = None
        self.item_tab.hide()
        self.rebuild()

    def _fit_to(self, pts):
        """Frame the given markers (zoom capped so one spot isn't absurdly close)."""
        if not pts:
            return
        xs = [d["x0"] for d in pts]
        ys = [d["y0"] for d in pts]
        w, h = self.canvas.get_allocated_width() or 760, self.canvas.get_allocated_height() or 600
        bw, bh = max(max(xs) - min(xs), 1), max(max(ys) - min(ys), 1)
        zoom = math.log2(min(w * 0.75 / bw, h * 0.75 / bh))
        zoom = min(max(zoom, self.m.min_zoom - 1), self.m.max_zoom)
        self.p["view"][self.mid] = [zoom, (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2]
        self.app.save_prefs()
        self.canvas.queue_draw()

    # ArcTracker map ids -> MetaForge map ids
    AT_MAPS = {"dam_battlegrounds": "dam", "the_spaceport": "spaceport", "buried_city": "buried-city",
               "the_blue_gate": "blue-gate", "stella_montis": "stella-montis", "riven_tide": "riven-tides",
               "riven_tides": "riven-tides", "pendola_pass": "pendola-pass"}

    def quest_resolver(self):
        """MetaForge quest-marker subcategory -> ArcTracker quest slug.

        Usually identical, but not always (2026-10-05): A Reveal in Ruins' 10
        pharmacy spots are filed under the ITEM it needs ("esr-analyzer"), and Off
        the Radar's under a typo ("off-the-raider"). Rules: exact slug; else the
        quest that requires that item; else a near-identical slug (>= 0.85).
        Matches by rule 2/3 only count on maps the quest actually uses (drops a
        stray ESR Analyzer spot on Blue Gate)."""
        if getattr(self, "_resolver", None) is not None:
            return self._resolver
        from difflib import SequenceMatcher
        try:
            ref = rows(self.app.data._get("quests")["quests"])
        except Exception:
            return lambda sub, mid: sub
        slugs = {q.get("slug"): q for q in ref if q.get("slug")}
        by_item = {}
        for q in ref:
            for r in q.get("requiredItemIds", []):
                by_item.setdefault(r["itemId"], q.get("slug"))
        cache = {}

        def resolve(sub, mid):
            if sub in slugs:
                return sub
            if sub not in cache:
                slug = by_item.get(sub.replace("-", "_"))
                if slug is None:
                    best = max(slugs, key=lambda sl: SequenceMatcher(None, sub, sl).ratio(), default=None)
                    if best and SequenceMatcher(None, sub, best).ratio() >= 0.85:
                        slug = best
                cache[sub] = slug
            slug = cache[sub]
            if slug is None:
                return sub                       # unknown: keep MetaForge's name
            q_maps = {self.AT_MAPS.get(m_) for m_ in slugs[slug].get("map", [])}
            return slug if not q_maps - {None} or mid in q_maps else None
        self._resolver = resolve
        return resolve

    def _scan_quest_maps(self):
        """slug -> {map: number of spots}, from every map's cached markers."""
        out = {}
        resolve = self.quest_resolver()
        for mid in MAPS:
            try:
                for d in store.get(f"map_{mid}", offline=True).data["allData"]:
                    if d["category"] == "quests":
                        slug = resolve(d["subcategory"], mid)
                        if slug is None:
                            continue
                        out.setdefault(slug, {})
                        out[slug][mid] = out[slug].get(mid, 0) + 1
            except Exception:
                continue
        self.quest_maps = out
        GLib.idle_add(lambda: (self._build_side(), False)[1])

    def apply_size(self, w, h):
        """Window edges resize the map itself; the header, floor row, sidebar and
        status line keep their size."""
        cw, ch = self.canvas.get_allocated_width(), self.canvas.get_allocated_height()
        if cw <= 1 or ch <= 1:
            return                                   # not laid out yet: canvas w/h already restored it
        chrome_w = max(self.get_allocated_width() - cw, 0)
        chrome_h = max(self.get_allocated_height() - ch, 0)
        nw, nh = max(MIN_W, int(w) - chrome_w), max(MIN_H, int(h) - chrome_h)
        self.canvas.set_size_request(nw, nh)
        self.state.update(w=nw, h=nh)                # the canvas size restored at startup
        self.resize(1, 1)

    # ---- view ---------------------------------------------------------------
    def view(self):
        return self.p["view"][self.mid]          # [zoom, cx0, cy0]

    def quest_name(self, slug):
        try:
            from .model import en
            for q in rows(self.app.data._get("quests")["quests"]):
                if q.get("slug") == slug:
                    return en(q["name"])
        except Exception:
            pass
        return pretty(slug)

    def _fit(self):
        x1, y1, x2, y2 = self.content
        w, h = self.canvas.get_size_request()
        zoom = math.log2(min(w / max(x2 - x1, 1), h / max(y2 - y1, 1)))
        self.p["view"][self.mid] = [max(zoom, 0.0), (x1 + x2) / 2, (y1 + y2) / 2]

    def _screen(self, x0, y0, W, H):
        zoom, cx, cy = self.view()
        k = 2 ** zoom
        return (x0 - cx) * k + W / 2, (y0 - cy) * k + H / 2

    # ---- drawing ------------------------------------------------------------
    def _draw_canvas(self, w, cr):
        # Not "_draw": that is overlay.Translucent's window-background handler, and
        # overriding it painted the map across the whole window.
        W, H = w.get_allocated_width(), w.get_allocated_height()
        cr.set_source_rgb(0.03, 0.03, 0.04)
        cr.paint()
        m = self.m
        zoom, cx, cy = self.view()
        tz = int(min(max(math.floor(zoom + 1e-6), m.min_zoom), m.max_zoom))
        scale = 2 ** (zoom - tz)
        ts = m.tile_size
        ox, oy = cx * 2 ** tz - W / 2 / scale, cy * 2 ** tz - H / 2 / scale
        url = m.layers[self.layer()].url
        # only draw tiles inside the content box (see _content_box)
        bx1, by1 = self._screen(self.content[0], self.content[1], W, H)
        bx2, by2 = self._screen(self.content[2], self.content[3], W, H)
        cr.save()
        cr.rectangle(bx1, by1, bx2 - bx1, by2 - by1)
        cr.clip()
        n = 2 ** tz * max(1, math.ceil(max(m.bounds_px(0)[2], m.bounds_px(0)[3]) / ts))
        for ty in range(max(0, int(oy // ts)), min(n, int((oy + H / scale) // ts) + 1)):
            for tx in range(max(0, int(ox // ts)), min(n, int((ox + W / scale) // ts) + 1)):
                surf = self.tiles.get((self.mid, self.layer(), tz, tx, ty), url.format(z=tz, x=tx, y=ty))
                if surf is None:
                    continue
                cr.save()
                cr.translate((tx * ts - ox) * scale, (ty * ts - oy) * scale)
                f = ts * scale / surf.get_width()
                cr.scale(f, f)
                cr.set_source_surface(surf, 0, 0)
                cr.get_source().set_filter(cairo.FILTER_GOOD)
                # 1 px of edge padding: scaled tiles otherwise leave hairline seams
                cr.get_source().set_extend(cairo.EXTEND_PAD)
                cr.rectangle(0, 0, surf.get_width() + 1, surf.get_height() + 1)
                cr.fill()
                cr.restore()
        cr.restore()

        size = 16 if zoom < 2.5 else 20 if zoom < 3.5 else 24 if zoom < 4.5 else 28
        rpts = [(*self._screen(*self.m.to_px(lat, lng, 0), W, H), lab) for lat, lng, lab, _s in self._route_pts()]
        draw_route(cr, rpts)
        tpts = [(*self._screen(d["x0"], d["y0"], W, H), "") for d in self.targets]
        me = self.me.get(self.mid)
        if self.exits and me:
            x0, y0 = self.exits[0][0]["x0"], self.exits[0][0]["y0"]
            draw_target_line(cr, self._screen(me[0], me[1], W, H), self._screen(x0, y0, W, H), EXIT_RGB)
        if tpts and me:
            draw_target_line(cr, self._screen(me[0], me[1], W, H), tpts[0])
        drawn = []
        # common markers first, the important ones on top
        for d in sorted(self.shown, key=lambda d: (bool(d.get("tracked") or d.get("exit")), d["subcategory"] in BIG)):
            x, y = self._screen(d["x0"], d["y0"], W, H)
            if -30 < x < W + 30 and -30 < y < H + 40:
                marked = d.get("tracked") or d.get("exit")
                sz = size + 10 if marked else size + 4 if d["subcategory"] in BIG else size
                # faded: an event-only spawn whose event isn't on, or an exit on another floor
                cx_, cy_, r_ = markers.draw(cr, d["category"], d["subcategory"], x, y, sz,
                                            0.45 if d.get("off_event") or d.get("other_floor") else 1.0)
                if d.get("tracked"):
                    markers.ring(cr, cx_, cy_, r_)
                elif d.get("exit"):
                    markers.ring(cr, cx_, cy_, r_, EXIT_RGB)
                drawn.append((cx_, cy_, r_, d))
        self.drawn = drawn
        draw_route_numbers(cr, rpts)
        draw_route_numbers(cr, tpts)
        self._draw_me(cr, W, H)
        self._draw_clock(cr, W, H)
        if self.hover:
            self._draw_hover(cr, self.hover, W, H)
        # resize grip
        cr.set_source_rgba(1, 1, 1, 0.35)
        for i in (6, 11, 16):
            cr.move_to(W - i, H - 2)
            cr.line_to(W - 2, H - i)
        cr.set_line_width(1.2)
        cr.stroke()
        return False

    def _draw_hover(self, cr, hit, W, H):
        x, y, r, d = hit
        cr.arc(x, y, r + 2, 0, 2 * math.pi)
        cr.set_source_rgb(1, 1, 1)
        cr.set_line_width(2)
        cr.stroke()
        lines = hover_lines(d, self)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(12.5)
        tw = max(cr.text_extents(t).x_advance for t in lines)
        bw, bh = tw + 16, 18 * len(lines) + 10
        bx = x + 12 if x + 12 + bw < W else x - 12 - bw
        by = min(max(y - bh / 2, 4), H - bh - 4)
        cr.rectangle(bx, by, bw, bh)
        cr.set_source_rgba(0.05, 0.06, 0.08, 0.92)
        cr.fill()
        for i, t in enumerate(lines):
            cr.set_source_rgb(1, 1, 1) if i == 0 else cr.set_source_rgb(0.7, 0.72, 0.76)
            cr.move_to(bx + 8, by + 20 + 18 * i)
            cr.show_text(t)

    # ---- mouse --------------------------------------------------------------
    def _c_press(self, w, ev):
        if ev.button == 3 and ev.type == Gdk.EventType.BUTTON_PRESS:
            self._context_menu(w, ev)
            return True
        if ev.button != 1:
            return True
        W, H = w.get_allocated_width(), w.get_allocated_height()
        if ev.x > W - GRIP and ev.y > H - GRIP:
            self._resize = (ev.x_root, ev.y_root, W, H)
        elif ev.type == Gdk.EventType._2BUTTON_PRESS:
            self._zoom_at(ev.x, ev.y, 1.0)
        else:
            zoom, cx, cy = self.view()
            self._drag = (ev.x, ev.y, cx, cy)
        return True                                  # don't let the panel start a window drag

    def _c_release(self, w, ev):
        if self._resize:
            W, H = w.get_allocated_width(), w.get_allocated_height()
            self.state.update(w=W, h=H)
        self._drag = self._resize = None
        self.save_soon()
        return True

    def _c_motion(self, w, ev):
        if self._resize:
            sx, sy, W0, H0 = self._resize
            self.canvas.set_size_request(max(MIN_W, int(W0 + ev.x_root - sx)), max(MIN_H, int(H0 + ev.y_root - sy)))
            self.resize(1, 1)
        elif self._drag:
            x0, y0, cx, cy = self._drag
            k = 2 ** self.view()[0]
            self.view()[1:] = [cx - (ev.x - x0) / k, cy - (ev.y - y0) / k]
            self.canvas.queue_draw()
        else:
            self._set_hover(self._nearest(ev.x, ev.y, w.get_allocated_width(), w.get_allocated_height()))
        return True

    def _nearest(self, px, py, W, H):
        """The badge under the pointer (topmost wins, as drawn last)."""
        for hit in reversed(getattr(self, "drawn", [])):
            x, y, r, _d = hit
            if (x - px) ** 2 + (y - py) ** 2 <= (r + 2) ** 2:
                return hit
        return None

    def _set_hover(self, hit):
        if (hit and hit[3]) is not (self.hover and self.hover[3]):
            self.hover = hit
            self.canvas.queue_draw()
        return False

    def _c_scroll(self, w, ev):
        if ev.direction == Gdk.ScrollDirection.SMOOTH:
            dz = -ev.delta_y * 0.25
        else:
            dz = {Gdk.ScrollDirection.UP: 0.25, Gdk.ScrollDirection.DOWN: -0.25}.get(ev.direction, 0)
        if dz:
            self._zoom_at(ev.x, ev.y, dz)
        return True

    def _zoom_at(self, px, py, dz):
        W, H = self.canvas.get_allocated_width(), self.canvas.get_allocated_height()
        zoom, cx, cy = self.view()
        nz = min(max(zoom + dz, self.m.min_zoom - 1), self.m.max_zoom + 2)
        wx, wy = cx + (px - W / 2) / 2 ** zoom, cy + (py - H / 2) / 2 ** zoom   # keep this point under the cursor
        self.p["view"][self.mid] = [nz, wx - (px - W / 2) / 2 ** nz, wy - (py - H / 2) / 2 ** nz]
        self.canvas.queue_draw()
        self.save_soon()

    def save_soon(self):
        """Debounced save_prefs: one write 1 s after the last pan/zoom/resize instead of
        a disk write per scroll tick and click."""
        if self._save_src is not None:
            GLib.source_remove(self._save_src)
        self._save_src = GLib.timeout_add(1000, self._save_view)

    def hide_panel(self):
        super().hide_panel()
        self.flush_save()                        # don't leave the last pan/zoom unsaved

    def flush_save(self):
        if self._save_src is not None:
            GLib.source_remove(self._save_src)
            self._save_view()

    def _save_view(self):
        self._save_src = None
        self.app.save_prefs()
        return False

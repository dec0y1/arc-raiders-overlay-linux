"""Item search: MetaForge's item database in a normal window (it needs keyboard
focus, which the overlay panels never take). Live filter over name, type, loot
area, ARC drops and traders; the right side shows where to find the selected
item, its guide text, crafting/recycling, and your ArcTracker progress.

"Show on map" hands the item to the map window, which highlights its spots
(and therefore Arc's own map too, via the in-game layer). Without the overlay
running (no Arc) the window still works standalone, just without that button.
"""
import html
import re
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango  # noqa: E402

from . import icons, markers, prefs, store  # noqa: E402
from .maps import MAPS  # noqa: E402
from .model import Data, norm  # noqa: E402

COSMETIC = {"Outfits", "Design", "Furniture", "Cosmetic", "Stencil"}
RARITY = {"Common": "#b8bcc4", "Uncommon": "#6fd16f", "Rare": "#4fa3ff",
          "Epic": "#c07cff", "Legendary": "#f2b84b"}
ROW_LIMIT = 250          # rows drawn at once; the count says how many matched
MF_ITEM_URL = "https://metaforge.app/arc-raiders/database/item/{}"
ZOOMS = (0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5, 1.7)


def areas_of(text):
    return {a.strip() for a in (text or "").split(",") if a.strip()}


def strip_html(s):
    s = re.sub(r"</p>\s*", "\n\n", s or "")
    s = re.sub(r"<br\s*/?>", "\n", s)
    s = re.sub(r"<li>", "• ", s)
    s = re.sub(r"</li>", "\n", s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\n{3,}", "\n\n", html.unescape(s)).strip()


class ItemIndex:
    """MetaForge items joined to every cached map's markers."""

    def __init__(self, items, maps):
        self.items = sorted((i for i in items if i.get("name")), key=lambda i: i["name"].lower())
        self.by_marker = {}                  # marker id -> map id
        self.by_sub = {}                     # nature/quest marker subcategory -> {map: n}
        self.arcs = {}                       # ARC marker subcategory -> {map: n}
        self.area = {}                       # loot area -> {map: n}
        self.types = {}                      # "category/subcategory" -> {map: n}
        for mid, data in maps.items():
            for d in data:
                sub = (d.get("subcategory") or "").strip()
                self.by_marker[d.get("id")] = mid
                if d["category"] != "quests":
                    t = self.types.setdefault(f"{d['category']}/{sub}", {})
                    t[mid] = t.get(mid, 0) + 1
                if d["category"] in ("nature", "quests"):
                    c = self.by_sub.setdefault(sub, {})
                    c[mid] = c.get(mid, 0) + 1
                elif d["category"] == "arc":
                    c = self.arcs.setdefault(sub, {})
                    c[mid] = c.get(mid, 0) + 1
                for a in areas_of(d.get("lootAreas")):
                    c = self.area.setdefault(a, {})
                    c[mid] = c.get(mid, 0) + 1
        self.by_norm = {norm(it["name"]): it for it in self.items}   # ArcTracker -> MetaForge by name
        for it in self.items:
            arcs = " ".join(a["arc"]["name"] for a in it.get("dropped_by") or [])
            traders = " ".join(s.get("trader_name", "") for s in it.get("sold_by") or [])
            it["_hay"] = " ".join([it["name"], it.get("item_type") or "", it.get("rarity") or "",
                                   it.get("loot_area") or "", arcs, traders]).lower()

    def focus(self, it, hints=(), pins=()):
        """What the map window needs to highlight this item. Exact spots (and
        your own spot types, `hints`, and your pins linked to it) win: with
        them, area/ARC hits are noise (a mushroom's "Nature" tag would light up
        every other plant)."""
        exact = self._merged(self._merged(self.exact(it), self.hint_spots(hints)), pin_counts(pins))
        return {"id": it["id"], "name": it["name"],
                "ids": {loc["id"] for loc in it.get("locations") or []},
                "subs": {it["id"]}, "hints": set(hints),
                "pin_ids": {p_["id"] for p_ in pins},
                "arcs": set() if exact else {a["arc"]["id"] for a in it.get("dropped_by") or []},
                "areas": set() if exact else areas_of(it.get("loot_area")),
                "maps": exact or self._merged(self.in_areas(it), self.arc_spawns(it))}

    @staticmethod
    def _merged(a, b):
        return {m: a.get(m, 0) + b.get(m, 0) for m in {*a, *b}}

    def exact(self, it):
        """{map: n} - spots that ARE this item (plants, quest pickups) or, for
        keys, the door it opens."""
        out = dict(self.by_sub.get(it["id"], {}))
        for loc in it.get("locations") or []:
            mid = self.by_marker.get(loc["id"])
            if mid:
                out[mid] = out.get(mid, 0) + 1
        return out

    def hint_spots(self, keys):
        out = {}
        for k in keys:
            for mid, n in self.types.get(k, {}).items():
                out[mid] = out.get(mid, 0) + n
        return out

    def type_name(self, key):
        cat, _, sub = key.partition("/")
        return f"{markers.cat_name(cat)} · {markers.style(cat, sub)['name']}"

    def in_areas(self, it):
        out = {}
        for a in areas_of(it.get("loot_area")):
            for mid, n in self.area.get(a, {}).items():
                out[mid] = out.get(mid, 0) + n
        return out

    def arc_spawns(self, it):
        out = {}
        for a in it.get("dropped_by") or []:
            for mid, n in self.arcs.get(a["arc"]["id"], {}).items():
                out[mid] = out.get(mid, 0) + n
        return out

    def search(self, text, cosmetics=False):
        q = text.lower().strip()
        words = q.split()
        hits = []
        for it in self.items:
            if not cosmetics and it.get("item_type") in COSMETIC:
                continue
            if not all(w in it["_hay"] for w in words):
                continue
            name = it["name"].lower()
            rank = 0 if q and name.startswith(q) else 1 if all(w in name for w in words) else 2
            hits.append((rank, it))
        hits.sort(key=lambda h: h[0])            # stable: alphabetical within a rank
        return [it for _r, it in hits]


def pin_counts(pins):
    out = {}
    for p_ in pins:
        out[p_["map"]] = out.get(p_["map"], 0) + 1
    return out


def item_pins(prefs_, item_id):
    """Your map pins linked to an item."""
    return [p_ for p_ in prefs_.get("map", {}).get("pins", []) if p_.get("item") == item_id]


_shared = None
_shared_ver = None


def _versions():
    """What the index is built from: store bumps these in _write."""
    return tuple(store.versions.get(n, 0) for n in ["mf_items"] + [f"map_{m}" for m in MAPS])


def shared_index():
    """One ItemIndex for the whole overlay, built from the cache only (never
    blocks on the network - the overlay's refresh keeps mf_items fresh).
    Rebuilt when mf_items or a map file was rewritten since it was built."""
    global _shared, _shared_ver
    ver = _versions()
    if _shared is None or ver != _shared_ver:
        _shared = load_index(offline=True)
        _shared_ver = ver
    return _shared


def load_index(offline=False):
    """Blocking (network on first run unless offline): call from a thread."""
    try:
        items = store.get("mf_items", offline=offline).data
    except store.Unavailable:
        items = store.get("mf_items", offline=True).data
    maps = {}
    for mid in MAPS:
        try:
            maps[mid] = store.get(f"map_{mid}", offline=True).data["allData"]
        except store.Unavailable:
            pass
    return ItemIndex(items, maps)


def counts(d):
    return ", ".join(f"{MAPS[m].name} {n}" for m, n in sorted(d.items(), key=lambda kv: -kv[1]) if m in MAPS)


class ItemSearch(Gtk.Window):
    def __init__(self, app=None, text="", on_close=None):
        super().__init__(title="Arc Raiders - item search")
        self.app = app
        self.on_close = on_close
        self.index = None
        self.current = None
        self.progress = None
        # size, divider and text size are remembered (prefs["item_search"])
        self.st = self._prefs().setdefault("item_search", {})
        self.set_default_size(self.st.get("w", 1000), self.st.get("h", 680))
        self.set_icon_name("system-search")
        self.set_name("arc-item-search")
        self.connect("key-press-event", self._key)
        self.connect("scroll-event", self._scroll)
        self.connect("delete-event", lambda *_: self._closed())
        self.connect("configure-event", lambda *_: self._save_later())
        self.css = Gtk.CssProvider()
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), self.css,
                                                 Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1)
        self._save_id = None

        self.paned = paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL, margin=10)
        paned.set_position(self.st.get("pane", 360))
        paned.connect("notify::position", lambda *_: self._save_later())
        self.add(paned)

        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        left.set_size_request(220, -1)
        self.entry = Gtk.SearchEntry(placeholder_text="item, type, loot area or ARC - e.g. mushroom, key, leaper")
        self.entry.set_text(text)
        self.entry.connect("search-changed", lambda *_: self._refresh())
        self.entry.connect("activate", lambda *_: self._pick_first())
        self.entry.connect("key-press-event", self._entry_key)
        left.pack_start(self.entry, False, False, 0)
        opts = Gtk.Box(spacing=4)
        self.cos_cb = Gtk.CheckButton(label="Cosmetics")
        self.cos_cb.set_tooltip_text("Also list outfits, furniture, designs and stencils")
        self.cos_cb.connect("toggled", lambda *_: self._refresh())
        opts.pack_start(self.cos_cb, False, False, 0)
        for txt, step, tip in (("A+", 1, "Bigger text (Ctrl +, Ctrl+scroll)"),
                               ("A−", -1, "Smaller text (Ctrl −)")):
            b = Gtk.Button(label=txt)
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_tooltip_text(tip)
            b.connect("clicked", lambda *_a, s=step: self._zoom(s))
            opts.pack_end(b, False, False, 0)
        left.pack_start(opts, False, False, 0)
        self.count = Gtk.Label(label="loading MetaForge items…", xalign=0)
        self.count.get_style_context().add_class("dim-label")
        left.pack_start(self.count, False, False, 0)
        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.BROWSE)
        self.list.connect("row-selected", lambda _l, row: row and self._show(row.item))
        sw.add(self.list)
        left.pack_start(sw, True, True, 0)
        paned.pack1(left, False, True)

        self.detail_sw = Gtk.ScrolledWindow(hexpand=True)
        self.detail_sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.detail = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4, margin=12)
        self.detail_sw.add(self.detail)
        paned.pack2(self.detail_sw, True, False)

        self._apply_zoom()
        threading.Thread(target=self._load, daemon=True).start()

    # ---- size / text size ----------------------------------------------------
    def _apply_zoom(self):
        z = self.st.get("zoom", 1.0)
        base = Pango.FontDescription(Gtk.Settings.get_default().props.gtk_font_name).get_size() / Pango.SCALE or 10
        self.css.load_from_data(f"#arc-item-search, #arc-item-search * {{ font-size: {base * z:.1f}pt; }}".encode())

    def _zoom(self, step):
        z = self.st.get("zoom", 1.0)
        i = min(range(len(ZOOMS)), key=lambda k: abs(ZOOMS[k] - z))
        self.st["zoom"] = 1.0 if step == 0 else ZOOMS[max(0, min(len(ZOOMS) - 1, i + step))]
        self._apply_zoom()
        self._save_prefs()

    def _scroll(self, w, ev):
        if not ev.state & Gdk.ModifierType.CONTROL_MASK:
            return False
        ok, _dx, dy = ev.get_scroll_deltas()
        d = (-1 if dy > 0 else 1) if ok and dy else \
            (1 if ev.direction == Gdk.ScrollDirection.UP else -1 if ev.direction == Gdk.ScrollDirection.DOWN else 0)
        if d:
            self._zoom(d)
        return True

    def _save_later(self):
        """Window size + divider, saved half a second after the last change."""
        if self._save_id:
            GLib.source_remove(self._save_id)
        self._save_id = GLib.timeout_add(500, self._save_geometry)
        return False

    def _save_geometry(self):
        self._save_id = None
        w, h = self.get_size()
        self.st.update(w=w, h=h, pane=self.paned.get_position())
        self._save_prefs()
        return False

    def _save_prefs(self):
        if self.app is not None:
            self.app.save_prefs()
        else:                                    # only our keys, onto a fresh copy: the
            fresh = prefs.load()                 # overlay may have saved others meanwhile
            for k in ("item_search", "item_hints"):
                if k in self._own_prefs:
                    fresh[k] = self._own_prefs[k]
            prefs.save(fresh)

    # ---- your own spot types per item (prefs["item_hints"]) ------------------
    def _prefs(self):
        if self.app is not None:
            return self.app.prefs
        if not hasattr(self, "_own_prefs"):
            self._own_prefs = prefs.load()
        return self._own_prefs

    def _hints(self, it):
        return self._prefs().setdefault("item_hints", {}).get(it["id"], [])

    def _set_hints(self, it, keys):
        h = self._prefs().setdefault("item_hints", {})
        if keys:
            h[it["id"]] = keys
        else:
            h.pop(it["id"], None)
        self._save_prefs()
        if self.app is not None:
            mp = self.app.map_panel
            if mp.item_focus and mp.item_focus["id"] == it["id"]:
                mp.show_item(self.index.focus(it, keys))
        self._show(it)

    # ---- data ---------------------------------------------------------------
    def _load(self):
        # Show the cached index at once (shared with the panels, no second build);
        # only when there is no cache at all do we wait for the network.
        try:
            idx = shared_index()
            cached = True
        except Exception:
            cached = False
            try:
                idx = load_index()
            except Exception as e:
                GLib.idle_add(self.count.set_text, f"MetaForge items unavailable: {e}")
                return
        try:
            data = self.app.data if self.app and self.app.data else Data(offline=True)
            prog = (data, data.needed(), data.stash)
        except Exception:
            prog = None                          # no ArcTracker keys/cache: just skip progress
        GLib.idle_add(self._loaded, idx, prog)
        if not cached:
            return
        # Refresh in the background when the cache is old, then swap the index in.
        at, max_age = store.cache_info("mf_items")
        if at is not None and time.time() - at < max_age:
            return
        try:
            store.get("mf_items")
            fresh = shared_index()
        except Exception:
            return                               # offline: the cached copy stays
        if fresh is not idx:
            GLib.idle_add(self._loaded, fresh, prog)

    def _loaded(self, idx, prog):
        self.index, self.progress = idx, prog
        self._refresh()
        return False

    # ---- list ---------------------------------------------------------------
    def _refresh(self):
        if self.index is None:
            return
        for c in self.list.get_children():
            self.list.remove(c)
        hits = self.index.search(self.entry.get_text(), self.cos_cb.get_active())
        for it in hits[:ROW_LIMIT]:
            row = Gtk.ListBoxRow()
            row.item = it
            v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, margin=5)
            title = Gtk.Label(xalign=0)
            col = RARITY.get(it.get("rarity"), "#b8bcc4")
            title.set_markup(f'<b><span foreground="{col}">{GLib.markup_escape_text(it["name"])}</span></b>')
            v.pack_start(title, False, False, 0)
            sub = " · ".join(dict.fromkeys(x for x in (it.get("item_type"), it.get("loot_area")) if x))
            if sub:
                s = Gtk.Label(label=sub, xalign=0)
                s.get_style_context().add_class("dim-label")
                v.pack_start(s, False, False, 0)
            row.add(v)
            self.list.add(row)
        more = f" (showing {ROW_LIMIT})" if len(hits) > ROW_LIMIT else ""
        self.count.set_text(f"{len(hits)} item{'s' if len(hits) != 1 else ''}{more}  ·  ↓ / Enter = select")
        self.list.show_all()
        first = self.list.get_row_at_index(0)
        if first is not None and (self.current is None or self.current not in hits[:ROW_LIMIT]):
            self.list.select_row(first)
        elif first is None:
            self._clear_detail()

    def _pick_first(self):
        row = self.list.get_selected_row() or self.list.get_row_at_index(0)
        if row is not None:
            self.list.select_row(row)
            row.grab_focus()

    def _entry_key(self, w, ev):
        if ev.keyval == Gdk.KEY_Down:
            self._pick_first()
            return True
        return False

    # ---- detail -------------------------------------------------------------
    def _clear_detail(self):
        for c in self.detail.get_children():
            self.detail.remove(c)

    def _add(self, markup=None, text=None, dim=False, top=0):
        lb = Gtk.Label(xalign=0, wrap=True, selectable=True, max_width_chars=80, margin_top=top)
        lb.set_line_wrap(True)
        if markup is not None:
            lb.set_markup(markup)
        else:
            lb.set_text(text)
        if dim:
            lb.get_style_context().add_class("dim-label")
        self.detail.pack_start(lb, False, False, 0)
        return lb

    def _head(self, text):
        return self._add(f"<b>{GLib.markup_escape_text(text.upper())}</b>", top=10)

    def _show(self, it):
        self.current = it
        self._clear_detail()
        e = GLib.markup_escape_text
        col = RARITY.get(it.get("rarity"), "#b8bcc4")

        top = Gtk.Box(spacing=10)
        self.icon = Gtk.Image()
        self.icon.set_size_request(64, 64)
        top.pack_start(self.icon, False, False, 0)
        t = Gtk.Label(xalign=0, wrap=True)
        t.set_markup(f'<span size="x-large" foreground="{col}"><b>{e(it["name"])}</b></span>\n'
                     f'{e(" · ".join(x for x in (it.get("rarity"), it.get("item_type")) if x))}')
        top.pack_start(t, True, True, 0)
        self.detail.pack_start(top, False, False, 0)
        self._icon(it.get("icon"))

        stats = it.get("stat_block") or {}
        facts = [f"sell {it['value']:,}" if it.get("value") else None,
                 f"{stats['weight']} kg" if stats.get("weight") else None,
                 f"stack {stats['stackSize']}" if stats.get("stackSize") else None]
        if any(facts):
            self._add(text="  ·  ".join(f for f in facts if f), dim=True)

        hints = self._hints(it)
        mypins = item_pins(self._prefs(), it["id"])
        focus = self.index.focus(it, hints, mypins)
        btns = Gtk.Box(spacing=6, margin_top=6)
        if self.app is not None:
            b = Gtk.Button(label="Show on map")
            if focus["maps"]:
                b.set_tooltip_text("Add its spots to the map window, gold-ringed (and to Arc's own map with Alt+O)")
            else:
                b.set_sensitive(False)
                b.set_tooltip_text("No map spots for this item - add a spot type under YOUR SPOTS, "
                                   "or right-click the map to drop a pin for it")
            b.connect("clicked", lambda *_: self.app.map_panel.show_item(focus))
            btns.pack_start(b, False, False, 0)
        link = Gtk.LinkButton.new_with_label(MF_ITEM_URL.format(it["id"]), "MetaForge page")
        btns.pack_start(link, False, False, 0)
        self.detail.pack_start(btns, False, False, 0)

        # ---- where to find
        self._head("Where to find")
        idx = self.index
        exact, areas, arcs = idx.exact(it), idx.in_areas(it), idx.arc_spawns(it)
        if it.get("loot_area"):
            self._add(f"<b>Loot area:</b> {e(it['loot_area'])}")
        if exact:
            what = "Door it opens" if it.get("item_type") == "Key" else "Exact spots"
            self._add(f"<b>{what}:</b> {e(counts(exact))}")
        if mypins:
            names = ", ".join(p_["name"] for p_ in mypins[:4] if p_.get("name")) 
            self._add(f"<b>Your pins:</b> {e(counts(pin_counts(mypins)))}" + (f"  <i>{e(names)}</i>" if names else ""))
        if areas and not exact:                  # with exact spots the area tag is noise
            self._add(f"<b>Containers tagged {e(it['loot_area'])}:</b> {e(counts(areas))}")
            self._add(text="(only some containers carry a loot-area tag on MetaForge, so this undercounts)",
                      dim=True)
        drops = it.get("dropped_by") or []
        if drops:
            self._add("<b>Dropped by:</b> " + e(", ".join(a["arc"]["name"] for a in drops)))
            if arcs:
                self._add(text=f"spawns: {counts(arcs)}", dim=True)
        sold = it.get("sold_by") or []
        if sold:
            self._add("<b>Sold by:</b> " + e(", ".join(
                f"{s.get('trader_name')}" + (f" ({s['price']:,})" if s.get("price") else "") for s in sold)))
        if not (it.get("loot_area") or exact or drops or sold or mypins):
            self._add(text="MetaForge lists no location for this item.", dim=True)
        self._your_spots(it, hints)
        guide = strip_html(it.get("article"))
        if guide:
            self._head("Guide")
            self._add(text=guide)

        # ---- your progress (ArcTracker)
        if self.progress:
            data, needed, stash = self.progress
            at = data.names.get(norm(it["name"]))
            if at:
                need = needed.get(at, [])
                have = stash.get(at, 0)
                self._head("You")
                if need:
                    total = sum(n.qty for n in need)
                    short = f", short {total - have}" if total > have else " - covered"
                    self._add(f"<b>Needed {total}</b>, in stash {have}{short}")
                    for n in sorted(need, key=lambda n: not n.now):
                        self._add(text=f"   {n.qty} × {n.kind}: {n.source}" + ("   ← now" if n.now else ""),
                                  dim=not n.now)
                else:
                    self._add(text=f"In stash {have} · not needed for any quest, hideout level or project")

        # ---- crafting / recycling
        def qty_list(rows, key):
            return ", ".join(f"{r.get('quantity', 1)}× {r[key]['name']}" for r in rows if r.get(key))
        for title, rows, key in (("Crafted from", it.get("components"), "component"),
                                 ("Recycles into", it.get("recycle_components"), "component"),
                                 ("Recycled from", it.get("recycle_from"), "item"),
                                 ("Used to make", it.get("used_in"), "item")):
            if rows:
                self._head(title)
                self._add(text=qty_list(rows, key))
        self.detail.show_all()
        self.detail_sw.get_vadjustment().set_value(0)

    def _your_spots(self, it, hints):
        """Spot types you know this item comes from (MetaForge doesn't say),
        e.g. Insulation Roll -> Emergency Shelter. Shown on the map like exact spots."""
        e = GLib.markup_escape_text
        self._head("Your spots")
        for k in hints:
            row = Gtk.Box(spacing=6)
            lb = Gtk.Label(xalign=0, wrap=True)
            lb.set_markup(f"<b>{e(self.index.type_name(k))}</b>  "
                          f"<span alpha='60%'>{e(counts(self.index.types.get(k, {})) or 'no markers')}</span>")
            row.pack_start(lb, False, False, 0)
            x = Gtk.Button(label="✕")
            x.set_relief(Gtk.ReliefStyle.NONE)
            x.set_tooltip_text("Remove")
            x.connect("clicked", lambda *_a, k=k: self._set_hints(it, [h for h in hints if h != k]))
            row.pack_start(x, False, False, 0)
            self.detail.pack_start(row, False, False, 0)
        b = Gtk.Button(label="Add a spot type…", halign=Gtk.Align.START)
        b.set_tooltip_text("Pick, map by map, the marker type this item drops from - "
                           "it is then shown with the item")
        b.connect("clicked", lambda btn: self._spot_picker(it, hints, btn).popup())
        self.detail.pack_start(b, False, False, 0)
        if not hints:
            self._add(text="Know where it drops (e.g. a container or shelter)? Add that marker type.", dim=True)

    def _spot_picker(self, it, hints, relative):
        """Map -> category -> marker type, with counts and a filter. Replaces a
        flat dropdown of every type (GTK's menu-style combo also opened with a
        big blank gap above the list when nothing was selected)."""
        pop = Gtk.Popover(relative_to=relative, position=Gtk.PositionType.BOTTOM)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=8)
        pop.add(box)
        find = Gtk.SearchEntry(placeholder_text="filter - e.g. shelter, cache, locker")
        box.pack_start(find, False, False, 0)

        # label, key ("" for map/category rows), count text, badge, already added
        store_ = Gtk.TreeStore(str, str, str, GdkPixbuf.Pixbuf, bool)
        idx = self.index
        cur_map = self.app.map_panel.mid if self.app is not None else None
        for mid, m in MAPS.items():
            by_cat = {}
            for k, per in idx.types.items():
                if per.get(mid):
                    by_cat.setdefault(k.partition("/")[0], []).append((k, per[mid]))
            if not by_cat:
                continue
            total = sum(n for v in by_cat.values() for _k, n in v)
            mrow = store_.append(None, [m.name, "", f"{total:,}", None, False])
            for cat in sorted(by_cat, key=markers.cat_name):
                rows_ = sorted(by_cat[cat], key=lambda kn: markers.style(*kn[0].split("/", 1))["name"])
                crow = store_.append(mrow, [markers.cat_name(cat), "", f"{sum(n for _k, n in rows_):,}",
                                            None, False])
                for k, n in rows_:
                    c, sub = k.split("/", 1)
                    try:
                        pb = GdkPixbuf.Pixbuf.new_from_file_at_size(markers.badge_png(c, sub, 18), 18, 18)
                    except Exception:
                        pb = None
                    added = k in hints
                    store_.append(crow, [markers.style(c, sub)["name"] + ("  ✓ added" if added else ""),
                                         k, f"{n:,}", pb, added])

        def matches(model, it_, q):
            if q in model[it_][0].lower():
                return True
            child = model.iter_children(it_)
            while child is not None:
                if matches(model, child, q):
                    return True
                child = model.iter_next(child)
            return False

        def visible(model, it_, _data):
            q = find.get_text().lower().strip()
            if not q:
                return True
            # a row shows if it, an ancestor or a descendant matches
            p_ = it_
            while p_ is not None:
                if q in model[p_][0].lower():
                    return True
                p_ = model.iter_parent(p_)
            return matches(model, it_, q)

        filt = store_.filter_new()
        filt.set_visible_func(visible)
        tv = Gtk.TreeView(model=filt, headers_visible=False, activate_on_single_click=True,
                          enable_search=False)
        col = Gtk.TreeViewColumn()
        pr = Gtk.CellRendererPixbuf()
        col.pack_start(pr, False)
        col.add_attribute(pr, "pixbuf", 3)
        tr = Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.END)
        col.pack_start(tr, True)
        col.add_attribute(tr, "text", 0)
        col.set_expand(True)
        tv.append_column(col)
        cr = Gtk.CellRendererText(xalign=1.0)
        cr.set_property("foreground", "#8a8f98")
        tv.append_column(Gtk.TreeViewColumn("", cr, text=2))

        def activated(view, path, _col):
            row = filt[path]
            if row[1] and not row[4]:
                pop.popdown()
                self._set_hints(it, hints + [row[1]])
            elif not row[1]:
                (view.collapse_row if view.row_expanded(path) else view.expand_row)(path, False)
        tv.connect("row-activated", activated)

        def refilter(*_):
            filt.refilter()
            if find.get_text().strip():
                tv.expand_all()
        find.connect("search-changed", refilter)

        def opened(*_):
            find.set_text("")
            tv.collapse_all()
            # open the map the window is showing (or the first one)
            it_ = filt.get_iter_first()
            while it_ is not None:
                if cur_map is None or filt[it_][0] == MAPS[cur_map].name:
                    tv.expand_row(filt.get_path(it_), False)
                    break
                it_ = filt.iter_next(it_)
            find.grab_focus()
        pop.connect("show", opened)

        sw = Gtk.ScrolledWindow()
        sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        sw.set_size_request(380, 420)
        sw.add(tv)
        box.pack_start(sw, True, True, 0)
        hint = Gtk.Label(label="click a map or category to open it, click a type to add it", xalign=0)
        hint.get_style_context().add_class("dim-label")
        box.pack_start(hint, False, False, 0)
        box.show_all()
        return pop

    def _icon(self, url):
        def set_icon(path, want):
            if path and self.current is want:
                try:
                    self.icon.set_from_pixbuf(GdkPixbuf.Pixbuf.new_from_file_at_size(path, 64, 64))
                except GLib.Error:
                    pass
            return False
        want = self.current
        path = icons.cached(url, 64)
        if path:
            set_icon(path, want)
        elif url:
            threading.Thread(target=lambda: GLib.idle_add(set_icon, icons.fetch(url, 64), want),
                             daemon=True).start()

    # ---- window -------------------------------------------------------------
    def set_query(self, text):
        if text:
            self.entry.set_text(text)
        self.entry.grab_focus()

    def _key(self, w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self._closed()
            self.destroy()
            return True
        if ev.state & Gdk.ModifierType.CONTROL_MASK:
            step = {Gdk.KEY_plus: 1, Gdk.KEY_equal: 1, Gdk.KEY_KP_Add: 1,
                    Gdk.KEY_minus: -1, Gdk.KEY_KP_Subtract: -1, Gdk.KEY_0: 0, Gdk.KEY_KP_0: 0}.get(ev.keyval)
            if step is not None:
                self._zoom(step)
                return True
        return False

    def _closed(self):
        if self._save_id:
            GLib.source_remove(self._save_id)
        self._save_geometry()
        Gtk.StyleContext.remove_provider_for_screen(Gdk.Screen.get_default(), self.css)
        if self.on_close:
            self.on_close()
        return False


def run_standalone(text=""):
    """`arc-overlay --items` with no overlay running (Arc closed)."""
    win = ItemSearch(None, text, on_close=Gtk.main_quit)
    win.connect("destroy", lambda *_: Gtk.main_quit())
    win.show_all()
    win.set_query(text)
    Gtk.main()
    return 0

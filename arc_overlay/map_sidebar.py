"""Sidebar of the map window: filters, presets, quest list, pins and routes
section. Methods are mixed into map_panel.MapPanel; they use its attributes
(self.p, self.raw, self.side_box ...)."""
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from . import markers, pins
from .maps import MAPS
from .model import rows
from .overlay import button, label

CAT_ORDER = ["locations", "containers", "arc", "nature", "quests", "events"]   # MetaForge's order


class SidebarMixin:
    # ---- sidebar ------------------------------------------------------------
    def _toggle_side(self, btn):
        if self._syncing:
            return
        self.p["sidebar"] = btn.get_active()
        self.app.save_prefs()
        self.side.set_visible(btn.get_active())
        self.resize(1, 1)

    def _build_side(self):
        self._building = True
        for c in self.side_box.get_children():
            self.side_box.remove(c)
        box = self.side_box

        exp = Gtk.Expander(expanded=not self.p.get("pins_collapsed", False))
        exp.connect("notify::expanded", lambda e, _p: (self.p.update(pins_collapsed=not e.get_expanded()),
                                                       self.app.save_prefs()))
        exp.set_label_widget(label("MY PINS & ROUTES", "arc-head"))
        exp.add(self._pins_section())
        box.pack_start(exp, False, False, 0)

        box.pack_start(label("PRESETS", "arc-head", margin_top=6), False, False, 0)
        flow = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3)
        for name in self.p["presets"]:
            b = button(name, "Apply preset (right-click a custom one to delete it)",
                       lambda w, n=name: self._apply_preset(n))
            b.connect("button-press-event", lambda w, ev, n=name: self._preset_menu(ev, n))
            flow.add(b)
        flow.add(button("+ save", "Save the current filters as a new preset", lambda *_: self._save_preset()))
        box.pack_start(flow, False, False, 0)

        self.ev_cb = ev = Gtk.CheckButton(label="Show event spawns even when\nthe event isn't live")
        ev.set_tooltip_text("Event-only markers (e.g. Hurricane caches, Cold Snap snow piles) are hidden unless that event is "
                            "running on this map. Tick to see them all; they draw as hollow rings.")
        ev.set_active(self.p.get("all_events", False))
        ev.connect("toggled", lambda w: None if self._building else self._set("all_events", w.get_active()))
        box.pack_start(ev, False, False, 0)

        fm = Gtk.CheckButton(label="Centre on me when Arc's\nmap shows where I am")
        fm.set_tooltip_text("Each time you open the map in game (M), this window marks where your "
                            "arrow was (YOU · N min ago). Ticked, it also moves the view there. "
                            "Not live: it only updates while Arc's map is open.")
        fm.set_active(self.p.get("follow_me", False))
        fm.connect("toggled", lambda w: None if self._building else self._set("follow_me", w.get_active()))
        box.pack_start(fm, False, False, 0)

        ht = Gtk.CheckButton(label="Mark the closest caches\nduring a Hurricane")
        ht.set_tooltip_text("When Arc's map (M) lists a Hurricane for your raid and Hurricane caches are "
                            "ticked below, marks the 3 closest to you, here and on Arc's map, with a line "
                            "to the nearest. Straight-line distance, and it can't tell if one is looted.")
        ht.set_active(self.p.get("hurricane_targets", True))
        ht.connect("toggled", lambda w: None if self._building else self._set("hurricane_targets", w.get_active()))
        box.pack_start(ht, False, False, 0)

        cs = Gtk.CheckButton(label="Snow piles during a Cold Snap\n(closest marked)")
        cs.set_tooltip_text("Snow piles only give Snowballs (for weekly trials and the odd project), so "
                            "they are off unless this is ticked. Ticked: when Arc's map (M) lists a Cold "
                            "Snap for your raid, shows the snow piles and marks the 3 closest to you, "
                            "here and on Arc's map. The Snow Pile filter below still shows them on its own.")
        cs.set_active(self.p.get("cold_snap_targets", False))
        cs.connect("toggled", lambda w: None if self._building else self._set("cold_snap_targets", w.get_active()))
        box.pack_start(cs, False, False, 0)

        xt = Gtk.CheckButton(label="Mark the nearest exits")
        xt.set_tooltip_text("Each time you open Arc's map (M), rings the 2 extraction points and the raider "
                            "hatch nearest to you in green, here and on Arc's map, with a line to the "
                            "nearest. Straight-line distance; it can't tell which exits are already shut, "
                            "and the hatch needs a key. Works whether or not exits are ticked below.")
        xt.set_active(self.p.get("exit_targets", True))
        xt.connect("toggled", lambda w: None if self._building else self._set("exit_targets", w.get_active()))
        box.pack_start(xt, False, False, 0)

        rc = Gtk.CheckButton(label="Raid clock")
        rc.set_tooltip_text("Shows the raid's countdown at the top of this map. It is read off Arc's map "
                            "each time you open it (M) and counted down here in between. It keeps "
                            "counting if you leave the raid early: there is nothing to tell it you left.")
        rc.set_active(self.p.get("raid_clock", True))
        rc.connect("toggled", lambda w: None if self._building else self._set("raid_clock", w.get_active()))
        box.pack_start(rc, False, False, 0)

        counts = {}
        for d in self.raw:
            counts.setdefault(d["category"], {}).setdefault(d["subcategory"], 0)
            counts[d["category"]][d["subcategory"]] += 1
        counts.setdefault("quests", {})                # quest list shows even if this map has none
        cats = [c for c in CAT_ORDER if c in counts] + sorted(set(counts) - set(CAT_ORDER))
        self.cat_cbs, self.sub_cbs = {}, {}
        expanded = self.p.setdefault("expanded", [])
        for cat in cats:
            subs = counts[cat]
            order = markers.sub_order(cat)                 # MetaForge's order, then any extras
            subs_sorted = [x for x in order if x in subs] + sorted(set(subs) - set(order))
            exp = Gtk.Expander(expanded=cat in expanded, margin_top=4)
            exp.connect("notify::expanded", lambda e, _p, c=cat: self._expanded(c, e.get_expanded()))
            head_sub = "x" if cat == "quests" else subs_sorted[0] if subs_sorted else "x"
            cb, cnt = self._row(cat, head_sub, markers.cat_name(cat), bold=True)
            cb.connect("toggled", lambda w, c=cat: self._toggle_cat(c, w.get_active()))
            self.cat_cbs[cat] = (cb, list(subs), cnt)
            exp.set_label_widget(cb)
            inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, margin_start=22, spacing=1)
            if cat == "quests":
                inner.pack_start(self.q_cb_inner(), False, False, 2)
            else:
                for sub in subs_sorted:
                    sc, scnt = self._row(cat, sub, markers.style(cat, sub)["name"])
                    sc.connect("toggled", lambda w, c=cat, s_=sub: self._toggle_sub(c, s_, w.get_active()))
                    self.sub_cbs[(cat, sub)] = (sc, scnt)
                    inner.pack_start(sc, False, False, 0)
            exp.add(inner)
            box.pack_start(exp, False, False, 0)
        box.show_all()
        self.side.set_visible(self.p.get("sidebar", True))
        self._building = False
        self._sync_side()

    def _row(self, cat, sub, text, bold=False):
        """A filter row: checkbox + MetaForge badge + name + count."""
        cb = Gtk.CheckButton()
        row = Gtk.Box(spacing=6)
        row.pack_start(Gtk.Image.new_from_file(markers.badge_png(cat, sub, 20 if bold else 18)), False, False, 0)
        name = label(text)
        if bold:
            name.set_markup(f"<b>{GLib.markup_escape_text(text)}</b>")
        row.pack_start(name, False, False, 0)
        cnt = label("", "arc-dim")
        row.pack_start(cnt, False, False, 0)
        cb.add(row)
        return cb, cnt

    def q_cb_inner(self):
        """Quests section: search button + YOUR list (quests added from search).
        Click a listed quest to show/hide its spots; x removes it from the list."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        self.q_cb = q = Gtk.CheckButton(label="Only quests I'm on")
        q.set_tooltip_text("For untracked quest spots: unlocked and not completed, from your ArcTracker progress")
        q.set_active(self.p.get("quests_mine", True))
        q.connect("toggled", lambda w: None if self._building else self._set("quests_mine", w.get_active()))
        box.pack_start(q, False, False, 0)
        sb = Gtk.Button(label="🔍  Search quests…")
        sb.set_tooltip_text("Search every quest by name, objective, trader or map, and add it to your list")
        sb.connect("clicked", lambda *_: self.open_search())
        box.pack_start(sb, False, False, 4)

        mine = self._my_list()
        if not mine:
            box.pack_start(label("Your list is empty - search for a quest you're doing and click it.",
                                 "arc-dim", wrap=True, max_width_chars=30), False, False, 2)
            return box
        box.pack_start(label("MY QUESTS", "arc-head", margin_top=4), False, False, 0)
        box.pack_start(label("click one to show / hide its spots", "arc-dim", wrap=True, max_width_chars=26), False, False, 0)
        tracked = set(self.p.get("tracked", []))
        for q_ in mine:
            on = q_["slug"] in tracked
            maps = ", ".join(f"{MAPS[mid].name} {n}" for mid, n in q_["maps"].items()) or "no map spots"
            line = Gtk.Box(spacing=0)
            b = Gtk.ToggleButton()
            b.get_style_context().add_class("arc-btn")
            b.set_relief(Gtk.ReliefStyle.NONE)
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            title = label(("★ " if on else "☆ ") + q_["name"], wrap=True, max_width_chars=19)
            if on:
                title.set_markup(f'<b><span foreground="#f2c14e">★ {GLib.markup_escape_text(q_["name"])}</span></b>')
            row.pack_start(title, False, False, 0)
            row.pack_start(label(f'{q_["trader"]} · {maps}', "arc-dim", wrap=True, max_width_chars=21), False, False, 0)
            if on:
                for o in q_["objectives"]:
                    row.pack_start(label("• " + o, wrap=True, max_width_chars=20, margin_start=6), False, False, 0)
            b.add(row)
            b.set_active(on)
            b.set_tooltip_text("Hide its spots" if on else "Show its spots on this map and on Arc's map")
            b.connect("toggled", lambda w, slug=q_["slug"]: None if self._building else self._track(slug))
            line.pack_start(b, True, True, 0)
            x = button("✕", "Remove from my list", lambda w, slug=q_["slug"]: self.remove_quest(slug))
            x.set_valign(Gtk.Align.START)
            line.pack_start(x, False, False, 0)
            box.pack_start(line, False, False, 0)
        return box

    def _my_list(self):
        """Quests on your list, minus any ArcTracker now shows completed (they
        drop off - and stop being tracked - automatically)."""
        slugs = list(self.p.get("quest_list", []))
        if not slugs:
            return []
        try:
            d = self.app.data
            done = {q["id"] for q in d._get("my_quests")["quests"] if q["completed"]}
            ref = {q.get("slug"): q for q in rows(d._get("quests")["quests"])}
        except Exception:
            return []
        from .model import en
        finished = [sl for sl in slugs if sl in ref and ref[sl]["id"] in done]
        if finished:
            self.p["quest_list"] = [sl for sl in slugs if sl not in finished]
            self.p["tracked"] = [sl for sl in self.p.get("tracked", []) if sl not in finished]
            self.app.save_prefs()
            GLib.idle_add(lambda: (self.rebuild(), False)[1])
        return [{"slug": sl, "name": en(ref[sl]["name"]), "trader": ref[sl].get("trader", ""),
                 "objectives": [en(o) for o in ref[sl].get("objectives", [])],
                 "maps": self.quest_maps.get(sl, {})}
                for sl in self.p.get("quest_list", []) if sl in ref]

    def add_quest(self, slug):
        """From search: put it on your list and show its spots."""
        lst = self.p.setdefault("quest_list", [])
        if slug not in lst:
            lst.append(slug)
        self.app.save_prefs()
        if slug not in self.p.get("tracked", []):
            self._track(slug)                       # tracks, jumps to its map, rebuilds the list
        else:
            self._build_side()

    def remove_quest(self, slug):
        self.p["quest_list"] = [s_ for s_ in self.p.get("quest_list", []) if s_ != slug]
        self.p["tracked"] = [s_ for s_ in self.p.get("tracked", []) if s_ != slug]
        self.app.save_prefs()
        self.rebuild()
        GLib.idle_add(lambda: (self._build_side(), False)[1])   # not inside the button's own handler

    def open_search(self):
        from .quest_search import QuestSearch
        if getattr(self, "search_win", None) is None:
            self.search_win = QuestSearch(self)
            self.app.add_window(self.search_win)
            # Beside the map window, never on it: the overlay panels are
            # override-redirect and always stack above normal windows.
            x, y = self.get_position()
            w, _h = self.get_size()
            g = Gdk.Display.get_default().get_monitor_at_point(x + w // 2, y + 10).get_geometry()
            left, right = x - g.x, g.x + g.width - (x + w)
            sx = x - 470 if left >= right else x + w + 10
            self.search_win.move(max(g.x, min(sx, g.x + g.width - 460)), max(g.y, y))
        self.search_win.show_all()
        self.search_win.present()
        self.search_win.entry.grab_focus()

    def _track(self, slug):
        tracked = set(self.p.get("tracked", []))
        if slug in tracked:
            tracked.discard(slug)
            self.p["tracked"] = sorted(tracked)
            self.app.save_prefs()
            self.rebuild()
            self._build_side()
            return
        tracked.add(slug)
        self.p["tracked"] = sorted(tracked)
        self.app.save_prefs()
        maps = self.quest_maps.get(slug, {})
        if maps and self.mid not in maps:          # its spots are on another map: go there
            self.load_map(next(iter(maps)))
        self.rebuild()
        self._build_side()
        self._fit_to([d for d in self.shown if d.get("tracked") and d.get("quest") == slug])

    def _pins_section(self):
        """Sidebar: MY PINS (this map) + ROUTES (this map)."""
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        mine = pins.pins(self.p, self.mid)
        cb = Gtk.CheckButton(label=f"Show my pins ({len(mine)} here)")
        cb.set_active(self.p.get("show_pins", True))
        cb.connect("toggled", lambda w: None if self._building else self._set("show_pins", w.get_active()))
        box.pack_start(cb, False, False, 0)
        if not mine and not pins.routes(self.p, self.mid):
            box.pack_start(label("Right-click the map to drop a pin or start a loot route.",
                                 "arc-dim", wrap=True, max_width_chars=28), False, False, 2)
        for pin in sorted(mine, key=lambda x: x.get("name", "").lower()):
            line = Gtk.Box(spacing=0)
            txt = pin.get("name") or "My pin"
            b = button(txt + (f"  · {pin['item_name']}" if pin.get("item_name") else ""),
                       pin.get("note") or "Show it", lambda w, pid=pin["id"]: self.frame_pin(pid))
            b.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            b.get_child().set_xalign(0)
            line.pack_start(b, True, True, 0)
            line.pack_start(button("✎", "Edit", lambda w, pid=pin["id"]: self.edit_pin(pid)), False, False, 0)
            box.pack_start(line, False, False, 0)

        box.pack_start(label("ROUTES", "arc-head", margin_top=6), False, False, 0)
        shown = self.p.setdefault("route_on", {}).get(self.mid)
        for r in pins.routes(self.p, self.mid):
            on = r["id"] == shown
            line = Gtk.Box(spacing=0)
            t = button(("● " if on else "○ ") + f"{r['name']}  ({len(r['stops'])})",
                       "Hide this route" if on else "Show this route here and on Arc's map",
                       lambda w, rid=r["id"]: self.show_route(rid))
            t.get_child().set_ellipsize(Pango.EllipsizeMode.END)
            t.get_child().set_xalign(0)
            line.pack_start(t, True, True, 0)
            line.pack_start(button("✎", "Rename", lambda w, rid=r["id"]: self.rename_route(rid)), False, False, 0)
            line.pack_start(button("🗑", "Delete route", lambda w, rid=r["id"]: self.delete_route(rid)),
                            False, False, 0)
            box.pack_start(line, False, False, 0)
            if on:
                pts = pins.stop_points(self.p, r)
                if not pts:
                    box.pack_start(label("right-click pins or markers to add stops", "arc-dim",
                                         wrap=True, max_width_chars=26, margin_start=14), False, False, 0)
                for i, (_lat, _lng, lab, s_) in enumerate(pts):
                    sl = Gtk.Box(spacing=0, margin_start=14)
                    sl.pack_start(label(f"{i + 1}. {lab}", ellipsize=Pango.EllipsizeMode.END,
                                        max_width_chars=18), True, True, 0)
                    idx = r["stops"].index(s_)
                    sl.pack_start(button("↑", "Earlier", lambda w, rid=r["id"], k=idx: self.move_stop(rid, k, -1)),
                                  False, False, 0)
                    sl.pack_start(button("↓", "Later", lambda w, rid=r["id"], k=idx: self.move_stop(rid, k, 1)),
                                  False, False, 0)
                    sl.pack_start(button("✕", "Remove stop", lambda w, rid=r["id"], st=s_: self.remove_stop(rid, st)),
                                  False, False, 0)
                    box.pack_start(sl, False, False, 0)
        box.pack_start(button("+ new route", "Start an empty route on this map (add stops by right-clicking)",
                              lambda *_: self.new_route()), False, False, 2)
        return box

    def _sync_side(self):
        """Update check states in place - rebuilding the widgets would collapse
        every open section and lose the scroll position."""
        if not hasattr(self, "cat_cbs") or self._building:
            return
        self._building = True
        for cat, (cb, subs, cnt) in self.cat_cbs.items():
            on = [s for s in subs if self._enabled(cat, s)]
            cb.set_active(bool(on))
            cb.set_inconsistent(0 < len(on) < len(subs))
            a = sum(self.avail.get((cat, s), 0) for s in subs)
            t = sum(self.total.get((cat, s), 0) for s in subs)
            cnt.set_text(f"{a}" if a == t else f"{a} of {t}")
        for (cat, sub), (sc, cnt) in self.sub_cbs.items():
            sc.set_active(self._enabled(cat, sub))
            self._count_label(sc, cnt, cat, sub)
        if hasattr(self, "q_cb"):
            self.q_cb.set_active(self.p.get("quests_mine", True))
        self.ev_cb.set_active(self.p.get("all_events", False))
        self._building = False

    def _count_label(self, sc, cnt, cat, sub):
        a, t = self.avail.get((cat, sub), 0), self.total.get((cat, sub), 0)
        cnt.set_text(f"{a}" if a == t else f"{a} of {t}")
        sc.set_tooltip_text(None if a == t else f"{t - a} more only spawn during an event that isn't live now")

    def _expanded(self, cat, open_):
        ex = set(self.p.setdefault("expanded", []))
        ex.add(cat) if open_ else ex.discard(cat)
        self.p["expanded"] = sorted(ex)
        self.app.save_prefs()

    def _set(self, key, value):
        self.p[key] = value
        self.app.save_prefs()
        self.rebuild()

    def _toggle_cat(self, cat, on):
        if self._building:
            return
        f = [x for x in self.p["filters"] if not x.startswith(cat + "/")]
        if on:
            f.append(f"{cat}/*")
        self._set("filters", f)

    def _toggle_sub(self, cat, sub, on):
        if self._building:
            return
        f = set(self.p["filters"])
        if f"{cat}/*" in f:                         # expand the wildcard before removing one
            f.discard(f"{cat}/*")
            f |= {f"{cat}/{s}" for s in {d["subcategory"] for d in self.raw if d["category"] == cat}}
        f.add(f"{cat}/{sub}") if on else f.discard(f"{cat}/{sub}")
        self._set("filters", sorted(f))

    def _apply_preset(self, name):
        self._set("filters", list(self.p["presets"][name]))

    def _save_preset(self):
        n = 1
        while f"Custom {n}" in self.p["presets"]:
            n += 1
        self.p["presets"][f"Custom {n}"] = list(self.p["filters"])
        self.app.save_prefs()
        self._build_side()

    def _preset_menu(self, ev, name):
        if ev.button == 3 and name.startswith("Custom"):
            del self.p["presets"][name]
            self.app.save_prefs()
            GLib.idle_add(lambda: (self._build_side(), False)[1])
            return True
        return False

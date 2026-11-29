"""The needed-items panel: what open quests/hideout/projects still need, and
blueprints not yet learned. Built from ArcTracker progress (as last synced by
ARC Tracker Link)."""
import math
import time
from datetime import datetime

from gi.repository import GLib, Gtk

from . import icons, overlay
from .model import dur, norm
from .overlay import button, hide_tip, label

STALE_S = 30 * 60          # ArcTracker data older than this: the ⟳ button turns red

ICON = 24
MAX_HEIGHT = 560


class NeededPanel(overlay.Panel):
    def __init__(self, app):
        super().__init__("needed", app.prefs["panels"]["needed"], app.save_prefs)
        self.app = app
        p = app.prefs["needed"]

        # Built before the header: restoring toggle states below fires rebuild().
        self.grid = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.foot = label("", "arc-dim", wrap=True, max_width_chars=50)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        self.add(outer)
        self.set_size_request(400, -1)

        head = Gtk.Box(spacing=2)
        head.pack_start(label("NEEDED", "arc-title"), False, False, 6)
        self.tab_items = button("Items", "What your quests, hideout and projects still need",
                                lambda b: self._tab(b, "items"), toggle=True)
        self.tab_bps = button("Blueprints", "Blueprints you haven't learned",
                              lambda b: self._tab(b, "blueprints"), toggle=True)
        self.tab_map = button("Map", "Shopping list: what you still need that drops on the map "
                              "picked in the map window, and where", lambda b: self._tab(b, "map"), toggle=True)
        self.tab_stash = button("Stash", "Stash cleanup: what to sell or recycle, what is spare, "
                                "and what your quests, hideout and projects still need",
                                lambda b: self._tab(b, "stash"), toggle=True)
        head.pack_start(self.tab_items, False, False, 0)
        head.pack_start(self.tab_bps, False, False, 0)
        head.pack_start(self.tab_map, False, False, 0)
        head.pack_start(self.tab_stash, False, False, 0)
        self.hide_btn = button("✕", hide_tip(app.prefs["hotkeys"]["needed"]), lambda *_: self.hide_panel())
        head.pack_end(self.hide_btn, False, False, 0)
        self.set_move_button(button("⇄", "Move to the other screen", self.to_other_monitor))
        head.pack_end(self.move_btn, False, False, 0)
        self.sync_btn = button("⟳", "Sync ArcTracker (Alt+S) - opens its Sync now page", lambda *_: app.open_sync())
        head.pack_end(self.sync_btn, False, False, 0)
        GLib.timeout_add_seconds(30, self._update_sync)
        self.now_btn = button("now", "Only what you can act on now: unlocked quests, "
                              "the next hideout level, the current project phase",
                              self._toggle_now, toggle=True)
        self.now_btn.set_no_show_all(True)           # rebuild() decides; show_all() must not
        head.pack_end(self.now_btn, False, False, 0)
        outer.pack_start(head, False, False, 0)

        # Height is set from the content in rebuild(): propagate-natural-height
        # leaves a popup window two rows tall here.
        self.sw = Gtk.ScrolledWindow()
        self.sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.sw.add(self.grid)
        outer.pack_start(self.sw, True, True, 0)
        outer.pack_start(self.foot, False, False, 0)

        self._syncing = True
        self.tab_items.set_active(p["tab"] == "items")
        self.tab_bps.set_active(p["tab"] == "blueprints")
        self.tab_map.set_active(p["tab"] == "map")
        self.tab_stash.set_active(p["tab"] == "stash")
        self.now_btn.set_active(p["now_only"])
        self._syncing = False

    # ---- controls ---------------------------------------------------------
    def _tab(self, btn, tab):
        if self._syncing:
            return
        self._syncing = True
        self.tab_items.set_active(tab == "items")
        self.tab_bps.set_active(tab == "blueprints")
        self.tab_map.set_active(tab == "map")
        self.tab_stash.set_active(tab == "stash")
        self._syncing = False
        self.app.prefs["needed"]["tab"] = tab
        self.app.save_prefs()
        self.rebuild()

    def _toggle_now(self, btn):
        if self._syncing:
            return
        self.app.prefs["needed"]["now_only"] = btn.get_active()
        self.app.save_prefs()
        self.rebuild()

    # ---- content ----------------------------------------------------------
    def rebuild(self):
        for child in self.grid.get_children():
            self.grid.remove(child)
        data = self.app.data
        if data is None:
            self.foot.set_text("no data cached yet - run arc-overlay --refresh")
        else:
            try:
                tab = self.app.prefs["needed"]["tab"]
                if tab == "blueprints":
                    summary = self._blueprints(data)
                elif tab == "map":
                    summary = self._map_list(data)
                elif tab == "stash":
                    summary = self._stash(data)
                else:
                    summary = self._items(data)
                self.foot.set_text(summary + self._sync_note(data))
            except Exception as e:     # missing/old cache: say so instead of dying
                self.foot.set_text(f"progress data unavailable: {e}")
        self.now_btn.set_visible(self.app.prefs["needed"]["tab"] in ("items", "map"))
        self._update_sync()
        self.grid.show_all()
        if "ph" in self.state:                       # user-sized: keep their height
            self._size_scroller(self.state["ph"])
        else:
            natural = self.grid.get_preferred_height()[1]
            self.sw.set_min_content_height(min(natural, MAX_HEIGHT))
            self.sw.set_max_content_height(MAX_HEIGHT)
        self.resize(1, 1)
        if self.get_visible():
            self.place()

    def _icon(self, item_id, row):
        img = Gtk.Image()
        path = icons.cached(self.app.data.items.get(item_id, {}).get("imageFilename"), ICON)
        if path:
            img.set_from_file(path)
        img.set_size_request(ICON, ICON)
        self.grid.attach(img, 0, row, 1, 1)

    def apply_size(self, w, h):
        self.set_size_request(int(w), -1)
        self._size_scroller(h)
        self.resize(int(w), int(h))

    def _size_scroller(self, h):
        """The list scrolls, so window height = list height + the fixed parts."""
        chrome = max(self.get_allocated_height() - self.sw.get_allocated_height(), 70)
        inner = max(int(h) - chrome, 60)
        self.sw.set_min_content_height(inner)
        self.sw.set_max_content_height(inner)

    def _items(self, data):
        now_only = self.app.prefs["needed"]["now_only"]
        have = data.stash
        rows = []
        for item_id, needs in data.needed().items():
            if now_only:
                needs = [n for n in needs if n.now]
            if needs:
                total = sum(n.qty for n in needs)
                rows.append((max(total - have.get(item_id, 0), 0), data.name(item_id),
                             item_id, total, have.get(item_id, 0), needs))
        rows.sort(key=lambda r: (-r[0], r[1]))
        for r, (short, name, item_id, total, h, needs) in enumerate(rows):
            self._icon(item_id, r)
            self.grid.attach(label(name, *(["arc-mine"] if short else [])), 1, r, 1, 1)
            self.grid.attach(label(f"{h}/{total}", "arc-live" if not short else "arc-dim",
                                   xalign=1.0), 2, r, 1, 1)
            first = sorted(needs, key=lambda n: not n.now)[0]
            src = f"{first.kind}: {first.source}" + (f"  +{len(needs) - 1}" if len(needs) > 1 else "")
            lb = label(src, "arc-live" if first.now else "arc-dim", hexpand=True)
            lb.set_tooltip_text("\n".join(f"{n.qty}× {n.kind}: {n.source}" + (" (now)" if n.now else "")
                                          for n in needs))
            self.grid.attach(lb, 3, r, 1, 1)
        if not rows:
            self.grid.attach(label("nothing needed" + (" right now" if now_only else ""), "arc-dim"), 0, 0, 4, 1)
        n_short = sum(1 for r in rows if r[0])
        return f"{len(rows)} items, {n_short} still short" + (" · actionable now" if now_only else "")

    def _blueprints(self, data):
        have = data.stash
        missing = sorted((b for b in data.blueprints if not b["learned"]),
                         key=lambda b: (not have.get(b["id"]), b.get("category", ""), b["name"]))
        row, section = 0, None
        for b in missing:
            sec = "IN YOUR STASH — LEARN THESE" if have.get(b["id"]) else b.get("category", "Other").upper()
            if sec != section:
                section = sec
                self.grid.attach(label(sec, "arc-mine" if have.get(b["id"]) else "arc-head",
                                       margin_top=0 if row == 0 else 6), 0, row, 4, 1)
                row += 1
            self._icon(b["id"], row)
            self.grid.attach(label(b["name"].removesuffix(" Blueprint")), 1, row, 1, 1)
            # ArcTracker marks every blueprint "Common"; the crafted item's rarity is what matters.
            tid = b.get("targetItemId", "")
            target = data.items.get(tid) or data.items.get(f"{tid}_i", {})   # levelled weapons: rascal -> rascal_i
            rarity = target.get("rarity", "")
            self.grid.attach(label(rarity, "arc-dim", hexpand=True), 3, row, 1, 1)
            row += 1
        if not missing:
            self.grid.attach(label("every blueprint learned", "arc-live"), 0, 0, 4, 1)
        in_stash = sum(1 for b in missing if have.get(b["id"]))
        return f"{len(missing)} not learned" + (f", {in_stash} already in your stash" if in_stash else "")

    # ---- stash cleanup -------------------------------------------------------
    STASH_GROUPS = (
        ("recycle", "RECYCLE", "arc-mine"),
        ("sell", "SELL", "arc-mine"),
        ("learn", "BLUEPRINTS TO LEARN", "arc-mine"),
        ("spare", "SPARE - CRAFTS SOMETHING, YOUR CALL (MOST SLOTS FIRST)", "arc-head"),
        ("keep", "KEEP - STILL NEEDED", "arc-head"),
    )

    def _stash(self, data):
        plan = data.stash_plan()
        row = 0
        for action, title, cls in self.STASH_GROUPS:
            rows = [r for r in plan if r.action == action]
            if not rows:
                continue
            if action == "keep":
                rows.sort(key=lambda r: r.name)
            elif action in ("sell", "recycle"):
                rows.sort(key=lambda r: (-r.slots_freed(), -r.qty * data.items.get(r.item_id, {}).get("value", 0)))
            else:
                rows.sort(key=lambda r: (-r.slots_freed(), r.name))
            self.grid.attach(label(title, cls if action in ("sell", "recycle", "learn") else "arc-head",
                                   margin_top=0 if row == 0 else 6), 0, row, 4, 1)
            row += 1
            for r in rows:
                self._icon(r.item_id, row)
                self.grid.attach(label(r.name, *(["arc-mine"] if action in ("sell", "recycle", "learn") else [])),
                                 1, row, 1, 1)
                if action == "keep":
                    qty = f"{r.qty} of {r.have}" if r.qty < r.have else f"{r.qty}"
                    first = sorted(r.needs, key=lambda n: not n.now)[0]
                    why = f"{first.kind}: {first.source}" + (f"  +{len(r.needs) - 1}" if len(r.needs) > 1 else "")
                    tip = "\n".join(f"{n.qty}× {n.kind}: {n.source}" for n in r.needs)
                else:
                    qty = f"×{r.qty}" + (f" of {r.have}" if r.qty < r.have else "")
                    freed = r.slots_freed()
                    slots = f"{freed} slot{'s' if freed != 1 else ''}" if freed else ""
                    each = data.items.get(r.item_id, {}).get("value", 0)
                    # the column is narrow: totals + slots first, the full reason is the tooltip
                    why = " · ".join(b for b in (
                        f"{r.qty * each:,}" if action == "sell" else
                        r.reason.split(" · ")[0] if action == "recycle" else
                        r.reason.split(":")[0] if action == "spare" else r.reason,
                        slots) if b)
                    tip = r.reason + f"\n{r.slots} stash slot{'s' if r.slots != 1 else ''} now, " \
                                     f"stacks of {r.stack}" + (f"; acting on these frees {freed}" if freed else "")
                self.grid.attach(label(qty, "arc-dim", xalign=1.0), 2, row, 1, 1)
                lb = label(why, "arc-dim", hexpand=True, ellipsize=3, max_width_chars=46)
                lb.set_tooltip_text(tip)
                self.grid.attach(lb, 3, row, 1, 1)
                row += 1
        st = data._get("my_stash")
        used, cap = st.get("slots", {}).get("used"), st.get("slots", {}).get("max")
        go = [r for r in plan if r.action in ("sell", "recycle")]
        coins = sum(r.qty * data.items.get(r.item_id, {}).get("value", 0) for r in go if r.action == "sell")
        freed = sum(r.slots_freed() for r in go)
        spare = sum(r.slots_freed() for r in plan if r.action == "spare")
        gear = [r for r in plan if r.action == "gear"]
        loose = sum(max(r.slots - math.ceil(r.have / max(r.stack, 1)), 0) for r in plan if r.action != "keep")
        bits = [f"stash {used}/{cap} slots" if used is not None else None,
                f"selling/recycling the top two lists frees {freed} slots (sales ≈{coins:,})" if go else None,
                f"spare crafting stock takes {spare} more" if spare else None,
                f"{loose} slots are part-stacks that could merge" if loose else None,
                f"{sum(r.slots for r in gear)} slots of gear, keys and consumables not judged" if gear else None]
        if not plan:
            self.grid.attach(label("stash is empty (or not synced yet)", "arc-dim"), 0, 0, 4, 1)
        return " · ".join(b for b in bits if b)

    @staticmethod
    def _sync_note(data):
        try:
            synced = data._get("my_stash").get("syncedAt")
            age = time.time() - datetime.fromisoformat(synced.replace("Z", "+00:00")).timestamp()
        except Exception:
            return ""
        note = f" · synced {dur(age)} ago"
        return note + (" — Alt+S to sync" if age > STALE_S else "")

    @staticmethod
    def _sync_age(data):
        try:
            synced = data._get("my_stash").get("syncedAt")
            return time.time() - datetime.fromisoformat(synced.replace("Z", "+00:00")).timestamp()
        except Exception:
            return None

    def _update_sync(self):
        """⟳ shows how old your ArcTracker data is; red past 30 min."""
        age = self._sync_age(self.app.data) if self.app.data else None
        ctx = self.sync_btn.get_style_context()
        if age is None:
            self.sync_btn.set_label("⟳")
            ctx.remove_class("arc-stale")
        else:
            self.sync_btn.set_label(f"⟳ {dur(age)}")
            (ctx.add_class if age > STALE_S else ctx.remove_class)("arc-stale")
            self.sync_btn.set_tooltip_text(f"ArcTracker last synced {dur(age)} ago"
                                           + (" - out of date" if age > STALE_S else "")
                                           + ".\nClick (or Alt+S) to open its Sync now page.")
        return True

    # ---- shopping list for one map ----------------------------------------
    def _map_list(self, data):
        """What you still need, sorted by how findable it is on the map the
        map window shows: exact spots / your pins / your spot types first,
        then ARC drops spawning there, then loot-area containers, then the rest."""
        mp = getattr(self.app, "map_panel", None)
        mid = mp.mid if mp is not None else self.app.prefs["map"].get("map", "dam")
        from .maps import MAPS
        mname = MAPS[mid].name if mid in MAPS else mid
        now_only = self.app.prefs["needed"]["now_only"]
        groups = self.shopping(data, mid, now_only)
        titles = {0: f"SPOTS ON {mname.upper()}", 1: f"DROPS FROM ARCS ON {mname.upper()}",
                  2: f"IN TAGGED CONTAINERS ON {mname.upper()}", 3: "ANY CONTAINER OF THESE LOOT AREAS",
                  4: "NOT ON THIS MAP / NO LOCATION DATA"}
        row = 0
        for tier in range(5):
            if not groups[tier]:
                continue
            self.grid.attach(label(titles[tier], "arc-head", margin_top=0 if row == 0 else 6), 0, row, 4, 1)
            row += 1
            for name, item_id, short, total, needs, it, where in sorted(groups[tier], key=lambda r: (-r[2], r[0])):
                self._icon(item_id, row)
                if it is not None and tier < 4:
                    b = button(name, "Show its spots on the map", lambda w, it=it: self._show_on_map(it))
                    b.get_child().get_style_context().add_class("arc-mine")
                    b.set_halign(Gtk.Align.START)
                    self.grid.attach(b, 1, row, 1, 1)
                else:
                    self.grid.attach(label(name, "arc-dim" if tier == 4 else "arc-mine"), 1, row, 1, 1)
                self.grid.attach(label(f"need {short}", "arc-dim", xalign=1.0), 2, row, 1, 1)
                lb = label(where, "arc-live" if tier == 0 else "arc-dim", hexpand=True,
                           ellipsize=3, max_width_chars=34)
                lb.set_tooltip_text(where + "\n" + "\n".join(f"{n.qty}× {n.kind}: {n.source}" for n in needs))
                self.grid.attach(lb, 3, row, 1, 1)
                row += 1
        if not row:
            self.grid.attach(label("nothing still needed" + (" right now" if now_only else ""), "arc-dim"),
                             0, 0, 4, 1)
        here = sum(len(groups[t]) for t in (0, 1, 2))
        return f"{mname}: {here} of {sum(len(g) for g in groups.values())} needed items findable here " \
               f"(change map in the map window)"

    def shopping(self, data, mid, now_only=False):
        """{tier: [(name, item_id, short, total, needs, mf_item, where)]} for one map.
        Tiers: 0 exact spots/pins, 1 ARC drops here, 2 tagged containers here,
        3 loot area anywhere, 4 not here / no data. Also used by the raid prep card."""
        from .item_search import counts, item_pins, pin_counts, shared_index
        idx = shared_index()
        hints_all = self.app.prefs.get("item_hints", {})
        have = data.stash
        groups = {0: [], 1: [], 2: [], 3: [], 4: []}
        for item_id, needs in data.needed().items():
            if now_only:
                needs = [n for n in needs if n.now]
            if not needs:
                continue
            total = sum(n.qty for n in needs)
            short = max(total - have.get(item_id, 0), 0)
            if not short:
                continue                                  # covered: not on the shopping list
            it = idx.by_norm.get(norm(data.name(item_id)))
            tier, where = self._where(it, mid, idx, hints_all, counts, item_pins, pin_counts)
            groups[tier].append((data.name(item_id), item_id, short, total, needs, it, where))
        return groups

    def _where(self, it, mid, idx, hints_all, counts, item_pins, pin_counts):
        """(tier, text) for one item on one map."""
        if it is None:
            return 4, "no MetaForge data"
        hints = hints_all.get(it["id"], [])
        exact = idx.exact(it).get(mid, 0) + idx.hint_spots(hints).get(mid, 0)
        mine = pin_counts(item_pins(self.app.prefs, it["id"])).get(mid, 0)
        if exact or mine:
            bits = ([f"{exact} spot{'s' if exact != 1 else ''}"] if exact else []) + \
                   ([f"{mine} of your pins"] if mine else [])
            return 0, " + ".join(bits)
        arcs = [a["arc"] for a in it.get("dropped_by") or []]
        here = [(a["name"], idx.arcs.get(a["id"], {}).get(mid, 0)) for a in arcs]
        here = [(n, c) for n, c in here if c]
        if here:
            return 1, "from " + ", ".join(f"{n} ({c})" for n, c in here[:3])
        area = it.get("loot_area") or ""
        tagged = idx.in_areas(it).get(mid, 0)
        if tagged:
            return 2, f"{area} · {tagged} tagged here"
        if area:
            return 3, area
        elsewhere = self._elsewhere(it, idx, hints, counts)
        return 4, ("elsewhere: " + elsewhere) if elsewhere else "no location data"

    @staticmethod
    def _elsewhere(it, idx, hints, counts):
        m = idx._merged(idx._merged(idx.exact(it), idx.hint_spots(hints)), idx.arc_spawns(it))
        return counts(m)

    def _show_on_map(self, it):
        from .item_search import item_pins, shared_index
        f = shared_index().focus(it, self.app.prefs.get("item_hints", {}).get(it["id"], []),
                                 item_pins(self.app.prefs, it["id"]))
        if not f["maps"] and not f["areas"] and not f["arcs"]:
            return
        self.app.map_panel.show_item(f)

    def icon_urls(self):
        """Every icon this panel can show (fetched off the main thread by the app)."""
        data = self.app.data
        if data is None:
            return []
        ids = set(data.needed()) | {b["id"] for b in data.blueprints if not b["learned"]} | set(data.stash)
        return [data.items[i].get("imageFilename") for i in ids if i in data.items]

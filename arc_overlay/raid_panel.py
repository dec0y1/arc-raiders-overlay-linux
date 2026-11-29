"""The raid panel (Alt+R).

Prep: one card for the map you're about to play - events there, your record
there, your synced loadout with warnings, open quests with spots there, and
the top of that map's shopping list. History: your raids from ArcTracker,
overall and per map. Everything comes from ArcTracker as of the last Sync now
(free tier), so it can't see a raid or a kit change until you sync.
"""
import time
from datetime import datetime

from gi.repository import GLib, Gtk

from . import icons, overlay
from .maps import MAPS
from .model import dur, rows
from .overlay import button, hide_tip, label

MAX_HEIGHT = 640
STALE_S = 30 * 60          # loadout older than this: say so (kit may have changed)
EVENTS_AHEAD_H = 2
SHOP_ROWS = 6
RECENT = 12
ICON = 20
ORDER = list(MAPS)         # map cycling order in the prep header


def money(v):
    """+9,505 / -94.7k / +25.1M"""
    sign = "+" if v > 0 else "-" if v < 0 else ""
    v = abs(v)
    if v >= 1_000_000:
        return f"{sign}{v / 1e6:.1f}M"
    return f"{sign}{v / 1e3:.1f}k" if v >= 10_000 else f"{sign}{v:,.0f}"


class RaidPanel(overlay.Panel):
    def __init__(self, app):
        super().__init__("raid", app.prefs["panels"]["raid"], app.save_prefs)
        self.app = app
        p = app.prefs["raid"]

        self.grid = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.foot = label("", "arc-dim", wrap=True, max_width_chars=56)

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        self.add(outer)
        self.set_size_request(440, -1)

        head = Gtk.Box(spacing=2)
        head.pack_start(label("RAID", "arc-title"), False, False, 6)
        self.tab_prep = button("Prep", "Before you deploy: the map's events, your record there, "
                               "your loadout, quests and shopping list", lambda b: self._tab("prep"), toggle=True)
        self.tab_hist = button("History", "Your raids, from ArcTracker", lambda b: self._tab("history"),
                               toggle=True)
        head.pack_start(self.tab_prep, False, False, 0)
        head.pack_start(self.tab_hist, False, False, 0)
        self.hide_btn = button("✕", hide_tip(app.prefs["hotkeys"]["raid"]), lambda *_: self.hide_panel())
        head.pack_end(self.hide_btn, False, False, 0)
        self.set_move_button(button("⇄", "Move to the other screen", self.to_other_monitor))
        head.pack_end(self.move_btn, False, False, 0)
        head.pack_end(button("⟳", "Sync ArcTracker (Alt+S) - your loadout and raids only update on "
                             "Sync now", lambda *_: app.open_sync()), False, False, 0)
        self.season_btn = button("all seasons", "History: every season, not just the current one",
                                 self._toggle_season, toggle=True)
        self.season_btn.set_no_show_all(True)        # rebuild() decides; show_all() must not
        head.pack_end(self.season_btn, False, False, 0)
        outer.pack_start(head, False, False, 0)

        self.sw = Gtk.ScrolledWindow()
        self.sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.sw.add(self.grid)
        outer.pack_start(self.sw, True, True, 0)
        outer.pack_start(self.foot, False, False, 0)

        self._syncing = True
        self.tab_prep.set_active(p["tab"] == "prep")
        self.tab_hist.set_active(p["tab"] == "history")
        self.season_btn.set_active(p["all_seasons"])
        self._syncing = False
        GLib.timeout_add_seconds(60, self._minute)

    # ---- controls ---------------------------------------------------------
    def _tab(self, tab):
        if self._syncing:
            return
        self._syncing = True
        self.tab_prep.set_active(tab == "prep")
        self.tab_hist.set_active(tab == "history")
        self._syncing = False
        self.app.prefs["raid"]["tab"] = tab
        self.app.save_prefs()
        self.rebuild()

    def _toggle_season(self, btn):
        if self._syncing:
            return
        self.app.prefs["raid"]["all_seasons"] = btn.get_active()
        self.app.save_prefs()
        self.rebuild()

    def show_panel(self):
        super().show_panel()
        self.rebuild()             # ages and countdowns are current the moment it opens

    def _minute(self):
        """Event countdowns and "synced N ago" age; cheap enough to rebuild."""
        if self.get_visible():
            self.rebuild()
        return True

    def _cycle_map(self, step):
        mp = self.app.map_panel
        mp.load_map(ORDER[(ORDER.index(mp.mid) + step) % len(ORDER)] if mp.mid in ORDER else ORDER[0])
        # load_map rebuilds us (it notifies the panels that follow its map)

    # ---- layout -----------------------------------------------------------
    def rebuild(self):
        for child in self.grid.get_children():
            self.grid.remove(child)
        self.row = 0
        tab = self.app.prefs["raid"]["tab"]
        data = self.app.data
        if data is None:
            self.foot.set_text("no data cached yet - run arc-overlay --refresh")
        else:
            try:
                self.foot.set_text(self._history(data) if tab == "history" else self._prep(data))
            except Exception as e:      # missing/old cache: say so instead of dying
                self.foot.set_text(f"raid data unavailable: {e}")
        self.season_btn.set_visible(tab == "history")
        self.grid.show_all()
        if "ph" in self.state:
            self._size_scroller(self.state["ph"])
        else:
            natural = self.grid.get_preferred_height()[1]
            self.sw.set_min_content_height(min(natural, MAX_HEIGHT))
            self.sw.set_max_content_height(MAX_HEIGHT)
        self.resize(1, 1)
        if self.get_visible():
            self.place()

    def apply_size(self, w, h):
        self.set_size_request(int(w), -1)
        self._size_scroller(h)
        self.resize(int(w), int(h))

    def _size_scroller(self, h):
        chrome = max(self.get_allocated_height() - self.sw.get_allocated_height(), 70)
        inner = max(int(h) - chrome, 60)
        self.sw.set_min_content_height(inner)
        self.sw.set_max_content_height(inner)

    def _head(self, text):
        self.grid.attach(label(text, "arc-head", margin_top=0 if self.row == 0 else 8), 0, self.row, 4, 1)
        self.row += 1

    def _line(self, *cells, classes=(), tip=None):
        """One row; cells are text or (text, class). The last cell takes the slack."""
        for i, c in enumerate(cells):
            text, cls = c if isinstance(c, tuple) else (c, classes[i] if i < len(classes) else None)
            lb = label(text, *([cls] if cls else []), hexpand=i == len(cells) - 1,
                       ellipsize=3 if i == len(cells) - 1 else 0, max_width_chars=60)
            if tip:
                lb.set_tooltip_text(tip)
            span = 4 - i if i == len(cells) - 1 else 1
            self.grid.attach(lb, i, self.row, span, 1)
        self.row += 1

    def _icon(self, item_id):
        img = Gtk.Image()
        path = icons.cached(self.app.data.items.get(item_id, {}).get("imageFilename"), 24)
        if path:
            img.set_from_file(path)
        img.set_size_request(ICON, ICON)
        return img

    # ---- prep -------------------------------------------------------------
    def _prep(self, data):
        mp = self.app.map_panel
        mid = mp.mid
        m = MAPS[mid]

        bar = Gtk.Box(spacing=2)
        bar.pack_start(button("◀", "Previous map (also switches the map window)",
                              lambda *_: self._cycle_map(-1)), False, False, 0)
        name = label(m.name.upper(), "arc-mine")
        name.set_tooltip_text("The map window's map. Opening Arc's map in a raid switches it automatically.")
        bar.pack_start(name, False, False, 4)
        bar.pack_start(button("▶", "Next map (also switches the map window)",
                              lambda *_: self._cycle_map(1)), False, False, 0)
        self.grid.attach(bar, 0, self.row, 4, 1)
        self.row += 1

        self._prep_events(m)
        self._prep_record(data, mid)
        lo_note = self._prep_loadout(data)
        self._prep_quests(data, mid)
        self._prep_shopping(data, mid, m)
        return lo_note

    def _prep_events(self, m):
        now = time.time() * 1000
        horizon = now + EVENTS_AHEAD_H * 3600_000
        evs = sorted((e for e in self.app.events if e["map"] == m.name and e["endTime"] > now
                      and e["startTime"] < horizon), key=lambda e: e["startTime"])
        self._head(f"EVENTS HERE · NOW AND NEXT {EVENTS_AHEAD_H} H")
        for e in evs:
            live = e["startTime"] <= now
            when = "now" if live else datetime.fromtimestamp(e["startTime"] / 1000).strftime("%H:%M")
            left = dur((e["endTime"] - now) / 1000) if live else dur((e["startTime"] - now) / 1000)
            mine = self.app.is_mine(e)
            self._line((when, "arc-live" if live else "arc-dim"), ("🔔 " if mine else "") + e["name"],
                       (f"ends in {left}" if live else f"in {left}", "arc-dim"))
        if not evs:
            self._line(("none", "arc-dim"))

    def _prep_record(self, data, mid):
        try:
            rounds = data.rounds
        except Exception:
            return                   # history not fetched yet: the rest of the card still helps
        season = max((r.get("seasonNumber") or 0 for r in rounds), default=0)
        here = [r for r in rounds if r["mid"] == mid and r.get("seasonNumber") == season]
        allhere = [r for r in rounds if r["mid"] == mid]
        self._head(f"YOU HERE · SEASON {season}")
        s = data.round_stats(here)
        if not s:
            a = data.round_stats(allhere)
            self._line(("no raids here this season" + (f" ({a['n']} in earlier seasons, "
                        f"{a['rate']:.0%} extracted)" if a else ""), "arc-dim"))
            return
        self._line(f"{s['n']} raids", (f"{s['rate']:.0%} extracted", "arc-live" if s["rate"] >= 0.9 else None),
                   (f"avg {money(s['avg'])} · {money(s['per_hour'])}/h", "arc-dim"),
                   tip=f"{s['extracted']} extracted, {s['died']} died, lost {s['lost']:,} on deaths, "
                       f"{s['avg_min']:.0f} min a raid.\n"
                       f"Net = value extracted minus value brought in. /h counts raid time only.")
        last = here[0]
        ago = dur(time.time() - last["t"])
        self._line(("last", "arc-dim"), "extracted" if last["outcome"] == "extracted" else "died",
                   (f"{money(last['netValue'])} · {ago} ago", "arc-dim"))

    def _prep_loadout(self, data):
        try:
            lo, synced, _value = data.loadout
        except Exception:
            self._head("LOADOUT")
            self._line(("not synced - Alt+S, Sync now", "arc-warn"))
            return ""
        age = time.time() - synced if synced else None
        self._head("LOADOUT" + (f" · SYNCED {dur(age).upper()} AGO" if age is not None else ""))
        if age is not None and age > STALE_S:
            self._line(("changed your kit since? Sync now (Alt+S), then reopen this", "arc-warn"))
        for slot in ("weapon1", "weapon2", "shield", "augment"):
            g = lo.get(slot)
            if not g:
                continue
            d = g.get("durabilityPercent")
            att = ", ".join(a["name"] for a in g.get("attachments") or [])
            self.grid.attach(self._icon(g["itemId"]), 0, self.row, 1, 1)
            self.grid.attach(label(g["name"]), 1, self.row, 1, 1)
            self.grid.attach(label(f"{d}%" if d is not None else "", "arc-dim", xalign=1.0), 2, self.row, 1, 1)
            self.grid.attach(label(att, "arc-dim", hexpand=True, ellipsize=3), 3, self.row, 1, 1)
            self.row += 1
        for slot, title in (("quickItems", "quick"), ("safePocket", "safe pocket"), ("backpack", "backpack")):
            xs = lo.get(slot) or []
            if xs:
                text = ", ".join(f"{x['quantity']} {x['name']}" if x.get("quantity", 1) > 1 else
                                 x["name"] + (f" {x['durabilityPercent']}%" if x.get("durabilityPercent")
                                              is not None else "") for x in xs)
                self._line((title, "arc-dim"), (text, None), tip=text)
        for level, text in data.loadout_check():
            self._line(("⚠" if level == "warn" else "·", "arc-warn" if level == "warn" else "arc-dim"),
                       (text, "arc-warn" if level == "warn" else "arc-dim"))
        return "loadout and raids are as of your last Sync now (Alt+S)"

    def _prep_quests(self, data, mid):
        from .map_panel import MapPanel
        mp = self.app.map_panel
        try:
            done = {q["id"] for q in data._get("my_quests")["quests"] if q["completed"]}
            ref = rows(data._get("quests")["quests"])
        except Exception:
            return
        from .model import en
        tracked = set(mp.p.get("tracked", []))
        here = []
        for q in ref:
            if q["id"] in done or not all(p in done for p in q.get("previousQuestIds", [])):
                continue
            slug = q.get("slug")
            spots = mp.quest_maps.get(slug, {}).get(mid, 0)
            on_map = mid in {MapPanel.AT_MAPS.get(x) for x in q.get("map", [])}
            if spots or on_map:
                here.append((slug in tracked, spots, en(q["name"]), q.get("trader", ""), slug))
        self._head(f"OPEN QUESTS HERE ({len(here)})")
        for is_tracked, spots, name, trader, slug in sorted(here, key=lambda h: (not h[0], -h[1], h[2])):
            b = button(("★ " if is_tracked else "") + name,
                       "Untrack" if is_tracked else "Track it: its spots light up on both maps",
                       lambda w, s=slug: mp._track(s))
            b.get_child().get_style_context().add_class("arc-mine" if is_tracked else "arc-live")
            b.set_halign(Gtk.Align.START)
            self.grid.attach(b, 0, self.row, 2, 1)
            self.grid.attach(label(f"{spots} spot{'s' if spots != 1 else ''}" if spots else "", "arc-dim",
                                   xalign=1.0), 2, self.row, 1, 1)
            self.grid.attach(label(trader, "arc-dim", hexpand=True), 3, self.row, 1, 1)
            self.row += 1
        if not here:
            self._line(("none of your open quests use this map", "arc-dim"))

    def _prep_shopping(self, data, mid, m):
        np_ = self.app.needed_panel
        groups = np_.shopping(data, mid)
        found = [r for t in (0, 1, 2) for r in sorted(groups[t], key=lambda r: -r[2])]
        self._head(f"SHOPPING LIST HERE ({len(found)})")
        for name, item_id, short, _total, needs, it, where in found[:SHOP_ROWS]:
            self.grid.attach(self._icon(item_id), 0, self.row, 1, 1)
            b = button(name, "Show its spots on the map", lambda w, it=it: np_._show_on_map(it))
            b.get_child().get_style_context().add_class("arc-mine")
            b.set_halign(Gtk.Align.START)
            self.grid.attach(b, 1, self.row, 1, 1)
            self.grid.attach(label(f"need {short}", "arc-dim", xalign=1.0), 2, self.row, 1, 1)
            lb = label(where, "arc-dim", hexpand=True, ellipsize=3, max_width_chars=30)
            lb.set_tooltip_text(where + "\n" + "\n".join(f"{n.qty}× {n.kind}: {n.source}" for n in needs))
            self.grid.attach(lb, 3, self.row, 1, 1)
            self.row += 1
        if len(found) > SHOP_ROWS:
            self._line((f"+{len(found) - SHOP_ROWS} more - Needed panel (Alt+N), Map tab", "arc-dim"))
        if not found:
            self._line(("nothing you still need is findable here", "arc-dim"))

    # ---- history ----------------------------------------------------------
    def _history(self, data):
        rounds = data.rounds
        if not rounds:
            self._line(("no raids synced yet - Sync now (Alt+S)", "arc-dim"))
            return ""
        season = max(r.get("seasonNumber") or 0 for r in rounds)
        if not self.app.prefs["raid"]["all_seasons"]:
            rounds = [r for r in rounds if r.get("seasonNumber") == season]
        scope = "ALL SEASONS" if self.app.prefs["raid"]["all_seasons"] else f"SEASON {season}"
        s = data.round_stats(rounds)
        self._head(f"{scope} · {s['n']} RAIDS")
        self._line(f"{s['rate']:.0%} extracted", (f"{s['died']} died", "arc-dim"),
                   (f"avg {money(s['avg'])} a raid · {money(s['per_hour'])}/h", "arc-dim"),
                   tip=f"{s['extracted']} extracted, {s['died']} died.\nNet = value extracted minus value "
                       f"brought in. /h counts raid time only, not the lobby.")
        self._line(f"net {money(s['net'])}", (f"{s['avg_min']:.0f} min avg", "arc-dim"),
                   (f"{s['arc_kills']:,} ARC · {s['player_kills']} raiders · {money(-s['lost'])} lost dying",
                    "arc-dim"))

        self._head("BY MAP · RAIDS · EXTRACTED · AVG NET · PER HOUR")
        by = {}
        for r in rounds:
            by.setdefault(r["mid"], []).append(r)
        for mid, rs in sorted(by.items(), key=lambda kv: -len(kv[1])):
            st = data.round_stats(rs)
            nm = MAPS[mid].name if mid in MAPS else rs[0].get("mapName", mid)
            self._line(nm, (f"{st['n']}", "arc-dim"),
                       (f"{st['rate']:.0%}", "arc-live" if st["rate"] >= 0.9 else "arc-warn" if st["rate"] < 0.75
                        else None),
                       (f"{money(st['avg'])} · {money(st['per_hour'])}/h", "arc-dim"),
                       tip=f"{st['extracted']} extracted, {st['died']} died · avg {st['avg_min']:.0f} min · "
                           f"{st['arc_kills']} ARC kills · lost {st['lost']:,} on deaths")

        self._head(f"LAST {RECENT}")
        for r in rounds[:RECENT]:
            when = datetime.fromtimestamp(r["t"]).strftime("%b %d %H:%M") if r["t"] else "?"
            ok = r["outcome"] == "extracted"
            self._line((when, "arc-dim"), (MAPS[r["mid"]].name if r["mid"] in MAPS else r.get("mapName", "")),
                       ("✔" if ok else "✖ died", "arc-live" if ok else "arc-warn"),
                       (f"{money(r.get('netValue') or 0)} · {(r.get('durationMs') or 0) / 60000:.0f} min · "
                        f"{r.get('kills') or 0} kills", "arc-dim"))
        # A round's own syncedAt is when IT arrived; the last Sync now is the stash's.
        from .model import ts
        synced = ts(data._get("my_stash").get("syncedAt"))
        age = f"last Sync now {dur(time.time() - synced)} ago" if synced else "ArcTracker"
        return f"as of your {age} · ArcTracker rounds raid times to the half hour"

    def icon_urls(self):
        data = self.app.data
        if data is None:
            return []
        try:
            lo = data.loadout[0]
        except Exception:
            return []
        ids = [g["itemId"] for g in (lo.get("weapon1"), lo.get("weapon2"), lo.get("shield"), lo.get("augment")) if g]
        return [data.items[i].get("imageFilename") for i in ids if i in data.items]

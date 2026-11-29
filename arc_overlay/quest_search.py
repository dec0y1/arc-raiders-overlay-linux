"""Quest search: a small normal window (it needs keyboard focus, which the
always-on-top overlay panels deliberately never take). Live filter over quest
names, objectives, traders and maps; click or Enter tracks the quest."""
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .maps import MAPS
from .model import en, rows


class QuestSearch(Gtk.Window):
    def __init__(self, panel):
        super().__init__(title="Search quests")
        self.panel = panel
        self.set_default_size(460, 520)
        self.set_keep_above(True)
        self.set_icon_name("system-search")
        self.connect("key-press-event", self._key)
        self.connect("delete-event", lambda *_: self._closed())

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        self.add(box)
        self.entry = Gtk.SearchEntry(placeholder_text="name, objective, trader or map - e.g. battery village")
        self.entry.connect("search-changed", lambda *_: self._refresh())
        self.entry.connect("activate", lambda *_: self._pick_first())
        box.pack_start(self.entry, False, False, 0)
        self.done_cb = Gtk.CheckButton(label="Include completed quests")
        self.done_cb.connect("toggled", lambda *_: self._refresh())
        box.pack_start(self.done_cb, False, False, 0)
        self.count = Gtk.Label(xalign=0)
        self.count.get_style_context().add_class("dim-label")
        box.pack_start(self.count, False, False, 0)
        sw = Gtk.ScrolledWindow(vexpand=True)
        self.list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE, activate_on_single_click=True)
        self.list.connect("row-activated", lambda _l, row: self._pick(row.slug))
        sw.add(self.list)
        box.pack_start(sw, True, True, 0)

        self.quests = self._load()
        self._refresh()

    def _load(self):
        data = self.panel.app.data
        try:
            done = {q["id"] for q in data._get("my_quests")["quests"] if q["completed"]}
            ref = rows(data._get("quests")["quests"])
        except Exception:
            return []
        out = []
        for q in ref:
            maps = self.panel.quest_maps.get(q.get("slug"), {})
            status = ("done" if q["id"] in done else
                      "active" if all(p in done for p in q.get("previousQuestIds", [])) else "locked")
            objectives = [en(o) for o in q.get("objectives", [])]
            map_names = [MAPS[m].name for m in maps]
            hay = " ".join([en(q["name"]), q.get("trader", ""), *objectives, *map_names,
                            *[str(m) for m in q.get("map", [])]]).lower()
            out.append({"slug": q.get("slug"), "name": en(q["name"]), "trader": q.get("trader", ""),
                        "objectives": objectives, "maps": maps, "status": status, "hay": hay})
        order = {"active": 0, "locked": 1, "done": 2}
        return sorted(out, key=lambda q: (order[q["status"]], q["name"]))

    def _matches(self):
        words = self.entry.get_text().lower().split()
        show_done = self.done_cb.get_active()
        for q in self.quests:
            if q["status"] == "done" and not show_done:
                continue
            if all(w in q["hay"] for w in words):
                yield q, words

    def _refresh(self):
        for c in self.list.get_children():
            self.list.remove(c)
        listed = set(self.panel.p.get("quest_list", []))
        n = 0
        for q, words in self._matches():
            n += 1
            row = Gtk.ListBoxRow()
            row.slug = q["slug"]
            v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1, margin=6)
            star = "★ " if q["slug"] in listed else ""
            colour = {"active": "#7bd88f", "locked": "#8a8f98", "done": "#5a5f68"}[q["status"]]
            title = Gtk.Label(xalign=0, wrap=True)
            title.set_markup(f"<b>{star}{GLib.markup_escape_text(q['name'])}</b>  "
                             f'<span foreground="{colour}" size="small">{q["status"]}</span>')
            v.pack_start(title, False, False, 0)
            maps = ", ".join(f"{MAPS[m].name} ({c})" for m, c in q["maps"].items()) or "no map spots"
            sub = Gtk.Label(label=f"{q['trader']} · {maps}", xalign=0, wrap=True)
            sub.get_style_context().add_class("dim-label")
            v.pack_start(sub, False, False, 0)
            # show the objective that matched (or the first one)
            hit = next((o for o in q["objectives"] if words and any(w in o.lower() for w in words)),
                       q["objectives"][0] if q["objectives"] else "")
            if hit:
                v.pack_start(Gtk.Label(label="• " + hit, xalign=0, wrap=True, max_width_chars=60), False, False, 0)
            row.add(v)
            self.list.add(row)
        self.count.set_text(f"{n} quest{'s' if n != 1 else ''}  ·  click to add to your list, Enter = top result")
        self.list.show_all()

    def _pick_first(self):
        first = next(self._matches(), None)
        if first:
            self._pick(first[0]["slug"])

    def _pick(self, slug):
        if slug:
            self.panel.add_quest(slug)                 # onto your list, spots shown
        self._refresh()

    def _key(self, w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self.destroy()
            self._closed()
            return True
        return False

    def _closed(self):
        self.panel.search_win = None
        return False

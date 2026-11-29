"""The events panel: what is running now and what starts next, per map."""
import time
from datetime import datetime

from gi.repository import GLib, Gtk

from . import icons, overlay
from .model import dur
from .overlay import button, hide_tip, label

MAX_NEXT = 14
ICON = 20


class EventsPanel(overlay.Panel):
    def __init__(self, app):
        super().__init__("events", app.prefs["panels"]["events"], app.save_prefs)
        self.app = app
        self.events, self.note = [], None
        self.countdowns = []          # [(Gtk.Label, target_ms, template)]
        self.next_change = 0

        # Built before the header: restoring the ★ toggle below fires rebuild().
        self.grid = Gtk.Grid(column_spacing=8, row_spacing=3)
        self.warn = label("", "arc-warn", wrap=True, max_width_chars=44)
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, margin=10)
        self.add(outer)
        self.set_size_request(340, -1)

        head = Gtk.Box(spacing=2)
        head.pack_start(label("EVENTS", "arc-title"), False, False, 0)
        self.hide_btn = button("✕", hide_tip(app.prefs["hotkeys"]["events"]), lambda *_: self.hide_panel())
        head.pack_end(self.hide_btn, False, False, 0)
        head.pack_end(button("⚙", "Settings", lambda *_: app.open_settings()), False, False, 0)
        self.set_move_button(button("⇄", "Move to the other screen", self.to_other_monitor))
        head.pack_end(self.move_btn, False, False, 0)
        self.mine_btn = button("★", "Only show events you get alerts for", self._toggle_mine, toggle=True)
        self.mine_btn.set_active(app.prefs["events"]["only_mine"])
        head.pack_end(self.mine_btn, False, False, 0)
        outer.pack_start(head, False, False, 0)

        outer.pack_start(self.grid, False, False, 0)
        outer.pack_start(self.warn, False, False, 0)

        GLib.timeout_add_seconds(1, self._tick)

    def set_events(self, events, note=None):
        self.events, self.note = events, note
        self.rebuild()

    def _toggle_mine(self, btn):
        self.app.prefs["events"]["only_mine"] = btn.get_active()
        self.app.save_prefs()
        self.rebuild()

    # ---- layout -----------------------------------------------------------
    def rebuild(self):
        for child in self.grid.get_children():
            self.grid.remove(child)
        self.countdowns = []
        p = self.app.prefs["events"]
        now = time.time() * 1000
        horizon = now + p["hours"] * 3600 * 1000
        shown = [e for e in self.events if not p["only_mine"] or self.app.is_mine(e)]
        live = [e for e in shown if e["startTime"] <= now < e["endTime"]]
        soon = sorted((e for e in shown if now < e["startTime"] < horizon),
                      key=lambda e: (e["startTime"], e["map"]))[:MAX_NEXT]

        row = 0
        self.grid.attach(label("NOW", "arc-head"), 0, row, 5, 1)
        row += 1
        for e in live:
            self._row(row, "●", e, e["endTime"], "ends in {}", "arc-live")
            row += 1
        if not live:
            self.grid.attach(label("nothing running" if not p["only_mine"] else
                                   "none of your events running", "arc-dim"), 0, row, 5, 1)
            row += 1

        self.grid.attach(label(f"NEXT {p['hours']:g}H", "arc-head", margin_top=6), 0, row, 5, 1)
        row += 1
        for e in soon:
            self._row(row, datetime.fromtimestamp(e["startTime"] / 1000).strftime("%H:%M"),
                      e, e["startTime"], "in {}", "arc-dim")
            row += 1
        if not soon:
            self.grid.attach(label("nothing scheduled", "arc-dim"), 0, row, 5, 1)

        edges = [e["endTime"] for e in live] + [e["startTime"] for e in soon]
        self.next_change = min(edges) if edges else now + 60_000
        if not self.events:
            self.warn.set_text(self.note or "loading events…")
        else:
            self.warn.set_text(self.note or "")
        self.warn.set_visible(bool(self.warn.get_text()))
        self.grid.show_all()
        self.resize(1, 1)             # shrink to fit when rows disappear
        if self.get_visible():
            self.place()

    def _row(self, row, when, e, target, template, when_class):
        mine = self.app.is_mine(e)
        self.grid.attach(label(when, when_class), 0, row, 1, 1)
        img = Gtk.Image()
        path = icons.cached(e.get("icon"), ICON)
        if path:
            img.set_from_file(path)
        img.set_size_request(ICON, ICON)
        self.grid.attach(img, 1, row, 1, 1)
        name = label(("🔔 " if mine else "") + e["name"], *(["arc-mine"] if mine else []))
        self.grid.attach(name, 2, row, 1, 1)
        self.grid.attach(label(e["map"], "arc-dim"), 3, row, 1, 1)
        cd = label("", "arc-dim", xalign=1.0, hexpand=True)
        self.grid.attach(cd, 4, row, 1, 1)
        self.countdowns.append((cd, target, template))
        self._update(cd, target, template)

    @staticmethod
    def _update(lbl, target, template):
        lbl.set_text(template.format(dur((target - time.time() * 1000) / 1000)))

    def _tick(self):
        if time.time() * 1000 >= self.next_change:
            self.rebuild()
        elif self.get_visible():
            for lbl, target, template in self.countdowns:
                self._update(lbl, target, template)
        return True

"""Settings window (a normal managed window - it needs keyboard focus)."""
from gi.repository import Gdk, GLib, Gtk
from Xlib import X

from . import config, overlay, prefs, store
from .hintbar import ENTRIES
from .hotkeys import parse, pretty

MAP_ORDER = ["Dam", "Spaceport", "Buried City", "Blue Gate", "Stella Montis", "Riven Tides", "Pendola Pass"]


def map_columns(known):
    seen = {m for maps in known.values() for m in maps}
    return [m for m in MAP_ORDER if m in seen] + sorted(seen - set(MAP_ORDER))


TITLES = dict(ENTRIES)
MOVABLE = ("events", "needed", "map", "raid")      # Shift+<key> moves these to the other screen
_MODIFIER_KEYS = {Gdk.KEY_Shift_L, Gdk.KEY_Shift_R, Gdk.KEY_Control_L, Gdk.KEY_Control_R, Gdk.KEY_Alt_L,
                  Gdk.KEY_Alt_R, Gdk.KEY_Meta_L, Gdk.KEY_Meta_R, Gdk.KEY_Super_L, Gdk.KEY_Super_R,
                  Gdk.KEY_Hyper_L, Gdk.KEY_Hyper_R, Gdk.KEY_ISO_Level3_Shift, Gdk.KEY_Caps_Lock,
                  Gdk.KEY_Num_Lock, Gdk.KEY_Mode_switch}


def _norm(accel):
    p = parse(accel)
    return (Gdk.keyval_to_lower(p[0]), p[1]) if p else None


def accel_from_event(keyval, state):
    """Gtk accelerator string ("<Control><Alt>m") for a key press, keyval taken at level 0
    (Shift held must not turn m into M). Built here, not by Gtk.accelerator_name, which
    would write <Primary>."""
    st = int(state)
    mods = "".join(t for bit, t in ((Gdk.ModifierType.SHIFT_MASK, "<Shift>"),
                                    (Gdk.ModifierType.CONTROL_MASK, "<Control>"),
                                    (Gdk.ModifierType.MOD1_MASK, "<Alt>"),
                                    (Gdk.ModifierType.MOD4_MASK | Gdk.ModifierType.SUPER_MASK, "<Super>"))
                   if st & int(bit))
    return mods + Gtk.accelerator_name(Gdk.keyval_to_lower(keyval), 0)


def validate_hotkey(hotkeys, action, accel):
    """Why `accel` cannot be the shortcut for `action`, or None if it can.
    hotkeys: {action: accelerator} as in prefs. Panel actions also reserve Shift+<key>."""
    p = _norm(accel)
    if not p:
        return "That is not a usable key"
    kv, mods = p
    if not mods & (X.ControlMask | X.Mod1Mask | X.Mod4Mask):
        return "Needs Ctrl, Alt or Super (a plain key would be taken away from the game)"
    mine = [(kv, mods)]
    if action in MOVABLE:
        if mods & X.ShiftMask:
            return "Shift is reserved for moving the panel to the other screen"
        mine.append((kv, mods | X.ShiftMask))
    for other, title in ENTRIES:
        if other == action or not hotkeys.get(other):
            continue
        q = _norm(hotkeys[other])
        if q is None:
            continue
        if q in mine:
            return f"Already used by {title}"
        if other in MOVABLE and (q[0], q[1] | X.ShiftMask) in mine:
            return f"Clashes with {title} (Shift+its key moves it to the other screen)"
    return None


class SettingsWindow(Gtk.Window):
    def __init__(self, app):
        super().__init__(title="arc-overlay settings")
        self.app = app
        self.set_default_size(780, 700)
        self.set_icon_name("applications-games")
        self.syncing = False
        self._cap = None                     # (action, button) while waiting for a shortcut
        self.connect("key-press-event", self._on_key)
        self.connect("focus-out-event", lambda *_: self._cancel_capture())

        nb = Gtk.Notebook()
        self.add(nb)
        nb.append_page(self._events_page(), Gtk.Label(label="Event alerts"))
        nb.append_page(self._general_page(), Gtk.Label(label="Hotkeys & screens"))
        self.connect("delete-event", self._closing)

    def _closing(self, *_):
        self._cancel_capture()
        self.app.settings_win = None
        return False

    # ---- event alerts -----------------------------------------------------
    def _events_page(self):
        p = self.app.prefs["events"]
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, margin=14)
        page.pack_start(Gtk.Label(
            label="Tick the event/map pairs you want an alert for. The left box ticks every map for that event.",
            xalign=0, wrap=True), False, False, 0)

        known, alerts = p["known"], p["alerts"]
        cols = map_columns(known)
        grid = Gtk.Grid(column_spacing=14, row_spacing=4)
        for c, m in enumerate(cols):
            grid.attach(Gtk.Label(label=m, xalign=0.5), c + 1, 0, 1, 1)
        self.cells, self.rows = {}, {}
        for r, name in enumerate(sorted(known), start=1):
            row_cb = Gtk.CheckButton(label=name)
            row_cb.connect("toggled", self._row_toggled, name)
            grid.attach(row_cb, 0, r, 1, 1)
            self.rows[name] = row_cb
            for c, m in enumerate(cols):
                if m in known[name]:
                    cb = Gtk.CheckButton(halign=Gtk.Align.CENTER)
                    cb.set_active(m in alerts.get(name, []))
                    cb.connect("toggled", self._cell_toggled, name, m)
                    grid.attach(cb, c + 1, r, 1, 1)
                    self.cells[(name, m)] = cb
                else:
                    grid.attach(Gtk.Label(label="·", sensitive=False), c + 1, r, 1, 1)
            self._sync_row(name)
        if not known:
            grid.attach(Gtk.Label(label="No events loaded yet - check the network, then reopen."), 0, 1, 1, 1)
        sw = Gtk.ScrolledWindow(vexpand=True)
        sw.add(grid)
        page.pack_start(sw, True, True, 0)

        opts = Gtk.Grid(column_spacing=10, row_spacing=8)
        region = Gtk.ComboBoxText()
        for rid, text in store.REGIONS.items():
            region.append(rid, text)
        region.set_active_id(p["region"] if p["region"] in store.REGIONS else "north-america")
        region.connect("changed", lambda c: self.app.set_region(c.get_active_id()))
        opts.attach(Gtk.Label(label="Event schedule region", xalign=0), 0, 4, 1, 1)
        opts.attach(region, 1, 4, 1, 1)
        lead = Gtk.SpinButton.new_with_range(1, 30, 1)
        lead.set_value(p["lead_min"])
        lead.connect("value-changed", lambda w: self._set("lead_min", int(w.get_value())))
        opts.attach(Gtk.Label(label="Alert this many minutes before it starts", xalign=0), 0, 0, 1, 1)
        opts.attach(lead, 1, 0, 1, 1)

        snd = Gtk.CheckButton(label="Play a sound")
        snd.set_active(p["sound"])
        snd.connect("toggled", lambda w: self._set("sound", w.get_active()))
        opts.attach(snd, 0, 1, 1, 1)
        test = Gtk.Button(label="Test alert")
        test.connect("clicked", lambda *_: self.app.test_alert())
        opts.attach(test, 1, 1, 1, 1)

        opts.attach(Gtk.Label(label="Show alerts on", xalign=0), 0, 2, 1, 1)
        opts.attach(self._monitor_combo(p["toast_monitor"], with_panel=True,
                                        on_change=lambda v: self._set("toast_monitor", v)), 1, 2, 1, 1)

        hours = Gtk.SpinButton.new_with_range(1, 24, 1)
        hours.set_value(p["hours"])
        hours.connect("value-changed", lambda w: self._set("hours", int(w.get_value())))
        opts.attach(Gtk.Label(label="Panel looks this many hours ahead", xalign=0), 0, 3, 1, 1)
        opts.attach(hours, 1, 3, 1, 1)
        page.pack_start(opts, False, False, 0)
        return page

    def _set(self, key, value):
        self.app.prefs["events"][key] = value
        self.app.prefs_changed()

    def _cell_toggled(self, cb, name, m):
        if self.syncing:
            return
        maps = set(self.app.prefs["events"]["alerts"].get(name, []))
        maps.add(m) if cb.get_active() else maps.discard(m)
        self._store(name, maps)
        self._sync_row(name)

    def _row_toggled(self, row_cb, name):
        if self.syncing:
            return
        on = row_cb.get_active()
        maps = set(self.app.prefs["events"]["known"][name]) if on else set()
        self.syncing = True
        for (n, m), cb in self.cells.items():
            if n == name:
                cb.set_active(on)
        self.syncing = False
        self._store(name, maps)
        self._sync_row(name)

    def _store(self, name, maps):
        alerts = self.app.prefs["events"]["alerts"]
        if maps:
            alerts[name] = sorted(maps)
        else:
            alerts.pop(name, None)
        self.app.prefs_changed()

    def _sync_row(self, name):
        known = self.app.prefs["events"]["known"][name]
        on = set(self.app.prefs["events"]["alerts"].get(name, []))
        row = self.rows[name]
        self.syncing = True
        row.set_inconsistent(bool(on) and len(on) < len(known))
        row.set_active(bool(on))
        self.syncing = False

    # ---- general ------------------------------------------------------------
    def _general_page(self):
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=14)
        page.pack_start(Gtk.Label(
            label="Click a shortcut, then press the new one. It needs Ctrl, Alt or Super so the game keeps its plain keys.",
            xalign=0, wrap=True), False, False, 0)
        hk = self.app.prefs["hotkeys"]
        failed = set(self.app.hotkey_failures)
        self.hk_rows = {}
        grid = Gtk.Grid(column_spacing=12, row_spacing=4)
        for r, (action, title) in enumerate(ENTRIES):
            grid.attach(Gtk.Label(label=title, xalign=0), 0, r, 1, 1)
            btn = Gtk.Button(label=self._hk_text(hk.get(action, "")))
            btn.set_size_request(150, -1)
            btn.set_tooltip_text("Click, then press the new shortcut")
            btn.connect("clicked", lambda _b, a=action: self._start_capture(a))
            grid.attach(btn, 1, r, 1, 1)
            note = Gtk.Label(label="", xalign=0)
            grid.attach(note, 2, r, 1, 1)
            self.hk_rows[action] = (btn, note)
            if hk.get(action) in failed:
                self._hk_note(action, "taken by another program")
        page.pack_start(grid, False, False, 0)
        reset = Gtk.Button(label="Reset to defaults", halign=Gtk.Align.START)
        reset.connect("clicked", lambda *_: self._reset_hotkeys())
        page.pack_start(reset, False, False, 0)
        self.hk_status = Gtk.Label(label="", xalign=0, wrap=True)
        page.pack_start(self.hk_status, False, False, 0)
        page.pack_start(Gtk.Label(
            label="Shift + the Events / Needed / Map / Raid shortcut moves that panel to the other screen (two screens only).\n"
                  "Drag a panel by any empty area to move it; it remembers the screen and position.\n"
                  "Panels on the game screen re-enable desktop compositing while they are visible.",
            xalign=0), False, False, 0)

        g = Gtk.Grid(column_spacing=10, row_spacing=8)
        g.attach(Gtk.Label(label="Events panel screen", xalign=0), 0, 0, 1, 1)
        panel = self.app.events_panel
        g.attach(self._monitor_combo(panel.state["monitor"], with_panel=False,
                                     on_change=lambda v: self._move_panel(panel, v)), 1, 0, 1, 1)
        g.attach(Gtk.Label(label="Hotkey bar on the game screen", xalign=0), 0, 1, 1, 1)
        from .hintbar import MODES
        hb = Gtk.ComboBoxText()
        for k, t in MODES.items():
            hb.append(k, t)
        hb.set_active_id(self.app.prefs.setdefault("hintbar", {}).get("mode", "auto"))
        hb.set_tooltip_text("A strip at the bottom of the game screen listing these shortcuts - for "
                            "single-screen setups. 'While Alt is held' keeps it off screen otherwise, "
                            "since any overlay on the game screen turns compositing back on.")
        hb.connect("changed", lambda c: self._hintbar(c.get_active_id()))
        g.attach(hb, 1, 1, 1, 1)
        page.pack_start(g, False, False, 0)
        sp = Gtk.CheckButton(label="When Arc starts, open ArcTracker's Sync now page if I have played since the last sync")
        sp.set_active(self.app.prefs["sync"]["prompt"])
        sp.set_tooltip_text("Opens on the other screen without taking the keyboard, and closes itself once "
                            "your click on Sync now has gone through. With one screen it is only a reminder.")
        sp.connect("toggled", lambda c: (self.app.prefs["sync"].update(prompt=c.get_active()), self.app.save_prefs()))
        page.pack_start(sp, False, False, 0)
        page.pack_start(self._keys_section(), False, False, 0)
        return page

    # ---- hotkey editor --------------------------------------------------------
    @staticmethod
    def _hk_text(accel):
        return pretty(accel) if accel else "none"

    def _hk_note(self, action, text):
        note = self.hk_rows[action][1]
        note.set_markup(f'<span foreground="#d9534f">{GLib.markup_escape_text(text)}</span>' if text else "")

    def _start_capture(self, action):
        self._cancel_capture()
        btn = self.hk_rows[action][0]
        self._hk_note(action, "")
        self.hk_status.set_text("")
        btn.set_label("Press the new shortcut… (Esc cancels, Backspace clears)")
        self._cap = (action, btn)
        try:
            self.app.hotkeys.suspend()       # else the overlay's own grabs eat Alt+M etc. before we see them
        except Exception as e:
            self.hk_status.set_text(f"could not free the shortcuts for capture: {e}")
            self._cap = None
            btn.set_label(self._hk_text(self.app.prefs["hotkeys"].get(action, "")))
            return
        self.grab_focus()

    def _cancel_capture(self):
        """Back to showing the real shortcut and give the grabs back."""
        if self._cap is None:
            return
        action, btn = self._cap
        self._cap = None
        btn.set_label(self._hk_text(self.app.prefs["hotkeys"].get(action, "")))
        try:
            self.app.hotkeys.resume()
        except Exception as e:
            self.hk_status.set_text(f"could not re-grab the shortcuts: {e}")

    def _on_key(self, _win, ev):
        if self._cap is None:
            return False
        if ev.keyval in _MODIFIER_KEYS:
            return True                       # a lone modifier: keep waiting for the key
        st = ev.state & (Gdk.ModifierType.SHIFT_MASK | Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK
                         | Gdk.ModifierType.MOD4_MASK | Gdk.ModifierType.SUPER_MASK)
        action = self._cap[0]
        if not st and ev.keyval == Gdk.KEY_Escape:
            self._cancel_capture()
            return True
        if not st and ev.keyval == Gdk.KEY_BackSpace:
            self._finish_capture("")
            return True
        keymap = Gdk.Keymap.get_for_display(self.get_display())
        ok, base, *_ = keymap.translate_keyboard_state(ev.hardware_keycode, Gdk.ModifierType(0), ev.group)
        self._finish_capture(accel_from_event(base if ok and base else ev.keyval, st))
        return True

    def _finish_capture(self, accel):
        """accel: a Gtk accelerator, or "" to clear. Validates, applies live, shows the outcome."""
        action, btn = self._cap
        self._cap = None
        hk = self.app.prefs["hotkeys"]
        err = None
        try:
            self.app.hotkeys.resume()         # grabs back first: the swap below needs them in place
        except Exception as e:
            err = f"could not re-grab the shortcuts: {e}"
        if err is None and accel != hk.get(action, ""):
            err = validate_hotkey(hk, action, accel) if accel else None
            if err is None:
                try:
                    if self.app.rebind_hotkeys({action: accel}):
                        err = "taken by another program - kept " + self._hk_text(hk.get(action, ""))
                except Exception as e:
                    err = f"could not apply: {e}"
        btn.set_label(self._hk_text(hk.get(action, "")))
        self._hk_note(action, err or "")

    def _reset_hotkeys(self):
        self._cancel_capture()
        want = prefs.DEFAULTS["hotkeys"]
        hk = self.app.prefs["hotkeys"]
        changes = {a: want[a] for a, _t in ENTRIES if a in want and hk.get(a) != want[a]}
        for a, _t in ENTRIES:
            self._hk_note(a, "")
        if not changes:
            self.hk_status.set_text("Already the defaults")
            return
        failed = self.app.rebind_hotkeys(changes)
        if failed:
            self.hk_status.set_text("Could not reset: " + ", ".join(pretty(f) for f in failed)
                                    + " is taken by another program (nothing was changed)")
        else:
            self.hk_status.set_text("Shortcuts reset to the defaults")
        for a, (btn, _n) in self.hk_rows.items():
            btn.set_label(self._hk_text(hk.get(a, "")))

    # ---- ArcTracker keys --------------------------------------------------------
    def _keys_section(self):
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.pack_start(Gtk.Label(
            label="ArcTracker keys (needed items, stash and quest progress). App key: arctracker.io/developers/apps. "
                  "User key: ArcTracker Settings -> Developer Access. Kept in ~/.config/arc-overlay/config.toml (mode 600).",
            xalign=0, wrap=True, max_width_chars=80), False, False, 0)
        grid = Gtk.Grid(column_spacing=10, row_spacing=4)
        self.key_entries = {}
        for r, (k, title) in enumerate((("app_key", "App key"), ("user_key", "User key"))):
            grid.attach(Gtk.Label(label=title, xalign=0), 0, r, 1, 1)
            e = Gtk.Entry(visibility=False, width_chars=34)
            e.set_input_purpose(Gtk.InputPurpose.PASSWORD)
            grid.attach(e, 1, r, 1, 1)
            self.key_entries[k] = e
        save = Gtk.Button(label="Save keys")
        save.connect("clicked", lambda *_: self._save_keys())
        grid.attach(save, 2, 0, 1, 2)
        box.pack_start(grid, False, False, 0)
        self.key_status = Gtk.Label(label="", xalign=0, wrap=True)
        box.pack_start(self.key_status, False, False, 0)
        self._keys_refresh()
        return box

    def _keys_refresh(self, saved=False):
        has = dict(zip(("app_key", "user_key"), config.arctracker_state()))
        for k, e in self.key_entries.items():
            e.set_text("")
            e.set_placeholder_text("••••••••  (leave empty to keep)" if has[k] else "not set")
        both = all(has.values())
        self.key_status.set_text(("Saved. " if saved else "") + (
            "Both keys are set." if both else "Missing: " + ", ".join(
                t for k, t in (("app_key", "app key"), ("user_key", "user key")) if not has[k]) + "."))

    def _save_keys(self):
        vals = {k: e.get_text().strip() for k, e in self.key_entries.items()}
        if not any(vals.values()):
            self.key_status.set_text("Nothing to save: both fields are empty (an empty field keeps the current key).")
            return
        try:
            config.write_arctracker_keys(vals["app_key"], vals["user_key"])
        except (config.ConfigError, OSError) as e:
            self.key_status.set_text(f"Not saved: {e}")
            return
        self._keys_refresh(saved=True)
        self.app.refresh_progress()

    def _hintbar(self, mode):
        self.app.prefs.setdefault("hintbar", {})["mode"] = mode
        self.app.save_prefs()
        self.app.hintbar.refresh()

    def _move_panel(self, panel, model):
        panel.state["monitor"] = model
        self.app.save_prefs()
        if panel.get_visible():
            panel.place()

    def _monitor_combo(self, current, with_panel, on_change):
        combo = Gtk.ComboBoxText()
        opts = [("primary", "Game screen (primary)")]
        if with_panel:
            opts.append(("panel", "Same screen as the events panel"))
        for m in overlay.monitors():
            opts.append((m.get_model(), m.get_model() + (" (primary)" if m.is_primary() else "")))
        if current == "other":                 # a fresh install's symbolic default
            opts.insert(1, ("other", "Other screen (automatic)"))
        for oid, text in opts:
            combo.append(oid, text)
        combo.set_active_id(current if any(o == current for o, _ in opts) else opts[0][0])
        combo.connect("changed", lambda c: on_change(c.get_active_id()))
        return combo

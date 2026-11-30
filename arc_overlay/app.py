"""The long-running overlay process: panels, hotkeys, tray icon, alerts, refresh."""
import sys
import threading
import time
from datetime import datetime

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from . import config, icons, markers, overlay, prefs, scanner, store  # noqa: E402
from .events_panel import EventsPanel  # noqa: E402
from .hotkeys import Hotkeys, pretty  # noqa: E402
from .ingame import Tracker  # noqa: E402
from .ingame_layer import InGameLayer  # noqa: E402
from .map_panel import MapPanel  # noqa: E402
from .needed_panel import NeededPanel  # noqa: E402
from .raid_panel import RaidPanel  # noqa: E402
from .model import Data, dur  # noqa: E402
from .scan_card import ScanCard  # noqa: E402
from .toast import Toaster  # noqa: E402

try:
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3 as Indicator
except (ValueError, ImportError):
    Indicator = None

APP_ID = "io.github.dec0y1.ArcRaidersOverlay"
REFRESH_S = 300        # store.get only hits the network once events are >1 h old
ALERT_CHECK_S = 10
ACTIONS = ["toggle-events", "move-events", "toggle-needed", "move-needed", "toggle-map", "move-map",
           "toggle-raid", "move-raid",
           "toggle-ingame", "off", "search-quests", "search-items", "sync", "scan",
           "settings", "test-alert", "refresh", "quit"]


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


class App(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)
        self.prefs = prefs.load()
        self.first_run = prefs.first_run()        # no settings.json yet: a fresh install
        self._first_activation = True             # the activate GApplication emits right after startup
        self.events = []
        self.fired = set()
        self.started = False
        self.settings_win = None
        self.hotkey_failures = []
        self.data = None              # model.Data over the on-disk cache (never blocks on network)
        self.scanning = False
        self.card = None
        self.item_win = None
        self.sync_win = None

    # ---- lifecycle --------------------------------------------------------
    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()                   # panels are popups, not app windows
        # A fresh single-screen install must not put a panel over the game.
        prefs.apply_first_run(self.prefs, len(overlay.monitors()), self.first_run)
        overlay.install_css()
        self.toaster = Toaster()
        self.events_panel = EventsPanel(self)
        self.needed_panel = NeededPanel(self)
        self._load_cached_events()
        self._reload_data()
        self.map_panel = MapPanel(self)
        self.raid_panel = RaidPanel(self)         # its prep card follows the map window's map
        self._safe("raid rebuild", self.raid_panel.rebuild)
        # Markers over Arc's own map: the game is on the primary monitor.
        self.ingame_layer = InGameLayer(self, overlay.primary())
        self.tracker = Tracker(overlay.primary().get_geometry(),
                               lambda mid, A, vel, t, pl: GLib.idle_add(self._ingame_update, mid, A, vel, t, pl),
                               self.ingame_layer.spot_list)
        self.tracker.enabled = self.prefs["ingame"]["enabled"]
        # marker icons: fetch every one now, off the main thread, so drawing never waits on the network
        markers.on_icon = lambda: GLib.idle_add(self._icons_landed)
        threading.Thread(target=markers.prefetch, daemon=True).start()
        for panel in (self.events_panel, self.needed_panel, self.map_panel, self.raid_panel):
            if panel.state.get("visible"):
                panel.show_panel()
        self._bind_hotkeys()
        from .hintbar import HintBar
        self.hintbar = HintBar(self)              # shortcut strip for single-screen setups
        self._actions()
        self._tray()
        # A monitor plugged in / out: the move-to-other-screen controls follow.
        Gdk.Screen.get_default().connect("monitors-changed", lambda *_: self.monitors_changed())
        self.refresh()
        self._sync_prompt_start()
        GLib.timeout_add_seconds(REFRESH_S, self.refresh)
        GLib.timeout_add_seconds(ALERT_CHECK_S, self.check_alerts)
        self.started = True
        log("arc-overlay running")

    def do_activate(self):
        # A second `arc-overlay --run` lands here in the running instance.
        first, self._first_activation = self._first_activation, False
        if first and not overlay.multi():
            return                    # one screen: the events panel would land on the game at every launch
        if self.started and not self.events_panel.get_visible():
            self.events_panel.show_panel()

    def save_prefs(self):
        prefs.save(self.prefs)

    def prefs_changed(self):
        self.save_prefs()
        self.events_panel.rebuild()

    # ---- hotkeys ------------------------------------------------------------
    # Actions whose Shift+<key> moves the panel to the other screen.
    MOVABLE = ("events", "needed", "map", "raid")

    def _hotkey_actions(self):
        """action -> (callback, move callback or None), in the order they were always bound."""
        return {"events": (self.events_panel.toggle, self.events_panel.to_other_monitor),
                "needed": (self.needed_panel.toggle, self.needed_panel.to_other_monitor),
                "map": (self.map_panel.toggle, self.map_panel.to_other_monitor),
                "raid": (self.raid_panel.toggle, self.raid_panel.to_other_monitor),
                "ingame": (self.toggle_ingame, None), "scan": (self.scan, None),
                "items": (self.open_item_search, None), "sync": (self.open_sync, None)}

    def _bind_hotkeys(self):
        self.hotkeys = Hotkeys()
        for action, (cb, move) in self._hotkey_actions().items():
            key = self.prefs["hotkeys"][action]
            if not key:                       # cleared in Settings: no shortcut for this action
                continue
            self.hotkeys.bind(key, cb)
            if move:
                self.hotkeys.bind("<Shift>" + key, move)
        self.hotkey_failures = self.hotkeys.start()
        for b in self.hotkeys.binds:
            ok = b[0] not in self.hotkey_failures
            log(f"hotkey {b[0]} " + ("bound" if ok else "FAILED - another program has grabbed it"))

    def rebind_hotkeys(self, changes):
        """Apply {action: new accelerator ("" = none)} live, all or nothing.
        Returns [] on success, else the accelerators that could not be grabbed (the old
        ones stay). Saves prefs and refreshes everything that shows a shortcut."""
        acts = self._hotkey_actions()
        hk = self.prefs["hotkeys"]
        pairs = []
        for action, new in changes.items():
            old = hk[action]
            if old == new:
                continue
            cb, move = acts[action]
            pairs.append((old, new, cb))
            if move:
                pairs.append(("<Shift>" + old if old else "", "<Shift>" + new if new else "", move))
        failed = self.hotkeys.rebind_many(pairs) if pairs else []
        if failed:
            log(f"hotkeys: could not apply {', '.join(failed)}")
            return failed
        for action, new in changes.items():
            hk[action] = new
        self.save_prefs()
        self.hotkeys_changed()
        return []

    def hotkeys_changed(self):
        """Shortcut text lives in the panel tooltips, the tray and the hint bar."""
        hk = self.prefs["hotkeys"]
        for action in self.MOVABLE:
            panel = getattr(self, f"{action}_panel")
            panel.hide_btn.set_tooltip_text(overlay.hide_tip(hk[action]))
        if getattr(self, "hintbar", None):
            self.hintbar.refresh()
        self._tray_rebuild()

    def monitors_changed(self):
        for panel in (self.events_panel, self.needed_panel, self.map_panel, self.raid_panel):
            panel.update_move_button()
        self._tray_rebuild()
        if getattr(self, "hintbar", None):
            self.hintbar.refresh()

    # ---- remote actions (arc-overlay --action NAME) -----------------------------
    def _actions(self):
        fns = {"toggle-events": self.events_panel.toggle, "move-events": self.events_panel.to_other_monitor,
               "toggle-needed": self.needed_panel.toggle,
               "move-needed": self.needed_panel.to_other_monitor,
               "toggle-map": self.map_panel.toggle,
               "move-map": self.map_panel.to_other_monitor,
               "toggle-raid": self.raid_panel.toggle,
               "move-raid": self.raid_panel.to_other_monitor,
               "toggle-ingame": self.toggle_ingame,
               "off": self.user_off,
               "search-quests": lambda: self.map_panel.open_search(),
               "search-items": self.open_item_search,
               "sync": self.open_sync,
               "scan": self.scan,
               "settings": self.open_settings, "test-alert": self.test_alert,
               "refresh": lambda: self.refresh(force=True), "quit": self.quit_soon}
        for name in ACTIONS:
            a = Gio.SimpleAction.new(name, None)
            a.connect("activate", lambda _a, _p, f=fns[name]: f())
            self.add_action(a)
        # `arc-overlay --items TEXT` while running: same window, query filled in
        a = Gio.SimpleAction.new("search-items-for", GLib.VariantType.new("s"))
        a.connect("activate", lambda _a, p: self.open_item_search(p.unpack()))
        self.add_action(a)

    # ---- tray -------------------------------------------------------------
    def _tray(self):
        if Indicator is None:
            log("no AppIndicator - running without a tray icon")
            return
        self.indicator = Indicator.Indicator.new(
            "arc-overlay", "applications-games", Indicator.IndicatorCategory.APPLICATION_STATUS)
        self.indicator.set_title("arc-overlay")
        self.indicator.set_status(Indicator.IndicatorStatus.ACTIVE)
        self.indicator.set_menu(self._tray_menu())

    def _tray_rebuild(self):
        """Shortcuts or the number of monitors changed: the menu text/items follow."""
        if getattr(self, "indicator", None) is not None:
            self.indicator.set_menu(self._tray_menu())

    def _tray_entries(self):
        """[(text, callback)], (None, None) = separator. The "Move ... to other screen"
        items exist only while there is another screen."""
        hk = self.prefs["hotkeys"]
        tip = lambda action: f" ({pretty(hk[action])})" if hk.get(action) else ""     # noqa: E731
        items = [("Show / hide events panel", self.events_panel.toggle),
                 ("Move events panel to other screen", self.events_panel.to_other_monitor),
                 ("Show / hide needed items", self.needed_panel.toggle),
                 ("Move needed items to other screen", self.needed_panel.to_other_monitor),
                 ("Show / hide map", self.map_panel.toggle),
                 ("Move map to other screen", self.map_panel.to_other_monitor),
                 ("Show / hide raid prep + history" + tip("raid"), self.raid_panel.toggle),
                 ("Move raid panel to other screen", self.raid_panel.to_other_monitor),
                 ("Markers on Arc's map on/off" + tip("ingame"), self.toggle_ingame),
                 ("Search items…" + tip("items"), self.open_item_search),
                 ("Sync ArcTracker…" + tip("sync"), self.open_sync),
                 ("Hotkey bar: always / while Alt held / off", self.cycle_hintbar),
                 ("Settings…", self.open_settings),
                 ("Test alert", self.test_alert),
                 ("Refresh data now", lambda: self.refresh(force=True)),
                 (None, None),
                 ("Turn off until Arc is next launched", self.user_off)]
        if not overlay.multi():
            items = [(t, f) for t, f in items if not (t and " to other screen" in t)]
        return items

    def _tray_menu(self):
        menu = Gtk.Menu()
        for text, fn in self._tray_entries():
            item = Gtk.SeparatorMenuItem() if text is None else Gtk.MenuItem(label=text)
            if fn:
                item.connect("activate", lambda _w, f=fn: f())
            menu.append(item)
        menu.show_all()
        return menu

    def open_item_search(self, text=""):
        """A normal (focus-taking) window, so it opens on the screen Arc is NOT
        on - typing into it never lands in the game."""
        from .item_search import ItemSearch
        if self.item_win is None:
            self.item_win = ItemSearch(self, text, on_close=lambda: setattr(self, "item_win", None))
            self.add_window(self.item_win)
            g = overlay.other(overlay.primary()).get_geometry()
            w, h = 1000, 680
            self.item_win.move(g.x + max(0, (g.width - w) // 2), g.y + max(0, (g.height - h) // 3))
        self.item_win.show_all()
        self.item_win.present()
        self.item_win.set_query(text)

    def cycle_hintbar(self):
        order = ["alt", "always", "off"]
        cur = self.hintbar.mode()
        nxt = order[(order.index(cur) + 1) % len(order)] if cur in order else "alt"
        self.prefs.setdefault("hintbar", {})["mode"] = nxt
        self.save_prefs()
        self.hintbar.refresh()
        self.toaster.show("arc-overlay", f"hotkey bar: {nxt.replace('alt', 'while Alt is held')}", None,
                          overlay.primary())
        log(f"hotkey bar -> {nxt}")

    def open_sync(self, prompted=False):
        """ArcTracker's settings page (Sync now) in a built-in browser window,
        on the screen Arc is not on. prompted: the overlay is opening it on its
        own, so it must not take the keyboard from the game, and it closes
        itself once the sync shows."""
        from .sync_window import SyncWindow
        new = self.sync_win is None
        if new:
            self.sync_win = SyncWindow(self, on_close=lambda: setattr(self, "sync_win", None))
            self.add_window(self.sync_win)
            g = overlay.other(overlay.primary()).get_geometry()
            w, h = self.sync_win.get_size()
            self.sync_win.move(g.x + max(0, (g.width - w) // 2), g.y + max(0, (g.height - h) // 4))
        if prompted:
            self.sync_win.auto_close = new        # never close a window you opened
            self.sync_win.set_focus_on_map(False)
            self.sync_win.show_all()
        else:
            self.sync_win.auto_close = False
            self.sync_win.show_all()
            self.sync_win.present()

    # ---- asking for a sync when Arc starts (sync_prompt.py) -----------------------
    def _sync_prompt_start(self):
        from . import sync_prompt, watch
        state = sync_prompt.load()
        seen, prompted = state.get("seen"), state.get("prompted")
        arc_start = sync_prompt.arc_started(watch.game_pids())
        self._session_seen()
        GLib.timeout_add_seconds(sync_prompt.SEEN_EVERY_S, self._session_seen)
        if not self.prefs["sync"]["prompt"] or arc_start is None:
            return
        try:
            config.arctracker_keys()
        except config.ConfigError as e:
            # No keys: the sync window could never show a result, and it would open at every launch
            if not getattr(self, "_nokeys_logged", False):
                self._nokeys_logged = True
                log(f"sync prompt: off - {e}")
            return

        def work():
            # Ask ArcTracker first: a sync done in a browser since counts.
            synced = sync_prompt.fetch_synced() or sync_prompt.stash_synced(Data(offline=True))
            GLib.idle_add(self.prompt_sync_if_due, synced, seen, prompted, arc_start)
        threading.Thread(target=work, daemon=True).start()

    def _session_seen(self, final=False):
        """Note that the overlay is running next to Arc now (nothing if Arc is not).
        final: on the way out - Arc has usually just exited, which still counts."""
        from . import sync_prompt, watch
        self.with_arc = bool(watch.game_pids()) or (final and getattr(self, "with_arc", False))
        if self.with_arc:
            sync_prompt.save({**sync_prompt.load(), "seen": time.time()})
        return True

    def prompt_sync_if_due(self, synced, seen, prompted, arc_start, now=None):
        from . import sync_prompt
        now = now or time.time()
        why = sync_prompt.due(synced, seen, prompted, arc_start, now)
        if not why:
            log(f"sync prompt: not needed (last sync {dur(now - synced) + ' ago' if synced else 'never'})")
            return False
        sync_prompt.save({**sync_prompt.load(), "prompted": now})
        age = f"last synced {dur(now - synced)} ago" if synced else "never synced"
        game = overlay.primary()
        two = len(overlay.monitors()) > 1
        log(f"sync prompt: {why} ({age}) - " + ("opening the sync window" if two else "toast only, one screen"))
        if two:
            self.open_sync(prompted=True)
            self.sync_win.watch.prime(synced)     # what we just fetched is the starting point
        self.toaster.show("Sync ArcTracker", f"{age} · " + ("click Sync now on the other screen" if two else
                          "Alt+S, then Sync now"), None, game)
        return False

    def sync_landed(self, synced):
        """The sync window saw ArcTracker's last-synced time move."""
        log("sync: ArcTracker has new data - re-reading progress")
        self.refresh_progress()
        self.toaster.show("ArcTracker synced", "stash, quests and raids are being updated", None, overlay.primary())

    def refresh_progress(self):
        """Re-read your progress now (after a Sync now) and again 30 s later,
        since ArcTracker can take a moment to finish the sync."""
        def work():
            for name in [n for n in store.CORE if n.startswith("my_")]:
                try:
                    store.get(name, force=True)
                except Exception as e:
                    log(f"refresh {name}: {e}")
            GLib.idle_add(self._reload_data)
        threading.Thread(target=work, daemon=True).start()
        GLib.timeout_add_seconds(30, lambda: (threading.Thread(target=work, daemon=True).start(), False)[1])

    def open_settings(self):
        from .settings_ui import SettingsWindow
        if self.settings_win is None:
            self.settings_win = SettingsWindow(self)
            self.add_window(self.settings_win)
        self.settings_win.show_all()
        self.settings_win.present()

    # ---- data -------------------------------------------------------------
    def _load_cached_events(self):
        try:
            r = store.get("events", offline=True)
            self._got_events(r.data["data"], None)
        except store.Unavailable:
            pass
        except Exception as e:      # at startup this must not stop the rest of do_startup
            log(f"cached events: {e!r}")

    def refresh(self, force=False):
        def work():
            try:
                r = store.get("events", force=force)
                evs = r.data["data"]
                note = f"events data is {dur(r.age)} old (refresh failed: {r.error})" if r.stale else None
            except Exception as e:      # keep the panel alive whatever the network does
                evs, note = None, f"no events data: {e}"
            if evs:
                try:
                    for url in {e.get("icon") for e in evs}:
                        icons.fetch(url, 20)
                        icons.fetch(url, 40)
                except Exception as e:      # one odd event must not abort the refresh
                    log(f"event icons: {e!r}")
            GLib.idle_add(self._got_events, evs, note)
            # Item DB + progress for the scanner; each source only refetches past its max_age.
            for name in store.CORE:
                if name != "events":
                    try:
                        store.get(name, force=force)
                    except Exception as e:
                        log(f"refresh {name}: {e}")
            GLib.idle_add(self._reload_data)
        threading.Thread(target=work, daemon=True).start()
        return True                     # keep the GLib timeout going

    def _got_events(self, evs, note):
        if evs is not None:
            self.events = evs
            known = self.prefs["events"]["known"]
            changed = False
            for e in evs:
                maps = known.setdefault(e["name"], [])
                if e["map"] not in maps:
                    maps.append(e["map"])
                    changed = True
            if changed:
                self.save_prefs()
        elif note:
            log(note)
        self.events_panel.set_events(self.events, note)
        if hasattr(self, "map_panel"):
            self.map_panel.rebuild()             # live events change which spawns exist
        if hasattr(self, "raid_panel"):
            self.raid_panel.rebuild()            # prep card lists this map's events
        self.check_alerts()
        return False

    def set_region(self, region):
        self.prefs["events"]["region"] = region
        self.save_prefs()
        store.set_region(region)
        self.fired = set()
        log(f"events region -> {region}")
        self.refresh()

    def user_off(self):
        """Quit AND keep the watcher from relaunching until Arc starts again
        (the watcher's own stop uses plain "quit", which does not suppress)."""
        from . import watch
        watch.suppress(watch.game_pids())
        log("turned off by user - stays off until Arc is next launched")
        self.quit_soon()

    def quit_soon(self):
        """Quit once the D-Bus reply to the caller is out. Quitting inside the action
        dropped the connection mid-call: the watcher logged "Connection reset by
        peer" at every Arc exit, and `arc-overlay --off` could show an error."""
        self._session_seen(final=True)
        self.map_panel.flush_save()
        GLib.timeout_add(100, lambda: (self.quit(), False)[1])

    # ---- markers on Arc's own map -----------------------------------------------
    def _ingame_update(self, mid, A, vel=None, t_ref=0.0, player=None):
        # Switching maps is heavy (parse, sidebar, panels): paint Arc's map first and
        # let the map window follow from an idle callback, in the same order as before.
        switching = bool(mid) and mid != self.map_panel.mid
        if switching:
            log(f"Arc's map shows {mid} - switching the map window to it")
            self.ingame_layer.update(mid, A, vel, t_ref, player)
            if getattr(self, "_load_pending", None) != mid:
                self._load_pending = mid
                GLib.idle_add(self._ingame_map_deferred, mid, player)
            return False
        self._ingame_map_follow(mid, player)
        self.ingame_layer.update(mid, A, vel, t_ref, player)
        return False

    def _icons_landed(self):
        """A marker icon finished downloading: its placeholder badges were dropped, redraw."""
        self.map_panel.canvas.queue_draw()
        self.ingame_layer.queue_draw()
        return False

    def _ingame_map_deferred(self, mid, player):
        if getattr(self, "_load_pending", None) == mid:    # else a newer switch superseded this one
            self._ingame_map_follow(mid, player)
        return False

    def _ingame_map_follow(self, mid, player):
        """Everything the map window takes from the tracker, after its load_map."""
        # mid is None when Arc's map closes: None == "no switch pending" must not load a
        # map (it fell back to Dam and the map window left the map you were on, 2026-11-29)
        if mid and getattr(self, "_load_pending", None) == mid:
            self._load_pending = None
            if mid != self.map_panel.mid:
                self.map_panel.load_map(mid)
                self.ingame_layer.queue_draw()   # its markers are now this map's
        if mid and self.tracker.raid_end is not None:
            self.map_panel.set_raid_clock(mid, self.tracker.raid_end)
        # Arc's map moved to another floor (Stella Montis): show that floor's markers.
        # Only on a change, so a floor picked by hand in the map window stays.
        floor = (mid, self.tracker.layer)
        if mid and floor[1] is not None and floor != getattr(self, "_floor", None):
            self._floor = floor
            self.map_panel.show_floor(*floor)
        if mid and self.tracker.raid_events is not None:     # None: not read yet, keep what we knew
            self.map_panel.set_raid_events(mid, self.tracker.raid_events)
        # player = (wx, wy, heading, t): the arrow Arc's map drew, in z4 world px
        if mid and player and player[3] != getattr(self, "_player_t", None):
            self._player_t = player[3]
            self.map_panel.set_player(mid, player[0] / 16, player[1] / 16, player[2])
        return False

    def toggle_ingame(self):
        on = not self.prefs["ingame"]["enabled"]
        self.prefs["ingame"]["enabled"] = on
        self.save_prefs()
        self.tracker.enabled = on
        self.tracker.wake.set()
        if not on:
            self.ingame_layer.update(None, None, None, 0.0)
        log(f"markers on Arc's map {'ON' if on else 'OFF'}")

    def _safe(self, label, fn):
        try:
            return fn()
        except Exception as e:
            log(f"{label}: {e!r}")

    def _reload_data(self):
        try:
            self.data = Data(offline=True)
        except Exception as e:      # e.g. my_quests not cached yet; panels keep their old data
            log(f"reload data: {e!r}")
            if self.data is None:
                return False
        self._safe("needed rebuild", self.needed_panel.rebuild)
        if hasattr(self, "map_panel"):
            self._safe("map rebuild", self.map_panel.rebuild)    # quest progress drives "quests I'm on"
        if hasattr(self, "raid_panel"):
            self._safe("raid rebuild", self.raid_panel.rebuild)
        urls = self._safe("icon urls", lambda: self.needed_panel.icon_urls() + (
            self.raid_panel.icon_urls() if hasattr(self, "raid_panel") else [])) or []

        def fetch_icons():
            missing = [u for u in urls if u and not icons.cached(u, 24)]
            for u in missing:
                try:
                    icons.fetch(u, 24)
                except Exception as e:
                    log(f"icon {u}: {e!r}")
            if missing:
                GLib.idle_add(lambda: (self._safe("needed rebuild", self.needed_panel.rebuild),
                                       self._safe("raid rebuild", self.raid_panel.rebuild), False)[2])
        threading.Thread(target=fetch_icons, daemon=True).start()
        return False

    # ---- item scanner -------------------------------------------------------
    def scan(self):
        if self.scanning:
            return
        if self.data is None:
            log("scan: no data cached yet")
            self._scan_toast("Scan: no item data yet")
            return
        self.scanning = True
        seat = Gdk.Display.get_default().get_default_seat()
        _s, px, py = seat.get_pointer().get_position()
        mon = Gdk.Display.get_default().get_monitor_at_point(px, py)
        g = mon.get_geometry()
        data, save = self.data, self.prefs["scan"]["save_samples"]

        def work():
            try:
                img = scanner.grab_monitor(g)
                res = scanner.scan_image(img, px - g.x, py - g.y, data.names)
                name = data.name(res.item_id) if res.item_id else None
                if save:
                    scanner.save_sample(img, px - g.x, py - g.y, res, name)
                found = "tooltip found" if res.box else "NO TOOLTIP"
                log(f"scan: {name or 'NO MATCH'} ({found}, {res.score:.2f}, read {res.text!r}, {res.ms})")
                GLib.idle_add(self._show_card, res, g, (px, py))
            except Exception as e:
                log(f"scan failed: {e!r}")
                self.scanning = False
                GLib.idle_add(self._scan_toast, "Scan: couldn't read the tooltip")

        def start():
            threading.Thread(target=work, daemon=True).start()
            return False

        # Our previous card must be off screen before capturing, or the OCR can
        # read it (or it can cover Arc's tooltip). Give X/the game a moment to repaint.
        card, self.card = self.card, None
        if card is not None and card.get_visible():
            card.destroy()
            GLib.timeout_add(150, start)
        else:
            start()

    def _scan_toast(self, msg):
        """Alt+X failed: nobody reads the log mid-raid. Main thread only."""
        try:
            self.toaster.show("arc-overlay", msg, None, overlay.primary())
        except Exception as e:
            log(f"scan toast: {e!r}")
        return False

    def _show_card(self, res, g, cursor):
        self.scanning = False
        try:
            synced = self.data._get("my_stash").get("syncedAt")
            age = time.time() - datetime.fromisoformat(synced.replace("Z", "+00:00")).timestamp() if synced else None
        except Exception:
            age = None
        self.card = ScanCard(self.data, res, g, cursor, age)
        return False

    # ---- alerts -----------------------------------------------------------
    def is_mine(self, e):
        return e["map"] in self.prefs["events"]["alerts"].get(e["name"], [])

    def check_alerts(self):
        p = self.prefs["events"]
        now = time.time() * 1000
        lead = p["lead_min"] * 60_000
        for e in self.events:
            key = (e["name"], e["map"], e["startTime"])
            if self.is_mine(e) and e["startTime"] - lead <= now < e["startTime"] and key not in self.fired:
                self.fired.add(key)
                self._toast(e)
        self.fired = {k for k in self.fired if k[2] > now}
        return True

    def _toast(self, e, test=False):
        p = self.prefs["events"]
        mins = max(1, round((e["startTime"] - time.time() * 1000) / 60_000))
        start = time.strftime("%H:%M", time.localtime(e["startTime"] / 1000))
        sub = f"starts in {mins} min · {start}" if mins > 0 else "starting now"
        target = p["toast_monitor"]
        mon = self.events_panel.monitor() if target == "panel" else overlay.by_model(target)
        self.toaster.show(("[TEST] " if test else "") + f"{e['name']} — {e['map']}", sub,
                          icons.cached(e.get("icon"), 40), mon,
                          p["sound_file"] if p["sound"] else None)
        log(f"alert: {e['name']} on {e['map']} at {start}{' (test)' if test else ''}")

    def test_alert(self):
        now = time.time() * 1000
        upcoming = sorted((e for e in self.events if e["startTime"] > now), key=lambda e: e["startTime"])
        pick = next((e for e in upcoming if self.is_mine(e)), upcoming[0] if upcoming else None)
        if pick:
            self._toast(pick, test=True)
        else:
            self.toaster.show("[TEST] arc-overlay", "no upcoming events loaded", None,
                              overlay.by_model(self.prefs["events"]["toast_monitor"]))


def run():
    return App().run([sys.argv[0]])


def is_running():
    """True if an overlay instance owns its D-Bus name."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    reply = bus.call_sync("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                          "NameHasOwner", GLib.Variant("(s)", (APP_ID,)), None,
                          Gio.DBusCallFlags.NONE, 3000, None)
    return reply.unpack()[0]


def remote(action, param=None):
    """Trigger an action in the running instance over D-Bus. False if none is running.
    `param` is a string for actions that take one (search-items-for)."""
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    path = "/" + APP_ID.replace(".", "/")
    params = [GLib.Variant("s", param)] if param is not None else []
    try:
        bus.call_sync(APP_ID, path, "org.gtk.Actions", "Activate",
                      GLib.Variant("(sava{sv})", (action, params, {})),
                      None, Gio.DBusCallFlags.NO_AUTO_START, 3000, None)
    except GLib.Error as e:
        if "ServiceUnknown" in str(e) or "NameHasNoOwner" in str(e):
            return False
        raise
    return True

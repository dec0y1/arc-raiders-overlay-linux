"""ArcTracker's settings page (where "Sync now" lives) in a small built-in
browser window, so syncing doesn't need Brave open.

The window keeps its OWN login (cookies in ~/.local/share/arc-overlay/webkit),
signed into once. Brave's cookies are deliberately not reused: they are
encrypted with the desktop keyring, and lifting another browser's logins is
fragile and a security smell.

Syncing stays your click on ArcTracker's own button - automatic sync is a
paid ArcTracker feature, so nothing here presses it. While the window is open
the overlay re-checks ArcTracker's "last synced" time every POLL_S seconds, so
the panels catch up by themselves once the click has gone through. A window
the overlay opened on its own (sync_prompt.py) then closes itself. Closing the
window by hand re-reads the progress too.
"""
import threading
import time
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("WebKit2", "4.1")
from gi.repository import Gdk, GLib, Gtk, Pango, WebKit2  # noqa: E402

from . import adblock, prefs  # noqa: E402
from .model import dur  # noqa: E402
from .sync_prompt import SyncWatch, fetch_synced, stash_synced  # noqa: E402

URL = "https://arctracker.io/settings"
HOME = "arctracker.io"
DATA_DIR = Path.home() / ".local/share/arc-overlay/webkit"
POLL_S = 20                # how often an open window asks ArcTracker for its last-synced time
POLL_FOR_S = 15 * 60       # ...and for how long (45 small requests at most)
CLOSE_AFTER_S = 4          # a window the overlay opened closes this long after the sync shows


def _context():
    DATA_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    dm = WebKit2.WebsiteDataManager(base_data_directory=str(DATA_DIR / "data"),
                                    base_cache_directory=str(DATA_DIR / "cache"))
    ctx = WebKit2.WebContext.new_with_website_data_manager(dm)
    cm = dm.get_cookie_manager()
    cm.set_persistent_storage(str(DATA_DIR / "cookies.sqlite"), WebKit2.CookiePersistentStorage.SQLITE)
    cm.set_accept_policy(WebKit2.CookieAcceptPolicy.NO_THIRD_PARTY)
    return ctx


def last_sync_text(data):
    """'synced 34m ago' from ArcTracker's own stash timestamp, or None."""
    try:
        s = data._get("my_stash").get("syncedAt")
        t = datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
        return f"last synced {dur(time.time() - t)} ago (as of the overlay's last check)"
    except Exception:
        return None


class SyncWindow(Gtk.Window):
    def __init__(self, app=None, on_close=None):
        super().__init__(title="ArcTracker - Sync now")
        self.app, self.on_close = app, on_close
        self.auto_close = False       # set by App.open_sync for a window nobody asked for
        self.synced_seen = None       # monotonic time a new sync was noticed
        st = (app.prefs if app else prefs.load()).setdefault("sync_window", {})
        self.st = st
        self.set_default_size(st.get("w", 900), st.get("h", 760))
        self.set_icon_name("view-refresh")
        self.connect("delete-event", lambda *_: self._closed())
        self.connect("key-press-event", self._key)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.add(box)
        bar = Gtk.Box(spacing=6, margin=6)
        for icon, tip, fn in (("go-previous-symbolic", "Back", lambda *_: self.view.go_back()),
                              ("view-refresh-symbolic", "Reload", lambda *_: self.view.reload()),
                              ("go-home-symbolic", "Settings page", lambda *_: self.view.load_uri(URL))):
            b = Gtk.Button.new_from_icon_name(icon, Gtk.IconSize.BUTTON)
            b.set_relief(Gtk.ReliefStyle.NONE)
            b.set_tooltip_text(tip)
            b.connect("clicked", fn)
            bar.pack_start(b, False, False, 0)
        self.info = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.END)
        self.info.get_style_context().add_class("dim-label")
        bar.pack_start(self.info, True, True, 6)
        done = Gtk.Button(label="Done")
        done.set_tooltip_text("Close; the overlay re-reads your progress from ArcTracker")
        done.connect("clicked", lambda *_: (self._closed(), self.destroy()))
        bar.pack_end(done, False, False, 0)
        box.pack_start(bar, False, False, 0)

        self.view = WebKit2.WebView.new_with_context(_context())
        s = self.view.get_settings()
        s.set_enable_developer_extras(False)
        s.set_javascript_can_open_windows_automatically(True)
        self.view.connect("create", self._popup)          # sign-in popups open in a child window
        self.view.connect("load-changed", self._loaded)
        box.pack_start(self.view, True, True, 0)
        # Ads/trackers blocked inside WebKit (EasyList + EasyPrivacy). The page
        # loads once the filter is in place, so ads never flash in first.
        self.ab_note = "ad blocker loading…"
        self._started = False
        adblock.blocker().apply(self.view, self._blocker_ready)
        GLib.timeout_add_seconds(10, self._start_late)   # never hang on it
        self._update_info()
        if app is not None:
            self.watch = SyncWatch(stash_synced(app.data))
            self.poll_until = time.monotonic() + POLL_FOR_S
            self._poll()                                  # where ArcTracker stands right now
            GLib.timeout_add_seconds(POLL_S, self._poll)

    def _start_late(self):
        self._start()
        return False

    def _blocker_ready(self, ok):
        if getattr(self, "_done", False):           # window closed while the blocker compiled
            return
        b = adblock.blocker()
        self.ab_note = (f"ads blocked ({b.stats['rules']:,} rules)" if ok and b.stats else
                        "ads blocked" if ok else f"ad blocker off: {b.failed}")
        self._start()
        self._update_info()

    def _start(self):
        if not self._started and not getattr(self, "_done", False):
            self._started = True
            self.view.load_uri(URL)

    # ---- noticing the sync ---------------------------------------------------
    def _poll(self):
        if getattr(self, "_done", False) or time.monotonic() > self.poll_until:
            return False
        threading.Thread(target=lambda: GLib.idle_add(self.sync_checked, fetch_synced()), daemon=True).start()
        return True

    def sync_checked(self, synced):
        """ArcTracker's last-synced time, just fetched. Newer than before: the
        click went through - bring the panels up to date."""
        if getattr(self, "_done", False) or not self.watch.check(synced):
            return False
        self.synced_seen = time.monotonic()
        self.app.sync_landed(synced)
        self._update_info()
        if self.auto_close:
            GLib.timeout_add_seconds(CLOSE_AFTER_S, self._close_after_sync)
        return False

    def _close_after_sync(self):
        if self.auto_close and not getattr(self, "_done", False):
            self._closed()
            self.destroy()
        return False

    def _update_info(self):
        if getattr(self, "_done", False):
            return
        sync = last_sync_text(self.app.data) if self.app and self.app.data else None
        if self.synced_seen:
            sync = "synced - the overlay is up to date" + ("; closing" if self.auto_close else "")
        elif self.auto_close and sync:
            sync = sync.split(" (")[0] + " - click Sync now; this window then closes itself"
        uri = self.view.get_uri() or URL
        where = "" if HOME in uri else f"  ·  {uri.split('/')[2] if '//' in uri else uri}"
        self.info.set_text((sync or "click Sync now on the page") + where + "  ·  " + self.ab_note)

    def _loaded(self, view, ev):
        if ev == WebKit2.LoadEvent.FINISHED:
            self._update_info()

    def _popup(self, view, action):
        """window.open / target=_blank (e.g. a sign-in provider): a child
        window sharing this login, closed by the page when it is done."""
        child = WebKit2.WebView.new_with_related_view(view)
        win = Gtk.Window(title="Sign in", transient_for=self, modal=False)
        win.set_default_size(520, 700)
        win.add(child)
        child.connect("ready-to-show", lambda *_: win.show_all())
        child.connect("close", lambda *_: win.destroy())
        return child

    def _key(self, w, ev):
        if ev.keyval == Gdk.KEY_Escape:
            self._closed()
            self.destroy()
            return True
        if ev.keyval == Gdk.KEY_F5:
            self.view.reload()
            return True
        return False

    def _closed(self):
        if getattr(self, "_done", False):
            return False
        self._done = True
        w, h = self.get_size()
        self.st.update(w=w, h=h)
        if self.app is not None:
            self.app.save_prefs()
            if not self.synced_seen or time.monotonic() - self.synced_seen > 60:
                self.app.refresh_progress()       # else sync_landed already has
        else:
            fresh = prefs.load()
            fresh["sync_window"] = self.st
            prefs.save(fresh)
        if self.on_close:
            self.on_close()
        return False


def run_standalone():
    """`arc-overlay --sync` with no overlay running (Arc closed)."""
    win = SyncWindow(None, on_close=Gtk.main_quit)
    win.connect("destroy", lambda *_: Gtk.main_quit())
    win.show_all()
    Gtk.main()
    return 0

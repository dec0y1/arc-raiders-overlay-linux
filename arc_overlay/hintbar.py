"""Hotkey bar for single-screen setups: a thin strip at the bottom of the game
screen listing the overlay's shortcuts, so nobody has to alt-tab to remember
them.

Modes (prefs["hintbar"]["mode"]):
  auto    one monitor -> "alt", two or more -> "off"   (default)
  alt     shown while Alt is held (every shortcut starts with Alt), and for
          10 s when the overlay starts
  always  always shown while the overlay runs
  off

Why not always-on by default: any overlay window on the game screen makes the
compositor redirect Arc again (unredirect-fullscreen-windows is on), which
can cost frames. A bar that appears only while Alt is down keeps that to the
moment you look at it.

Click-through (empty input shape), never takes focus. Alt is watched with
X RECORD - observed, not grabbed, so the game still gets every key.
"""
import threading
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import GLib, Gtk  # noqa: E402

from . import overlay  # noqa: E402

MODES = {"auto": "Automatic (only with one screen, while Alt is held)",
         "alt": "While Alt is held", "always": "Always", "off": "Off"}
STARTUP_S = 10
ENTRIES = (("events", "Events"), ("needed", "Needed"), ("map", "Map"), ("raid", "Raid prep"),
           ("items", "Item search"),
           ("sync", "Sync"), ("scan", "Scan item"), ("ingame", "Markers on Arc's map"))


def nice(accel):
    return (accel.replace("<Alt>", "Alt+").replace("<Shift>", "Shift+")
            .replace("<Control>", "Ctrl+").replace("<Super>", "Super+").upper())


def log(msg):
    import sys
    print(time.strftime("%H:%M:%S"), msg, file=sys.stderr, flush=True)


class HintBar(Gtk.Window):
    def __init__(self, app):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.app = app
        self.alt_down = False
        self.startup_until = time.monotonic() + STARTUP_S
        screen = self.get_screen()
        if screen.get_rgba_visual():
            self.set_visual(screen.get_rgba_visual())
        self.set_app_paintable(True)
        self.connect("draw", self._paint)
        self.connect("realize", lambda w: w.input_shape_combine_region(cairo.Region()))   # click-through
        self._items = []
        self._layout()
        threading.Thread(target=self._watch_alt, daemon=True).start()
        GLib.timeout_add(250, self._tick)
        GLib.timeout_add_seconds(3, self._raise)

    # ---- state ----------------------------------------------------------------
    def mode(self):
        m = self.app.prefs.setdefault("hintbar", {}).get("mode", "auto")
        if m == "auto":
            return "alt" if len(overlay.monitors()) == 1 else "off"
        return m

    def wanted(self):
        m = self.mode()
        if m == "always":
            return True
        if m == "alt":
            return self.alt_down or time.monotonic() < self.startup_until
        return False

    def _tick(self):
        want = self.wanted()
        if want and not self.get_visible():
            self._layout()
            self.show_all()
            self.get_window().raise_()
        elif not want and self.get_visible():
            self.hide()
        return True

    def _raise(self):
        if self.get_visible():
            self.get_window().raise_()
        return True

    def refresh(self):
        """Prefs changed (mode / hotkeys): re-measure and re-evaluate."""
        self.startup_until = time.monotonic() + (STARTUP_S if self.mode() == "alt" else 0)
        self._layout()
        self.queue_draw()
        self._tick()

    # ---- layout / drawing -----------------------------------------------------
    def _layout(self):
        hk = self.app.prefs["hotkeys"]
        failed = set(getattr(self.app, "hotkey_failures", []) or [])
        self._items = [(nice(hk[k]), text + (" (taken)" if hk[k] in failed else ""), hk[k] in failed)
                       for k, text in ENTRIES if hk.get(k)]
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1, 1)
        cr = cairo.Context(surf)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(12)
        w = 16
        self._geo = []
        for key, text, _bad in self._items:
            kw = cr.text_extents(key).x_advance + 12
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            tw = cr.text_extents(text).x_advance
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            self._geo.append((w, kw, tw))
            w += kw + 6 + tw + 18
        self.W, self.H = int(w), 30
        mon = overlay.primary()                       # the game screen
        g = mon.get_geometry()
        self.set_default_size(self.W, self.H)
        self.resize(self.W, self.H)
        self.move(g.x + (g.width - self.W) // 2, g.y + g.height - self.H - 6)

    def _paint(self, w, cr):
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        W, H = self.W, self.H
        r = 8
        cr.new_path()
        cr.arc(r, r, r, 3.1416, 4.7124)
        cr.arc(W - r, r, r, 4.7124, 0)
        cr.arc(W - r, H - r, r, 0, 1.5708)
        cr.arc(r, H - r, r, 1.5708, 3.1416)
        cr.close_path()
        cr.set_source_rgba(0.055, 0.063, 0.078, 0.82)
        cr.fill_preserve()
        cr.set_source_rgba(0.95, 0.76, 0.31, 0.45)
        cr.set_line_width(1)
        cr.stroke()
        cr.set_font_size(12)
        for (key, text, bad), (x, kw, _tw) in zip(self._items, self._geo):
            cr.new_path()
            cr.rectangle(x, 6, kw, H - 12)                        # key cap
            cr.set_source_rgba(1, 1, 1, 0.10)
            cr.fill()
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
            cr.set_source_rgb(1.0, 0.55, 0.41) if bad else cr.set_source_rgb(0.95, 0.76, 0.31)
            cr.move_to(x + 6, H / 2 + 4.5)
            cr.show_text(key)
            cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
            cr.set_source_rgb(0.9, 0.9, 0.9)
            cr.move_to(x + kw + 6, H / 2 + 4.5)
            cr.show_text(text)
        return False

    # ---- Alt watcher (X RECORD: observes, never grabs) ----------------------------
    def _watch_alt(self):
        try:
            from Xlib import X, XK, display
            from Xlib.ext import record
            from Xlib.protocol import rq
            d = display.Display()
            alts = {d.keysym_to_keycode(XK.string_to_keysym(k)) for k in ("Alt_L", "Alt_R", "Meta_L")}
            alts.discard(0)
            ctx = d.record_create_context(0, [record.AllClients], [{
                "core_requests": (0, 0), "core_replies": (0, 0), "ext_requests": (0, 0, 0, 0),
                "ext_replies": (0, 0, 0, 0), "delivered_events": (0, 0),
                "device_events": (X.KeyPress, X.KeyRelease), "errors": (0, 0),
                "client_started": False, "client_died": False}])

            def cb(reply):
                if reply.category != record.FromServer or reply.client_swapped or not reply.data:
                    return
                data = reply.data
                while data:
                    ev, data = rq.EventField(None).parse_binary_value(data, d.display, None, None)
                    if ev.detail in alts and ev.type in (X.KeyPress, X.KeyRelease):
                        down = ev.type == X.KeyPress
                        if down != self.alt_down:
                            self.alt_down = down
                            GLib.idle_add(lambda: (self._tick(), False)[1])
            d.record_enable_context(ctx, cb)          # blocks forever
        except Exception as e:
            log(f"hotkey bar: Alt watcher unavailable ({e!r}) - 'while Alt is held' won't work")

"""Alert popups: top-centre of a chosen monitor, stack downward, auto-dismiss."""
import subprocess

from gi.repository import Gdk, GLib, Gtk

from . import overlay
from .overlay import label

TOP = 70          # px below the monitor's top edge
GAP = 10
SECONDS = 10


class Toaster:
    def __init__(self):
        self.live = []

    def show(self, title, subtitle, icon_path=None, monitor=None, sound=None):
        t = _Toast(title, subtitle, icon_path, self._closed)
        self.live.append(t)
        t.show_all()
        self._layout(monitor or overlay.primary())
        t.raise_top()
        if sound:
            try:
                subprocess.Popen(["paplay", sound], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            except OSError:
                pass

    def _layout(self, monitor):
        g = monitor.get_geometry()
        y = g.y + TOP
        for t in self.live:
            w, h = t.get_size()
            t.move(g.x + (g.width - w) // 2, y)
            t.monitor = monitor
            y += h + GAP

    def _closed(self, t):
        if t in self.live:
            mon = getattr(t, "monitor", None)
            self.live.remove(t)
            if self.live and mon:
                self._layout(mon)


class _Toast(overlay.Translucent):
    def __init__(self, title, subtitle, icon_path, on_close):
        super().__init__("arc-toast")
        self.on_close = on_close
        box = Gtk.Box(spacing=12, margin=12)
        if icon_path:
            box.pack_start(Gtk.Image.new_from_file(icon_path), False, False, 0)
        text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        text.pack_start(label(title, "arc-toast-title"), False, False, 0)
        text.pack_start(label(subtitle, "arc-dim"), False, False, 0)
        box.pack_start(text, False, False, 0)
        self.add(box)
        self.set_size_request(320, -1)
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.connect("button-press-event", lambda *_: self.close_toast())
        GLib.timeout_add_seconds(SECONDS, self.close_toast)

    def close_toast(self):
        if self.get_visible():
            self.destroy()
            self.on_close(self)
        return False

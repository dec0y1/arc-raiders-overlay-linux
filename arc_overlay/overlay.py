"""Shared window plumbing: monitors, the panel base class, styling.

Panels and toasts are override-redirect (Gtk.WindowType.POPUP) windows. The
window manager does not manage them, so they stay above a fullscreen game
without focus tricks and never steal keyboard focus from it. The cost is that
the WM cannot move them, so dragging is done by hand here.
"""
import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

CSS = b"""
.arc-panel {
    background-color: rgba(14, 16, 20, 0.90);
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 8px;
    color: #e6e6e6;
    font-size: 10.5pt;
}
.arc-panel label { color: #e6e6e6; }
.arc-panel .arc-title  { font-weight: bold; letter-spacing: 1px; color: #f2c14e; }
.arc-panel .arc-head   { font-size: 8.5pt; font-weight: bold; color: #8a8f98; letter-spacing: 1px; }
.arc-panel .arc-dim    { color: #8a8f98; }
.arc-panel .arc-live   { color: #7bd88f; font-weight: bold; }
.arc-panel .arc-mine   { color: #f2c14e; font-weight: bold; }
.arc-panel .arc-warn   { color: #ff8c69; font-size: 8.5pt; }
.arc-btn    { padding: 0 6px; min-height: 0; min-width: 0; border: none;
              background: transparent; color: #8a8f98; box-shadow: none; }
.arc-btn:hover { color: #ffffff; background: rgba(255,255,255,0.08); }
.arc-btn:checked { color: #f2c14e; }
/* button text is a label, which ".arc-panel label" would otherwise force to white */
.arc-panel .arc-btn label { color: #8a8f98; }
.arc-panel .arc-btn:hover label { color: #ffffff; }
.arc-panel .arc-btn:checked label { color: #f2c14e; font-weight: bold; }
.arc-toast  { border: 1px solid rgba(242, 193, 78, 0.55); }
/* map header: the item from item search, shown as a tab */
.arc-tab    { border: 1px solid rgba(242, 193, 78, 0.55); border-radius: 4px;
              background: rgba(242, 193, 78, 0.10); }
.arc-panel .arc-tab .arc-btn label { color: #f2c14e; }
.arc-panel .arc-mapsel label { color: #e6e6e6; font-weight: bold; }
/* needed panel: ArcTracker data older than 30 min */
.arc-panel .arc-btn.arc-stale label { color: #ff8c69; font-weight: bold; }
.arc-panel .arc-mapsel:hover label { color: #ffffff; }
.arc-panel .arc-toast-title { font-size: 13pt; font-weight: bold; color: #ffffff; }
"""


def install_css():
    prov = Gtk.CssProvider()
    prov.load_from_data(CSS)
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


# ---- monitors -----------------------------------------------------------------
def monitors():
    d = Gdk.Display.get_default()
    return [d.get_monitor(i) for i in range(d.get_n_monitors())]


def primary():
    ms = monitors()
    return next((m for m in ms if m.is_primary()), ms[0])


def multi():
    """More than one monitor right now (single-screen setups hide the move-to-other-screen controls)."""
    return len(monitors()) > 1


def non_primary():
    """The first monitor that is not the primary one, or the primary if it is alone."""
    p = primary()
    return next((m for m in monitors() if m != p), p)


def by_model(model):
    """Monitor by RandR output name (e.g. DisplayPort-0); falls back to primary.
    "primary" and "other" (the first non-primary monitor, else the primary) are symbolic."""
    if model == "primary":
        return primary()
    if model == "other":
        return non_primary()
    return next((m for m in monitors() if m.get_model() == model), primary())


def other(mon):
    ms = monitors()
    if len(ms) < 2:
        return mon
    return ms[(ms.index(mon) + 1) % len(ms)] if mon in ms else ms[0]


def hide_tip(accel):
    """Tooltip of a panel's close button: "Hide (ALT+E)", or just "Hide" with no shortcut."""
    if not accel:
        return "Hide"
    for tok, text in (("<Alt>", "Alt+"), ("<Shift>", "Shift+"), ("<Control>", "Ctrl+"), ("<Super>", "Super+")):
        accel = accel.replace(tok, text)
    return f"Hide ({accel.upper()})"


def label(text, *classes, xalign=0.0, **kw):
    lb = Gtk.Label(label=text, xalign=xalign, **kw)
    for c in classes:
        lb.get_style_context().add_class(c)
    return lb


def button(text, tooltip, cb, toggle=False):
    b = Gtk.ToggleButton(label=text) if toggle else Gtk.Button(label=text)
    b.get_style_context().add_class("arc-btn")
    b.set_relief(Gtk.ReliefStyle.NONE)
    b.set_tooltip_text(tooltip)
    b.connect("toggled" if toggle else "clicked", cb)
    return b


class Translucent(Gtk.Window):
    """Override-redirect window with a rounded, translucent CSS-styled background."""

    def __init__(self, *classes):
        super().__init__(type=Gtk.WindowType.POPUP)
        screen = self.get_screen()
        if screen.get_rgba_visual() and screen.is_composited():
            self.set_visual(screen.get_rgba_visual())
        self.set_app_paintable(True)
        for c in ("arc-panel",) + classes:
            self.get_style_context().add_class(c)
        self.connect("draw", self._draw)

    # The CSS background on a toplevel paints the full rectangle (square corners
    # on black), so clear to transparent and render the styled box ourselves.
    def _draw(self, widget, cr):
        ctx = self.get_style_context()
        w, h = self.get_allocated_width(), self.get_allocated_height()
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        Gtk.render_background(ctx, cr, 0, 0, w, h)
        Gtk.render_frame(ctx, cr, 0, 0, w, h)
        return False

    def raise_top(self):
        if self.get_window():
            self.get_window().raise_()


class Panel(Translucent):
    """Draggable, monitor-aware overlay panel.

    State (monitor, offset within it, visibility) lives in prefs["panels"][key]
    and is saved through `on_save` whenever it changes.
    """

    EDGE = 10                      # px band along each edge that resizes
    MIN_SIZE = (240, 120)
    CURSORS = {"l": "w-resize", "r": "e-resize", "t": "n-resize", "b": "s-resize",
               "tl": "nw-resize", "tr": "ne-resize", "bl": "sw-resize", "br": "se-resize"}

    def __init__(self, key, state, on_save):
        super().__init__()
        self.key, self.state, self.on_save = key, state, on_save
        self._win_resize = None
        self._cursor_zone = None
        self.add_events(Gdk.EventMask.BUTTON_PRESS_MASK | Gdk.EventMask.BUTTON_RELEASE_MASK
                        | Gdk.EventMask.POINTER_MOTION_MASK)
        self.connect("button-press-event", self._press)
        self.connect("motion-notify-event", self._motion)
        self.connect("button-release-event", self._release)
        self._win_drag = None
        # Edges are watched in the CAPTURE phase, in this window's own coordinates:
        # before any child sees the event. Watched from the window's own handlers,
        # a child that eats motion (the map canvas) left the resize cursor stuck
        # on, and a child passing motion up gave child-relative coordinates, so the
        # bands were wrong (2026-10-30).
        self._edge_motion = Gtk.EventControllerMotion.new(self)
        self._edge_motion.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._edge_motion.connect("motion", self._edge_moved)
        self._edge_motion.connect("leave", lambda *_: None if self._win_resize else self._set_cursor(None))
        # GestureDrag, not GestureMultiPress: a click gesture cancels itself once the
        # pointer moves, so its "released" never came and the resize never ended.
        self._edge_press = Gtk.GestureDrag.new(self)
        self._edge_press.set_button(1)
        self._edge_press.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        self._edge_press.connect("drag-begin", self._edge_pressed)
        self._edge_press.connect("drag-update", lambda *_: self._edge_resize())
        self._edge_press.connect("drag-end", self._edge_released)
        self._edge_press.connect("cancel", self._edge_released)
        # Something fullscreen can be raised over us after we map; re-raise cheaply.
        GLib.timeout_add_seconds(3, self._keep_on_top)

    # ---- placement --------------------------------------------------------
    def monitor(self):
        return by_model(self.state.get("monitor", "primary"))

    def place(self):
        g = self.monitor().get_geometry()
        w, h = self.get_size()
        x = min(max(self.state.get("x", 40), 0), max(g.width - w, 0))
        y = min(max(self.state.get("y", 40), 0), max(g.height - h, 0))
        self.move(g.x + x, g.y + y)

    def show_panel(self):
        self.show_all()
        if "pw" in self.state:                       # size the user dragged it to last time
            self.apply_size(self.state["pw"], self.state["ph"])
        self.place()
        self.raise_top()
        self._set_visible(True)

    def hide_panel(self):
        self.hide()
        self._set_visible(False)

    def toggle(self, *_):
        self.hide_panel() if self.get_visible() else self.show_panel()

    def set_move_button(self, btn):
        """The header's move-to-other-screen button: only shown while there is another screen.
        no_show_all, or show_all() would bring it back on a single monitor."""
        self.move_btn = btn
        btn.set_no_show_all(True)
        btn.set_visible(multi())

    def update_move_button(self):
        btn = getattr(self, "move_btn", None)
        if btn is not None:
            btn.set_visible(multi())

    def to_other_monitor(self, *_):
        if not multi():
            return                 # nowhere to go (the Shift+hotkey lands here too)
        self.state["monitor"] = other(self.monitor()).get_model()
        self.on_save()
        if self.get_visible():
            self.place()
        else:
            self.show_panel()

    def _set_visible(self, v):
        if self.state.get("visible") != v:
            self.state["visible"] = v
            self.on_save()

    def _keep_on_top(self):
        if self.get_visible():
            self.raise_top()
        return True

    # ---- resizing (override-redirect windows get no WM resize either) ----------
    def apply_size(self, w, h):
        """Make the panel w x h. Panels whose content scrolls or draws (needed,
        map) override this to grow that content instead."""
        self.set_size_request(int(w), int(h))
        self.resize(int(w), int(h))

    def _zone(self, x, y):
        """Resize zone at (x, y) in this window's coordinates, or None."""
        W, H = self.get_allocated_width(), self.get_allocated_height()
        e = self.EDGE
        z = ("t" if y < e else "b" if y > H - e else "") + ("l" if x < e else "r" if x > W - e else "")
        return z or None

    def _root_pointer(self):
        ev = Gtk.get_current_event()
        ok, x, y = ev.get_root_coords() if ev else (False, 0, 0)
        if not ok:
            _s, x, y = self.get_display().get_default_seat().get_pointer().get_position()
        return x, y

    def _edge_moved(self, _c, x, y):
        if not self._win_resize and not self._win_drag:
            self._set_cursor(self._zone(x, y))

    def _edge_resize(self):
        if self._win_resize:
            zone, sx, sy, x0, y0, W0, H0 = self._win_resize
            rx, ry = self._root_pointer()
            dx, dy = rx - sx, ry - sy
            mw, mh = self.MIN_SIZE
            nw = W0 + dx if "r" in zone else W0 - dx if "l" in zone else W0
            nh = H0 + dy if "b" in zone else H0 - dy if "t" in zone else H0
            nw, nh = max(mw, nw), max(mh, nh)
            nx = x0 + (W0 - nw) if "l" in zone else x0
            ny = y0 + (H0 - nh) if "t" in zone else y0
            self.apply_size(nw, nh)
            self.move(int(nx), int(ny))
            self._resized_to = (int(nx), int(ny), int(nw), int(nh))

    def _edge_pressed(self, g, x, y):
        zone = self._zone(x, y)
        if not zone:
            g.set_state(Gtk.EventSequenceState.DENIED)     # not an edge: children get the click
            return
        rx, ry = self._root_pointer()
        X, Y = self.get_position()
        W, H = self.get_size()
        self._win_resize = (zone, rx, ry, X, Y, W, H)
        self._resized_to = None
        g.set_state(Gtk.EventSequenceState.CLAIMED)        # an edge: nothing underneath gets it

    def _edge_released(self, *_):
        if self._win_resize:
            self._win_resize = None
            if self._resized_to:
                # what we asked for: get_size() can still be the old size here,
                # since X applies the resize asynchronously
                x, y, w, h = self._resized_to
                self.state.update(pw=w, ph=h)
                self._save_place(x, y, w, h)               # left/top edges move it too

    def _set_cursor(self, zone):
        if zone == self._cursor_zone or not self.get_window():
            return
        self._cursor_zone = zone
        cur = Gdk.Cursor.new_from_name(self.get_display(), self.CURSORS[zone]) if zone else None
        self.get_window().set_cursor(cur)

    # ---- manual drag (override-redirect windows get no WM move) ---------------
    def _press(self, w, ev):
        if ev.button == 1 and not self._win_resize:          # edges are handled by _edge_pressed
            x, y = self.get_position()
            self._win_drag = (ev.x_root, ev.y_root, x, y)
        return False

    def _motion(self, w, ev):
        if self._win_drag and not self._win_resize:
            sx, sy, wx, wy = self._win_drag
            self.move(int(wx + ev.x_root - sx), int(wy + ev.y_root - sy))
        return False

    def _release(self, w, ev):
        if self._win_drag and ev.button == 1:
            self._win_drag = None
            self._save_place()
        return False

    def _save_place(self, x=None, y=None, w_=None, h_=None):
        if x is None:
            x, y = self.get_position()
            w_, h_ = self.get_size()
        # Whichever monitor holds the panel's centre now owns it.
        d = Gdk.Display.get_default()
        mon = d.get_monitor_at_point(x + w_ // 2, y + h_ // 2)
        g = mon.get_geometry()
        self.state.update(monitor=mon.get_model(), x=x - g.x, y=y - g.y)
        self.on_save()

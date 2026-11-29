"""Markers drawn over Arc's own map. Click-through: every click, drag and scroll
goes to the game (empty X input shape), so Arc's map works as normal."""
import math
import sys
import time

import cairo
import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from . import ingame  # noqa: E402
from . import markers  # noqa: E402
from .map_draw import BIG, EXIT_RGB, draw_route, draw_route_numbers, draw_target_line, hover_lines, pretty  # noqa: E402
from .maps import MAPS  # noqa: E402

HOVER_PX = 10
# Prediction: draw where Arc's map WILL be when our frame reaches the screen,
# not where it was in the screenshot. LEAD covers compositing/scan-out;
# MAX_PRED caps how far ahead we ever extrapolate (overshoot on a sudden stop
# is bounded by speed x MAX_PRED, and the follower zeroes speed within ~33 ms).
LEAD_S = 0.024          # measured: 0.012 left dots 12 ms behind the map (clip 5)
MAX_PRED_S = 0.10
PRED_FPS = 60
# Until the tracker has found your arrow this open, badges this close (screen px) to where
# it should be are not drawn: our tracked-quest pins sat exactly on it in saved frames, the
# capture includes this layer, so the tracker could not see the arrow (and neither could you).
ARROW_CLEAR = 30


class InGameLayer(Gtk.Window):
    def __init__(self, app, monitor):
        super().__init__(type=Gtk.WindowType.POPUP)
        self.app, self.mon = app, monitor
        self.mid, self.A, self.Ai = None, None, None
        self.vel, self.t_ref, self._anim = None, 0.0, None
        self.player = None
        self.spots = []                    # screen positions drawn last frame (viewport coords)
        self.hover = None
        self.label_box = None              # hover label rect, so the tracker can ignore it
        self.number_spots = []             # numbers on the closest caches, ditto
        screen = self.get_screen()
        if screen.get_rgba_visual():
            self.set_visual(screen.get_rgba_visual())
        self.set_app_paintable(True)
        self._place(monitor.get_geometry())
        self.connect("draw", self._paint)
        self.connect("realize", lambda w: w.input_shape_combine_region(cairo.Region()))   # click-through
        GLib.timeout_add(100, self._poll_pointer)
        # Hotplug, resolution change, sleep/wake re-enumeration: the monitor the game is on
        # can move or resize under us (DP-0/DP-1 swap between boots). Each of these fires
        # several signals in a burst, so they only arm a debounce timer.
        self._mon_timer = None
        scr = Gdk.Screen.get_default()
        scr.connect("monitors-changed", self._monitors_changed)
        scr.connect("size-changed", self._monitors_changed)

    def _place(self, g):
        """Size and position the layer for monitor geometry g."""
        self.geom = (g.x, g.y, g.width, g.height)
        self.vx1, self.vy1, vx2, vy2 = ingame._scaled(ingame.VIEW, g)
        self.move(g.x + self.vx1, g.y + self.vy1)
        self.set_default_size(vx2 - self.vx1, vy2 - self.vy1)
        self.resize(vx2 - self.vx1, vy2 - self.vy1)
        self.panels = [tuple(v - o for v, o in zip(ingame._scaled(b, g), (self.vx1, self.vy1) * 2))
                       for b in ingame.PANELS]

    def _monitors_changed(self, *_):
        if self._mon_timer is None:
            self._mon_timer = GLib.timeout_add(500, self._resolve_monitor)

    def _resolve_monitor(self):
        self._mon_timer = None
        try:
            from . import overlay
            mon = overlay.primary()          # the same choice the app made at startup
            g = mon.get_geometry()
            self.mon = mon
            if (g.x, g.y, g.width, g.height) != self.geom:
                self._place(g)
                self.queue_draw()
            # app.py builds this layer before the tracker, so it may not exist yet; compare
            # with the tracker's own geometry, not ours, so a missed change still gets through.
            t = getattr(self.app, "tracker", None)
            if t is not None and (t.g.x, t.g.y, t.g.width, t.g.height) != (g.x, g.y, g.width, g.height):
                t.set_geometry(g)
        except Exception as e:
            print(f"ingame layer: monitor change not handled: {e!r}", file=sys.stderr, flush=True)
        return False

    # called on the main loop by the app with each tracker result
    def update(self, mid, A, vel=None, t_ref=0.0, player=None):
        self.mid, self.A, self.vel, self.t_ref = mid, A, vel, t_ref
        self.player = player
        self.Ai = None if A is None else _invert(A)
        if mid and self.app.prefs["ingame"]["enabled"]:
            # Stay mapped while the map is open and just paint nothing when A is None (a zoom
            # in progress). Unmapping/remapping an override-redirect window over the fullscreen
            # game on every zoom can make the compositor flip unredirect: hitch / flicker.
            if not self.get_visible():
                self.show_all()
                self.get_window().raise_()        # only when showing: not on every publish
            if A is None:
                self._forget()                    # so the tracker doesn't mask stale badges
            self.queue_draw()
            if A is not None and self._moving() and self._anim is None:   # redraw between tracker updates
                self._anim = GLib.timeout_add(int(1000 / PRED_FPS), self._tick)
        elif self.get_visible():
            self.hide()
            self._forget()

    def _forget(self):
        self.spots = []
        self.number_spots = []
        self.label_box = None
        self.hover = None

    def _arrow_clear_at(self, Ai):
        """Screen point where your arrow should be while the tracker is still looking
        for it this open, else None (found, guessed, or unknown)."""
        t = getattr(self.app, "tracker", None)
        ow = getattr(t, "open_world", None)
        if ow is None or getattr(t, "arrow_found", True) or getattr(t, "arrow_guessed", True):
            return None
        return (Ai[0, 0] * ow[0] + Ai[0, 1] * ow[1] + Ai[0, 2],
                Ai[1, 0] * ow[0] + Ai[1, 1] * ow[1] + Ai[1, 2])

    def _moving(self):
        return self.vel is not None and bool(self.vel.any())

    def _tick(self):
        if not (self.get_visible() and self._moving()):
            self._anim = None
            self.queue_draw()                  # final, un-extrapolated position
            return False
        self.queue_draw()
        return True

    def _predicted_Ai(self):
        """Inverse transform for NOW: the tracker's A pushed along the map's
        velocity by the time since its frame (+ display lead), capped."""
        if not self._moving():
            return self.Ai
        dt = min(time.monotonic() - self.t_ref + LEAD_S, MAX_PRED_S)
        A = self.A.copy()
        A[:, 2] -= A[:, :2] @ (self.vel * dt)  # content moves further by vel*dt
        return _invert(A)

    def _markers(self):
        mp = self.app.map_panel
        return mp.shown if mp.mid == self.mid else []

    def _to_screen(self, d, Ai=None):
        m = MAPS[self.mid]
        wx, wy = m.to_px(d["lat"], d["lng"], ingame.REF_ZOOM)
        Ai = self.Ai if Ai is None else Ai
        return Ai[0, 0] * wx + Ai[0, 1] * wy + Ai[0, 2], Ai[1, 0] * wx + Ai[1, 1] * wy + Ai[1, 2]

    def _paint(self, w, cr):
        cr.set_operator(cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        if self.Ai is None:
            return False
        Ai = self._predicted_Ai()
        W, H = w.get_allocated_width(), w.get_allocated_height()
        cr.rectangle(0, 0, W, H)                  # everything except Arc's panels
        for x1, y1, x2, y2 in self.panels:
            cr.rectangle(x2, y1, x1 - x2, y2 - y1)  # reversed winding = hole
        cr.set_fill_rule(cairo.FILL_RULE_WINDING)
        cr.clip()
        scale = 1 / math.hypot(self.A[0, 0], self.A[1, 0])     # screen px per z4 world px
        # Arc's three zoom levels are 0.30 / 0.60 / 0.90 screen px per world px
        size = 18 if scale < 0.45 else 22 if scale < 0.75 else 26
        rpts = []
        mp = self.app.map_panel
        if mp.mid == self.mid:                    # the route shown in the map window, if any
            for lat, lng, lab, _s in mp._route_pts():
                x, y = self._to_screen({"lat": lat, "lng": lng}, Ai)
                rpts.append((x, y, lab))
        draw_route(cr, rpts)
        # closest caches during a Hurricane or Cold Snap: not filtered by _in_panel, the clip
        # hides those and the numbers must stay 1, 2, 3
        tpts = [(*self._to_screen(d, Ai), "") for d in mp.targets] if mp.mid == self.mid else []
        me = mp.me.get(self.mid)
        exits = mp.exits if mp.mid == self.mid else []
        if me and (tpts or exits):
            s = 2 ** ingame.REF_ZOOM
            wx, wy = me[0] * s, me[1] * s
            you = (Ai[0, 0] * wx + Ai[0, 1] * wy + Ai[0, 2], Ai[1, 0] * wx + Ai[1, 1] * wy + Ai[1, 2])
            if exits:
                draw_target_line(cr, you, self._to_screen(exits[0][0], Ai), EXIT_RGB)
            if tpts:
                draw_target_line(cr, you, tpts[0])
        spots = []
        clear = self._arrow_clear_at(Ai)
        for d in sorted(self._markers(), key=lambda d: (bool(d.get("tracked") or d.get("exit")), d["subcategory"] in BIG)):
            x, y = self._to_screen(d, Ai)
            if not (-30 < x < W + 30 and -30 < y < H + 40) or self._in_panel(x, y):
                continue
            if clear and (x - clear[0]) ** 2 + (y - clear[1]) ** 2 < ARROW_CLEAR ** 2:
                continue                          # would sit on your arrow: not drawn, not in spots
            marked = d.get("tracked") or d.get("exit")
            sz = size + 10 if marked else size + 4 if d["subcategory"] in BIG else size
            cx, cy, r = markers.draw(cr, d["category"], d["subcategory"], x, y, sz,
                                     0.45 if d.get("off_event") or d.get("other_floor") else 1.0)
            if d.get("tracked"):
                markers.ring(cr, cx, cy, r)
            elif d.get("exit"):
                markers.ring(cr, cx, cy, r, EXIT_RGB)
            spots.append((cx, cy, r, d))
        self.spots = spots
        draw_route_numbers(cr, [p_ for p_ in rpts if not self._in_panel(p_[0], p_[1])])
        draw_route_numbers(cr, tpts)
        self.number_spots = [(x + 11, y - 22, 9) for x, y, _l in tpts]    # see draw_route_numbers
        self.label_box = None
        if self.hover:
            self._label(cr, self.hover, W, H)
        return False

    def _in_panel(self, x, y):
        return any(x1 <= x < x2 and y1 <= y < y2 for x1, y1, x2, y2 in self.panels)

    def _label(self, cr, hit, W, H):
        x, y, _r, d = hit
        lines = hover_lines(d, self.app.map_panel)       # full label, as in the map window (2026-11-29 trial)
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(13)
        tw = max(cr.text_extents(t).x_advance for t in lines)
        bw, bh = tw + 16, 19 * len(lines) + 10
        bx = x + 14 if x + 14 + bw < W else x - 14 - bw
        by = min(max(y - bh / 2, 4), H - bh - 4)
        self.label_box = (bx, by, bx + bw, by + bh)
        cr.rectangle(bx, by, bw, bh)
        cr.set_source_rgba(0.05, 0.06, 0.08, 0.92)
        cr.fill()
        for i, t in enumerate(lines):
            cr.set_source_rgb(1, 1, 1) if i == 0 else cr.set_source_rgb(0.72, 0.74, 0.78)
            cr.move_to(bx + 8, by + 21 + 19 * i)
            cr.show_text(t)

    def _poll_pointer(self):
        """Hover labels without taking input: just watch where the pointer is."""
        if self.get_visible() and self.spots:
            g = self.mon.get_geometry()
            _s, px, py = Gdk.Display.get_default().get_default_seat().get_pointer().get_position()
            px, py = px - g.x - self.vx1, py - g.y - self.vy1
            best = None
            for s in reversed(self.spots):          # topmost badge wins
                if (s[0] - px) ** 2 + (s[1] - py) ** 2 <= (s[2] + 2) ** 2:
                    best = s
                    break
            if (best and best[3]) is not (self.hover and self.hover[3]):
                self.hover = best
                self.queue_draw()
        return True

    def spot_list(self):
        """For the tracker: what we drew - badges (centre, radius) and the hover
        label (box) - so it can ignore them in the screen capture."""
        box = self.label_box                   # tracker thread: read once, the paint may reset it
        out = [(x, y, r) for x, y, r, _d in self.spots] + self.number_spots
        return out + [box] if box else out


def _invert(A):
    import numpy as np
    M = np.vstack([A, [0, 0, 1]])
    return np.linalg.inv(M)[:2]

"""Raid state for the map window: what Arc's map told us about your raid (events,
clock, where you are) and the closest caches / exits derived from it. Methods are
mixed into map_panel.MapPanel; they use its attributes (self.p, self.raw, self.me ...)."""
import math
import time

import cairo

from .maps import EVENT_BITS, MAPS

ME_HIDE_S = 30 * 60       # "you were here" marker disappears after this long
# When Arc's own map lists one of these events for this raid (the schedule can't
# tell you what your raid has): mark the event's caches closest to your last known
# position, also from Arc's map, so it only updates when that is opened.
# event -> (category, subcategory, what to call them, the sidebar tick that turns it on)
# Hurricane caches also need their filter ticked. Snow piles (they only give
# Snowballs, for trials and the odd project) have one tick of their own that
# both shows them during a Cold Snap and rings the closest; off by default.
TARGETS = {"Hurricane": ("containers", "hurricane_cache", "Hurricane caches", "hurricane_targets"),
           "Cold Snap": ("events", "snow_pile", "snow piles", "cold_snap_targets")}
TARGET_DEFAULT = {"hurricane_targets": True, "cold_snap_targets": False}
# What Arc's map listed for your raid beats the schedule for this long after the
# last look at it. There is no "raid ended" signal, so afterwards (lobby) the map
# goes back to the schedule.
RAID_KNOWN_S = 15 * 60
TARGET_N = 3
TARGET_STALE_S = 15 * 60  # an older fix is probably a previous raid: mark nothing
TARGET_SAME_SPOT = 0.5    # z0 px: MetaForge lists a few caches twice
# Nearest ways out, marked in every raid from the same fix: (subcategory, how many,
# hover labels). Two extraction points because Arc shuts them down one by one and
# this can't see which are still open; the hatch needs a Raider Hatch Key. Their
# eventConditionMask is ignored: MetaForge's event flags on exits are inconsistent
# (hatches on three maps are flagged as absent from ordinary raids).
EXIT_KINDS = (("extraction", 2, ("Nearest exit", "2nd nearest exit")),
              ("hatch", 1, ("Nearest hatch (needs a Raider Hatch Key)",)))
# Raid clock on the map window: white, amber under 10 min, red under 5.
CLOCK_AMBER_S, CLOCK_RED_S = 10 * 60, 5 * 60


class RaidStateMixin:
    def _raid_events(self):
        """Event names Arc's map listed for the raid on this map (() = none), or
        None when that isn't known recently enough."""
        r = self.raid_events.get(self.mid)
        return r[0] if r and time.time() - r[1] <= RAID_KNOWN_S else None

    def _active_event_bits(self):
        """(marker bits, event names) in effect on this map: what Arc's map listed
        for your raid if known, else the schedule. A scheduled event is an option
        when queueing, not something every raid on the map has."""
        bits = EVENT_BITS.get(self.mid, {})
        live = self._raid_events()
        if live is None:
            now = time.time() * 1000
            live = [e["name"] for e in self.app.events
                    if e["map"] == self.m.name and e["startTime"] <= now < e["endTime"]]
        return {bits[n] for n in live if n in bits}, list(live)

    def set_raid_events(self, mid, names):
        """Arc's map lists these events for the raid on this map (called on every
        tracker update while its map is open, so it also keeps them fresh)."""
        prev = self.raid_events.get(mid)
        was = prev[0] if prev and time.time() - prev[1] <= RAID_KNOWN_S else None
        self.raid_events[mid] = (tuple(names), time.time())
        if mid == self.mid and was != tuple(names):
            self.rebuild()

    def _closest_caches(self):
        """The TARGET_N event caches nearest your last known position, closest first.
        Straight-line distance; locked-door ones only if nothing else is left. Only
        caches that event really spawns (its bit in the mask), on the floor shown.
        Nothing if Arc's map doesn't list the event or that cache type is filtered off."""
        self.target_kind = None
        me = self.me.get(self.mid)
        if not me or time.time() - me[3] > TARGET_STALE_S:
            return []
        bits = EVENT_BITS.get(self.mid, {})
        # the first event of your raid that has caches here, with its tick on
        pick = next(((ev, *TARGETS[ev]) for ev in (self._raid_events() or ())
                     if ev in TARGETS and ev in bits and self.p.get(TARGETS[ev][3], TARGET_DEFAULT[TARGETS[ev][3]])
                     and self._wanted(*TARGETS[ev][:2])), None)
        if pick is None:
            return []
        ev, cat, sub, self.target_kind, _pref = pick
        ev_bit = bits[ev]
        floor = 1 << self.layer()
        cands = [d for d in self.raw if d["category"] == cat and d["subcategory"] == sub
                 and (d.get("zlayers") or floor) & floor and (d.get("eventConditionMask") or 0) >> ev_bit & 1]
        cands.sort(key=lambda d: (bool(d.get("behindLockedDoor")), math.hypot(d["x0"] - me[0], d["y0"] - me[1])))
        out = []
        for d in cands:
            if all(math.hypot(d["x0"] - o["x0"], d["y0"] - o["y0"]) >= TARGET_SAME_SPOT for o in out):
                out.append(d)
                if len(out) == TARGET_N:
                    break
        return out

    def _nearest_exits(self):
        """[(marker, hover label)] - the ways out nearest your last known position:
        EXIT_KINDS, extraction points first. Straight-line distance, any floor (the
        way out can be on another one; those draw faded). Nothing without a recent fix."""
        me = self.me.get(self.mid)
        if not self.p.get("exit_targets", True) or not me or time.time() - me[3] > TARGET_STALE_S:
            return []
        dist = lambda d: math.hypot(d["x0"] - me[0], d["y0"] - me[1])    # noqa: E731
        out = []
        for sub, n, labels in EXIT_KINDS:
            picked = []
            for d in sorted((d for d in self.raw if d["category"] == "locations" and d["subcategory"] == sub),
                            key=dist):
                if all(math.hypot(d["x0"] - o["x0"], d["y0"] - o["y0"]) >= TARGET_SAME_SPOT for o in picked):
                    picked.append(d)
                    if len(picked) == n:
                        break
            out += zip(picked, labels)
        return out

    # ---- raid clock ---------------------------------------------------------------
    def set_raid_clock(self, mid, end):
        """Arc's map showed the raid ending at `end` (time.time()). It is a countdown,
        so this window keeps counting between looks at Arc's map."""
        if self.raid_clock != (mid, end):
            self.raid_clock = (mid, end)
            self.canvas.queue_draw()

    def _clock_left(self):
        """Seconds left in the raid, or None (unknown, switched off, or over)."""
        if not self.raid_clock or not self.p.get("raid_clock", True):
            return None
        left = self.raid_clock[1] - time.time()
        return left if left > 0 else None

    def _clock_tick(self):
        if not self.get_visible():
            return True
        left = self._clock_left()
        if left is None:
            if self._clock_shown:
                self.canvas.queue_draw()         # once more after it runs out, to clear it
        elif not self._clock_shown or self._clock_rect is None or self._clock_band(left) != self._clock_drawn_band:
            self.canvas.queue_draw()             # appearing or changing colour: full redraw
        else:                                    # just the digits: repainting the whole canvas
            bx, by, bw, bh = self._clock_rect    # (tiles + every badge) every second was wasteful
            self.canvas.queue_draw_area(int(bx) - 4, int(by) - 4, int(bw) + 8, int(bh) + 8)
        return True

    @staticmethod
    def _clock_band(left):
        return 2 if left <= CLOCK_RED_S else 1 if left <= CLOCK_AMBER_S else 0

    def _draw_clock(self, cr, W, H):
        left = self._clock_left()
        self._clock_shown = left is not None
        if left is None:
            self._clock_rect = None
            return
        self._clock_drawn_band = self._clock_band(left)
        rgb = (1.0, 0.36, 0.30) if left <= CLOCK_RED_S else (0.95, 0.76, 0.31) if left <= CLOCK_AMBER_S \
            else (1, 1, 1)
        text = f"{int(left) // 60}:{int(left) % 60:02d}"
        mname = MAPS[self.raid_clock[0]].name if self.raid_clock[0] in MAPS else ""
        cr.save()
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(30)
        tw = cr.text_extents("00:00").x_advance      # fixed width: the box must not jitter
        cr.set_font_size(10)
        cap = f"RAID · {mname.upper()}" if mname else "RAID"
        cw = cr.text_extents(cap).x_advance
        bw, bh = max(tw, cw) + 24, 58
        bx, by = (W - bw) / 2, 8
        self._clock_rect = (bx, by, bw, bh)
        cr.rectangle(bx, by, bw, bh)
        cr.set_source_rgba(0.05, 0.06, 0.08, 0.86)
        cr.fill()
        cr.set_source_rgb(0.62, 0.65, 0.70)
        cr.move_to(bx + (bw - cw) / 2, by + 16)
        cr.show_text(cap)
        cr.set_font_size(30)
        cr.set_source_rgb(*rgb)
        cr.move_to(bx + (bw - cr.text_extents(text).x_advance) / 2, by + 47)
        cr.show_text(text)
        cr.restore()

    # ---- you (last seen on Arc's own map) -----------------------------------------
    def set_player(self, mid, x0, y0, heading):
        """Arc's map showed the player arrow at zoom-0 px (x0, y0). Not live: it only
        updates while Arc's map is open, so the marker says how long ago it was."""
        prev = self.me.get(mid)
        self.me[mid] = (x0, y0, heading, time.time())
        # the tracker re-sends every ~2 s while Arc's map is open: only recentre
        # when you have moved, so panning this window meanwhile isn't undone
        moved = prev is None or time.time() - prev[3] > 60 or math.hypot(x0 - prev[0], y0 - prev[1]) > 2
        if mid == self.mid and moved and self.p.get("follow_me", False):
            v = self.view()
            v[1:] = [x0, y0]
            self.save_soon()
        if mid == self.mid:                      # you moved: the closest caches / exits may have changed
            ids = [d["id"] for d in self._closest_caches()]
            exits = [d["id"] for d, _lab in self._nearest_exits()]
            if ids != [d["id"] for d in self.targets] or exits != [d["id"] for d, _lab in self.exits]:
                self.rebuild()
        self.canvas.queue_draw()

    def _draw_me(self, cr, W, H):
        me = self.me.get(self.mid)
        if not me:
            return
        x0, y0, _heading, t = me
        age = time.time() - t
        if age > ME_HIDE_S:
            return
        x, y = self._screen(x0, y0, W, H)
        # full strength for 2 min, then fades to 40% at 15 min
        a = 1.0 if age < 120 else max(0.4, 1.0 - 0.6 * (age - 120) / 780)
        r = 9
        cr.save()
        cr.translate(x, y)
        cr.arc(0, 0, r + 10, 0, 2 * math.pi)            # soft halo so it reads on any tile
        cr.set_source_rgba(0.25, 0.9, 1.0, 0.18 * a)
        cr.fill()
        cr.arc(0, 0, r, 0, 2 * math.pi)                 # no heading: see ingame._find_player
        cr.set_source_rgba(0.25, 0.9, 1.0, a)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, a)
        cr.set_line_width(2)
        cr.stroke()
        cr.restore()
        mins = int(age // 60)
        text = "YOU" + (f" · {mins}m ago" if mins else "")
        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
        cr.set_font_size(11)
        ext = cr.text_extents(text)
        tx, ty = x - ext.width / 2, y + r + 22
        cr.set_source_rgba(0, 0, 0, 0.65 * a)
        cr.rectangle(tx - 4, ty - ext.height - 3, ext.width + 8, ext.height + 6)
        cr.fill()
        cr.set_source_rgba(0.6, 0.95, 1.0, a)
        cr.move_to(tx, ty)
        cr.show_text(text)

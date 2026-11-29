"""Drawing helpers for the map window and the in-game layer: route / target lines,
numbered stops, the shared hover text. Pure cairo / text, no widgets."""
import math

import cairo

from . import markers, pins

BIG = {"extraction", "hatch", "field_depot", "security_breach", "locked_room"}
TARGET_LINE_GAP = 24      # screen px kept clear around you: must not cover Arc's arrow
EXIT_RGB = (0.48, 0.85, 0.56)


def pretty(key):
    return key.replace("_", " ").replace("-", " ").strip().title()


def draw_route(cr, pts, rgb=markers.GOLD):
    """Dashed line (gold unless told otherwise) through a route's stops (screen coords + label)."""
    if len(pts) < 2:
        return
    cr.save()
    cr.set_line_join(cairo.LINE_JOIN_ROUND)
    cr.set_line_cap(cairo.LINE_CAP_ROUND)
    for width, rgba, dash in ((6, (0, 0, 0, 0.55), []), (3, (*rgb, 0.95), [10, 6])):
        cr.set_dash(dash)
        cr.set_line_width(width)
        cr.set_source_rgba(*rgba)
        cr.move_to(pts[0][0], pts[0][1])
        for x, y, _l in pts[1:]:
            cr.line_to(x, y)
        cr.stroke()
    cr.restore()


def draw_target_line(cr, me, target, rgb=markers.GOLD):
    """Dashed line from you (screen coords) to the closest cache (gold) or exit
    (green), stopping short of you: the tracker has to keep finding Arc's arrow
    underneath."""
    dx, dy = target[0] - me[0], target[1] - me[1]
    dist = math.hypot(dx, dy)
    if dist > TARGET_LINE_GAP * 2:
        k = TARGET_LINE_GAP / dist
        draw_route(cr, [(me[0] + dx * k, me[1] + dy * k, ""), (target[0], target[1], "")], rgb)


def draw_route_numbers(cr, pts):
    """Numbered discs on each stop, drawn above the markers."""
    cr.save()
    cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD)
    cr.set_font_size(11)
    for i, (x, y, _l) in enumerate(pts):
        t = str(i + 1)
        cx, cy = x + 11, y - 22                      # beside the marker's head, not on it
        cr.new_path()                                # show_text leaves a current point: no joining line
        cr.arc(cx, cy, 9, 0, 2 * math.pi)
        cr.set_source_rgb(0.95, 0.76, 0.31)
        cr.fill_preserve()
        cr.set_source_rgba(0, 0, 0, 0.8)
        cr.set_line_width(1.5)
        cr.stroke()
        ext = cr.text_extents(t)
        cr.move_to(cx - ext.x_advance / 2, cy + ext.height / 2)
        cr.set_source_rgb(0.08, 0.08, 0.1)
        cr.show_text(t)
    cr.restore()


def hover_lines(d, mp, detail=True):
    """Text lines of a marker's hover label (first line = title). Shared by the map
    window and the in-game layer, which used to carry two drifting copies. mp is the
    MapPanel (quest names, route stop numbers, event names). detail=False is the
    in-game layer: it leaves out the "only/also during" event line and the loot
    areas (the map window shows them)."""
    if d.get("mine"):
        lines = pins.label_lines(d)
    else:
        lines = [markers.style(d["category"], d["subcategory"])["name"] if d["category"] != "quests"
                 else "Quest: " + mp.quest_name(d.get("quest") or d["subcategory"])]
    stop_no = mp._stop_number(d)
    if stop_no:
        lines[0] = f"{stop_no}. {lines[0]}"
    if d.get("target"):
        lines[0] = f"#{d['target']} closest: {lines[0]}"
    if d.get("exit"):
        lines[0] = d["exit"]
        if d.get("other_floor"):
            lines.append("on another floor")
    if d.get("instanceName"):
        lines.append(d["instanceName"])
    if detail:
        mask = d.get("eventConditionMask")
        if mask:
            evs = mp._event_names(mask)
            if evs:
                lines.append(("also during: " if mask & 1 else "only during: ") + ", ".join(evs))
    if d.get("behindLockedDoor"):
        lines.append("behind a locked door")
    if detail and d.get("lootAreas"):
        lines.append(d["lootAreas"])
    return lines

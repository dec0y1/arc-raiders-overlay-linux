"""MetaForge-style map markers: per-subcategory icon badges (pin / square / bare
icon) rendered once with PIL and cached as cairo surfaces.

Style data (names, icons, colours, variants) is MetaForge's own category
config, copied into mf_style.json. Icons are their PNGs from
static.metaforge.app/arc-raiders/map-icons/, cached in ~/.cache/arc-overlay/mficons.
"""
import json
import threading
import time
import urllib.request
from pathlib import Path

import cairo
import numpy as np
from PIL import Image, ImageDraw

from . import config, store

STYLE = json.load(open(Path(__file__).with_name("mf_style.json")))
CATS = STYLE["categories"]
ICON_BASE = STYLE["icon_base"]
ICON_DIR = config.CACHE_DIR / "mficons"
BADGE_DIR = config.CACHE_DIR / "mfbadges"       # PNGs for GTK widgets (sidebar)
SS = 4                                            # supersampling for smooth edges

_SUBS = {(c, s["key"]): s for c, v in CATS.items() for s in v["subs"]}
_cache = {}
_lock = threading.Lock()
RETRY_S = 60                    # after a failed icon download, leave it alone this long
_inflight = set()               # icon files being downloaded right now
_failed = {}                    # icon file -> time.time() of the last failure
_waiting = {}                   # icon file -> badge cache keys drawn without it (placeholders)
on_icon = None                  # set by the app: called (from a worker thread) when an icon lands


def _hex(c, default="#888888"):
    c = (c or default).lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)
    return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))


MINE = {"name": "My pin", "icon": None, "variant": "pin", "bg": "#f2c14e", "tint": None, "scale": 1.15}


def style(cat, sub):
    """Resolved style dict: name, icon file, variant, bg, tint, scale."""
    if cat == "mine":                               # your own pins (pins.py)
        return dict(MINE)
    top = CATS.get(cat, {})
    s = _SUBS.get((cat, sub), {})
    return {
        "name": s.get("name") or sub.replace("_", " ").replace("-", " ").title(),
        # Spotter has no icon in MetaForge's config; give it a generic ARC drone
        "icon": s.get("url") or top.get("url") or ("droid.png" if cat == "arc" else None),
        "variant": s.get("variant") or top.get("variant", "pin"),
        "bg": s.get("bgColor") or top.get("bgColor"),
        "tint": s.get("tint") or top.get("tint"),
        "scale": float(s.get("scale") or top.get("scale") or 1),
    }


def cat_name(cat):
    if cat == "mine":
        return "My pins"
    return CATS.get(cat, {}).get("name") or cat.title()


def sub_order(cat):
    """MetaForge's display order for a category's subcategories."""
    return [s["key"] for s in CATS.get(cat, {}).get("subs", [])]


def _download(fname):
    """Fetch one icon file (worker threads only). True if it is on disk afterwards."""
    p = ICON_DIR / fname
    if p.exists():
        return True
    with _lock:
        if fname in _inflight or time.time() - _failed.get(fname, 0) < RETRY_S:
            return False
        _inflight.add(fname)
    ok = False
    try:
        ICON_DIR.mkdir(parents=True, exist_ok=True)
        req = urllib.request.Request(ICON_BASE + fname, headers={"User-Agent": store.UA})
        with urllib.request.urlopen(req, timeout=10) as r:
            p.write_bytes(r.read())
        ok = True
    except (OSError, ValueError):
        pass
    with _lock:
        _inflight.discard(fname)
        if not ok:
            _failed[fname] = time.time()
        keys = _waiting.pop(fname, ()) if ok else ()
        for k in keys:                          # drawn as a placeholder: re-render with the icon
            _cache.pop(k, None)
    if ok and on_icon:
        on_icon()
    return ok


def _fetch_bg(fname):
    with _lock:
        if fname in _inflight or time.time() - _failed.get(fname, 0) < RETRY_S:
            return
    threading.Thread(target=_download, args=(fname,), daemon=True).start()


def _icon(fname, block=False):
    """The icon as PIL RGBA, or None. Never touches the network unless block=True
    (prefetch's worker thread): drawing runs on the GTK main thread and must not
    wait on it. A missing icon is fetched in the background instead."""
    if not fname:
        return None
    p = ICON_DIR / fname
    if not p.exists():
        if block:
            _download(fname)
        else:
            _fetch_bg(fname)
    try:
        return Image.open(p).convert("RGBA")
    except OSError:
        return None


def _tinted(im, tint):
    if not tint:
        return im
    r, g, b = _hex(tint)
    a = np.asarray(im).copy()
    a[..., 0], a[..., 1], a[..., 2] = r, g, b
    return Image.fromarray(a)


def render(cat, sub, size):
    """PIL RGBA badge and its anchor (x, y) in badge pixels (the map point)."""
    st = style(cat, sub)
    s = max(8, int(round(size * st["scale"])))
    icon = _icon(st["icon"])
    v = st["variant"]
    if v == "pin":
        w, h = s, int(s * 1.3)
        im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        bg = _hex(st["bg"])
        R = s * SS / 2
        d.polygon([(R * 0.45, R * 1.55), (R * 1.55, R * 1.55), (R, h * SS - SS)], fill=bg + (255,),
                  outline=(255, 255, 255, 230), width=SS + 1)    # white edge: visible on dark ground
        d.ellipse([SS, SS, w * SS - SS, w * SS - SS], fill=bg + (255,), outline=(255, 255, 255, 230), width=SS + 1)
        if icon:
            k = int(s * 0.62 * SS)
            ic = _tinted(icon, st["tint"]).resize((k, k), Image.LANCZOS)
            im.alpha_composite(ic, (int(R - k / 2), int(R - k / 2)))
        elif cat == "mine":                         # your pin: gold with a dark centre dot
            k = R * 0.38
            d.ellipse([R - k, R - k, R + k, R + k], fill=(20, 22, 28, 255))
        anchor = (w / 2, h - 1)
    elif v == "square":
        w = h = s
        im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        d = ImageDraw.Draw(im)
        d.rounded_rectangle([SS, SS, w * SS - SS, h * SS - SS], radius=s * SS * 0.18,
                            fill=_hex(st["bg"], "#ffffff") + (255,), outline=(0, 0, 0, 200), width=SS)
        if icon:
            k = int(s * 0.72 * SS)
            ic = _tinted(icon, st["tint"]).resize((k, k), Image.LANCZOS)
            im.alpha_composite(ic, (int((w * SS - k) / 2), int((h * SS - k) / 2)))
        anchor = (w / 2, h / 2)
    else:                                           # "none": the bare icon (husks)
        w = h = s
        im = Image.new("RGBA", (w * SS, h * SS), (0, 0, 0, 0))
        if icon:
            ic = icon.resize((w * SS, h * SS), Image.LANCZOS)
            im.alpha_composite(ic)
        else:
            ImageDraw.Draw(im).ellipse([0, 0, w * SS - 1, h * SS - 1], fill=_hex(st["bg"]) + (255,))
        anchor = (w / 2, h / 2)
    return im.resize((w, h), Image.LANCZOS), anchor


def badge(cat, sub, size):
    """(cairo.ImageSurface, anchor_x, anchor_y) - cached per (cat, sub, size)."""
    key = (cat, sub, int(size))
    with _lock:
        hit = _cache.get(key)
    if hit:
        return hit
    icon = style(cat, sub)["icon"]
    missing = bool(icon) and not (ICON_DIR / icon).exists()   # then this is a placeholder
    im, (ax, ay) = render(cat, sub, size)
    a = np.asarray(im, dtype=np.uint16)
    alpha = a[..., 3:4]
    pre = a[..., :3] * alpha // 255                 # cairo wants premultiplied BGRA
    bgra = np.dstack([pre[..., 2], pre[..., 1], pre[..., 0], a[..., 3]]).astype(np.uint8)
    h, w = bgra.shape[:2]
    stride = cairo.ImageSurface.format_stride_for_width(cairo.FORMAT_ARGB32, w)
    buf = bytearray(stride * h)
    rows = np.frombuffer(buf, np.uint8).reshape(h, stride)
    rows[:, :w * 4] = bgra.reshape(h, w * 4)
    surf = cairo.ImageSurface.create_for_data(buf, cairo.FORMAT_ARGB32, w, h, stride)
    hit = (surf, ax, ay, buf)                       # keep buf alive with the surface
    with _lock:
        if missing:
            if (ICON_DIR / icon).exists():          # landed while rendering: don't keep the placeholder
                return hit
            _waiting.setdefault(icon, set()).add(key)   # dropped from _cache when the icon lands
        _cache[key] = hit
    return hit


def badge_png(cat, sub, size=18):
    """Path to a PNG of the badge, for Gtk.Image in the sidebar."""
    p = BADGE_DIR / f"{cat}__{sub}__{size}.png"
    if not p.exists():
        BADGE_DIR.mkdir(parents=True, exist_ok=True)
        im, _ = render(cat, sub, size)
        icon = style(cat, sub)["icon"]
        if icon and not (ICON_DIR / icon).exists():   # icon still downloading: don't keep the placeholder
            p = BADGE_DIR / f"pending__{cat}__{sub}__{size}.png"
        im.save(p)
    return str(p)


def prefetch():
    """Download every icon the style references (call from a worker thread)."""
    for v in CATS.values():
        _icon(v.get("url"), block=True)
        for s in v["subs"]:
            _icon(s.get("url"), block=True)


def draw(cr, cat, sub, x, y, size, alpha=1.0):
    """Draw a badge with its anchor at (x, y). Returns (cx, cy, r): the visual
    centre and radius, for hover hit-testing and for masking our own markers
    out of screen captures."""
    surf, ax, ay, _buf = badge(cat, sub, size)
    w, h = surf.get_width(), surf.get_height()
    left, top = x - ax, y - ay
    cr.save()
    cr.set_source_surface(surf, left, top)
    cr.rectangle(left, top, w, h)          # paint only the badge, not the whole clip
    if alpha >= 1:
        cr.fill()
    else:
        cr.clip()
        cr.paint_with_alpha(alpha)
    cr.restore()
    if style(cat, sub)["variant"] == "pin":
        return left + w / 2, top + w / 2, w / 2       # the round head
    return left + w / 2, top + h / 2, max(w, h) / 2


GOLD = (0.95, 0.76, 0.31)


def ring(cr, cx, cy, r, rgb=GOLD):
    """Highlight ring with a dark edge: gold for a tracked spot, green for an exit."""
    cr.save()
    cr.arc(cx, cy, r + 5, 0, 6.2832)
    cr.set_source_rgba(0, 0, 0, 0.6)
    cr.set_line_width(5)
    cr.stroke_preserve()
    cr.set_source_rgb(*rgb)
    cr.set_line_width(2.5)
    cr.stroke()
    cr.restore()

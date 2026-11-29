"""Item scanner: find Arc's tooltip near the cursor -> tesseract -> item-name match.

Arc's item tooltip is a cream panel with the name in bold capitals near the
top. The scanner locates that panel by colour and reads only inside it, so
text elsewhere on screen (menus, our own card, the other monitor) can never
be matched. No panel near the cursor means "no tooltip", not a guess.

Screen capture only (XGetImage on the root window, like OBS). Never touches
the game process.
"""
import json
import os
import re
import subprocess
import time
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from io import BytesIO

import numpy as np
from PIL import Image, ImageGrab, ImageOps

from . import config
from .model import norm

SAMPLES = config.CACHE_DIR / "samples"
KEEP_SAMPLES = 60
SEARCH_X, SEARCH_Y = 650, 700     # look this far from the cursor for the panel
MIN_W, MIN_H = 250, 150           # smallest plausible tooltip, px at 1080p
NAME_ZONE = 0.45                  # the name sits in the top part of the panel
MIN_SCORE = 0.88


@dataclass
class Line:
    text: str
    height: int
    top: int
    left: int
    conf: float


@dataclass
class Result:
    item_id: str | None
    score: float
    text: str                          # the OCR line that matched
    lines: list = field(default_factory=list)
    ms: dict = field(default_factory=dict)
    box: tuple | None = None           # tooltip panel in image coords, None = not found


def grab_monitor(geom):
    """Full-monitor screenshot as RGB (fast: one XGetImage)."""
    return ImageGrab.grab(bbox=(geom.x, geom.y, geom.x + geom.width, geom.y + geom.height),
                          xdisplay=None).convert("RGB")


def _runs(flags, gap=0):
    """[(start, end)] of True runs, bridging gaps of up to `gap` False entries."""
    out, start, last = [], None, None
    for i, f in enumerate(flags):
        if f:
            if start is None:
                start = i
            elif i - last > gap + 1:
                out.append((start, last + 1))
                start = i
            last = i
    if start is not None:
        out.append((start, last + 1))
    return out


def _dist(a, b, p):
    return 0 if a <= p < b else min(abs(p - a), abs(p - b))


def find_tooltip(img, cx, cy):
    """Bounding box of the cream tooltip panel nearest the cursor, or None."""
    W, H = img.size
    x0, y0 = max(cx - SEARCH_X, 0), max(cy - SEARCH_Y, 0)
    x1, y1 = min(cx + SEARCH_X, W), min(cy + SEARCH_Y, H)
    a = np.asarray(img.crop((x0, y0, x1, y1)), dtype=np.int16)
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    cream = (r >= 205) & (g >= 188) & (b >= 165) & (r - b >= 12) & (r - b <= 60) & (r >= g) & (g >= b)
    cols = _runs(cream.sum(0) >= MIN_H * 0.8, gap=3)
    cols = [c for c in cols if c[1] - c[0] >= MIN_W]
    if not cols:
        return None
    xa, xb = min(cols, key=lambda c: _dist(c[0], c[1], cx - x0))
    cover = cream[:, xa:xb].mean(1)
    rows = [rr for rr in _runs(cover >= 0.45, gap=10) if rr[1] - rr[0] >= MIN_H]
    if not rows:
        return None
    ya, yb = min(rows, key=lambda rr: _dist(rr[0], rr[1], cy - y0))
    return (x0 + xa, y0 + ya, x0 + xb, y0 + yb)


def ocr(img):
    buf = BytesIO()
    img.save(buf, format="PNG")
    # One core at nice 10: tesseract otherwise fans out over every core via
    # OpenMP, which is exactly the kind of burst that could hitch the game.
    out = subprocess.run(["nice", "-n", "10", "tesseract", "stdin", "stdout", "--psm", "11", "-l", "eng", "tsv"],
                         input=buf.getvalue(), capture_output=True, timeout=15,
                         env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.decode(errors="replace")
    groups = {}
    for row in out.splitlines()[1:]:
        f = row.split("\t")
        if len(f) < 12 or f[0] != "5" or not f[11].strip() or float(f[10]) < 0:
            continue
        groups.setdefault((f[2], f[3], f[4]), []).append(f)     # block, paragraph, line
    lines = []
    for ws in groups.values():
        hs = sorted(int(w[9]) for w in ws)
        lines.append(Line(" ".join(w[11] for w in ws), hs[len(hs) // 2],
                          min(int(w[7]) for w in ws), min(int(w[6]) for w in ws),
                          sum(float(w[10]) for w in ws) / len(ws)))
    lines.sort(key=lambda l: (l.top, l.left))
    return lines


def ocr_norm(text):
    """norm() plus fixes for Arc's font: the numeral I reads as ! or | or l or 1."""
    toks = []
    for t in text.replace("!", "I").replace("|", "I").split():
        if re.fullmatch(r"[Il1]{1,3}", t):
            t = "I" * len(t)
        elif re.fullmatch(r"[Il1][Vv]", t):
            t = "IV"
        elif re.fullmatch(r"[Vv][Il1]{0,3}", t):
            t = "V" + "I" * (len(t) - 1)
        toks.append(t)
    return norm(" ".join(toks))


def _caps(text):
    letters = [c for c in text if c.isalpha()]
    return bool(letters) and sum(c.isupper() for c in letters) / len(letters) >= 0.8


def match(lines, names, zone_bottom=None):
    """Best (score, item_id, text). Lines below `zone_bottom` (px) are ignored.

    Arc prints the item name in CAPITALS at the top of the tooltip, while item
    names mentioned elsewhere in it ("Used to craft: ... Energy Clip", ammo
    types) are in normal case. So capitals and position decide, not height:
    descenders make a lowercase "Energy Clip" box taller than the name's.
    """
    if zone_bottom is not None:
        lines = [l for l in lines if l.top < zone_bottom]
    if not lines:
        return 0.0, None, ""
    span = zone_bottom or (max(l.top for l in lines) + 1)
    cands = []
    for i, l in enumerate(lines):
        cands.append((l.text, l.top))
        if i + 1 < len(lines) and lines[i + 1].top - l.top < l.height * 2.5:
            cands.append((l.text + " " + lines[i + 1].text, l.top))   # names wrap onto 2 lines
    best = (0.0, None, "")
    for text, top in cands:
        n = ocr_norm(text)
        if len(n) < 3:
            continue
        bonus = (0.10 if _caps(text) else 0.0) + 0.04 * (1 - min(top / span, 1))
        for name, item_id in names.items():
            if abs(len(name) - len(n)) > max(6, len(name) // 2):
                continue
            sm = SequenceMatcher(None, n, name)
            if sm.real_quick_ratio() + bonus < best[0] or sm.quick_ratio() + bonus < best[0]:
                continue
            score = sm.ratio() + bonus
            if score > best[0]:
                best = (score, item_id, text)
    return best


def scan_image(img, cx, cy, names):
    t0 = time.monotonic()
    box = find_tooltip(img, cx, cy)
    t1 = time.monotonic()
    if box is None:
        return Result(None, 0.0, "", [], {"find": int((t1 - t0) * 1000), "ocr": 0, "match": 0})
    crop = img.crop(box)
    crop = crop.resize((crop.width * 2, crop.height * 2), Image.LANCZOS)   # small text OCRs better big
    lines = ocr(ImageOps.autocontrast(crop.convert("L"), cutoff=1))
    t2 = time.monotonic()
    score, item_id, text = match(lines, names, zone_bottom=crop.height * NAME_ZONE)
    t3 = time.monotonic()
    ok = item_id if score >= MIN_SCORE else None
    return Result(ok, score, text, lines,
                  {"find": int((t1 - t0) * 1000), "ocr": int((t2 - t1) * 1000), "match": int((t3 - t2) * 1000)},
                  box)


def save_sample(img, cx, cy, res, item_name):
    SAMPLES.mkdir(parents=True, exist_ok=True)
    stem = time.strftime("%Y%m%d-%H%M%S")
    img.save(SAMPLES / f"{stem}.png")
    with open(SAMPLES / f"{stem}.json", "w") as f:
        json.dump({"cursor": [cx, cy], "matched": item_name, "item_id": res.item_id,
                   "score": round(res.score, 3), "text": res.text, "ms": res.ms, "box": res.box,
                   "lines": [l.__dict__ for l in res.lines]}, f, indent=1)
    for old in sorted(SAMPLES.glob("*.png"))[:-KEEP_SAMPLES]:
        old.unlink(missing_ok=True)
        old.with_suffix(".json").unlink(missing_ok=True)
    return SAMPLES / f"{stem}.png"

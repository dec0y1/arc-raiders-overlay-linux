"""In-game map tracking: is Arc's map open, which map, and where is it pointing.

All from the screen (XGetImage of the game monitor) - never the game process:
- which map: OCR of the title in Arc's map legend ("DAM BATTLEGROUNDS 28:48")
- where: SIFT features of the visible map matched against MetaForge's tiles
  (north-up, so a similarity transform: scale + translation) on one thread,
  and a separate 30 Hz follower that tracks pans by phase correlation.
- when: polls slowly, and immediately when M / Tab / Esc is pressed (X RECORD
  observes those keys without grabbing them - the game still gets them).

Coordinates assume Arc's UI at 1920x1080 and scale linearly to other sizes.
Measured 2026-10-04: SIFT at 0.6x of the viewport = ~100 ms for 80+ inliers.
"""
import io
import re
import os
import subprocess
import threading
import time

import cv2
import numpy as np
from PIL import Image

from . import config, store
from .maps import EVENT_BITS, MAPS

cv2.setNumThreads(1)                     # one core, like the scanner's OCR

REF_ZOOM = 4                             # world-pixel zoom that every transform is expressed in
# References per map: detailed (z4) for normal zooms, coarser (z3) for Arc's
# far zoom-out - at ~0.3 screen px per z4 px the z4 reference matched almost
# nothing (179/225 frames lost, 2026-10-04 clip 3) while z3 matched them all.
REF_LEVELS = (4, 3)
FAR_SCALE = 0.5                          # screen px per z4 px below which z3 is tried first
SCREEN_SCALE = 0.6                       # downscale before SIFT (speed/quality sweet spot)
MIN_INLIERS = 20
# Maps where Arc's map shows one floor at a time and the floors look different, so
# each floor needs its own reference. Verified on saved frames for Stella Montis:
# its bottom floor never locked on (2026-11-01, 11-05) and matches a bottom-floor
# reference at once, with no frame matching the wrong floor. Blue Gate's tunnels
# (Underground layer) the same: 16 of 18 lock-on failures 2026-11-13..28 were Blue
# Gate, the saved fail frame (11-25, tunnels quest) matches an Underground reference
# at z3 and z4 and no Surface one, and the surface frame only the Surface one.
# Spaceport has a second MetaForge layer too, but no frame of Arc showing it has
# been seen yet - add it here once one has.
FLOOR_MAPS = {"stella-montis", "blue-gate"}
FULL_EVERY_S = 0.6                       # full re-match this often while the map moves
FULL_STILL_S = 2.0                       # ...and while it has been still for a while
FOLLOW_MOVING_S = 1 / 30                 # follower rate while the map moves
FOLLOW_STILL_S = 1 / 10                  # ...and while it is still
# Only follow when the map is really moving. On a still map, Arc's own
# animations (ticking timers, the player icon) made the follower creep
# +2..5 px between full matches; a still map measured -0.4 px with full
# matches alone (2026-10-04).
MOTION_MIN = 1.5                         # mean abs grey-level change, quarter res
SETTLE_S = 0.4                           # second match after a drag ends (Arc's easing)
PAN_DEADBAND = 1.5                       # full-res px; smaller "pans" are noise
# Arc's map only moves while you drag it (then eases to a stop) or scroll to
# zoom. Motion with neither is NOT a pan: Arc's tooltip follows the mouse over
# its icons, and the follower read that as the map moving, sliding every marker
# along with the mouse (2026-10-30). Buttons are observed with X RECORD, never grabbed.
PAN_BUTTONS = (1, 2, 3)
SCROLL_BUTTONS = (4, 5, 6, 7)
EASE_S = 0.6                             # after release: Arc's map is still easing
ZOOM_S = 0.5                             # after a wheel step: still zooming
CHECK_S = 1.0                            # unexplained change: full match at most this often
KEY_S = 0.5                              # after M / Tab / Esc: the map may be closing
# A change this big is the whole screen (map closed, menu opened), never a
# tooltip (~1-2): always let it through. Gating it delayed hiding the markers
# on close until the title check noticed, ~1-3 s (2026-10-30).
BIG_CHANGE = 8.0
IDLE_POLL_S = 2.0                        # title check while the map is closed
# After M / Tab / Esc the map may be closing. Titles are read at once and then this
# often (not every 1 s), and a miss in that window plus a failed match closes at once:
# waiting for two misses 1 s apart left ~2 s of failing SIFT matches over gameplay.
KEY_TITLE_S = 0.4
KEY_WINDOW_S = 2.0
REMATCH_MIN_S = 0.33                     # follower: rematch requests while the map is not matched
# Player arrow on Arc's map (for the map window's "you were here" marker).
# A UI icon: its screen size does not change with map zoom. Measured in a squad
# raid on Buried City, 2026-10-23: YOUR arrow is the big light-blue one (legend
# row 1, with a person glyph), H 96-99 S 103-163 V 192-232, ~130-150 px, 20x18.
# Teammates' arrows are smaller and other colours (orange H 21, green H 78).
# Your waypoint pin shares your colour but is a hollow ring: rejected by its hole.
ARROW_HSV_LO = (88, 90, 150)             # OpenCV hue 0-180
ARROW_HSV_HI = (104, 255, 255)
ARROW_AREA = (70, 600)                   # px of the arrow at 1080p
ARROW_SOLIDITY = 0.5                     # area / convex hull area: rejects lines
ARROW_HOLE = 12                          # px: holes smaller than this are noise
ARROW_NEAR = 150                         # px from where the map opened centred on you
PLAYER_STILL_S = 0.3                     # only look on a map that is not moving
# The arrow is not always there to find: in a squad a teammate's arrow sits on top
# of yours (riven-tides / blue-gate frames of 2026-11-11, a squadmate's name tooltip
# at the centre), and one solo frame had no arrow 0.2 s after opening (buried-city,
# 2026-11-12). The next look used to come 2 s later, so a short map check gave no
# position at all - and with it no exit rings and no YOU dot. So: look again every
# ARROW_RETRY_S, and from ARROW_GUESS_AFTER_S on use where the arrow must be - Arc
# opens its map centred on you (the arrow is dead centre in every first frame where
# it can be seen), moved by every pan since. A found arrow always wins.
ARROW_RETRY_S = 0.4
ARROW_LOOKS = 8                          # quick looks per map open
ARROW_GUESS_AFTER_S = 1.0
REF_DIR = config.CACHE_DIR / "ingame"

# Arc's map screen at 1920x1080
TITLE = (1505, 135, 1880, 182)           # legend title: map name + raid timer
TIMER = (1778, 138, 1872, 180)           # the raid's countdown, right of the title's rule line
CLOCK_READS = 3                          # tries per map open; stops once two agree
CLOCK_AGREE_S = 2.0
EVENT_ROWS = (1550, 172, 1880, 232)      # legend rows under the title: the raid's events ("Night Raid")
EVENT_READS = 6                          # tries per map open before "unreadable" counts as not listed
EVENT_RETRY_S = 0.5
# A "not listed" verdict waits this long after the map opens: every read that is
# known to be right (2026-11-04 Hurricane raid) came 1.5 s+ after opening, and a
# legend row that draws late must not read as "no event". "Listed" counts at once.
EVENT_NO_AFTER_S = 1.2
EVENT_WHITE = 190                        # legend text is 230-255; the map behind it measured <= 120
VIEW = (48, 112, 1872, 968)              # the map viewport
PANELS = [(64, 130, 520, 940),           # quest list (left)
          (1505, 130, 1870, 700)]        # legend (right)

# Pan-follower strip in VIEWPORT coords. Its size matters: OpenCV's
# phaseCorrelate returned shifts biased by exactly half a pixel for some image
# sizes - a 967x745 strip (242x186 at quarter res) read every pan +2 px too far
# right, which piled up to 8-17 px while dragging (2026-10-04 clip). 960x744
# (240x186) measured unbiased; widths 240/216 clean, 241/242/224/225 biased.
STRIP = (485, 56, 1445, 800)

# Words of each map's title. Matched fuzzily per word: tesseract read
# "BURIED CITY" as "BURED (CITY" and an exact "BURIED" check never fired
# (Buried City showed nothing, 2026-10-04).
TITLE_WORDS = {"dam": ("DAM", "BATTLEGROUNDS"), "spaceport": ("SPACEPORT",),
               "buried-city": ("BURIED", "CITY"), "blue-gate": ("BLUE", "GATE"),
               "stella-montis": ("STELLA", "MONTIS"), "riven-tides": ("RIVEN", "TIDES"),
               "pendola-pass": ("PENDOLA", "PASS")}
TITLE_MIN = 0.75
TITLE_WHITE_MIN = 0.02                   # share of near-white pixels in the title crop (see read_title)
# Events Arc's legend lists that MetaForge gives no marker bit ("BIRD CITY", seen 5x):
# they count as the raid's event for display ("your raid: Bird City") but spawn nothing,
# so they stay out of maps.EVENT_BITS. map_panel only looks names up in EVENT_BITS
# (`if n in bits`), so an unknown name there is harmless.
NO_BIT_EVENTS = {"buried-city": ("Bird City",)}

# Maps whose exits Arc keeps drawing when the map itself is hidden. Pendola Pass's
# Snowblind covers everything but a small square around you, but its 4 gondola
# exits ("Gondola Transceiver") stay on screen; on 2026-12-10 the 4 icons fitted
# MetaForge's 4 `locations/extraction` points to within 0.7 px. When SIFT finds
# no map, the icons give the transform instead (scale + shift; Arc never rotates).
EXIT_ANCHORS = {"pendola-pass": "extraction"}
EXIT_ICON_PX = (18, 38)        # the icon's box at 1080p, any zoom (24 px; 32 hovered)
EXIT_WHITE = 200
EXIT_FIT_PX = 3.0              # screen px an icon may sit off its exit
EXIT_MIN = 3                   # icons that must fit: 2 fit by chance too easily
EXIT_SCALE = (0.3, 12.0)       # z4 world px per screen px Arc's zoom can give
# tesseract's CLI arms SIGFPE on float overflow, and --psm 7 + a whitelist overflows on
# junk (the game world behind a closed map): 94 core dumps by 2026-11-10. See nofpe.c.
_NOFPE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nofpe.so")
_TESS_ENV = {"OMP_THREAD_LIMIT": "1", **({"LD_PRELOAD": _NOFPE} if os.path.exists(_NOFPE) else {})}
_NOFPE_WARNED = False


def log(msg):
    import sys
    print(time.strftime("%H:%M:%S"), "ingame:", msg, file=sys.stderr, flush=True)


def _warn_no_nofpe():
    """Once: the preload is missing (not built), tesseract runs without it."""
    global _NOFPE_WARNED
    if "LD_PRELOAD" not in _TESS_ENV and not _NOFPE_WARNED:
        _NOFPE_WARNED = True
        log("nofpe.so missing - run ./install.sh (tesseract may crash on junk frames)")


def _scaled(box, g):
    sx, sy = g.width / 1920, g.height / 1080
    return tuple(int(v * (sx if i % 2 == 0 else sy)) for i, v in enumerate(box))


def read_title(img):
    """Map id from the legend title crop, or None (map closed / unknown map).

    Name only (not the rule line or raid timer), x3, Otsu to pure black-on-white,
    capitals-only whitelist. The plain version read "BURIED CITY" as "BURED cmv"
    at full zoom-out, where Arc drops the dark box behind its legend.
    """
    g = np.array(img.convert("L"))
    g = g[:, :int(g.shape[1] * 0.62)]
    # Cheap pre-gate: the title is white text, 7-13% of this crop on all 22 real frames
    # saved so far (min 6.97%, 2026-11-29); a black/closed screen is 0%. Without it
    # tesseract ran every IDLE_POLL_S for the whole session, map open or not.
    if (g >= EVENT_WHITE).mean() < TITLE_WHITE_MIN:
        return None
    g = cv2.resize(g, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    _, b = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    if b.mean() < 128:
        b = 255 - b
    b = cv2.copyMakeBorder(b, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    png = cv2.imencode(".png", b)[1].tobytes()
    _warn_no_nofpe()
    out = subprocess.run(["nice", "-n", "10", "tesseract", "stdin", "stdout", "--psm", "7",
                          "-c", "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZ "],
                         input=png, capture_output=True, timeout=10,
                         env={**os.environ, **_TESS_ENV}).stdout.decode(errors="replace").upper()
    return match_title(out)


def read_event_rows(img):
    """Capitals text of the legend rows that name this raid's events ("" if none readable).

    Keeps only near-white pixels. Otsu (as the title uses) turned the map into
    "text" wherever Arc draws these rows without the dark box behind them:
    'PIK NQ EE A' for a plain player-name row (frames of 2026-10-12/13)."""
    g = np.array(img.convert("L"))
    if (g >= EVENT_WHITE).mean() < 0.002:          # no white text at all: nothing to read
        return ""
    g = cv2.resize(g, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    b = np.where(g >= EVENT_WHITE, 0, 255).astype(np.uint8)
    b = cv2.copyMakeBorder(b, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    png = cv2.imencode(".png", b)[1].tobytes()
    _warn_no_nofpe()
    out = subprocess.run(["nice", "-n", "10", "tesseract", "stdin", "stdout", "--psm", "6",
                          "-c", "tessedit_char_whitelist=ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz "],
                         input=png, capture_output=True, timeout=10,
                         env={**os.environ, **_TESS_ENV}).stdout.decode(errors="replace")
    return " ".join(out.upper().split())


def read_timer(img):
    """Seconds left on the raid countdown beside the map title ("28:38"), or None.
    White text only, digits only. Read 17 of 17 saved frames right (2026-11-12),
    33:46 on Dam included - raids are not all 30 minutes."""
    import re
    g = np.array(img.convert("L"))
    if (g >= EVENT_WHITE).mean() < 0.002:
        return None
    g = cv2.resize(g, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
    b = np.where(g >= EVENT_WHITE, 0, 255).astype(np.uint8)
    b = cv2.copyMakeBorder(b, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    png = cv2.imencode(".png", b)[1].tobytes()
    _warn_no_nofpe()
    out = subprocess.run(["nice", "-n", "10", "tesseract", "stdin", "stdout", "--psm", "7",
                          "-c", "tessedit_char_whitelist=0123456789:"],
                         input=png, capture_output=True, timeout=10,
                         env={**os.environ, **_TESS_ENV}).stdout.decode(errors="replace")
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", "".join(out.split()))
    if not m or int(m.group(1)) > 59 or int(m.group(2)) > 59:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def reads_clean(text):
    """Does OCR'd legend text look like real words (a player name, "NIGHT RAID") rather
    than junk ("AH WOS Y ARS Y I A", "EAE")?"""
    import re
    toks = re.findall(r"[A-Z]+", text)
    return bool(toks) and min(map(len, toks)) >= 3 and max(map(len, toks)) >= 4


def events_in(text, names):
    """Which of these event names the OCR'd legend text lists. Fuzzy per word, like
    the title, and every word of a name must be there ("Night Raid", "Cold Snap")."""
    import re
    from difflib import SequenceMatcher
    toks = re.findall(r"[A-Z]+", text.upper())
    out = []
    for name in names:
        words = re.findall(r"[A-Z]+", name.upper())
        if words and all(any(SequenceMatcher(None, w, t).ratio() >= 0.75 for t in toks) for w in words):
            out.append(name)
    return out


def match_title(text):
    """Map id whose title words best match the OCR'd words, or None."""
    import re
    from difflib import SequenceMatcher
    toks = re.findall(r"[A-Z]{3,}", text.upper())
    best, best_score = None, 0.0
    for mid, words in TITLE_WORDS.items():
        per = [max((SequenceMatcher(None, w, t).ratio() for t in toks), default=0) for w in words]
        if min(per) < 0.65:                         # every title word must be there ("Bird City" != Buried City)
            continue
        score = sum(per) / len(per)
        if score > best_score:
            best, best_score = mid, score
    return best if best_score >= TITLE_MIN else None


def _paint(img, shapes, value, scale=1.0, off=(0, 0)):
    """Paint over our own drawings in a capture: circles (x, y, r) are badges,
    boxes (x1, y1, x2, y2) the hover label. Viewport coords; scale/off map them
    into img (the follower's quarter-res strip)."""
    ox, oy = off
    for sh in shapes:
        if len(sh) == 3:
            x, y, r = sh
            cv2.circle(img, (int((x - ox) * scale), int((y - oy) * scale)), int(r * 1.4 * scale) + 2, value, -1)
        else:
            x1, y1, x2, y2 = (int((v - o) * scale) for v, o in zip(sh, (ox, oy, ox, oy)))
            img[max(y1 - 2, 0):max(y2 + 2, 0), max(x1 - 2, 0):max(x2 + 2, 0)] = value


def find_exit_icons(gray, keep=None, scale=1.0):
    """Centres (viewport px) of white square icons of an exit's size. keep: mask,
    0 where icons are not looked for (Arc's panels: the legend has one too)."""
    n, _, st, _ = cv2.connectedComponentsWithStats((gray >= EXIT_WHITE).astype(np.uint8), connectivity=8)
    lo, hi = EXIT_ICON_PX[0] * scale, EXIT_ICON_PX[1] * scale
    out = []
    for x, y, w, h, a in st[1:]:
        if not (lo <= w <= hi and lo <= h <= hi and abs(int(w) - int(h)) <= 0.2 * max(w, h)
                and 0.15 <= a / (w * h) <= 0.8):
            continue
        c = (x + w / 2, y + h / 2)
        if keep is not None and not keep[min(int(c[1]), keep.shape[0] - 1), min(int(c[0]), keep.shape[1] - 1)]:
            continue
        if all(np.hypot(c[0] - o[0], c[1] - o[1]) > 8 * scale for o in out):   # hovered: two outlines
            out.append(c)
    return out


def fit_exits(icons, world):
    """(A, fitted, worst px) mapping viewport px -> z4 world px from icons on
    screen and the exits' world points, or None. Needs EXIT_MIN icons to agree,
    and no other fit as good (ambiguous)."""
    P, W = np.float64(icons), np.float64(world)
    if len(P) < EXIT_MIN or len(W) < EXIT_MIN:
        return None
    fits = []
    for i in range(len(P)):
        for j in range(i + 1, len(P)):
            dp = P[j] - P[i]
            lp = np.hypot(*dp)
            if lp < 10:
                continue
            for a in range(len(W)):
                for b in range(len(W)):
                    if a == b:
                        continue
                    dw = W[b] - W[a]
                    sc = np.hypot(*dw) / lp
                    if not EXIT_SCALE[0] < sc < EXIT_SCALE[1]:
                        continue
                    cross = dp[0] * dw[1] - dp[1] * dw[0]
                    if abs(cross) / (lp * np.hypot(*dw)) > 0.03:     # > ~1.7 deg apart: Arc doesn't rotate
                        continue
                    if dp @ dw <= 0:
                        continue
                    t = W[a] - sc * P[i]
                    d = np.hypot(*((P * sc + t)[:, None] - W[None]).transpose(2, 0, 1)).min(1) / sc
                    ok = d < EXIT_FIT_PX
                    if ok.sum() < EXIT_MIN:
                        continue
                    # refine on every fitted icon (least squares, scale + shift)
                    Pk = P[ok]
                    Wk = W[np.hypot(*((Pk * sc + t)[:, None] - W[None]).transpose(2, 0, 1)).argmin(1)]
                    pc, wc = Pk.mean(0), Wk.mean(0)
                    sc = float(((Pk - pc) * (Wk - wc)).sum() / max(((Pk - pc) ** 2).sum(), 1e-9))
                    t = wc - sc * pc
                    worst = float((np.hypot(*(Pk * sc + t - Wk).T) / sc).max())
                    if worst < EXIT_FIT_PX:
                        fits.append((int(ok.sum()), worst, sc, t))
    if not fits:
        return None
    fits.sort(key=lambda f: (-f[0], f[1]))
    n, worst, sc, t = fits[0]
    for m_, w_, s2, t2 in fits[1:]:
        if m_ < n:
            break
        if abs(s2 - sc) / sc > 0.02 or np.hypot(*(t2 - t)) > 3 * sc:    # same count, other place
            return None
    return np.float64([[sc, 0, t[0]], [0, sc, t[1]]]), n, worst


class Reference:
    """MetaForge tiles for one floor of one map at one zoom level, stitched, with
    SIFT features (cached). layer None = the map's base layer."""

    def __init__(self, mid, zoom=REF_ZOOM, layer=None):
        self.mid, self.zoom = mid, zoom
        m = MAPS[mid]
        self.layer = m.base_layer if layer is None else layer
        tag = "" if self.layer == m.base_layer else f"-L{self.layer}"
        path = REF_DIR / f"{mid}{tag}-z{zoom}.npz"
        # MetaForge puts a version in the tile URL and re-renders a map under a new one.
        # The file name can't carry it (renaming = a 320 MB re-download), so the file does:
        # a different URL inside = stale, rebuild. No url inside = built before this check
        # existed: accepted as it is, no mass rebuild.
        template = m.layers[self.layer].url
        loaded = False
        if path.exists():
            z = np.load(path)
            saved = str(z["url"]) if "url" in z.files else None
            if saved is None or saved == template:
                self.pts, self.desc, self.origin = z["pts"], z["desc"], tuple(z["origin"])
                loaded = True
            else:
                log(f"{mid} z{zoom}: reference is for {saved}, tiles are now {template} - rebuilding")
        if not loaded:
            missing = self._build(m)
            if missing:
                # Not cached: a reference with holes would be kept for good and the
                # map would lock on badly (or never) until the file was deleted.
                log(f"{mid} z{zoom}: {missing} tiles failed to download - reference not cached, "
                    f"it is rebuilt next time")
            else:
                REF_DIR.mkdir(parents=True, exist_ok=True)
                np.savez_compressed(path, pts=self.pts, desc=self.desc, origin=np.array(self.origin),
                                    url=np.array(template))
        self.flann = cv2.FlannBasedMatcher(dict(algorithm=1, trees=4), dict(checks=48))
        self.flann.add([self.desc])
        self.flann.train()

    def _build(self, m):
        import urllib.request
        data = store.get(f"map_{self.mid}").data["allData"]
        Z = self.zoom
        pts = np.array([m.to_px(d["lat"], d["lng"], Z) for d in data])
        x1, y1 = pts.min(0) - 200
        x2, y2 = pts.max(0) + 200
        ts, L = m.tile_size, m.layers[self.layer]
        from . import tiles                    # lazy: pulls in cairo/GLib, which the tracker tests don't need
        tiles.check_layer(self.mid, self.layer)   # before reading tiles off disk: they may be a re-rendered map's old ones
        missing = 0
        tx1, ty1, tx2, ty2 = int(max(x1, 0) // ts), int(max(y1, 0) // ts), int(x2 // ts), int(y2 // ts)
        ref = Image.new("L", ((tx2 - tx1 + 1) * ts, (ty2 - ty1 + 1) * ts))
        tdir = config.CACHE_DIR / "tiles" / self.mid / str(self.layer) / str(Z)
        tdir.mkdir(parents=True, exist_ok=True)
        for tx in range(tx1, tx2 + 1):
            for ty in range(ty1, ty2 + 1):
                p = tdir / f"{tx}_{ty}.png"
                if not p.exists():
                    try:
                        req = urllib.request.Request(L.url.format(z=Z, x=tx, y=ty),
                                                     headers={"User-Agent": store.UA})
                        with urllib.request.urlopen(req, timeout=15) as r:
                            Image.open(io.BytesIO(r.read())).convert("RGB").save(p)
                    except urllib.error.HTTPError as e:
                        if e.code != 404:              # 404: no tile there (map edge), not a failure
                            missing += 1
                        continue
                    except Exception:
                        missing += 1
                        continue
                t = Image.open(p).convert("L")
                ref.paste(t if t.size == (ts, ts) else t.resize((ts, ts)), ((tx - tx1) * ts, (ty - ty1) * ts))
        k, d = cv2.SIFT_create(nfeatures=6000).detectAndCompute(np.array(ref), None)
        self.pts = np.float32([kp.pt for kp in k])
        self.desc = d
        self.origin = (tx1 * ts, ty1 * ts)       # ref pixel (0,0) = world pixel origin at self.zoom
        log(f"built z{Z} reference for {self.mid} ({L.name}): {len(k)} features")
        return missing


class Grabber:
    """Screen grabs over ONE persistent X connection. PIL's ImageGrab opens a new
    connection per call: ~26 ms of fixed cost vs ~5 ms here (measured
    2026-10-04 with Arc running). python-xlib is not thread-safe, so each
    thread owns its own Grabber."""

    def __init__(self, g):
        from Xlib import X, display
        self.X, self.g = X, g
        self.d = display.Display()
        self.root = self.d.screen().root

    def _raw(self, box):
        x1, y1, x2, y2 = box
        w, h = x2 - x1, y2 - y1
        r = self.root.get_image(self.g.x + x1, self.g.y + y1, w, h, self.X.ZPixmap, 0xFFFFFFFF)
        return np.frombuffer(r.data, np.uint8).reshape(h, w, 4)      # BGRX

    def grey(self, box):
        """Green channel - a fine luminance stand-in and free to extract."""
        return np.ascontiguousarray(self._raw(box)[:, :, 1])

    def image(self, box):
        a = self._raw(box)
        return Image.fromarray(np.ascontiguousarray(a[:, :, 2::-1]))  # BGR(X) -> RGB


class Tracker:
    """Two threads, publishing (mid, A) via on_update; A maps viewport pixels
    (full-res, relative to VIEW's corner) to REF_ZOOM world pixels, or None.

    - control thread: map open/closed/which (title OCR), and full SIFT matches
      every FULL_EVERY_S. A match is computed on a frame from the past, so the
      pans the follower saw since that frame are re-applied before use.
    - follower thread: grabs a strip of the map 30x/s while it moves (10x/s
      while still) and follows pans by phase correlation. Never blocks on
      OCR or SIFT, so dragging stays smooth.
    """

    def __init__(self, monitor_geom, on_update, marker_spots):
        self.on_update = on_update
        self.marker_spots = marker_spots          # callable -> [(x, y)] we drew (viewport coords)
        self.wake = threading.Event()             # key press / toggle / map change
        self.rematch = threading.Event()          # follower lost it (zoom): match now
        self.open = threading.Event()             # set while Arc's map is open
        self.lock = threading.Lock()
        self.enabled = True
        self.refs = {}                            # mid -> {(layer, zoom): Reference}
        self.floor_seen = {}                      # mid -> layer of the last match (tried first)
        self.layer = None                         # FLOOR_MAPS only: the floor Arc's map shows now
        self.preparing = set()
        self.mid, self.A = None, None
        self.last_scale = None
        self.player = None                        # (wx, wy, heading, t) of Arc's player arrow, z4 world px
        self.open_world = None                    # z4 world px the map opened centred on = you
        # When the raid ends (time.time() terms), from the countdown beside the map
        # title. Arc only shows it on its map, but it is a countdown: one read and
        # the map window can keep counting. Kept across map opens.
        self.raid_end = None
        self.clock_reads, self.clock_cand, self.clock_done = 0, None, False
        self.geom_gen = 0                         # +1 per set_geometry: the threads re-point their Grabbers
        self._derive_geometry(monitor_geom)
        self.arrow_looks = 0                      # since the map opened
        self.arrow_found = False                  # ...and whether a look has found it
        self.arrow_guessed = False                # position taken from the map's centre instead
        self.arrow_diag = ""                      # what the last look saw, for the log
        self.arrow_frame = None                   # its frame, kept until close (saved if never found)
        # The events Arc's map lists for this raid (names from maps.EVENT_BITS; ()
        # for none). None = not read yet since the map opened: whoever uses it keeps
        # what it knew. Resetting at every open took the closest-cache rings away
        # for 1.5-2.6 s each time, and for good when the map was closed sooner than
        # that (2026-11-04 raid log).
        self.raid_events = None
        self.event_reads = 0
        self.debug_saved = set()                  # (map, ok|fail) frames saved this run
        self.vel = np.zeros(2)                    # map content velocity, full-res px/s (for prediction)
        self.t_ref = 0.0                          # monotonic time of the frame A describes
        self.pan_total = np.zeros(2)              # content shift seen by the follower, full-res px
        self.pan_open = np.zeros(2)               # pan_total when the map last opened
        self.last_motion = 0.0
        self.input_seen = False                   # X RECORD works: gate pans on real input
        self.ignored = 0                          # non-drag changes that would have read as pans
        self.buttons = set()                      # pan buttons held now
        self.last_release = self.last_scroll = self.last_key = 0.0
        self.open_gen = 0                         # +1 per map open: the follower drops its old frame
        self.sift = cv2.SIFT_create(nfeatures=1500)
        self._exit_world = {}                   # mid -> exits in z4 world px (EXIT_ANCHORS)
        self._exit_logged = None
        threading.Thread(target=self._control, daemon=True).start()
        threading.Thread(target=self._follow, daemon=True).start()
        threading.Thread(target=self._keys, daemon=True).start()

    # ---- helpers ------------------------------------------------------------
    def _derive_geometry(self, g):
        """Everything that depends on the monitor's size/position. Callers hold no
        lock at construction; set_geometry holds self.lock."""
        self.g = g
        self.title_box = _scaled(TITLE, g)
        self.timer_box = _scaled(TIMER, g)
        self.event_box = _scaled(EVENT_ROWS, g)
        self.vbox = _scaled(VIEW, g)
        # follower strip (viewport coords), between Arc's panels
        sx, sy = g.width / 1920, g.height / 1080
        self.strip = tuple(int(v * (sx if i % 2 == 0 else sy)) for i, v in enumerate(STRIP))

    def set_geometry(self, g):
        """The game's monitor changed (hotplug, resolution, sleep/wake re-enumeration).
        Re-derive every capture box and treat the map as closed: the transform A was
        for the old geometry, and a stale A drawn at the new one would be wrong. The
        control thread then reads the title afresh. Without this, a box outside the
        root window makes XGetImage raise BadMatch for good."""
        with self.lock:
            self._derive_geometry(g)
            self.geom_gen += 1
        log(f"monitor geometry now {g.width}x{g.height} at {g.x},{g.y}")
        self._set_closed()
        self.wake.set()

    def _sync_grab(self, grab, gen):
        """Per thread: point its Grabber at the current geometry. Returns the gen seen."""
        if gen != self.geom_gen:
            gen = self.geom_gen
            grab.g = self.g
        return gen

    def _publish(self):
        with self.lock:
            mid, A = self.mid, None if self.A is None else self.A.copy()
            vel, t_ref = self.vel.copy(), self.t_ref
            player = self.player
        self.on_update(mid, A, vel, t_ref, player)

    def _set_closed(self):
        if self.mid and self.arrow_looks and not self.arrow_found:
            log(f"your arrow was not found in {self.arrow_looks} looks ({self.arrow_diag}) - "
                + ("used the map's centre" if self.arrow_guessed else "no position this time"))
            if self.arrow_frame is not None:       # in colour, to see why (one per map per run)
                self._debug_frame(self.arrow_frame, "noarrow")
        self.arrow_frame = None
        if self.ignored:
            log(f"ignored {self.ignored} map changes with no drag/zoom that would have moved "
                f"the markers (Arc tooltips, hover labels)")
            self.ignored = 0
        with self.lock:
            self.mid, self.A, self.player = None, None, None
        self.layer = None
        self.open.clear()
        self._publish()

    def _mask(self, shape):
        vx1, vy1, _, _ = self.vbox
        m = np.full(shape, 255, np.uint8)
        for b in PANELS:
            x1, y1, x2, y2 = _scaled(b, self.g)
            m[max(y1 - vy1, 0):max(y2 - vy1, 0), max(x1 - vx1, 0):max(x2 - vx1, 0)] = 0
        _paint(m, self.marker_spots(), 0)          # our own badges + hover label are in the capture
        return m

    def _explained(self, t):
        """Is a drag or zoom in progress (or just finished and easing)?"""
        return (bool(self.buttons) or t - self.last_release < EASE_S or t - self.last_scroll < ZOOM_S
                or t - self.last_key < KEY_S)

    def _features(self, gray):
        """SIFT features of a viewport frame, or None. Once per frame: it is the
        expensive part, and one frame can be tried against several references."""
        sc = SCREEN_SCALE
        small = cv2.resize(gray, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        mk = cv2.resize(self._mask(gray.shape), (small.shape[1], small.shape[0]), interpolation=cv2.INTER_NEAREST)
        k, d = self.sift.detectAndCompute(small, mk)
        return None if d is None or len(k) < MIN_INLIERS else (k, d)

    def _full_match(self, feats, ref):
        k, d = feats
        sc = SCREEN_SCALE
        good = [a for a, b in ref.flann.knnMatch(d, k=2) if a.distance < 0.75 * b.distance]
        if len(good) < MIN_INLIERS:
            return None
        src = np.float32([k[g.queryIdx].pt for g in good]) / sc
        dst = ref.pts[[g.trainIdx for g in good]]
        A, inl = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=4.0)
        if A is None or int(inl.sum()) < MIN_INLIERS:
            return None
        s = float(np.hypot(A[0, 0], A[1, 0]))
        if abs(np.degrees(np.arctan2(A[1, 0], A[0, 0]))) > 1.0 or not 0.1 < s < 10:
            return None                            # Arc's map never rotates: reject bad fits
        A = A.copy()
        A[:, 2] += ref.origin                      # -> world pixels at ref.zoom
        return A * 2 ** (REF_ZOOM - ref.zoom)      # -> world pixels at REF_ZOOM (z4)

    def _floors(self, mid):
        """Layers to try, the one that matched last first."""
        base = MAPS[mid].base_layer
        if mid not in FLOOR_MAPS:
            return [base]
        cur = self.floor_seen.get(mid, base)
        return [cur] + [L for L in range(len(MAPS[mid].layers)) if L != cur]

    def _prepare_floors(self, mid):
        """Load (first time ever: build - tile downloads + SIFT, several seconds) the
        references for a map's other floors, off the control thread."""
        def work():
            m = MAPS[mid]
            try:
                for L in range(len(m.layers)):
                    for z in REF_LEVELS:
                        if L != m.base_layer and (L, z) not in self.refs[mid]:
                            self.refs[mid][(L, z)] = Reference(mid, z, L)
            except Exception as e:
                log(f"floor references for {mid}: {e!r}")
            finally:
                self.preparing.discard(mid)
                self.rematch.set()                 # they may be what the open map needs
        if mid in FLOOR_MAPS and mid not in self.preparing:
            self.preparing.add(mid)
            threading.Thread(target=work, daemon=True).start()

    def _match_any(self, gray):
        """Try the floor seen last and the reference suited to the current zoom
        first, then the others."""
        mid = self.mid
        refs = self.refs[mid]
        base = MAPS[mid].base_layer
        far = self.last_scale is not None and self.last_scale < FAR_SCALE
        order = sorted(REF_LEVELS, reverse=not far)        # far: z3 first; else z4 first
        feats = None
        for L in self._floors(mid):
            for z in order:
                ref = refs.get((L, z))
                if ref is None:
                    if L != base:
                        continue                           # still being prepared in the background
                    ref = refs[(L, z)] = Reference(mid, z)
                if feats is None:
                    feats = self._features(gray)
                    if feats is None:
                        return None
                A = self._full_match(feats, ref)
                if A is not None:
                    self.last_scale = float(1 / np.hypot(A[0, 0], A[1, 0]))
                    if mid in FLOOR_MAPS:
                        if self.floor_seen.get(mid, base) != L:
                            log(f"{mid}: Arc's map shows the {MAPS[mid].layers[L].name.lower()}")
                        self.floor_seen[mid] = L
                        self.layer = L
                    return A
        return self._exit_match(gray)

    def _exit_match(self, gray):
        """No map to match (Snowblind): lock on to the exits Arc still draws."""
        sub = EXIT_ANCHORS.get(self.mid)
        if sub is None:
            return None
        if self._exit_world.get(self.mid) is None:
            try:
                m = MAPS[self.mid]
                data = store.get(f"map_{self.mid}", offline=True).data["allData"]
                self._exit_world[self.mid] = [m.to_px(d["lat"], d["lng"], REF_ZOOM) for d in data
                                              if d["category"] == "locations" and d["subcategory"] == sub]
            except Exception as e:
                log(f"{self.mid}: no exit positions for the Snowblind lock-on: {e!r}")
                self._exit_world[self.mid] = []
        icons = find_exit_icons(gray, self._mask(gray.shape), self.g.height / 1080)
        fit = fit_exits(icons, self._exit_world[self.mid])
        if fit is None:
            return None
        A, n, worst = fit
        if self._exit_logged != self.open_gen:
            self._exit_logged = self.open_gen
            log(f"{self.mid}: map hidden - locked on by {n} of its exits (off by {worst:.1f} px at most)")
        self.last_scale = float(1 / A[0, 0])
        return A

    # ---- control thread -------------------------------------------------------
    def _control(self):
        grab = Grabber(self.g)
        gen = self.geom_gen
        last_err = None
        last_title = 0.0
        opened_at, locked, fails = 0.0, False, 0
        title_misses = 0
        last_event = last_clock = 0.0
        while True:
            try:
                gen = self._sync_grab(grab, gen)
                if not self.enabled:
                    if self.mid:
                        self._set_closed()
                    self.wake.wait(1.0)
                    self.wake.clear()
                    continue
                if self.mid is None:                   # map closed: cheap title polling
                    self.wake.wait(IDLE_POLL_S)
                    self.wake.clear()
                    if not self.enabled:
                        continue
                    time.sleep(0.25)                   # let Arc draw its map screen after M
                    gen = self._sync_grab(grab, gen)     # woken by set_geometry: new boxes, new origin
                    mid = read_title(grab.image(self.title_box))
                    last_err = None                    # the grab worked
                    if mid:
                        log(f"map open: {mid}")
                        self.refs.setdefault(mid, {})
                        base = (MAPS[mid].base_layer, REF_ZOOM)
                        if base not in self.refs[mid]:
                            self.refs[mid][base] = Reference(mid, REF_ZOOM)
                        self._prepare_floors(mid)
                        with self.lock:
                            self.mid, self.A = mid, None
                        with self.lock:
                            self.pan_open = self.pan_total.copy()   # map opens centred on you
                        self.raid_events, self.event_reads, last_event = None, 0, 0.0
                        self.arrow_looks, self.arrow_found, self.arrow_guessed = 0, False, False
                        self.open_world = None
                        self.clock_reads, self.clock_cand, self.clock_done, last_clock = 0, None, False, 0.0
                        self.open_gen += 1
                        self.open.set()
                        self.rematch.set()
                        title_misses = 0
                        last_title = time.monotonic()
                        opened_at, locked, fails = time.monotonic(), False, 0
                    continue
                keyed = self.wake.is_set()                # M / Tab / Esc: the map may be closing
                if keyed:
                    self.wake.clear()
                now = time.monotonic()
                after_key = now - self.last_key < KEY_WINDOW_S
                if keyed or now - last_title > (KEY_TITLE_S if after_key else 1.0):   # still open? same map?
                    mid = read_title(grab.image(self.title_box))
                    last_title = time.monotonic()
                    if mid is not None and mid != self.mid:
                        log(f"map changed to {mid}")
                        self._set_closed()
                        self.wake.set()
                        continue
                    if mid is None:
                        # An unreadable title alone is not "closed": only close if the
                        # map image no longer matches either (a misread hid every marker
                        # at Buried City's full zoom-out, 2026-10-04).
                        if self._match_any(grab.grey(self.vbox)) is None:
                            title_misses += 1
                            if title_misses >= 2 or time.monotonic() - self.last_key < KEY_WINDOW_S:
                                log("map closed")
                                self._set_closed()
                                continue
                        else:
                            title_misses = 0
                    else:
                        title_misses = 0
                still = time.monotonic() - self.last_motion > 2.0
                wait = FULL_STILL_S if still else FULL_EVERY_S
                if locked and not self.arrow_found and self.arrow_looks < ARROW_LOOKS:
                    wait = min(wait, ARROW_RETRY_S)        # your arrow not found yet: look again soon
                if locked and not self.clock_done and self.clock_reads < CLOCK_READS:
                    wait = min(wait, EVENT_RETRY_S)        # raid clock not confirmed by a second read yet
                if locked and self.raid_events is None and self.event_reads < EVENT_READS:
                    # event rows not read yet: come back soon, and land on the moment a
                    # "no event" may count rather than just short of it
                    wait = min(wait, EVENT_RETRY_S)
                    to_guard = opened_at + EVENT_NO_AFTER_S - time.monotonic()
                    if 0.05 < to_guard < wait + 0.3:
                        wait = to_guard
                if time.monotonic() - self.last_key < KEY_WINDOW_S:
                    wait = min(wait, KEY_TITLE_S)          # keep reading the title while it may close
                self.rematch.wait(wait)
                self.rematch.clear()
                with self.lock:
                    p0 = self.pan_total.copy()
                t_grab = time.monotonic()
                raw = grab._raw(self.vbox)
                last_err = None
                gray = np.ascontiguousarray(raw[:, :, 1])
                A = self._match_any(gray)
                # Diagnostics: say whether we locked on, and keep one frame per map
                # per run (debug-<map>-ok/-fail.jpg) so a bad map can be examined
                # offline afterwards (Buried City "didn't load", 2026-10-04).
                first_lock = A is not None and not locked
                if first_lock:
                    locked = True
                    log(f"locked on to {self.mid}: {self.last_scale:.2f} screen px per world px "
                        f"after {time.monotonic() - opened_at:.1f}s")
                elif A is None and not locked:
                    fails += 1
                    if fails == 5:
                        log(f"can't lock on to {self.mid} after {time.monotonic() - opened_at:.1f}s "
                            f"- saved a frame for diagnosis")
                        self._debug_frame(gray, "fail")
                if A is not None and self.open_world is None:
                    # A is still exactly the grab frame's here; p0 - pan_open = pans since open.
                    # In world terms, so it holds through later pans and zooms.
                    vx1, vy1, vx2, vy2 = self.vbox
                    c = (p0 - self.pan_open) + ((vx2 - vx1) / 2, (vy2 - vy1) / 2)
                    self.open_world = A @ np.array([c[0], c[1], 1.0])
                if A is not None:
                    A_grab = A.copy()                  # for the arrow look below, which needs the grab frame's
                    with self.lock:
                        d = self.pan_total - p0        # pans since that frame was grabbed
                        A[:, 2] -= A[:, :2] @ d
                        self.A = A
                        if not d.any():                # no follower frame since: A is as of the grab
                            self.t_ref = t_grab
                    self._publish()
                    # After the markers are out, so none of this delays them (the JPEG
                    # encode and the arrow look used to come first on a lock-on).
                    if first_lock:
                        self._debug_frame(gray, "ok")
                    if t_grab - self.last_motion > PLAYER_STILL_S:
                        had_player = self.player
                        self._look_for_player(raw, A_grab, time.monotonic() - opened_at)
                        if self.player is not had_player:
                            self._publish()            # the arrow goes out too
                    if (self.raid_events is None and self.event_reads < EVENT_READS
                            and time.monotonic() - last_event >= EVENT_RETRY_S / 2):
                        last_event = time.monotonic()
                        self._read_event(grab, opened_at)
                    if (not self.clock_done and self.clock_reads < CLOCK_READS
                            and time.monotonic() - last_clock >= EVENT_RETRY_S / 2):
                        last_clock = time.monotonic()
                        self._read_clock(grab)
            except Exception as e:
                # A grab outside the root window (monitor gone / resized: BadMatch) fails on
                # every try: say so once per distinct error, not every loop, and wait.
                if repr(e) != last_err:
                    log(f"control error: {e!r}")
                    last_err = repr(e)
                self._set_closed()
                time.sleep(1)

    def _read_clock(self, grab):
        """One read of the raid countdown. With no clock, or one that has run out, a
        valid read is used at once. A read that contradicts a clock still running (>20 s
        off) waits for a second read that agrees: one misread (8 -> 3) replaced a good
        clock for good and logged a false new raid. A new raid costs one extra read
        (~0.5 s). A second read that agrees ends the reading for this map open."""
        self.clock_reads += 1
        left = read_timer(grab.image(self.timer_box))
        if left is None:
            return
        now = time.time()
        end = now + left
        agree = self.clock_cand is not None and abs(end - self.clock_cand) <= CLOCK_AGREE_S
        self.clock_done = agree
        self.clock_cand = end
        if not agree and self.raid_end is not None and self.raid_end > now and abs(end - self.raid_end) > 20:
            return                                 # contradicts a clock still running: one read is not enough
        new_raid = self.raid_end is None or abs(end - self.raid_end) > 30
        self.raid_end = end
        if new_raid:
            log(f"raid clock: {left // 60}:{left % 60:02d} left")
        self._publish()

    def _read_event(self, grab, opened_at):
        """One try at the legend's event rows; publishes once there is a verdict."""
        text = read_event_rows(grab.image(self.event_box))
        self.event_reads += 1
        names = events_in(text, [*EVENT_BITS.get(self.mid, {}), *NO_BIT_EVENTS.get(self.mid, ())])
        if not names:
            if time.monotonic() - opened_at < EVENT_NO_AFTER_S:
                self.event_reads -= 1              # too early for "no event": doesn't use up a try
                return
            if not reads_clean(text) and self.event_reads < EVENT_READS:
                return                             # junk: try again
        self.raid_events = tuple(names)
        log(f"Arc's map lists {text!r}: " + (", ".join(names) if names else "no event"))
        self._publish()

    # ---- player arrow -----------------------------------------------------------
    def _find_player(self, raw, expect):
        """Your arrow on Arc's map in a viewport frame (BGRX) -> (x, y, None) in
        viewport px (None: no heading, see below); or None.
        expect: where it should be - Arc opens its map centred on you, so the
        viewport centre at open, moved by every pan since."""
        bgr = np.ascontiguousarray(raw[:, :, :3])
        hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
        m = cv2.inRange(hsv, ARROW_HSV_LO, ARROW_HSV_HI)
        m &= self._mask(m.shape)                   # not under Arc's panels or our own badges
        k = self.g.width / 1920
        cs, hier = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
        holes = {}                                 # outer contour -> area of its holes
        for i, c in enumerate(cs):
            if hier[0][i][3] != -1:
                holes[hier[0][i][3]] = holes.get(hier[0][i][3], 0) + cv2.contourArea(c)
        best, seen = None, []
        for i, c in enumerate(cs):
            # a waypoint pin is a ring; the arrow can have 1-2 px noise holes (missed
            # it in the first test frame), so only a real hole counts
            if hier[0][i][3] != -1 or holes.get(i, 0) > ARROW_HOLE * k * k:
                continue
            area = cv2.contourArea(c)
            if not ARROW_AREA[0] * k * k <= area <= ARROW_AREA[1] * k * k:
                continue
            hull = cv2.contourArea(cv2.convexHull(c))
            if hull <= 0 or area / hull < ARROW_SOLIDITY:
                continue
            x, y, w, h = cv2.boundingRect(c)
            if max(w, h) > 2.2 * min(w, h):        # long and thin: a line, not an arrow
                continue
            mo = cv2.moments(c)
            cx, cy = mo["m10"] / mo["m00"], mo["m01"] / mo["m00"]
            dist = float(np.hypot(cx - expect[0], cy - expect[1]))
            seen.append(dist)
            if dist <= ARROW_NEAR * k and (best is None or dist < best[0]):
                best = (dist, c, cx, cy)
        self.arrow_diag = (f"{len(seen)} arrow-like blue shapes, nearest {min(seen):.0f} px from where "
                           f"it should be" if seen else "no arrow-like blue shape on the map")
        if best is None:
            return None
        # No heading: the arrow is a near-equilateral triangle ~20 px across, and
        # which corner is the tip could not be told reliably (2026-10-23 frames).
        return best[2], best[3], None

    def _look_for_player(self, raw, A, open_for):
        """One look for your arrow in a still frame A describes; open_for: seconds
        since the map opened."""
        if self.arrow_looks >= ARROW_LOOKS and not self.arrow_found and self.arrow_guessed:
            return                                 # ARROW_LOOKS per open, then the map's centre stands in
        Ai = np.linalg.inv(np.vstack([A, [0, 0, 1]]))[:2]
        expect = Ai @ np.array([self.open_world[0], self.open_world[1], 1.0])   # where it should be on screen
        self.arrow_looks += 1
        try:
            found = self._find_player(raw, expect)
        except Exception as e:
            log(f"player arrow: {e!r}")
            return
        if found is not None:
            self.arrow_found, self.arrow_frame = True, None
            wx, wy = A @ np.array([found[0], found[1], 1.0])
            heading = found[2]
        elif self.arrow_found or open_for < ARROW_GUESS_AFTER_S:
            return                                 # had it this open (keep that), or too early to guess
        else:
            # not there to be found (see ARROW_RETRY_S): it is where the map opened
            self.arrow_guessed = True
            if self.arrow_frame is None:           # once per open: a 4.7 MB copy per look
                self.arrow_frame = np.ascontiguousarray(raw[:, :, 2::-1])   # RGB
            (wx, wy), heading = self.open_world, None
        with self.lock:
            self.player = (float(wx), float(wy), heading, time.time())

    def _debug_frame(self, gray, tag):
        key = (self.mid, tag)
        if key in self.debug_saved:
            return
        self.debug_saved.add(key)
        try:
            REF_DIR.mkdir(parents=True, exist_ok=True)
            Image.fromarray(gray).save(REF_DIR / f"debug-{self.mid}-{tag}-{time.strftime('%Y%m%d-%H%M%S')}.jpg",
                                       quality=85)
            # Keep the newest "ok" frame per map, and the newest 16 of the rest (fail,
            # noarrow). One cap for all let each run's routine "ok" frames push out the
            # failures, which are the frames worth having. By AGE, not name: sorted by
            # name, every map before "stella-montis" was deleted first.
            frames = sorted(REF_DIR.glob("debug-*.jpg"), key=lambda f: f.stat().st_mtime, reverse=True)
            ok_seen, rest = set(), 0
            for f in frames:
                m = re.match(r"debug-(.+)-ok-\d{8}-\d{6}\.jpg$", f.name)
                if m:
                    drop = m[1] in ok_seen
                    ok_seen.add(m[1])
                else:
                    rest += 1
                    drop = rest > 16
                if drop:
                    f.unlink(missing_ok=True)
        except OSError:
            pass

    # ---- follower thread ------------------------------------------------------
    def _strip_frame(self, grab):
        vx1, vy1, _, _ = self.vbox
        sx1, sy1, sx2, sy2 = self.strip
        g = grab.grey((vx1 + sx1, vy1 + sy1, vx1 + sx2, vy1 + sy2))
        small = cv2.resize(g, None, fx=0.25, fy=0.25, interpolation=cv2.INTER_AREA).astype(np.float32)
        # Blank OUR OWN markers: unmasked, the follower saw our dots move after a
        # full-match correction, read it as a pan and pushed them further - a
        # feedback loop measured at +8..11 px of drift (2026-10-04).
        _paint(small, self.marker_spots(), float(np.median(small)), scale=0.25, off=(sx1, sy1))
        return small

    def _follow(self):
        grab = Grabber(self.g)
        gen_g, last_err = self.geom_gen, None
        prev, hann, prev_t = None, None, 0.0
        was_moving, settle_at = False, None
        last_check = last_rematch = 0.0
        gen = self.open_gen
        while True:
            gen_g = self._sync_grab(grab, gen_g)
            if not self.open.wait(1.0):
                prev = None
                continue
            if gen != self.open_gen:
                # Closed and reopened inside the 1 s above: prev is the old open's frame
                # and the first diff would be added to open_world as a bogus pan.
                gen, prev, was_moving, settle_at = self.open_gen, None, False, None
            t0 = time.monotonic()
            gen_g = self._sync_grab(grab, gen_g)
            try:
                small = self._strip_frame(grab)
            except Exception as e:
                if repr(e) != last_err:                # once per distinct error, not every try
                    log(f"follower grab: {e!r}")
                    last_err = repr(e)
                prev = None                            # a frame from before the gap is not a neighbour
                time.sleep(1)
            change = float(np.mean(np.abs(small - prev))) if prev is not None else 0.0
            moving = change >= MOTION_MIN
            if moving and self.input_seen and change < BIG_CHANGE and not self._explained(t0):
                # changed with no drag/zoom going on: a tooltip, a hover label, an
                # animation. Don't follow it; let a full match confirm the map is still.
                # Count the ones the old code would have followed (logged on close).
                if hann is None or hann.shape != small.shape[::-1]:
                    hann = cv2.createHanningWindow(small.shape[::-1], cv2.CV_32F)
                (dx, dy), resp = cv2.phaseCorrelate(prev, small, hann)
                if resp > 0.35 and np.hypot(dx, dy) * 4 >= PAN_DEADBAND:
                    self.ignored += 1
                moving = False
                if t0 - last_check >= CHECK_S:
                    last_check = t0
                    self.rematch.set()
            if moving:
                self.last_motion = t0
                if hann is None or hann.shape != small.shape[::-1]:
                    hann = cv2.createHanningWindow(small.shape[::-1], cv2.CV_32F)
                (dx, dy), resp = cv2.phaseCorrelate(prev, small, hann)
                d = np.array([dx, dy]) * 4             # content moved by d (full-res px)
                if resp > 0.35:
                    if np.hypot(*d) >= PAN_DEADBAND:
                        v_inst = d / max(t0 - prev_t, 1e-3)
                        with self.lock:
                            self.pan_total += d
                            if self.A is not None:
                                self.A[:, 2] -= self.A[:, :2] @ d
                            self.vel = 0.5 * self.vel + 0.5 * v_inst     # light smoothing
                            self.t_ref = t0
                        self._publish()
                else:
                    # moving but not a clean shift = zooming: hide rather than show
                    # markers in the wrong place, and get a full match now
                    with self.lock:
                        had = self.A is not None
                        self.A = None
                        self.vel[:] = 0
                    if had:
                        self._publish()
                    # Already hidden: a closing map reads as this on every frame, and each
                    # request is a failing ~90 ms match over every zoom and floor.
                    if had or t0 - last_rematch >= REMATCH_MIN_S:
                        last_rematch = t0
                        self.rematch.set()
            if not moving and self.vel.any():        # stopped: no more prediction
                with self.lock:
                    self.vel[:] = 0
                    self.t_ref = t0
                self._publish()
            prev, prev_t = small, t0
            # Arc's map eases to a stop: the last tiny steps fall under MOTION_MIN
            # and are never applied, leaving up to ~15 px of error on a still map
            # until the next scheduled match (measured 0.6-0.8 s, 2026-10-04 clip 2).
            # So match as soon as movement stops, and again once the easing is done.
            if was_moving and not moving:
                self.rematch.set()
                settle_at = t0 + SETTLE_S
            elif moving:
                settle_at = None
            elif settle_at is not None and t0 >= settle_at:
                self.rematch.set()
                settle_at = None
            was_moving = moving
            # 30 Hz while moving, 10 Hz while still (just watching for the next drag)
            period = FOLLOW_MOVING_S if moving else FOLLOW_STILL_S
            time.sleep(max(0.0, period - (time.monotonic() - t0)))

    def _on_key(self):
        """M / Tab / Esc pressed. While the map is open the control thread is usually
        asleep in rematch.wait: wake it too, so the title is read now."""
        self.last_key = time.monotonic()
        self.wake.set()
        if self.open.is_set():
            self.rematch.set()

    # ---- key observer (does not grab) --------------------------------------------
    def _keys(self):
        """Wake the loop when M / Tab / Esc is pressed (only these keycodes are looked
        at), and track mouse buttons so the follower knows when Arc's map can move."""
        try:
            from Xlib import X, XK, display
            from Xlib.ext import record
            from Xlib.protocol import rq
            d = display.Display()
            watch = {d.keysym_to_keycode(XK.string_to_keysym(k)) for k in ("m", "Tab", "Escape")}
            ctx = d.record_create_context(0, [record.AllClients], [{
                "core_requests": (0, 0), "core_replies": (0, 0), "ext_requests": (0, 0, 0, 0),
                "ext_replies": (0, 0, 0, 0), "delivered_events": (0, 0),
                "device_events": (X.KeyPress, X.ButtonRelease), "errors": (0, 0),
                "client_started": False, "client_died": False}])

            def cb(reply):
                if reply.category != record.FromServer or reply.client_swapped or not reply.data:
                    return
                data = reply.data
                while data:
                    ev, data = rq.EventField(None).parse_binary_value(data, d.display, None, None)
                    if ev.type == X.KeyPress and ev.detail in watch:
                        self._on_key()
                    elif ev.type == X.ButtonPress:
                        if ev.detail in SCROLL_BUTTONS:
                            self.last_scroll = time.monotonic()
                        elif ev.detail in PAN_BUTTONS:
                            self.buttons.add(ev.detail)
                    elif ev.type == X.ButtonRelease and ev.detail in self.buttons:
                        self.buttons.discard(ev.detail)
                        self.last_release = time.monotonic()
            self.input_seen = True                 # until now (or if this failed): follow all motion
            d.record_enable_context(ctx, cb)       # blocks forever
        except Exception as e:
            log(f"key observer unavailable ({e!r}) - falling back to polling only")

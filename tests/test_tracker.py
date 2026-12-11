"""The tracker's control thread, end to end, with no game and nothing on screen:
the screen grabber is replaced by one that serves saved frames of Arc's map
(tests/frames, all Stella Montis). Covers map open/close, lock-on, the event
rows under the map title, and floor following.

Needs the Stella Montis references in ~/.cache/arc-overlay/ingame (built on
first use, which downloads its tiles). Run: python3 tests/run.py
"""
import os
import sys
import time
import types

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# The checks run on real screenshots of Arc's map (tests/frames). They are not part of
# the public repo (they show a player's own screen); without them there is nothing to test.
FRAMES = ("top-floor-night-raid.jpg", "no-event.jpg", "no-event-no-box.jpg", "bottom-floor.jpg",
          "blue-gate-tunnels.jpg", "blue-gate-surface.jpg")
if not all(os.path.exists(os.path.join(HERE, "frames", f)) for f in FRAMES):
    print("SKIP tracker checks (tests/frames: saved screenshots of Arc's map are not present)")
    print("TRACKER OK", flush=True)
    sys.exit(0)
import numpy as np  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from arc_overlay import ingame, maps  # noqa: E402

MID = "stella-montis"
# The frames are all Stella Montis, which only has Night Raid: lend it two more
# events so a Hurricane raid can be played back on it.
maps.EVENT_BITS[MID] = {"Night Raid": 7, "Hurricane": 12, "Cold Snap": 9}
VX, VY = ingame.VIEW[:2]


def screen_from(name):
    """Saved viewport frame (grey) -> a 1080p BGRX "screen"."""
    scr = np.zeros((1080, 1920, 4), np.uint8)
    g = np.array(Image.open(os.path.join(HERE, "frames", name)).convert("L"))
    scr[VY:VY + g.shape[0], VX:VX + g.shape[1], :3] = g[:, :, None]
    return scr


NIGHT = screen_from("top-floor-night-raid.jpg")      # event row: "Night Raid"
PLAIN = screen_from("no-event.jpg")                  # no event: the row is the player name
NOBOX = screen_from("no-event-no-box.jpg")           # same, without the dark box behind the rows
BOTTOM = screen_from("bottom-floor.jpg")
CLOSED = np.zeros((1080, 1920, 4), np.uint8)
# a Hurricane raid: NIGHT with the event row's text replaced
HURR = NIGHT.copy()
x1, y1, x2, y2 = ingame.EVENT_ROWS
HURR[y1 + 2:y1 + 28, x1:x1 + 200, :3] = 16
_im = Image.fromarray(HURR[:, :, 0])
ImageDraw.Draw(_im).text((x1 + 6, y1 + 5), "Hurricane", fill=235,
                         font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17))
HURR[:, :, :3] = np.array(_im)[:, :, None]


class FakeGrab:
    cur = CLOSED
    fail = None                      # an exception to raise on every grab (BadMatch from a box off the root window)
    raw_calls = 0
    made = []

    def __init__(self, g):
        self.g = g
        FakeGrab.made.append(self)

    def _raw(self, box):
        FakeGrab.raw_calls += 1
        if FakeGrab.fail is not None:
            raise FakeGrab.fail
        bx1, by1, bx2, by2 = box
        out = np.zeros((by2 - by1, bx2 - bx1, 4), np.uint8)
        s = FakeGrab.cur[by1:min(by2, 1080), bx1:min(bx2, 1920)]
        out[:s.shape[0], :s.shape[1]] = s
        return out

    def grey(self, box):
        return np.ascontiguousarray(self._raw(box)[:, :, 1])

    def image(self, box):
        return Image.fromarray(np.ascontiguousarray(self._raw(box)[:, :, 2::-1]))


ingame.Grabber = FakeGrab
ingame.Tracker._keys = lambda self: None                     # no X at all
ingame.Tracker._debug_frame = lambda self, g, tag: None      # don't write frames
logs = []
ingame.log = lambda m: logs.append((time.monotonic(), m))

# the app's side, as app._ingame_update does it: None = not read yet, keep what we knew
panel = {"raid": {}, "calls": []}


def on_update(mid, A, vel, t, player):
    if mid and tr.raid_events is not None and panel["raid"].get(mid) != tr.raid_events:
        panel["raid"][mid] = tr.raid_events
        panel["calls"].append(tr.raid_events)
    panel["last"] = (mid, A is not None)


tr = ingame.Tracker(types.SimpleNamespace(x=0, y=0, width=1920, height=1080), on_update, lambda: [])
fails = []


def check(name, ok, extra=""):
    print("PASS" if ok else "FAIL", name, extra, flush=True)
    if not ok:
        fails.append(name)


def open_map(scr):
    FakeGrab.cur = scr
    tr.wake.set()


def close_map(wait=6.0):
    FakeGrab.cur = CLOSED
    t = time.monotonic()
    while tr.mid is not None and time.monotonic() - t < wait:
        time.sleep(0.05)
    return tr.mid is None


def wait_for(cond, secs):
    t = time.monotonic()
    while time.monotonic() - t < secs:
        if cond():
            return time.monotonic() - t
        time.sleep(0.02)
    return None


def took(dt):
    return f"after {dt:.2f}s" if dt is not None else "never"


raid = lambda: panel["raid"].get(MID)                        # noqa: E731
locked = lambda layer: panel.get("last") == (MID, True) and tr.layer == layer   # noqa: E731

time.sleep(0.5)
# title pre-gate: a black screen never reaches tesseract, a real map title still reads
tess_calls = [0]
_real_run = ingame.subprocess.run


def _counting_run(*a, **k):
    tess_calls[0] += 1
    return _real_run(*a, **k)


ingame.subprocess = types.SimpleNamespace(run=_counting_run)
title_crop = lambda scr: Image.fromarray(np.ascontiguousarray(     # noqa: E731
    scr[ingame.TITLE[1]:ingame.TITLE[3], ingame.TITLE[0]:ingame.TITLE[2], 2::-1]))
n0 = tess_calls[0]
check("closed (black) screen: no title, tesseract not run", ingame.read_title(title_crop(CLOSED)) is None
      and tess_calls[0] == n0)
time.sleep(ingame.IDLE_POLL_S + 1)
check("  ...and the idle poll over it runs no tesseract either", tess_calls[0] == n0, f"{tess_calls[0] - n0} calls")
check("real map frames: the title still reads (all 6, tesseract used)",
      all(ingame.read_title(title_crop(f)) == m for f, m in
          ((NIGHT, MID), (PLAIN, MID), (NOBOX, MID), (BOTTOM, MID),
           (screen_from("blue-gate-tunnels.jpg"), "blue-gate"),
           (screen_from("blue-gate-surface.jpg"), "blue-gate"))) and tess_calls[0] == n0 + 6)
# Hurricane raid: recognised fast, and the map locks on
open_map(HURR)
dt = wait_for(lambda: raid() == ("Hurricane",), 30)          # first open may load references
check("Hurricane raid: the event reaches the app", dt is not None, took(dt))
check("  ...and the map locked on", panel.get("last") == (MID, True))
check("map closes", close_map())
tr.raid_events = None                                        # (a real open resets it; don't race that)
open_map(HURR)
dt = wait_for(lambda: tr.raid_events == ("Hurricane",), 5)
check("  ...within 1 s of opening", dt is not None and dt < 1.0, took(dt))
close_map()
# quick re-opens in the same raid: the app is never told anything else
n0 = len(panel["calls"])
for hold in (0.4, 0.8, 1.5, 0.3):
    open_map(HURR)
    wait_for(lambda: tr.mid is not None, 2)
    time.sleep(hold)
    close_map()
check("4 quick re-opens: the app's state never changes", not panel["calls"][n0:] and raid() == ("Hurricane",),
      str(panel["calls"][n0:]))
# next raid, no event: "no event", but not before the guard
open_map(PLAIN)
dt = wait_for(lambda: raid() == (), 6)
check("no-event raid: 'no event' reaches the app", dt is not None, took(dt))
check("  ...not before the guard", dt is not None and dt >= ingame.EVENT_NO_AFTER_S - 0.3)
check("  ...within 2.5 s", dt is not None and dt < 2.5)
close_map()
# a 0.5 s open is too short for a "no event": the app keeps what it knew
panel["raid"][MID] = ("Hurricane",)
open_map(PLAIN)
wait_for(lambda: tr.mid is not None, 2)
time.sleep(0.5)
close_map()
check("0.5 s open with no event: no verdict", raid() == ("Hurricane",))
open_map(NIGHT)
dt = wait_for(lambda: raid() == ("Night Raid",), 6)
check("Night Raid listed: recognised within 1 s", dt is not None and dt < 1.0, took(dt))
close_map()
panel["raid"][MID] = ("Hurricane",)
open_map(NOBOX)
dt = wait_for(lambda: raid() == (), 6)
check("no dark box behind the rows: still a clean 'no event'", dt is not None and dt < 2.5, took(dt))
close_map()
# Stella Montis floors
open_map(BOTTOM)
dt = wait_for(lambda: locked(0), 40)
check("bottom floor: locks on and reports floor 0", dt is not None, took(dt))
close_map()
open_map(BOTTOM)
dt = wait_for(lambda: locked(0), 5)
check("bottom floor again: locks within 1 s", dt is not None and dt < 1.0, took(dt))
close_map()
open_map(NIGHT)
dt = wait_for(lambda: locked(1), 5)
check("back on the top floor: reports floor 1", dt is not None and dt < 1.5, took(dt))
close_map()
check("closed map reports no floor", tr.layer is None)
# Blue Gate tunnels (Underground layer): real frames from 2026-11-25, where the
# tunnels never locked on before blue-gate was in FLOOR_MAPS
TUNNELS = screen_from("blue-gate-tunnels.jpg")
SURFACE = screen_from("blue-gate-surface.jpg")
bg_locked = lambda layer: panel.get("last") == ("blue-gate", True) and tr.layer == layer   # noqa: E731
open_map(TUNNELS)
dt = wait_for(lambda: bg_locked(0), 60)                      # first time may download the tunnel tiles
check("Blue Gate tunnels: locks on and reports the underground floor", dt is not None, took(dt))
close_map()
open_map(SURFACE)
dt = wait_for(lambda: bg_locked(1), 10)
check("Blue Gate surface: reports the surface floor", dt is not None, took(dt))
close_map()

# your arrow: found where it is drawn; if it can't be seen, the map's centre stands in
import cv2  # noqa: E402

vw, vh = ingame.VIEW[2] - VX, ingame.VIEW[3] - VY
ARROW = NIGHT.copy()                                         # a light-blue arrow 60 px right, 40 px below the centre
ax, ay = VX + vw // 2 + 60, VY + vh // 2 + 40
blue = cv2.cvtColor(np.uint8([[[96, 130, 215]]]), cv2.COLOR_HSV2BGR)[0, 0]
bgr = np.ascontiguousarray(ARROW[:, :, :3])
cv2.fillPoly(bgr, [np.array([[ax, ay - 11], [ax - 10, ay + 9], [ax + 10, ay + 9]])], tuple(int(v) for v in blue))
ARROW[:, :, :3] = bgr


def where():
    """Your position as the viewport pixel it maps to, relative to the centre."""
    with tr.lock:
        A, pl = tr.A, tr.player
    if A is None or pl is None:
        return None
    x, y = np.linalg.inv(np.vstack([A, [0, 0, 1]]))[:2] @ np.array([pl[0], pl[1], 1.0])
    return x - vw / 2, y - vh / 2


open_map(ARROW)
dt = wait_for(lambda: tr.arrow_found, 5)
w = where()
check("your arrow is found where it is drawn", dt is not None and w is not None and abs(w[0] - 60) < 3 and abs(w[1] - 42) < 3,     # the triangle's centroid
      f"{took(dt)}, at {w and tuple(round(v) for v in w)} px from the centre")
check("  ...on the first look", tr.arrow_looks == 1, f"{tr.arrow_looks} looks")
close_map()
open_map(NIGHT)                                              # the frames are grey: no arrow to find
wait_for(lambda: tr.mid is not None, 2)
time.sleep(0.6)
check("no arrow, map open 0.6 s: no guess yet", tr.player is None and tr.arrow_looks >= 1, f"{tr.arrow_looks} looks")
dt = wait_for(lambda: tr.player is not None, 4)
w = where()
check("no arrow: the map's centre stands in after ~1 s", dt is not None and dt < 1.5 and w is not None and abs(w[0]) < 2 and abs(w[1]) < 2,
      f"{took(dt)} more, at {w and tuple(round(v) for v in w)}")
check("  ...and that is flagged, not passed off as a found arrow", tr.arrow_guessed and not tr.arrow_found)
close_map()
check("  ...and logged on close", any("your arrow was not found" in m for _t, m in logs), "")

# raid clock: the countdown beside the title (19:57 on the Night Raid frame, 28:35 on the plain one)
tr.raid_end = None
n_logs = len(logs)
open_map(NIGHT)
dt = wait_for(lambda: tr.raid_end is not None, 5)
left = tr.raid_end - time.time() if tr.raid_end else None
check("raid clock is read off the title", left is not None and abs(left - (19 * 60 + 57)) < 3,
      f"{took(dt)}: {left and round(left)} s left")
dt = wait_for(lambda: tr.clock_done, 3)
check("  ...and a second read confirms it", dt is not None and tr.clock_reads == 2, f"{tr.clock_reads} reads")
close_map()
end = tr.raid_end
time.sleep(1.5)
check("  ...and it keeps counting with the map closed", tr.raid_end == end and end - time.time() < 19 * 60 + 57 - 1,
      f"{end - time.time():.0f} s left")
open_map(PLAIN)
dt = wait_for(lambda: abs(tr.raid_end - time.time() - (28 * 60 + 35)) < 3, 5)
# A clock still running is only replaced by two agreeing reads (one misread 8 -> 3 used to
# stick), ~0.5 s apart, so a new raid is in within ~1.5 s rather than on the first read.
check("a new raid's clock replaces it (two agreeing reads)", dt is not None and dt < 2.5, took(dt))
close_map()
clock_logs = [m for _t, m in logs[n_logs:] if "raid clock" in m]
check("  ...logged once per raid", clock_logs == ["raid clock: 19:57 left", "raid clock: 28:35 left"], str(clock_logs))


# ---- the rest: close handling, clock misreads, arrow looks, Bird City ----------------
def wait_locked(scr, secs=10):
    open_map(scr)
    return wait_for(lambda: panel.get("last") == (MID, True) and tr.mid == MID, secs)


# map closes: no storm of failing matches, and a key press closes it at once
n_match, _orig_match = [0], tr._match_any


def _counted_match(gray):
    n_match[0] += 1
    return _orig_match(gray)


tr._match_any = _counted_match
wait_locked(NIGHT)
time.sleep(1.0)
n0 = n_match[0]
t0 = time.monotonic()
close_map()
dt = time.monotonic() - t0
check("map closed (no key): at most ~3 matches/s (+ the 2 title-driven) while it works out it is closed", n_match[0] - n0 <= 3 * dt + 3,
      f"{n_match[0] - n0} matches in {dt:.1f}s")
wait_locked(NIGHT)
time.sleep(1.0)
n0 = n_match[0]
FakeGrab.cur = CLOSED
t0 = time.monotonic()
tr._on_key()
dt = wait_for(lambda: tr.mid is None, 3)
check("map closed with Esc/M: declared closed within 0.8 s", dt is not None and dt < 0.8, took(dt))
check("  ...after at most 2 matches", n_match[0] - n0 <= 2, f"{n_match[0] - n0} matches")
gen0 = tr.open_gen
wait_locked(NIGHT)
check("open_gen counts map opens (the follower drops its old frame on a change)", tr.open_gen == gen0 + 1)
time.sleep(1.0)
tr._on_key()                                              # e.g. Esc closing a tooltip: the map stays
time.sleep(1.8)
check("a key press with the map still open does not close it", tr.mid == MID and panel.get("last") == (MID, True))
close_map()

# arrow looks stop at ARROW_LOOKS; the guess's frame copy is made once per open
find_calls = [0]
_orig_find = tr._find_player


def _counted_find(raw, expect):
    find_calls[0] += 1
    return _orig_find(raw, expect)


tr._find_player = _counted_find
open_map(NIGHT)
wait_for(lambda: tr.arrow_guessed and tr.arrow_frame is not None, 5)
frame1 = tr.arrow_frame
time.sleep(6.0)
check("arrow: looks stop at ARROW_LOOKS for this open", tr.arrow_looks == ingame.ARROW_LOOKS == find_calls[0],
      f"{tr.arrow_looks} looks, {find_calls[0]} searches")
check("  ...and the RGB frame was copied once", frame1 is not None and tr.arrow_frame is frame1)
close_map()

# raid clock: a misread does not replace a clock that is still running
_real_timer = ingame.read_timer
reads = []
ingame.read_timer = lambda img: reads.pop(0)
g0 = FakeGrab(None)


def clock_read(left, state_end=None, fresh=True):
    if fresh:
        tr.clock_cand, tr.clock_done = None, False
    reads.append(left)
    tr._read_clock(g0)


n_logs = len(logs)
tr.raid_end = time.time() + 480
clock_read(180)                                          # 8:00 left -> misread as 3:00
check("clock misread (8 -> 3): the running clock stays", abs(tr.raid_end - time.time() - 480) < 3)
clock_read(478, fresh=False)                             # the next read is right
check("  ...the next read is accepted, no false new raid",
      abs(tr.raid_end - time.time() - 478) < 3 and not [m for _t, m in logs[n_logs:] if "raid clock" in m])
tr.raid_end = time.time() + 480
clock_read(1500)
check("a different clock needs a second read", abs(tr.raid_end - time.time() - 480) < 3)
clock_read(1499, fresh=False)
check("  ...two that agree replace it and log the new raid",
      abs(tr.raid_end - time.time() - 1499) < 3 and tr.clock_done
      and [m for _t, m in logs[n_logs:] if "raid clock" in m] == ["raid clock: 24:59 left"])
tr.raid_end = time.time() - 5                            # last raid is over
clock_read(900)
check("an expired clock is replaced on the first read", abs(tr.raid_end - time.time() - 900) < 3)
ingame.read_timer = _real_timer

# Bird City: listed in Arc's legend, no marker bit in MetaForge's data -> still the raid's event
BIRD = np.zeros((1080, 1920, 4), np.uint8)
BIRD[y1 + 2:y1 + 60, x1:x2, :3] = 16
_im = Image.fromarray(BIRD[:, :, 0])
ImageDraw.Draw(_im).text((x1 + 6, y1 + 5), "Bird City", fill=235,
                         font=ImageFont.truetype("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", 17))
BIRD[:, :, :3] = np.array(_im)[:, :, None]


class _Shot:
    def image(self, box):
        bx1, by1, bx2, by2 = box
        return Image.fromarray(np.ascontiguousarray(BIRD[by1:by2, bx1:bx2, 2::-1]))


fake = types.SimpleNamespace(mid="buried-city", event_box=ingame._scaled(ingame.EVENT_ROWS, types.SimpleNamespace(width=1920, height=1080)), event_reads=0, raid_events=None, _publish=lambda: None)
ingame.Tracker._read_event(fake, _Shot(), time.monotonic() - 5)
check("Bird City is the raid's event though it has no marker bit", fake.raid_events == ("Bird City",),
      str(fake.raid_events))
check("  ...and EVENT_BITS (so the markers shown) is unchanged", "Bird City" not in maps.EVENT_BITS["buried-city"])
check("  ...a Buried City title is not read as Bird City's row",
      ingame.events_in("BURIED CITY", [*maps.EVENT_BITS["buried-city"], "Bird City"]) == [])

# ---- monitor geometry changes (hotplug / resolution change) ----------------------------
G1080 = types.SimpleNamespace(x=0, y=0, width=1920, height=1080)
G1440 = types.SimpleNamespace(x=1920, y=0, width=2560, height=1440)
close_map()
open_map(NIGHT)
check("geometry: locks on at 1080p first", wait_locked(NIGHT) is not None)
old = (tr.vbox, tr.strip, tr.title_box, tr.timer_box, tr.event_box)
FakeGrab.cur = CLOSED                                    # the screen changed under it too
tr.set_geometry(G1440)
check("geometry: the map counts as closed after set_geometry", tr.mid is None and tr.A is None
      and not tr.open.is_set(), str((tr.mid, tr.A is None)))
new = (tr.vbox, tr.strip, tr.title_box, tr.timer_box, tr.event_box)
k = 1440 / 1080
check("geometry: boxes are the 1080p ones scaled by 4/3 (offsets come from g at grab time)",
      all(abs(n - o * k) <= 1.5 for ob, nb in zip(old, new) for o, n in zip(ob, nb)), f"{old} -> {new}")
check("  ...and are exactly _scaled() of the new geometry",
      new == (ingame._scaled(ingame.VIEW, G1440), ingame._scaled(ingame.STRIP, G1440),
              ingame._scaled(ingame.TITLE, G1440), ingame._scaled(ingame.TIMER, G1440),
              ingame._scaled(ingame.EVENT_ROWS, G1440)))
time.sleep(1.4)                                          # the threads notice the new generation
check("  ...and the threads' Grabbers follow", all(g.g is G1440 for g in FakeGrab.made[:2]), str([g.g for g in FakeGrab.made[:2]]))
tr.set_geometry(G1080)
check("geometry: back at 1080p the boxes are the originals",
      (tr.vbox, tr.strip, tr.title_box, tr.timer_box, tr.event_box) == old)
check("  ...and a map locks on again", wait_locked(NIGHT) is not None)

# a grab that raises every time: logged once, no spin, and recovery afterwards
close_map()
n_err0 = sum("control error" in m for _, m in logs)
FakeGrab.fail = RuntimeError("BadMatch (fake)")
FakeGrab.raw_calls = 0
for _ in range(4):
    tr.wake.set()
    time.sleep(0.9)
n_err = sum("control error" in m for _, m in logs) - n_err0
check("grab errors: one log line for the same error repeated", n_err == 1, str(n_err))
check("  ...and no busy loop (<= 12 grabs in 3.6 s)", FakeGrab.raw_calls <= 12, str(FakeGrab.raw_calls))
FakeGrab.fail = None
check("  ...and a map locks on after the error clears", wait_locked(NIGHT, 15) is not None)

# ---- cache keys follow the tile URL -----------------------------------------------------
import pathlib
import tempfile

from arc_overlay import tiles  # noqa: E402

_tmp = pathlib.Path(tempfile.mkdtemp(prefix="arc-cache-test-"))
tiles.DIR, ingame.REF_DIR = _tmp / "tiles", _tmp / "ingame"
for L in (0, 1):
    for sub in ("3/1_1.png", "3/1_2.none", "4/5_5.png"):
        f = tiles.DIR / MID / str(L) / sub
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
tiles._stamped.clear()
tiles.check_layer(MID, 0)
tiles.check_layer(MID, 1)
check("tiles: no stamp = cache adopted, stamp written",
      len(list(tiles.DIR.rglob("*.png"))) == 4 and (tiles.DIR / MID / "1" / ".url").read_text().strip()
      == maps.MAPS[MID].layers[1].url)
(tiles.DIR / MID / "1" / ".url").write_text("https://old.example/v1/{z}/{x}/{y}.webp\n")
tiles._stamped.clear()
tiles.check_layer(MID, 0)
tiles.check_layer(MID, 1)
left = sorted(str(f.relative_to(tiles.DIR)) for f in tiles.DIR.rglob("*") if f.is_file() and f.name != ".url")
check("tiles: a changed URL clears only that layer's PNG/.none files",
      left == [f"{MID}/0/3/1_1.png", f"{MID}/0/3/1_2.none", f"{MID}/0/4/5_5.png"], str(left))
check("  ...and re-stamps it", (tiles.DIR / MID / "1" / ".url").read_text().strip() == maps.MAPS[MID].layers[1].url)
(tiles.DIR / MID / "0" / "3" / "9_9.png").write_bytes(b"x")
tiles._stamped.clear()
tiles.check_layer(MID, 0)
check("tiles: same URL = nothing deleted", (tiles.DIR / MID / "0" / "3" / "9_9.png").exists())

_built = []
_rng = np.random.default_rng(1)


def _fake_build(self, m):
    _built.append(self.mid)
    self.pts = np.float32(_rng.random((50, 2)) * 100)
    self.desc = _rng.random((50, 128)).astype(np.float32)
    self.origin = (0, 0)
    return 0


ingame.Reference._build = _fake_build
_npz = ingame.REF_DIR / "dam-z4.npz"
ingame.Reference("dam", 4)
z = np.load(_npz)
check("reference: a new file records the layer URL", "url" in z.files and str(z["url"]) == maps.MAPS["dam"].layers[0].url
      and _built == ["dam"])
ingame.Reference("dam", 4)
check("  ...and is reused while the URL is the same", _built == ["dam"])
np.savez_compressed(_npz, pts=z["pts"], desc=z["desc"], origin=z["origin"])          # as built before this check
ingame.Reference("dam", 4)
check("reference: a file with no url field loads as it is (no mass rebuild)",
      _built == ["dam"] and "url" not in np.load(_npz).files)
np.savez_compressed(_npz, pts=z["pts"], desc=z["desc"], origin=z["origin"], url=np.array("https://old.example/v1"))
ingame.Reference("dam", 4)
check("reference: a file for another URL is rebuilt and rewritten",
      _built == ["dam", "dam"] and str(np.load(_npz)["url"]) == maps.MAPS["dam"].layers[0].url)

if fails or "-v" in sys.argv:
    print("--- tracker log")
    for t, m in logs:
        print(f"  {t - logs[0][0]:6.2f}  {m}"[:120])
# Snowblind (Pendola Pass): the map is hidden, its 4 exits are not. The exit
# icons alone must place the map; the clear square around you on this frame was
# 15 z4 px from a normal lock 18 s earlier (2026-12-10).
_sb = os.path.join(HERE, "frames", "pendola-snowblind.jpg")
if os.path.exists(_sb):
    import json as _json
    _m = maps.MAPS["pendola-pass"]
    _rows = _json.load(open(ingame.config.CACHE_DIR / "map_pendola-pass.json"))["data"]["allData"]
    _W = [_m.to_px(d["lat"], d["lng"], 4) for d in _rows if d["subcategory"] == "extraction"]

    def _keep(shape):
        k = np.full(shape, 255, np.uint8)
        for x1, y1, x2, y2 in ingame.PANELS:
            k[max(y1 - VY, 0):max(y2 - VY, 0), max(x1 - VX, 0):max(x2 - VX, 0)] = 0
        return k
    _g = np.array(Image.open(_sb).convert("L"))
    _fit = ingame.fit_exits(ingame.find_exit_icons(_g, _keep(_g.shape)), _W)
    _me = _fit[0] @ [1036, 125, 1] if _fit else None
    check("Snowblind: the 4 exit icons place the hidden map", _fit is not None and _fit[1] == 4
          and abs(_fit[0][0, 0] - 5.596) < 0.05 and np.hypot(*(_me - (4786, 2385))) < 40,
          f"{_fit[1]} exits, {_fit[0][0, 0]:.3f} world px per screen px, you at {_me.round()}" if _fit else "no fit")
    _false = [f for f in FRAMES if ingame.fit_exits(ingame.find_exit_icons(
        np.array(Image.open(os.path.join(HERE, "frames", f)).convert("L"))), _W)]
    check("  ...and no other saved frame fits Pendola's exits", not _false, _false)

print("TRACKER", "OK" if not fails else f"FAILED: {fails}", flush=True)
os._exit(1 if fails else 0)                                  # the tracker's threads never end

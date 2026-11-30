"""The real App under another D-Bus name: no hotkeys, tray, tracker or network,
nothing saved and nothing shown on screen. Rebuilds every panel from the cached
data and checks the map window's raid logic. Started by tests/run.py, which then
asks it to quit the way the watcher does.
"""
import os
import sys
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from arc_overlay import app as A, config, overlay, prefs, store  # noqa: E402
from gi.repository import GLib  # noqa: E402

prefs.save = lambda p: None


class NoKeys:
    binds = []

    def bind(self, *a):
        pass

    def start(self):
        return []

    # live rebinding, as far as the Settings window can tell (the real thing is checked in real_rebind)
    fail = set()
    calls = []

    def rebind_many(self, pairs):
        NoKeys.calls.append(pairs)
        return [n for _o, n, _c in pairs if n in NoKeys.fail]

    def suspend(self):
        NoKeys.calls.append("suspend")

    def resume(self):
        NoKeys.calls.append("resume")


class NoTracker:
    enabled = False
    raid_events = None
    layer = None
    raid_end = None
    wake = type("W", (), {"set": lambda s: None})()

    def __init__(self, *a):
        pass


A.Hotkeys, A.Tracker = NoKeys, NoTracker
A.App._tray = lambda self: None
A.App.refresh = lambda self, force=False: True
A.App.check_alerts = lambda self: True                 # would toast real upcoming events
A.App._sync_prompt_start = lambda self: None            # reads the process list, asks ArcTracker
A.App._session_seen = lambda self, final=False: True    # writes session.json
A.APP_ID = "io.github.dec0y1.ArcRaidersOverlayTest"
import arc_overlay.hintbar as hb  # noqa: E402

hb.HintBar = lambda app: None
_load = prefs.load


def load():
    p = _load()
    for k in p["panels"]:
        p["panels"][k]["visible"] = False
    return p


prefs.load = load
# GApplication's launch-time activate shows the events panel (a second --run's job): in a
# test that put a real window on screen at every run. Swallow that one call only;
# the checks below call do_activate themselves and get the real thing.
_real_activate = A.App.do_activate


def _quiet_activate(self):
    if not getattr(self, "_test_launched", False):
        self._test_launched, self._first_activation = True, False
        return
    _real_activate(self)


A.App.do_activate = _quiet_activate
app = A.App()
ME = (239.2, 220.5)        # a spot on Buried City, zoom-0 px
bad = []


class NoCache(Exception):
    """The check needs data this machine has not cached (a fresh install)."""


def need_cache(*names):
    """Skip the calling check unless every named cache file exists ("core" = the item DB + progress)."""
    want = [n for k in names for n in (store.CORE if k == "core" else [k])]
    if not all((config.CACHE_DIR / f"{n}.json").exists() for n in want):
        raise NoCache


def run(name, fn):
    try:
        fn()
        print("PASS", name, flush=True)
    except NoCache:
        print(f"SKIP {name} (no cached data)", flush=True)
    except Exception:
        bad.append(name)
        print("FAIL", name, flush=True)
        traceback.print_exc()


def hurricane(now):
    return [{"name": "Hurricane", "map": "Buried City", "icon": None,
             "startTime": now - 1000, "endTime": now + 3600_000}]


def panels():
    need_cache("core")
    np_, rp = app.needed_panel, app.raid_panel
    for tab in ("items", "blueprints", "map", "stash"):
        app.prefs["needed"]["tab"] = tab
        np_.rebuild()
        assert "unavailable" not in np_.foot.get_text(), (tab, np_.foot.get_text())
    for tab in ("prep", "history"):
        app.prefs["raid"]["tab"] = tab
        rp.rebuild()
        assert "unavailable" not in rp.foot.get_text(), (tab, rp.foot.get_text())
    app.events_panel.rebuild()


def every_map():
    need_cache(*[f"map_{m}" for m in store.MAPS])
    mp = app.map_panel
    for mid in ("dam", "spaceport", "buried-city", "blue-gate", "stella-montis", "riven-tides", "pendola-pass"):
        mp.load_map(mid)
        mp.rebuild()
        assert mp.raw, f"{mid}: no markers cached"


def raid_events():
    need_cache("map_buried-city")
    mp = app.map_panel
    now = time.time() * 1000
    mp.load_map("buried-city")
    mp.p["filters"] = sorted(set(mp.p["filters"]) | {"containers/hurricane_cache"})
    mp.p["all_events"] = False
    mp.me["buried-city"] = (*ME, None, time.time())
    caches = lambda: [d for d in mp.shown if d["subcategory"] == "hurricane_cache"]     # noqa: E731
    every = sum(d["subcategory"] == "hurricane_cache" for d in mp.raw)
    mp.raid_events.clear()
    app.events = hurricane(now)
    mp.rebuild()
    sched_on = len(caches())
    app.events = []
    mp.rebuild()
    sched_off = len(caches())
    assert sched_on > 60 and sched_off < 10, (sched_on, sched_off)
    # schedule says Hurricane, the raid has none
    app.events = hurricane(now)
    app.tracker.raid_events = ()
    app._ingame_update("buried-city", None)
    assert len(caches()) == sched_off and not mp.targets, (len(caches()), len(mp.targets))
    assert "your raid: no event" in mp.status.get_text(), mp.status.get_text()
    # schedule says nothing, the raid has one
    app.events = []
    app.tracker.raid_events = ("Hurricane",)
    app._ingame_update("buried-city", None)
    assert len(caches()) == sched_on and len(mp.targets) == 3 and not any(d["off_event"] for d in mp.targets)
    assert "your raid: Hurricane" in mp.status.get_text(), mp.status.get_text()
    # not read yet (map just opened): nothing changes
    app.tracker.raid_events = None
    app._ingame_update("buried-city", None)
    assert len(caches()) == sched_on and len(mp.targets) == 3
    # Hurricane caches unticked: no rings
    f = list(mp.p["filters"])
    mp.p["filters"] = [x for x in f if "hurricane" not in x]
    mp.rebuild()
    assert not mp.targets and not caches()
    mp.p["filters"] = f
    mp.rebuild()
    assert len(mp.targets) == 3
    # 16 min after the last look: back to the schedule
    names, _t = mp.raid_events["buried-city"]
    mp.raid_events["buried-city"] = (names, time.time() - 16 * 60)
    mp.rebuild()
    assert len(caches()) == sched_off and not mp.targets and "your raid" not in mp.status.get_text()
    app.events = hurricane(now)
    mp.rebuild()
    assert len(caches()) == sched_on and "scheduled now: Hurricane" in mp.status.get_text(), mp.status.get_text()
    # the override checkbox still shows everything
    app.tracker.raid_events = ()
    app._ingame_update("buried-city", None)
    mp.p["all_events"] = True
    mp.rebuild()
    assert len(caches()) == every and sum(d["off_event"] for d in caches()) > 60
    mp.p["all_events"] = False
    # another map is not affected by this map's raid
    mp.load_map("dam")
    assert mp._raid_events() is None
    app.tracker.raid_events = None
    app.events = []


def floors():
    need_cache("map_stella-montis", "map_dam")
    mp = app.map_panel
    mp.load_map("stella-montis")
    mp.p.setdefault("layer", {})["stella-montis"] = 1
    mp.rebuild()
    top = {d["id"] for d in mp.shown}
    app.tracker.layer = 0
    app._ingame_update("stella-montis", None)
    assert mp.layer() == 0 and mp.floor_btns[0].get_active() and not mp.floor_btns[1].get_active(), mp.layer()
    assert {d["id"] for d in mp.shown} != top, "same markers on both floors?"
    mp._pick_floor(mp.floor_btns[1], 1)                       # a floor picked by hand...
    app._ingame_update("stella-montis", None)                 # ...stays while Arc's map doesn't change floor
    assert mp.layer() == 1, "a hand-picked floor was overridden"
    app.tracker.layer = 1
    app._ingame_update("stella-montis", None)
    app.tracker.layer = 0
    app._ingame_update("stella-montis", None)
    assert mp.layer() == 0
    app.tracker.layer = None
    app._ingame_update("dam", None)
    for _ in range(50):                                       # the map window follows from an idle callback
        GLib.MainContext.default().iteration(False)
    assert mp.mid == "dam"


def exits():
    need_cache("map_buried-city")
    import math
    mp = app.map_panel
    ex = lambda: [(d["subcategory"], lab) for d, lab in mp.exits]          # noqa: E731
    mp.load_map("buried-city")
    mp.raid_events.clear()
    mp.p["filters"] = [f for f in mp.p["filters"] if f not in ("locations/extraction", "locations/hatch", "locations/*")]
    mp.me.pop("buried-city", None)
    mp.rebuild()
    assert not mp.exits and not any(d.get("exit") for d in mp.shown), "exits marked with no position"
    app._ingame_update("buried-city", None, player=(ME[0] * 16, ME[1] * 16, None, time.time()))
    assert [k for k, _l in ex()] == ["extraction", "extraction", "hatch"], ex()
    assert ex()[0][1] == "Nearest exit" and ex()[1][1] == "2nd nearest exit", ex()
    dist = lambda d: math.hypot(d["x0"] - ME[0], d["y0"] - ME[1])          # noqa: E731
    every = sorted(dist(d) for d in mp.raw if d["category"] == "locations" and d["subcategory"] == "extraction")
    assert abs(dist(mp.exits[0][0]) - every[0]) < 1e-6 and dist(mp.exits[0][0]) <= dist(mp.exits[1][0])
    ringed = [d for d in mp.shown if d.get("exit")]
    assert len(ringed) == 3 and not any(d.get("tracked") or d["off_event"] for d in ringed), len(ringed)
    assert "nearest exits" in mp.status.get_text()
    # you moved across the map: the nearest exit changes
    first = mp.exits[0][0]["id"]
    far = max((d for d in mp.raw if d["category"] == "locations" and d["subcategory"] == "extraction"), key=dist)
    app._ingame_update("buried-city", None, player=(far["x0"] * 16, far["y0"] * 16, None, time.time() + 1))
    assert mp.exits[0][0]["id"] == far["id"] != first
    # off switch, and a stale position
    mp.p["exit_targets"] = False
    mp.rebuild()
    assert not mp.exits and not any(d.get("exit") for d in mp.shown)
    mp.p["exit_targets"] = True
    mp.me["buried-city"] = (*ME, None, time.time() - 16 * 60)
    mp.rebuild()
    assert not mp.exits
    # Stella Montis top floor: its exits are downstairs, still marked, as "other floor"
    mp.load_map("stella-montis")
    mp.p.setdefault("layer", {})["stella-montis"] = 1
    mp.me["stella-montis"] = (100.0, 100.0, None, time.time())
    mp.rebuild()
    ringed = [d for d in mp.shown if d.get("exit")]
    assert len(ringed) == 3 and any(d["other_floor"] for d in ringed), [(d["subcategory"], d["other_floor"]) for d in ringed]
    # a map with no hatches
    mp.load_map("pendola-pass")
    mp.me["pendola-pass"] = (200.0, 200.0, None, time.time())
    mp.rebuild()
    assert [k for k, _l in ex()] == ["extraction", "extraction"], ex()
    for m in ("buried-city", "stella-montis", "pendola-pass"):
        mp.me.pop(m, None)


def raid_clock():
    need_cache("map_dam")
    if not any(f.is_file() for f in (config.CACHE_DIR / "tiles" / "dam").rglob("*")):
        raise NoCache                     # the clock is read off the painted map: needs its tiles
    import cairo
    from arc_overlay import map_panel as MP
    mp = app.map_panel

    class Size:
        def get_allocated_width(self):
            return 700

        def get_allocated_height(self):
            return 500

    def paint():
        """Paint the map and return the colour of the brightest pixel in the clock's place."""
        s = cairo.ImageSurface(cairo.FORMAT_ARGB32, 700, 500)
        mp._draw_canvas(Size(), cairo.Context(s))
        box = memoryview(s.get_data()).cast("B")
        best = (0, 0, 0)
        for y in range(30, 60):
            for x in range(300, 400):
                b, g, r = box[(y * 700 + x) * 4:(y * 700 + x) * 4 + 3]
                if r + g + b > sum(best):
                    best = (r, g, b)
        return best

    mp.load_map("dam")
    mp.raid_clock = None
    assert mp._clock_left() is None
    idle = paint()
    app.tracker.raid_end = time.time() + 20 * 60 + 30
    app._ingame_update("dam", None)
    assert abs(mp._clock_left() - 1230) < 2 and mp.raid_clock[0] == "dam"
    white = paint()
    assert white != idle and min(white) > 230, (idle, white)                    # white digits
    mp.set_raid_clock("dam", time.time() + MP.CLOCK_AMBER_S - 5)
    amber = paint()
    assert amber[0] > 200 and amber[2] < 130, amber
    mp.set_raid_clock("dam", time.time() + MP.CLOCK_RED_S - 5)
    red = paint()
    assert red[0] > 200 and red[1] < 130, red
    mp.p["raid_clock"] = False                                                   # the off switch
    assert mp._clock_left() is None and paint() == idle
    mp.p["raid_clock"] = True
    mp.set_raid_clock("dam", time.time() - 1)                                    # raid over: gone
    assert mp._clock_left() is None and paint() == idle
    mp.load_map("buried-city")                                                   # another map shown: still the raid's clock
    mp.set_raid_clock("dam", time.time() + 600)
    assert mp._clock_left() is not None
    mp.raid_clock = None
    app.tracker.raid_end = None


def sync_prompt():
    from arc_overlay import sync_prompt as sp, overlay
    H = 3600
    now = 1_800_000_000.0
    arc = now - 60                                   # Arc launched a minute ago
    due = lambda synced, seen, prompted=None, arc_start=arc: sp.due(synced, seen, prompted, arc_start, now)
    assert due(now - 20 * H, now - 12 * H), "played after the last sync"
    assert due(now - 12 * H, now - 20 * H) is None, "synced after the last session"
    assert due(None, now - 12 * H), "never synced"
    assert due(now - 600, now - 300) is None, "synced ten minutes ago (crash and relaunch)"
    assert due(now - 20 * H, None), "no session on record, sync is old"
    assert due(now - 2 * H, None) is None, "no session on record, sync is recent"
    assert due(now - 20 * H, now - 12 * H, arc_start=None) is None, "Arc is not running"
    assert due(now - 20 * H, now - 12 * H, arc_start=now - 2 * H) is None, "overlay restarted mid-session"
    assert due(now - 20 * H, now - 12 * H, prompted=now - 30) is None, "already asked for this launch"
    assert due(now - 20 * H, now - 12 * H, prompted=now - 12 * H), "asked for an earlier launch"

    w = sp.SyncWatch(now - 20 * H)
    assert not w.check(None)
    assert not w.check(now - 3 * H) and w.base == now - 3 * H, "first answer only sets the start"
    assert not w.check(now - 3 * H)
    assert w.check(now) and not w.check(now), "a newer time is one sync"
    w = sp.SyncWatch(None)
    w.prime(now - H)
    assert not w.check(now - H) and w.check(now)

    started = sp.arc_started([os.getpid(), 999_999_999])
    assert started and 0 <= time.time() - started < 600, started
    assert sp.arc_started([]) is None

    calls = []
    real = sp.save, app.open_sync, app.toaster.show, app.sync_win

    class Win:
        watch = sp.SyncWatch()

    def open_sync(prompted=False):
        calls.append(("open", prompted))
        app.sync_win = Win()
    sp.save = lambda st: calls.append(("save", st.get("prompted")))
    app.open_sync = open_sync
    app.toaster.show = lambda title, sub, *a, **k: calls.append(("toast", title, sub))
    try:
        app.prompt_sync_if_due(now - 12 * H, now - 20 * H, None, arc, now)
        assert calls == [], calls
        app.prompt_sync_if_due(now - 20 * H, now - 12 * H, None, arc, now)
        two = len(overlay.monitors()) > 1
        assert ("save", now) in calls, calls
        assert (("open", True) in calls) == two, calls
        toast = [c for c in calls if c[0] == "toast"]
        assert len(toast) == 1 and "20h00m ago" in toast[0][2], toast
        assert ("other screen" in toast[0][2]) == two, toast
        if two:
            assert app.sync_win.watch.primed and app.sync_win.watch.base == now - 20 * H
    finally:
        sp.save, app.open_sync, app.toaster.show, app.sync_win = real
    assert app.prefs["sync"]["prompt"] in (True, False)


def cold_snap():
    """Snow piles exist only during a Cold Snap, even MetaForge's unmasked ones.
    Their own tick (off by default) shows them then and rings the closest."""
    need_cache("map_buried-city", "map_pendola-pass", "map_dam")
    mp = app.map_panel
    mp.load_map("buried-city")
    f, cst = list(mp.p["filters"]), mp.p.get("cold_snap_targets", False)
    mp.p["filters"] = [x for x in f if x != "events/snow_pile"]
    mp.p["all_events"] = False
    mp.p.pop("cold_snap_targets", None)
    mp.me["buried-city"] = (*ME, None, time.time())
    piles = lambda: [d for d in mp.shown if d["subcategory"] == "snow_pile"]     # noqa: E731
    every = sum(d["subcategory"] == "snow_pile" for d in mp.raw)
    assert every > 100, every
    try:
        mp.set_raid_events("buried-city", ("Cold Snap",))
        assert not piles() and not mp.targets, "off by default"
        mp.p["cold_snap_targets"] = True
        mp.set_raid_events("buried-city", ())
        assert not piles() and not mp.targets, len(piles())
        mp.set_raid_events("buried-city", ("Night Raid",))
        assert not piles() and not mp.targets
        mp.set_raid_events("buried-city", ("Cold Snap",))
        assert len(piles()) == every, (len(piles()), every)
        assert len(mp.targets) == 3 and all(d["subcategory"] == "snow_pile" for d in mp.targets)
        assert "closest snow piles marked 1-3" in mp.status.get_text(), mp.status.get_text()
        # tick off, Snow Pile filter on: shown, not ringed
        mp.p["cold_snap_targets"] = False
        mp.p["filters"] = sorted(set(mp.p["filters"]) | {"events/snow_pile"})
        mp.rebuild()
        assert len(piles()) == every and not mp.targets
        # Hurricane raid with both on: Hurricane caches are the rings, no piles
        mp.p["cold_snap_targets"] = True
        mp.p["filters"] = sorted(set(mp.p["filters"]) | {"containers/hurricane_cache"})
        mp.set_raid_events("buried-city", ("Hurricane",))
        assert mp.targets and all(d["subcategory"] == "hurricane_cache" for d in mp.targets)
        assert not piles()
        # Pendola Pass is always snowy: its piles stay as they are
        mp.load_map("pendola-pass")
        mp.raid_events.clear()
        app.events = []
        mp.rebuild()
        assert piles(), "Pendola Pass snow piles"
    finally:
        mp.p["filters"], mp.p["cold_snap_targets"] = f, cst
        mp.raid_events.clear()
        mp.load_map("dam")


def ingame_layer():
    """Layer stays mapped through a zoom (A=None), hides only when the map closes, and
    keeps badges off your arrow until the tracker has found it."""
    import numpy as np
    import cairo
    from arc_overlay import ingame, markers
    from arc_overlay.maps import MAPS
    L, mp = app.ingame_layer, app.map_panel
    calls, vis = [], [False]
    panels0 = L.panels
    L.show_all = lambda: (calls.append("show"), vis.__setitem__(0, True))
    L.hide = lambda: (calls.append("hide"), vis.__setitem__(0, False))
    L.get_visible = lambda: vis[0]
    L.get_window = lambda: type("Win", (), {"raise_": lambda s: calls.append("raise")})()
    L.queue_draw = lambda: None
    en, tr = app.prefs["ingame"]["enabled"], app.tracker
    app.prefs["ingame"]["enabled"] = True
    try:
        mp.load_map("dam")
        mp.rebuild()
        d = next(d for d in mp.shown if not d.get("tracked"))
        wx, wy = MAPS["dam"].to_px(d["lat"], d["lng"], ingame.REF_ZOOM)
        A = np.array([[1.0, 0, wx - 700], [0, 1.0, wy - 500]])
        L.update("dam", A)
        assert calls == ["show", "raise"], calls
        L.spots, L.number_spots, L.label_box = [(1, 1, 1, d)], [(1, 1, 1)], (0, 0, 1, 1)
        L.update("dam", None)                                  # a zoom in progress
        assert calls == ["show", "raise"], "no unmap/raise/remap on a zoom: " + str(calls)
        assert L.spots == [] and L.number_spots == [] and L.label_box is None and L.spot_list() == []
        L.update("dam", A)
        assert calls == ["show", "raise"], calls
        # your arrow: a badge where the map opened is held back until the arrow is found
        class T:
            open_world, arrow_found, arrow_guessed = (wx, wy), False, False
        app.tracker = T
        surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 1920, 1080)
        W = type("W", (), {"get_allocated_width": lambda s: 1920, "get_allocated_height": lambda s: 1080})()
        L.panels = []
        L.update("dam", A)
        L._paint(W, cairo.Context(surf))
        assert not any(sp[3] is d for sp in L.spots), "badge drawn on the arrow"
        n_hidden = len(L.spots)
        for found, guessed in ((True, False), (False, True)):
            T.arrow_found, T.arrow_guessed = found, guessed
            L._paint(W, cairo.Context(surf))
            assert any(sp[3] is d for sp in L.spots), (found, guessed)
        T.open_world, T.arrow_found, T.arrow_guessed = None, False, False     # unknown: draw normally
        L._paint(W, cairo.Context(surf))
        assert len(L.spots) > n_hidden
        L.update(None, None)                                   # map closed
        assert calls[-1] == "hide" and not vis[0] and L.spots == []
    finally:
        app.tracker = tr
        app.prefs["ingame"]["enabled"] = en
        for n in ("show_all", "hide", "get_visible", "get_window", "queue_draw"):
            delattr(L, n)                                      # back to the real methods
        L.panels = panels0
        L.spots = []


def map_switch_deferred():
    """A map switch updates the layer first; the map window loads from an idle callback and
    its clock/events still arrive after the load. Parsed marker data is kept per map."""
    need_cache("map_dam", "map_spaceport")
    mp, L = app.map_panel, app.ingame_layer
    mp.load_map("dam")
    order = []
    ol, ou = mp.load_map, L.update
    mp.load_map = lambda mid: (order.append("load"), ol(mid))
    L.update = lambda *a: (order.append("layer"), ou(*a))
    app.tracker.raid_end = time.time() + 900
    try:
        app._ingame_update("spaceport", None)
        assert order == ["layer"] and mp.mid == "dam", order
        for _ in range(50):                                    # let the idle callback run
            GLib.MainContext.default().iteration(False)
        assert order == ["layer", "load"] and mp.mid == "spaceport", order
        assert mp.raid_clock and mp.raid_clock[0] == "spaceport", "clock set after the load"
        # Arc's map closing (mid None) must leave the map window where it is: it fell back
        # to Dam at every close, so the window and the in-game markers left your map
        for _ in range(3):
            app._ingame_update(None, None)
            GLib.MainContext.default().iteration(False)
        assert mp.mid == "spaceport" and order.count("load") == 1, (mp.mid, order)
        assert app.prefs["map"]["map"] == "spaceport"
    finally:
        mp.load_map, L.update = ol, ou
        mp.raid_clock = None
        app.tracker.raid_end = None
    assert "spaceport" in mp._data
    from arc_overlay import store
    ge = store.get
    store.get = lambda *a, **k: (_ for _ in ()).throw(AssertionError("re-read from disk"))
    try:
        mp.load_map("spaceport")
    finally:
        store.get = ge
    mp._markers_arrived("spaceport", [])
    assert mp._data["spaceport"] == [], "a refetch replaces the cached parse"
    mp._data.pop("spaceport")
    mp.load_map("dam")


def prefs_debounced():
    mp = app.map_panel
    n = []
    sp = app.save_prefs
    app.save_prefs = lambda: n.append(1)
    try:
        mp.load_map("dam")
        n.clear()
        for _ in range(5):
            mp._zoom_at(100, 100, 0.25)
        assert not n and mp._save_src is not None
        mp.flush_save()
        assert n == [1] and mp._save_src is None
        mp.flush_save()
        assert n == [1]
    finally:
        app.save_prefs = sp


def clock_partial_redraw():
    from arc_overlay import map_panel as MP
    mp = app.map_panel
    areas, fulls = [], []
    cv = mp.canvas
    oa, ofull, ov = cv.queue_draw_area, cv.queue_draw, mp.get_visible
    cv.queue_draw_area = lambda *a: areas.append(a)
    cv.queue_draw = lambda: fulls.append(1)
    mp.get_visible = lambda: True
    try:
        mp.set_raid_clock("dam", time.time() + 1200)
        mp._clock_shown, mp._clock_rect, mp._clock_drawn_band = True, (300, 8, 100, 58), 0
        areas.clear(), fulls.clear()
        mp._clock_tick()
        assert len(areas) == 1 and not fulls, (areas, fulls)
        mp.set_raid_clock("dam", time.time() + MP.CLOCK_AMBER_S - 5)       # colour band changes
        fulls.clear()
        mp._clock_tick()
        assert fulls and len(areas) == 1
        mp.raid_clock = None
        mp._clock_tick()                                                    # gone: one full clear
        mp._clock_shown = False
        fulls.clear()
        mp._clock_tick()
        assert not fulls
    finally:
        cv.queue_draw_area, cv.queue_draw, mp.get_visible = oa, ofull, ov
        del cv.queue_draw_area, cv.queue_draw, mp.get_visible
        mp.raid_clock = None


def marker_icons_never_block():
    import os
    import tempfile
    from pathlib import Path
    from arc_overlay import markers
    with tempfile.TemporaryDirectory() as td:
        od, ou, oi = markers.ICON_DIR, markers.urllib.request.urlopen, markers.on_icon
        markers.ICON_DIR = Path(td)
        markers._cache.clear()
        hits, landed = [], []
        markers.on_icon = lambda: landed.append(1)

        def fake(req, timeout=0):
            hits.append(req.full_url)
            raise OSError("offline")
        markers.urllib.request.urlopen = fake
        try:
            cat, sub = next((c, s["key"]) for c, v in markers.CATS.items() for s in v["subs"] if markers.style(c, s["key"])["icon"])
            fname = markers.style(cat, sub)["icon"]
            surf = markers.badge(cat, sub, 22)[0]                  # no icon, no network wait: a placeholder
            assert surf.get_width() > 0
            for _ in range(100):
                if not markers._inflight and hits:
                    break
                time.sleep(0.02)
            markers.badge(cat, sub, 22)
            time.sleep(0.1)
            assert len(hits) == 1 and fname in markers._failed, (hits, "failures are remembered for 60 s")
            # the icon lands: placeholder dropped from the cache, redraw requested
            import PIL.Image
            import io
            buf = io.BytesIO()
            PIL.Image.new("RGBA", (8, 8), (255, 0, 0, 255)).save(buf, "PNG")
            markers._failed.clear()
            with markers._lock:
                markers._waiting.setdefault(fname, set()).add((cat, sub, 22))
            assert (cat, sub, 22) in markers._cache
            markers.urllib.request.urlopen = lambda *a, **k: io.BytesIO(buf.getvalue())
            assert markers._download(fname) and landed and (cat, sub, 22) not in markers._cache
        finally:
            markers.ICON_DIR, markers.urllib.request.urlopen, markers.on_icon = od, ou, oi
            markers._cache.clear()
            markers._failed.clear()
            markers._waiting.clear()


# ---- single screen, hotkey editor ---------------------------------------------------
class Mon:
    def __init__(self, model, primary):
        self.model, self.prim = model, primary

    def is_primary(self):
        return self.prim

    def get_model(self):
        return self.model


class Screens:
    """Pretend overlay.monitors() returns these (restored on exit)."""

    def __init__(self, *mons):
        self.mons = list(mons)

    def __enter__(self):
        self.real = overlay.monitors
        overlay.monitors = lambda: self.mons
        return self

    def __exit__(self, *a):
        overlay.monitors = self.real


ONE = [Mon("DP-1", True)]
TWO = [Mon("DP-1", True), Mon("DP-0", False)]


def single_screen():
    import copy
    panels_ = (app.events_panel, app.needed_panel, app.map_panel, app.raid_panel)
    # fresh install: one screen -> nothing visible; two screens -> today's defaults
    d1 = prefs.apply_first_run(copy.deepcopy(prefs.DEFAULTS), 1, first=True)
    assert not any(st["visible"] for st in d1["panels"].values()), d1["panels"]
    d2 = prefs.apply_first_run(copy.deepcopy(prefs.DEFAULTS), 2, first=True)
    assert d2["panels"] == prefs.DEFAULTS["panels"] and d2["panels"]["events"]["visible"] is True
    d3 = prefs.apply_first_run(copy.deepcopy(prefs.DEFAULTS), 1, first=False)      # settings.json existed
    assert d3["panels"] == prefs.DEFAULTS["panels"]
    assert all(st["monitor"] == "other" for st in prefs.DEFAULTS["panels"].values())
    # "other" = first non-primary, else the primary
    with Screens(*TWO):
        assert overlay.by_model("other") is TWO[1] and overlay.by_model("DP-0") is TWO[1]
        assert overlay.by_model("primary") is TWO[0]
    with Screens(*ONE):
        assert overlay.by_model("other") is ONE[0]
    with Screens(TWO[1], TWO[0]):                       # primary listed second
        assert overlay.by_model("other") is TWO[1]
    # controls follow the monitor count
    with Screens(*ONE):
        app.monitors_changed()
        assert not any(p.move_btn.get_visible() for p in panels_)
        assert all(p.move_btn.get_no_show_all() for p in panels_)       # show_all() must not bring them back
        items = [t for t, _f in app._tray_entries() if t]
        assert not any("other screen" in t for t in items) and "Settings…" in items, items
        before = dict(app.map_panel.state)
        app.map_panel.to_other_monitor()               # Shift+hotkey with one screen: nothing, and no error
        assert app.map_panel.state == before and not app.map_panel.get_visible()
    with Screens(*TWO):
        app.monitors_changed()
        assert all(p.move_btn.get_visible() for p in panels_)
        items = [t for t, _f in app._tray_entries() if t]
        assert sum("other screen" in t for t in items) == 4, items
        assert "Show / hide raid prep + history (Alt+R)" in items and "Search items… (Alt+F)" in items
        assert "Markers on Arc's map on/off (Alt+O)" in items and "Sync ArcTracker… (Alt+S)" in items
    # the activate GApplication emits at launch must not undo "nothing visible" on one screen
    ep, shown = app.events_panel, []
    ep.hide_panel()
    real_show, ep.show_panel = ep.show_panel, lambda: shown.append(1)
    try:
        with Screens(*ONE):
            app._first_activation = True
            app.do_activate()
            assert not shown and not ep.get_visible()
        with Screens(*TWO):
            app._first_activation = True
            app.do_activate()
            assert shown == [1]                  # two screens: as it always was
    finally:
        ep.show_panel = real_show
        app._first_activation = False
    # nothing here can take the keyboard from the game: all override-redirect popups
    from gi.repository import Gtk
    for p in panels_:
        assert p.get_property("type") == Gtk.WindowType.POPUP, p
    for p in panels_:
        assert p.hide_btn.get_tooltip_text().startswith("Hide ("), p.hide_btn.get_tooltip_text()


def hotkey_editor():
    from gi.repository import Gdk
    from arc_overlay import settings_ui as S
    from arc_overlay.hintbar import ENTRIES
    hk = app.prefs["hotkeys"]
    saved = dict(hk)
    D = prefs.DEFAULTS["hotkeys"]
    try:
        hk.update(D)
        win = S.SettingsWindow(app)
        assert [a for a, _ in ENTRIES] == list(win.hk_rows) and win.hk_rows["map"][0].get_label() == "Alt+M"
        # validation
        v = lambda a, k: S.validate_hotkey(hk, a, k)                                    # noqa: E731
        assert v("map", "<Alt>q") is None and v("items", "<Control><Shift>f") is None
        assert "Ctrl, Alt or Super" in v("map", "<Shift>q") and "Ctrl, Alt or Super" in v("map", "q")
        assert "Already used by Needed" in v("map", "<Alt>n")
        assert "Already used by Needed" in v("map", "<Alt>N")                           # case does not hide it
        assert "Already used by Map" in v("items", "<Alt>m")
        assert "Clashes with Map" in v("scan", "<Shift><Alt>m")                         # Map's move combo
        assert "Clashes with Map" in v("events", "<Alt><Shift>m") or "Shift is reserved" in v("events", "<Alt><Shift>m")
        assert "Shift is reserved" in v("raid", "<Alt><Shift>q")
        assert v("map", "<Alt>m") is None                                                # re-picking its own key is fine
        assert v("map", "<Super>m") is None
        # key events -> accelerator strings
        K, M = Gdk.KEY_m, Gdk.ModifierType
        assert S.accel_from_event(K, M.MOD1_MASK) == "<Alt>m"
        assert S.accel_from_event(Gdk.KEY_M, M.MOD1_MASK | M.SHIFT_MASK) == "<Shift><Alt>m"
        assert S.accel_from_event(K, M.CONTROL_MASK | M.SUPER_MASK) == "<Control><Super>m"
        assert S.accel_from_event(Gdk.KEY_F5, M.CONTROL_MASK) == "<Control>F5"
        # capture flow (the key press itself: lone modifiers wait, Esc cancels)
        ev = lambda kv, st=0: type("E", (), {"keyval": kv, "state": M(st), "hardware_keycode": 58, "group": 0})()   # noqa: E731
        NoKeys.calls.clear()
        win._start_capture("map")
        assert "Press the new shortcut" in win.hk_rows["map"][0].get_label() and win._cap
        assert win._on_key(win, ev(Gdk.KEY_Alt_L, M.MOD1_MASK)) and win._cap          # modifier alone: still waiting
        assert win._on_key(win, ev(Gdk.KEY_Escape)) and win._cap is None
        assert win.hk_rows["map"][0].get_label() == "Alt+M" and hk["map"] == "<Alt>m"
        assert NoKeys.calls == ["suspend", "resume"], NoKeys.calls                    # grabs freed, then back
        # a good one is applied live and shown everywhere
        win._start_capture("map")
        win._cap = ("map", win.hk_rows["map"][0])
        NoKeys.calls.clear()
        win._finish_capture("<Control><Alt>k")
        assert hk["map"] == "<Control><Alt>k" and win.hk_rows["map"][0].get_label() == "Ctrl+Alt+K"
        pairs = [c for c in NoKeys.calls if isinstance(c, list)][-1]
        assert [(o, n) for o, n, _c in pairs] == [("<Alt>m", "<Control><Alt>k"),
                                                  ("<Shift><Alt>m", "<Shift><Control><Alt>k")], pairs
        assert app.map_panel.hide_btn.get_tooltip_text() == "Hide (CTRL+ALT+K)"
        # a duplicate is refused before anything is touched
        NoKeys.calls.clear()
        win._cap = ("items", win.hk_rows["items"][0])
        win._finish_capture("<Alt>n")
        assert hk["items"] == "<Alt>f" and "Already used by Needed" in win.hk_rows["items"][1].get_text()
        assert not [c for c in NoKeys.calls if isinstance(c, list)]
        # grabbed by another program: the old shortcut stays
        NoKeys.fail = {"<Alt>q"}
        win._cap = ("items", win.hk_rows["items"][0])
        win._finish_capture("<Alt>q")
        assert hk["items"] == "<Alt>f" and "taken by another program" in win.hk_rows["items"][1].get_text()
        assert win.hk_rows["items"][0].get_label() == "Alt+F"
        NoKeys.fail = set()
        # Backspace clears; the tray and hint bar drop it
        win._start_capture("sync")
        assert win._on_key(win, ev(Gdk.KEY_BackSpace)) and hk["sync"] == "" and win.hk_rows["sync"][0].get_label() == "none"
        assert "Sync ArcTracker…" in [t for t, _f in app._tray_entries()]
        # reset restores every default in one transaction
        NoKeys.calls.clear()
        win._reset_hotkeys()
        assert hk == D, hk
        assert win.hk_rows["map"][0].get_label() == "Alt+M" and win.hk_rows["sync"][0].get_label() == "Alt+S"
        assert sum(isinstance(c, list) for c in NoKeys.calls) == 1
        assert app.map_panel.hide_btn.get_tooltip_text() == "Hide (ALT+M)"
        win.destroy()
    finally:
        hk.clear()
        hk.update(saved)
        NoKeys.fail = set()
        app.hotkeys_changed()


def real_rebind():
    """The real X grabs, live, from a non-listener thread; a second client plays 'another program'."""
    import contextlib
    import io
    from Xlib import X, display
    from arc_overlay.hotkeys import Hotkeys, parse
    A_, B_, C_, D_ = ("<Control><Alt><Super>" + k for k in ("F9", "F10", "F11", "F12"))
    other = display.Display()

    def owned_by_other(accel):
        kc, mods = other.keysym_to_keycode(parse(accel)[0]), parse(accel)[1]
        errs = []
        other.screen().root.grab_key(kc, mods, True, X.GrabModeAsync, X.GrabModeAsync, onerror=lambda *a: errs.append(a))
        other.sync()
        if not errs:
            other.screen().root.ungrab_key(kc, mods)
            other.sync()
        return bool(errs)

    with contextlib.redirect_stderr(io.StringIO()):          # python-xlib prints BadAccess it was told to expect
        h = Hotkeys()
        h.bind(A_, lambda: 0)
        h.bind("<Shift>" + A_, lambda: 0)
        h.bind(B_, lambda: 0)
        try:
            assert h.start() == []
            assert owned_by_other(A_) and owned_by_other(B_) and not owned_by_other(C_)
            assert h.rebind_many([(A_, C_, None), ("<Shift>" + A_, "<Shift>" + C_, None)]) == []
            assert not owned_by_other(A_) and owned_by_other(C_) and owned_by_other("<Shift>" + C_)
            assert h.rebind_many([(C_, B_, None)]) == [B_] and owned_by_other(C_)          # duplicate: refused, C kept
            kc, mods = other.keysym_to_keycode(parse(D_)[0]), parse(D_)[1]
            other.screen().root.grab_key(kc, mods, True, X.GrabModeAsync, X.GrabModeAsync)
            other.sync()
            assert h.rebind_many([(C_, D_, None)]) == [D_] and owned_by_other(C_)          # foreign grab: C kept
            assert h.rebind_many([(B_, C_, None), (C_, B_, None)]) == []                   # swap works in one go
            # key events still reach the listener through the new select loop (no fake key presses:
            # a property change on a window the listener owns stands in)
            import time as _t
            seen = []
            real_handle = h._handle
            h._handle = lambda e: (seen.append(e.type), real_handle(e))[1]
            win = h._on_listener(lambda: h.root.create_window(0, 0, 1, 1, 0, 0, event_mask=X.PropertyChangeMask).id)
            other.create_resource_object("window", win).change_property(other.intern_atom("ARC_TEST"), other.intern_atom("STRING"), 8, b"x")
            other.sync()
            end = _t.time() + 2
            while X.PropertyNotify not in seen and _t.time() < end:
                _t.sleep(0.02)
            assert X.PropertyNotify in seen, seen
            cpu = _t.process_time()
            _t.sleep(1)
            assert _t.process_time() - cpu < 0.3, "listener is busy-looping"
            h._handle = real_handle
            h.suspend()
            assert not owned_by_other(B_) and not owned_by_other(C_)
            h.resume()
            assert owned_by_other(B_) and owned_by_other(C_)
            assert h.rebind_many([(C_, "", None)]) == [] and not owned_by_other(C_)        # cleared
        finally:
            h.rebind_many([(b[0], "", None) for b in list(h.binds)])
            other.close()
    assert parse("<Super>x")[1] & X.Mod4Mask and parse("") is None


TESTS = [("every panel rebuilds from the cached data", panels),
         ("every map loads its markers", every_map),
         ("map events come from Arc's map when known, else the schedule", raid_events),
         ("map window follows Arc's floor on Stella Montis; a hand-picked floor stays", floors),
         ("nearest exits are ringed from your last position", exits),
         ("raid clock counts down on the map window, amber then red, off when over", raid_clock),
         ("Cold Snap: snow piles only during one and only when ticked, the closest ringed", cold_snap),
         ("in-game layer stays mapped through a zoom and keeps badges off your arrow", ingame_layer),
         ("map switch: layer first, map window after, parsed data cached", map_switch_deferred),
         ("map prefs saves are debounced", prefs_debounced),
         ("raid clock repaints only its box", clock_partial_redraw),
         ("marker icons never block drawing", marker_icons_never_block),
         ("sync prompt: only at an Arc launch, only when you have played since the sync", sync_prompt),
         ("one screen: fresh install hides panels, move controls hidden, 'other' falls back to primary",
          single_screen),
         ("hotkey editor: validation, live rebind, clear, reset", hotkey_editor),
         ("hotkeys rebind live on the real X connection, all or nothing", real_rebind)]


def test():
    for name, fn in TESTS:
        run(name, fn)
    print("APP", "OK" if not bad else f"FAILED: {bad}", flush=True)
    return False


GLib.timeout_add(700, test)
GLib.timeout_add_seconds(90, lambda: (app.quit(), False)[1])      # in case nobody asks
app.run([sys.argv[0]])

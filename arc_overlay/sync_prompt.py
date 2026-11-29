"""When to put ArcTracker's Sync now page in front of you.

The free ArcTracker tier only syncs on a click, so the stash, quests and raid
history the overlay shows are as old as the last click. Nothing here presses
the button (automatic sync is ArcTracker's paid feature). This only picks the
moment: Arc has just been launched and you have played since the last sync.

"Played since" comes from a small state file the overlay keeps while Arc runs
(~/.cache/arc-overlay/session.json): `seen` is when the overlay last ran next
to the game, `prompted` is when it last asked.

The game's start time is read from /proc/<pid>/stat - the process list, kernel
metadata, the same kind of read the watcher does. Nothing touches the game.
"""
import json
import os
import time

from . import config, store
from .model import ts

PATH = config.CACHE_DIR / "session.json"
FRESH_ARC_S = 10 * 60      # Arc older than this: the overlay was restarted, Arc was not launched
MIN_AGE_S = 30 * 60        # never ask sooner than this after a sync (a crash and relaunch)
NO_HISTORY_AGE_S = 6 * 3600   # no session on record: go by the sync's age alone
SEEN_EVERY_S = 120


def load():
    try:
        with open(PATH) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def save(state):
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = PATH.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, PATH)


def stash_synced(data):
    """Epoch of ArcTracker's last sync as the overlay's cached data has it, or None."""
    try:
        return ts(data._get("my_stash").get("syncedAt"))
    except Exception:
        return None


def fetch_synced():
    """Ask ArcTracker now (one small request); epoch of its last sync, or None."""
    try:
        return ts(store.get("my_stash", force=True).data.get("syncedAt"))
    except Exception:
        return None


class SyncWatch:
    """Has ArcTracker's last-synced time moved while the sync window is open?

    The overlay's cached copy can be minutes behind ArcTracker, so the first
    answer from ArcTracker only sets the starting point; a later, newer one is
    a sync that happened in the window."""

    def __init__(self, known=None):
        self.base, self.primed = known, False

    def prime(self, synced):
        if synced:
            self.base, self.primed = max(self.base or 0, synced), True

    def check(self, synced):
        """True once per new sync."""
        if not synced:
            return False
        if not self.primed:
            self.prime(synced)
            return False
        if synced <= (self.base or 0):
            return False
        self.base = synced
        return True


def arc_started(pids, now=None):
    """Epoch time the oldest of these processes started, or None."""
    now = now or time.time()
    try:
        with open("/proc/uptime") as f:
            up = float(f.read().split()[0])
        tick = os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError):
        return None
    ages = []
    for pid in pids:
        try:
            with open(f"/proc/{pid}/stat") as f:
                # the name (field 2) can hold spaces and brackets; starttime is field 22
                rest = f.read().rsplit(")", 1)[1].split()
            ages.append(up - int(rest[19]) / tick)
        except (OSError, ValueError, IndexError):
            continue
    return now - max(ages) if ages else None


def due(synced, seen, prompted, arc_start, now):
    """Why to ask for a sync now (a short phrase), or None.

    synced    epoch of ArcTracker's last sync, None if never
    seen      epoch the overlay last ran with Arc BEFORE this start, None if unknown
    prompted  epoch of the last prompt, None if never
    arc_start epoch Arc was launched, None if it is not running
    """
    if arc_start is None or now - arc_start > FRESH_ARC_S:
        return None                       # not an Arc launch
    if prompted and prompted >= arc_start - 5:
        return None                       # already asked for this launch
    if synced is None:
        return "never synced"
    age = now - synced
    if age < MIN_AGE_S:
        return None
    if seen is None:
        return "not synced lately" if age > NO_HISTORY_AGE_S else None
    return "you have played since the last sync" if synced < seen else None

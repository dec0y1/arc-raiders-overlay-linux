"""GUI-managed preferences (~/.config/arc-overlay/settings.json).

Separate from config.toml, which holds the API keys and is hand-edited.
"""
import copy
import json
import os
import sys
import tempfile
import time

from . import config

PATH = config.CONFIG_DIR / "settings.json"

DEFAULTS = {
    # Keybinder accelerator strings. "Move to other monitor" is <Shift> + the same key.
    "hotkeys": {"events": "<Alt>e", "map": "<Alt>m", "needed": "<Alt>n", "scan": "<Alt>x",
                "ingame": "<Alt>o", "items": "<Alt>f",
                "sync": "<Alt>s", "raid": "<Alt>r"},
    "events": {
        "alerts": {},            # {event name: [map, ...]} - the pairs you ticked
        "known": {},             # {event name: [map, ...]} - every pair ever seen, so the
                                 #   settings grid stays stable as the 42 h schedule rolls
        # MetaForge's schedule differs per region and defaults to Europe.
        # Accepted: north-america, europe, oceania (anything else -> Europe).
        "region": "north-america",
        "lead_min": 5,
        "sound": True,
        "sound_file": "/usr/share/sounds/freedesktop/stereo/message-new-instant.oga",
        "toast_monitor": "primary",   # "primary" | "panel" | a monitor model e.g. "DisplayPort-0"
        "only_mine": False,      # panel shows only ticked events
        "hours": 4,              # how far ahead the panel looks
    },
    # Set True to save every Alt+X screenshot + OCR result to
    # ~/.cache/arc-overlay/samples/ (newest 60 kept) - for re-tuning the scanner.
    # Off since 2026-10-05: the scanner reads reliably.
    "scan": {"save_samples": False},
    "needed": {"tab": "items", "now_only": False},
    # When Arc is launched and you have played since the last ArcTracker sync, open
    # its Sync now page on the other screen (sync_prompt.py). The click stays yours.
    "sync": {"prompt": True},
    # Raid panel (Alt+R): prep card for the map window's map, or raid history.
    "raid": {"tab": "prep", "all_seasons": False},
    # Hotkey bar at the bottom of the game screen (hintbar.py): auto | alt | always | off.
    # auto = only with a single monitor, shown while Alt is held.
    "hintbar": {"mode": "auto"},
    # Markers drawn over Arc's own map (M in game). Uses the map window's filters.
    "ingame": {"enabled": True},
    # Map window. filters/presets are "category/subcategory" keys from MetaForge's
    # marker data; "category/*" means every subcategory.
    "map": {
        "map": "dam", "layer": {}, "view": {}, "sidebar": True, "quests_mine": True,
        "filters": ['containers/weapon_case', 'containers/security_breach', 'containers/breachable_container', 'containers/med_crate', 'containers/ammo_crate', 'containers/hurricane_cache', 'locations/field_crate', 'locations/field_depot', 'locations/extraction', 'locations/hatch', 'quests/*'],
        "presets": {
            # raider_cache is MetaForge's name for the ORDINARY container (~800 on Dam)
            "Loot": ['containers/weapon_case', 'containers/security_breach', 'containers/breachable_container', 'containers/med_crate', 'containers/ammo_crate', 'containers/hurricane_cache', 'locations/field_crate', 'locations/field_depot'],
            "Raider caches": ["containers/raider_cache"],
            "Extract": ['locations/extraction', 'locations/hatch'],
            "Keys & rooms": ["locations/locked_room", "locations/breach_room"],
            "Nature": ["nature/*"],
            "ARC": ["arc/*"],
            "Quests": ["quests/*"],
        },
    },
    # Arc is on the primary monitor; persistent panels default to "other": the first
    # non-primary monitor, or the primary itself on a single-screen setup.
    "panels": {"events": {"monitor": "other", "x": 40, "y": 40, "visible": True},
               "needed": {"monitor": "other", "x": 420, "y": 40, "visible": False},
               "raid": {"monitor": "other", "x": 420, "y": 420, "visible": False},
               "map": {"monitor": "other", "x": 860, "y": 40, "visible": False, "w": 760, "h": 600}},
}


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in over.items():
        if isinstance(out.get(k), dict):
            # a non-dict where a dict belongs ("events": null) would crash every reader
            out[k] = _merge(out[k], v) if isinstance(v, dict) else out[k]
        else:
            out[k] = v
    return out


# What the file held when we last loaded/saved it. save() 3-way merges against it so a
# hand edit of settings.json (e.g. hotkeys) is not overwritten by the in-memory copy.
_base = None
_first_run = False            # settings.json did not exist at the last load()
_MISSING = object()


def _adopt(ours, disk, base):
    """Copy into ours every leaf only the file changed (disk != base, ours == base).
    Where both changed, ours wins. Lists are leaves. Keys the file dropped are kept."""
    for k, d in disk.items():
        b = base.get(k, _MISSING) if isinstance(base, dict) else _MISSING
        o = ours.get(k, _MISSING)
        if isinstance(d, dict) and isinstance(o, dict):
            _adopt(o, d, b if isinstance(b, dict) else {})
        elif d != b and o == b:
            ours[k] = copy.deepcopy(d)


def first_run():
    """True if the last load() found no settings.json (a fresh install)."""
    return _first_run


def apply_first_run(p, monitor_count, first=None):
    """Single-screen fresh install: no panel starts visible (the events panel would sit
    over the game). Anything else - 2+ monitors or an existing settings.json - is untouched."""
    if (first_run() if first is None else first) and monitor_count <= 1:
        for st in p["panels"].values():
            st["visible"] = False
    return p


def load():
    global _base, _first_run
    _first_run = False
    p = _load()
    _base = copy.deepcopy(p)
    return p


def _load():
    global _first_run
    try:
        with open(PATH, encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            raise ValueError("top level is not an object")
        return _merge(DEFAULTS, raw)
    except FileNotFoundError:
        _first_run = True
        return copy.deepcopy(DEFAULTS)
    except Exception as e:
        # Keep the unusable file: the app saves over settings.json within a second.
        bak = PATH.with_name(f"settings.json.bad-{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            os.replace(PATH, bak)
            print(f"arc-overlay: settings.json unusable ({e!r}); kept as {bak}, using defaults",
                  file=sys.stderr, flush=True)
        except OSError:
            print(f"arc-overlay: settings.json unusable ({e!r}); using defaults",
                  file=sys.stderr, flush=True)
        return copy.deepcopy(DEFAULTS)


def save(prefs):
    global _base
    if _base is not None:
        try:
            with open(PATH, encoding="utf-8") as f:
                disk = json.load(f)
            if isinstance(disk, dict):
                _adopt(prefs, disk, _base)
        except Exception:
            pass                # unreadable file: just save ours
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=config.CONFIG_DIR, prefix="settings.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(prefs, f, indent=2)
        os.replace(tmp, PATH)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    _base = copy.deepcopy(prefs)

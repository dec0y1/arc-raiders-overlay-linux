"""Fetch-and-cache layer. Every source is a JSON URL cached on disk.

MetaForge's terms ask that API data is cached rather than called live, and
both sites can change or go down without warning, so callers always get the
last good copy when a refresh fails (Result.stale is then True).
"""
import json
import os
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import config, prefs

UA = "arc-overlay/0.1 (personal Linux overlay)"
AT = "https://arctracker.io"
MF = "https://metaforge.app/api"

MIN, HOUR, DAY = 60, 3600, 86400


@dataclass(frozen=True)
class Source:
    url: str
    max_age: int
    auth: bool = False       # needs the ArcTracker app + user keys
    paged: bool = False      # MetaForge list endpoint: follow ?page= until hasNextPage is false
    merge: bool = False      # ArcTracker raid history: fetch only rounds newer than the cache


SOURCES = {
    # ArcTracker reference data. Its item ids match the user endpoints below,
    # so it is the item database (no name-joining across sites).
    "items":         Source(f"{AT}/api/items", DAY),
    "quests":        Source(f"{AT}/api/quests", DAY),
    "hideout":       Source(f"{AT}/api/hideout", DAY),
    "projects":      Source(f"{AT}/api/projects", DAY),
    # your progress, as last synced by ARC Tracker Link
    "my_quests":     Source(f"{AT}/api/v2/user/quests", 5 * MIN, auth=True),
    "my_hideout":    Source(f"{AT}/api/v2/user/hideout", 5 * MIN, auth=True),
    "my_projects":   Source(f"{AT}/api/v2/user/projects", 5 * MIN, auth=True),
    "my_blueprints": Source(f"{AT}/api/v2/user/blueprints", 5 * MIN, auth=True),
    # per_page is the only paging param it honours (perPage/limit are ignored)
    "my_stash":      Source(f"{AT}/api/v2/user/stash?per_page=1000", 5 * MIN, auth=True),
    # What you take into the next raid, as of the last sync
    "my_loadout":    Source(f"{AT}/api/v2/user/loadout", 5 * MIN, auth=True),
    # Every raid since Link was first synced (1,763 on 2026-10-30), newest first.
    # Pages by limit/offset, 200 max per request; see _fetch_rounds.
    "my_rounds":     Source(f"{AT}/api/v2/user/rounds", 5 * MIN, auth=True, merge=True),
    # MetaForge: events (~42 h ahead, per region - see set_region) and map markers
    "events":        Source(f"{MF}/arc-raiders/events-schedule", HOUR),
    # MetaForge item database for the item search window: loot area, where-to-find
    # guide text, ARC drops, traders, crafting/recycling, and marker ids per map.
    # ~1,100 items, 12 pages of 100, ~7.5 MB.
    "mf_items":      Source(f"{MF}/arc-raiders/items?limit=100&includeComponents=true", DAY, paged=True),
}
REGIONS = {"north-america": "North America", "europe": "Europe", "oceania": "Oceania"}


def set_region(region):
    """Point the events source at a region. A cached copy for another region
    no longer counts as fresh (its URL differs), so the next get() refetches."""
    SOURCES["events"] = Source(f"{MF}/arc-raiders/events-schedule?region={region}", HOUR)


set_region(prefs.load().get("events", {}).get("region", "north-america"))

# MetaForge map ids (pendola-pass has markers since its 2026-10 release).
MAPS = ["dam", "spaceport", "buried-city", "blue-gate", "stella-montis", "riven-tides", "pendola-pass"]
for _m in MAPS:
    SOURCES[f"map_{_m}"] = Source(f"{MF}/game-map-data?tableID=arc_map_data&mapID={_m}", DAY)

# What --refresh covers without --all (map markers are 1-3 MB each, fetched on demand)
CORE = [n for n in SOURCES if not n.startswith("map_")]


class Unavailable(Exception):
    """No cached copy and the fetch failed."""


@dataclass
class Result:
    data: object
    fetched_at: float
    stale: bool = False
    error: str | None = None

    @property
    def age(self):
        return time.time() - self.fetched_at


# Bumped by _write per source name, so an in-memory index built from the cache
# (item_search.shared_index) can tell when the files under it changed.
versions = {}


def _path(name):
    return config.CACHE_DIR / f"{name}.json"


def _read(name):
    try:
        with open(_path(name)) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _write(name, payload):
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    # unique temp: two fetches of the same source used to race on <name>.tmp
    fd, tmp = tempfile.mkstemp(dir=config.CACHE_DIR, prefix=name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(payload, f)
        os.replace(tmp, _path(name))
        versions[name] = versions.get(name, 0) + 1
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _request(url, headers, auth_headers=None):
    """Auth headers are unredirected: urllib copies normal headers to a redirect
    target on any host, which would leak the keys."""
    req = urllib.request.Request(url, headers=headers)
    for k, v in (auth_headers or {}).items():
        req.add_unredirected_header(k, v)
    return req


def _rows(data):
    """The schedule list inside an events payload ({"data": [...]}), else the payload."""
    return data["data"] if isinstance(data, dict) and "data" in data else data


def _valid(name, data, cached):
    """Raise ValueError for a payload that must not replace the cached copy."""
    if data is None:
        raise ValueError("bad response: null")
    old = cached["data"]
    if name.startswith("map_"):
        if not (isinstance(data, dict) and isinstance(data.get("allData"), list) and data["allData"]):
            raise ValueError("bad response: no allData rows")
    elif name == "events":
        if not isinstance(data, (list, dict)):
            raise ValueError("bad response: events is not a list or object")
        if not _rows(data) and _rows(old):
            raise ValueError("bad response: empty schedule")
    # reference data never empties; your own (loadout, stash) legitimately can
    if old and not SOURCES[name].auth and isinstance(data, (list, dict)) and not data:
        raise ValueError("bad response: empty payload")


def _fetch(src, old=None):
    headers = {"User-Agent": UA, "Accept": "application/json"}
    auth = {}
    if src.auth:
        app, user = config.arctracker_keys()
        auth = {"X-App-Key": app, "Authorization": f"Bearer {user}"}
    if src.merge:
        return _fetch_rounds(src.url, headers, old, auth)
    if src.paged:
        return _fetch_pages(src.url, headers, auth)
    req = _request(src.url, headers, auth)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = json.load(r)
    except urllib.error.HTTPError as e:
        detail = e.read(300).decode(errors="replace")
        raise OSError(f"HTTP {e.code}: {detail}") from None
    # ArcTracker user endpoints wrap the payload as {"data": ..., "meta": ...}
    return body["data"] if src.auth and isinstance(body, dict) and "data" in body else body


def _fetch_pages(url, headers, auth=None, max_pages=50):
    out = []
    for page in range(1, max_pages + 1):
        req = _request(f"{url}&page={page}", headers, auth)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                body = json.load(r)
        except urllib.error.HTTPError as e:
            raise OSError(f"HTTP {e.code} on page {page}") from None
        out += body["data"]
        if not body.get("pagination", {}).get("hasNextPage"):
            return out
    raise ValueError(f"more than {max_pages} pages - refusing to keep going")


def _fetch_rounds(url, headers, old, auth=None, page=200):
    """Raid history, newest first. Pages only until it reaches rounds already
    cached, so a refresh is normally a single request (the full history is ~9)."""
    known = {r["id"] for r in old or []}
    new = []
    for off in range(0, 100_000, page):
        req = _request(f"{url}?limit={page}&offset={off}", headers, auth)
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                body = json.load(r)["data"]
        except urllib.error.HTTPError as e:
            raise OSError(f"HTTP {e.code} at offset {off}") from None
        rows = body["rounds"]
        fresh = [r for r in rows if r["id"] not in known]
        new += fresh
        if len(fresh) < len(rows) or off + page >= body["pagination"]["total"]:
            break
    out = new + [r for r in old or [] if r["id"] not in {n["id"] for n in new}]
    out.sort(key=lambda r: r.get("roundEndedAt") or "", reverse=True)
    return out


def get(name, force=False, offline=False):
    """Cached data for a source, refreshing it first if it is older than max_age."""
    src = SOURCES[name]
    cached = _read(name)
    if cached and cached.get("url") != src.url:
        cached = None if not offline else cached     # e.g. events cached for another region
    if cached and not force and time.time() - cached["fetched_at"] < src.max_age:
        return Result(cached["data"], cached["fetched_at"])
    if offline:
        if cached:
            return Result(cached["data"], cached["fetched_at"], stale=True, error="offline")
        raise Unavailable(f"{name}: not cached")
    try:
        data = _fetch(src, cached["data"] if cached and src.merge else None)
        if cached:              # with no cache, anything is better than nothing
            _valid(name, data, cached)
    except config.ConfigError:
        raise
    except Exception as e:
        # Not just OSError/ValueError: IncompleteRead (http.client.HTTPException)
        # happened 2026-11-23, and a changed response shape raises KeyError/TypeError.
        if cached:
            return Result(cached["data"], cached["fetched_at"], stale=True, error=str(e) or repr(e))
        raise Unavailable(f"{name}: {e or repr(e)}") from None
    now = time.time()
    try:
        _write(name, {"fetched_at": now, "url": src.url, "data": data})
    except OSError:
        pass                    # disk trouble: the fresh data is still good this time
    return Result(data, now)


def cache_info(name):
    """(fetched_at or None, max_age) without touching the network."""
    cached = _read(name)
    return (cached["fetched_at"] if cached else None), SOURCES[name].max_age

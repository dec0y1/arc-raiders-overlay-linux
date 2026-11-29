"""Data-layer checks with no network and no real config/cache: prefs recovery,
store fallbacks, unredirected auth headers, tile retry back-off.
"""
import http.client
import json
import os
import sys
import tempfile
import time
import traceback
import urllib.error

# config.py reads these at import - must be set before anything from arc_overlay.
CFG = tempfile.mkdtemp(prefix="arc-test-cfg-")
CACHE = tempfile.mkdtemp(prefix="arc-test-cache-")
os.environ["XDG_CONFIG_HOME"] = CFG
os.environ["XDG_CACHE_HOME"] = CACHE

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from arc_overlay import config, prefs, store  # noqa: E402

assert str(config.CONFIG_DIR).startswith(CFG) and str(config.CACHE_DIR).startswith(CACHE), "not isolated"

bad = []


def run(name, fn):
    try:
        fn()
        print("PASS", name, flush=True)
    except Exception:
        bad.append(name)
        print("FAIL", name, flush=True)
        traceback.print_exc()


def clean_cfg():
    config.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    for f in config.CONFIG_DIR.iterdir():
        f.unlink()


def baks():
    return sorted(config.CONFIG_DIR.glob("settings.json.bad-*"))


def t_not_json():
    clean_cfg()
    prefs.PATH.write_text("{not json")
    assert prefs.load() == prefs.DEFAULTS
    assert not prefs.PATH.exists() and len(baks()) == 1
    assert baks()[0].read_text() == "{not json"


def t_null_section():
    clean_cfg()
    prefs.PATH.write_text('{"events": null, "hotkeys": {"map": "<Alt>q"}}')
    p = prefs.load()
    assert p["events"] == prefs.DEFAULTS["events"]
    assert p["hotkeys"]["map"] == "<Alt>q" and p["hotkeys"]["events"] == "<Alt>e"
    assert prefs.PATH.exists() and not baks()


def t_odd_files():
    clean_cfg()
    prefs.PATH.write_text("[]")
    assert prefs.load() == prefs.DEFAULTS
    clean_cfg()
    prefs.PATH.write_bytes(b"\xff\xfe\x00bad")
    assert prefs.load() == prefs.DEFAULTS
    clean_cfg()
    assert prefs.load() == prefs.DEFAULTS and not baks()     # missing file: silent


def t_save_roundtrip():
    clean_cfg()
    p = prefs.load()
    p["events"]["lead_min"] = 9
    prefs.save(p)
    assert prefs.load()["events"]["lead_min"] == 9
    assert [f.name for f in config.CONFIG_DIR.iterdir()] == ["settings.json"]


def seed(name, data, age=10 ** 6):
    store._write(name, {"fetched_at": time.time() - age, "url": store.SOURCES[name].url, "data": data})


def fake_fetch(result=None, exc=None):
    def f(src, old=None):
        if exc:
            raise exc
        return result
    store._fetch = f


def t_incomplete_read():
    seed("quests", [{"id": 1}])
    fake_fetch(exc=http.client.IncompleteRead(b"x"))
    r = store.get("quests")
    assert r.stale and r.data == [{"id": 1}]


def t_empty_map():
    rows = [{"a": 1}, {"a": 2}, {"a": 3}]
    seed("map_dam", {"allData": rows})
    path = store._path("map_dam")
    before = path.read_bytes()
    fake_fetch(result={"allData": []})
    r = store.get("map_dam")
    assert r.stale and r.data == {"allData": rows} and "bad response" in r.error
    assert path.read_bytes() == before


def t_empty_events():
    seed("events", {"data": [{"name": "x"}], "region": 1})
    fake_fetch(result={"data": [], "region": 1})
    assert store.get("events").stale
    fake_fetch(result={"data": [{"name": "y"}]})
    r = store.get("events")
    assert not r.stale and json.load(open(store._path("events")))["data"]["data"] == [{"name": "y"}]


def t_empty_own_data_accepted():
    # your own data can really be empty (no loadout after a death): it must replace the cache
    seed("my_loadout", [{"id": 1}])
    fake_fetch(result=[])
    r = store.get("my_loadout")
    assert not r.stale and r.data == []


def t_keyerror_no_cache():
    store._path("hideout").unlink(missing_ok=True)
    fake_fetch(exc=KeyError("data"))
    try:
        store.get("hideout")
    except store.Unavailable:
        return
    raise AssertionError("expected Unavailable")


def t_no_cache_accepts():
    store._path("projects").unlink(missing_ok=True)
    fake_fetch(result=[])
    r = store.get("projects")
    assert r.data == [] and not r.stale


def t_write_failure():
    store._path("items").unlink(missing_ok=True)
    fake_fetch(result=[{"id": 1}])
    real = store._write
    store._write = lambda *a: (_ for _ in ()).throw(OSError("disk full"))
    try:
        assert store.get("items").data == [{"id": 1}]
    finally:
        store._write = real


def t_unredirected():
    auth = {"X-App-Key": "k", "Authorization": "Bearer u"}
    req = store._request("https://example.invalid/x", {"User-Agent": "ua"}, auth)
    assert {"X-app-key", "Authorization"} <= set(req.unredirected_hdrs), req.unredirected_hdrs
    assert "X-app-key" not in req.headers and "Authorization" not in req.headers
    assert req.headers.get("User-agent") == "ua"


def t_tiles():
    from gi.repository import GLib
    import urllib.request
    from arc_overlay import tiles
    calls = []

    def boom(req, timeout=None):
        calls.append(req.full_url)
        raise urllib.error.URLError("offline")

    urllib.request.urlopen = boom
    ready = []
    tc = tiles.TileCache(lambda: ready.append(1))
    queued = []
    tc.q.put = lambda item: queued.append(item)           # keep the real workers out of it
    key = ("dam", 0, 1, 2, 3)
    assert tc.get(key, "http://x/t") is None and tc.get(key, "http://x/t") is None
    assert len(queued) == 1
    assert tc._fetch_one(key, "http://x/t") == "failed" and calls
    tc._done(key, "failed")
    assert key in tc.failed and key not in tc.pending and not ready
    assert tc.get(key, "http://x/t") is None and len(queued) == 1      # backed off
    tc.failed[key] -= tiles.RETRY_S + 1
    tc.get(key, "http://x/t")
    assert len(queued) == 2                                           # retried after RETRY_S
    # 404 is remembered, success path writes a PNG via temp file
    def nf(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
    urllib.request.urlopen = nf
    k2 = ("dam", 0, 1, 9, 9)
    assert tc._fetch_one(k2, "http://x/n") == "missing"
    assert tc._path(k2).with_suffix(".none").exists()
    import io
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (4, 4)).save(buf, "PNG")
    urllib.request.urlopen = lambda req, timeout=None: io.BytesIO(buf.getvalue())
    k3 = ("dam", 0, 1, 8, 8)
    assert tc._fetch_one(k3, "http://x/ok") == "ok" and tc._path(k3).exists()
    assert not list(tc._path(k3).parent.glob("*.tmp"))


def t_prefs_merge():
    import json
    clean_cfg()
    p = prefs.load()
    prefs.save(p)
    d = json.loads(prefs.PATH.read_text())
    d["hotkeys"]["map"] = "<Alt>q"           # hand edit while the app runs
    d["events"]["lead_min"] = 7              # both sides change this one
    prefs.PATH.write_text(json.dumps(d))
    p["panels"]["map"]["x"] = 123
    p["events"]["lead_min"] = 3
    prefs.save(p)
    out = json.loads(prefs.PATH.read_text())
    assert out["hotkeys"]["map"] == "<Alt>q" and out["panels"]["map"]["x"] == 123
    assert out["events"]["lead_min"] == 3                # ours wins on conflict
    assert p["hotkeys"]["map"] == "<Alt>q"               # running dict updated in place
    prefs.save(p)                                        # base advanced: stable
    assert json.loads(prefs.PATH.read_text()) == out
    prefs.PATH.write_text("{junk")                       # unreadable: ours is written
    p["panels"]["map"]["x"] = 5
    prefs.save(p)
    assert json.loads(prefs.PATH.read_text())["panels"]["map"]["x"] == 5


def t_versions_and_suppress():
    v = store.versions.get("events", 0)
    store._write("events", {"fetched_at": 1, "url": "u", "data": []})
    assert store.versions["events"] == v + 1          # shared_index rebuilds on this
    from arc_overlay import watch
    watch.suppress({3, 1})
    assert watch.suppressed_pids() == {1, 3}
    assert not list(watch.suppress_path().parent.glob("suppressed.json.tmp"))


def t_first_run_flag():
    clean_cfg()
    prefs.load()
    assert prefs.first_run() is True                      # no settings.json: a fresh install
    q = prefs.load()
    prefs.save(q)
    prefs.load()
    assert prefs.first_run() is False                     # it exists now
    assert all(st["monitor"] == "other" for st in prefs.DEFAULTS["panels"].values())
    prefs.PATH.write_text("{not json")                    # unusable != fresh: panels keep what defaults give
    prefs.load()
    assert prefs.first_run() is False


def t_arctracker_keys_written():
    clean_cfg()
    assert config.arctracker_state() == (False, False)
    config.write_arctracker_keys("APPKEY-1", "USERKEY-1")            # no file at all
    assert config.CONFIG_FILE.stat().st_mode & 0o777 == 0o600
    assert config.arctracker_keys() == ("APPKEY-1", "USERKEY-1") and config.arctracker_state() == (True, True)
    config.write_arctracker_keys("", "USERKEY-2")                    # empty = unchanged
    assert config.arctracker_keys() == ("APPKEY-1", "USERKEY-2")
    config.write_arctracker_keys('ap"p\\key', None)                 # quoting survives
    assert config.arctracker_keys() == ('ap"p\\key', "USERKEY-2")
    config.write_arctracker_keys(None, "  ")                        # nothing to do
    assert config.arctracker_keys() == ('ap"p\\key', "USERKEY-2")


def t_arctracker_keys_keep_other_content():
    clean_cfg()
    config.CONFIG_FILE.write_text(
        '# my notes\n[other]\nx = 1\nlist = [1, 2]\n\n[arctracker]\napp_key = "old"  # c\n\n[tail]\ny = "z"\n')
    config.CONFIG_FILE.chmod(0o644)
    config.write_arctracker_keys(None, "NEWUSER")
    t = config.CONFIG_FILE.read_text()
    assert t.startswith("# my notes\n[other]\nx = 1\nlist = [1, 2]\n\n[arctracker]\napp_key = \"old\"  # c\n")
    assert t.endswith('[tail]\ny = "z"\n')
    c = config.load()
    assert c["other"] == {"x": 1, "list": [1, 2]} and c["tail"] == {"y": "z"}
    assert config.arctracker_keys() == ("old", "NEWUSER")
    assert config.CONFIG_FILE.stat().st_mode & 0o777 == 0o600
    assert not list(config.CONFIG_DIR.glob("config.*.tmp"))
    # a file without the table gets one appended, the rest untouched
    config.CONFIG_FILE.write_text('[other]\nx = 1')                # and no trailing newline
    config.write_arctracker_keys("A", "U")
    assert config.CONFIG_FILE.read_text().startswith("[other]\nx = 1\n")
    assert config.load() == {"other": {"x": 1}, "arctracker": {"app_key": "A", "user_key": "U"}}
    # a layout it cannot edit safely is refused untouched, and the message carries no key
    for body in ('arctracker = { app_key = "k" }\n', 'arctracker.app_key = "k"\n', "[broken\n"):
        config.CONFIG_FILE.write_text(body)
        try:
            config.write_arctracker_keys("SECRET-NEW", "SECRET-NEW2")
            raise AssertionError("should have refused: " + body)
        except config.ConfigError as e:
            assert "SECRET" not in str(e)
        assert config.CONFIG_FILE.read_text() == body
    try:
        config.write_arctracker_keys("bad\nkey", None)
        raise AssertionError("newline accepted")
    except config.ConfigError:
        pass


for n, f in list(globals().items()):
    if n.startswith("t_"):
        run(n[2:], f)
print("DATA FAILED" if bad else "DATA OK", flush=True)
sys.exit(1 if bad else 0)

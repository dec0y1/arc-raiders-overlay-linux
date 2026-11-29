"""Map tile cache: background download, PNG on disk, cairo surfaces in memory.

MetaForge serves .webp; cairo only reads PNG, so each tile is converted once
by PIL. A 404 is remembered (empty .none file) - most of the square tile grid
outside the playable area does not exist.
"""
import io
import os
import queue
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections import OrderedDict

import cairo
from gi.repository import GLib
from PIL import Image

from . import config, store
from .maps import MAPS

DIR = config.CACHE_DIR / "tiles"
MEM_TILES = 160             # ~1 MiB each decoded: 400 was up to ~400 MB RSS; 160 still covers a
                            # full-screen view at two zoom levels, and the rest reload fast from disk
WORKERS = 3
RETRY_S = 60                # after a failed download, leave the tile alone this long


_stamped = set()                  # (mid, layer) already checked in this process
_stamp_lock = threading.Lock()    # the map window and the tracker's reference builder both come here


def check_layer(mid, layer):
    """Tiles are cached by (map, layer, z, x, y), but MetaForge's tile URL carries a
    version that changes when it re-renders a map, so old tiles would be shown for
    ever. DIR/<mid>/<layer>/.url holds the URL template the cached tiles came from.
    First use per process: no stamp = adopt the cache as it is; a different stamp =
    drop this layer's tiles (PNG and remembered 404s) and re-stamp. Not the whole map."""
    with _stamp_lock:
        if (mid, layer) in _stamped:
            return
        _stamped.add((mid, layer))
        try:
            template = MAPS[mid].layers[layer].url
            d = DIR / mid / str(layer)
            stamp = d / ".url"
            old = stamp.read_text().strip() if stamp.exists() else None
            if old is not None and old != template:
                gone = 0
                for pat in ("*/*.png", "*/*.none"):
                    for f in d.glob(pat):
                        f.unlink(missing_ok=True)
                        gone += 1
                print(f"tiles: {mid} layer {layer} URL changed ({old} -> {template}); dropped {gone} cached tiles",
                      file=sys.stderr, flush=True)
            if old != template:
                d.mkdir(parents=True, exist_ok=True)
                stamp.write_text(template + "\n")
        except (OSError, KeyError, IndexError):
            pass                  # a cache hygiene check must never break drawing


class TileCache:
    def __init__(self, on_ready):
        self.on_ready = on_ready          # called on the main loop when a tile lands
        self.mem = OrderedDict()          # key -> cairo.ImageSurface | None (missing)
        self.pending = set()
        self.failed = {}                  # key -> time.time() of the last failure (main thread only)
        self.q = queue.LifoQueue()        # newest request first: what is on screen now
        for _ in range(WORKERS):
            threading.Thread(target=self._worker, daemon=True).start()

    def get(self, key, url):
        """Surface if loaded, None if missing or not yet loaded (then queued)."""
        if key in self.mem:
            self.mem.move_to_end(key)
            return self.mem[key]
        check_layer(key[0], key[1])
        path = self._path(key)
        if path.exists():
            return self._load(key, path)
        if path.with_suffix(".none").exists():
            self.mem[key] = None
            return None
        if time.time() - self.failed.get(key, 0) < RETRY_S:
            return None
        if key not in self.pending:
            self.pending.add(key)
            self.q.put((key, url))
        return None

    def _path(self, key):
        mid, layer, z, x, y = key
        return DIR / mid / str(layer) / str(z) / f"{x}_{y}.png"

    def _load(self, key, path):
        try:
            surf = cairo.ImageSurface.create_from_png(str(path))
        except (cairo.Error, MemoryError):
            path.unlink(missing_ok=True)
            return None
        self.mem[key] = surf
        while len(self.mem) > MEM_TILES:
            self.mem.popitem(last=False)
        return surf

    def _worker(self):
        while True:
            key, url = self.q.get()
            try:
                status = self._fetch_one(key, url)
            except Exception:           # a worker thread must never die
                status = "failed"
            GLib.idle_add(self._done, key, status)

    def _fetch_one(self, key, url):
        """Download one tile. Returns "ok", "missing" (404, remembered) or "failed"."""
        path = self._path(key)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            req = urllib.request.Request(url, headers={"User-Agent": store.UA})
            with urllib.request.urlopen(req, timeout=15) as r:
                im = Image.open(io.BytesIO(r.read())).convert("RGB")
            # temp + replace: a killed process must not leave a truncated PNG
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.stem + ".", suffix=".tmp")
            try:
                with os.fdopen(fd, "wb") as f:
                    im.save(f, "PNG")
                os.replace(tmp, path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return "ok"
        except urllib.error.HTTPError as e:
            if e.code == 404:
                try:
                    path.with_suffix(".none").touch()
                    return "missing"
                except OSError:
                    pass
            return "failed"
        except Exception:
            return "failed"

    def _done(self, key, status="ok"):
        self.pending.discard(key)
        if status == "failed":
            self.failed[key] = time.time()    # no redraw: it would just re-queue the tile
            return False
        self.on_ready()
        return False

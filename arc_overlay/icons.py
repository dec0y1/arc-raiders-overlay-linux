"""Event/item icons: MetaForge serves .webp, GdkPixbuf here has no webp loader,
so PIL converts once to a PNG in the cache and GTK loads that."""
import hashlib
import io
import os
import tempfile
import urllib.request

from PIL import Image

from . import config, store

DIR = config.CACHE_DIR / "icons"


def path(url, size):
    return DIR / f"{hashlib.sha1(url.encode()).hexdigest()[:16]}-{size}.png"


def cached(url, size):
    p = path(url, size)
    return str(p) if url and p.exists() else None


def fetch(url, size):
    """Download + convert (blocking - call from a worker thread). Returns the path or None."""
    if not url:
        return None
    p = path(url, size)
    if p.exists():
        return str(p)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": store.UA})
        with urllib.request.urlopen(req, timeout=15) as r:
            im = Image.open(io.BytesIO(r.read())).convert("RGBA")
        im.thumbnail((size, size), Image.LANCZOS)
        DIR.mkdir(parents=True, exist_ok=True)
        # temp + replace: a killed process must not leave a truncated PNG that cached() trusts
        fd, tmp = tempfile.mkstemp(dir=DIR, prefix=p.stem + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                im.save(f, "PNG")
            os.replace(tmp, p)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        return str(p)
    except Exception:
        return None

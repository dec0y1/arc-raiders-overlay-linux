"""Ad / tracker blocking for the built-in browser window (sync_window).

EasyList + EasyPrivacy (the lists uBlock Origin and Adblock Plus ship with),
converted from Adblock Plus syntax to WebKit content-blocker JSON (the format
Safari's blockers use) and compiled by WebKit's own engine, so blocking is
done natively inside WebKit, not by Python.

Lists refresh weekly. The compiled result is cached in WebKit's filter store,
so after the first compile (a few seconds) loading it is instant. Rules WebKit
cannot express (regex rules, csp/redirect/removeparam options, procedural
cosmetics like :has-text) are skipped - that is a few percent of the list.
"""
import hashlib
import json
import os
import threading
import time
import urllib.request
from pathlib import Path

import gi

gi.require_version("WebKit2", "4.1")
from gi.repository import GLib, WebKit2  # noqa: E402

from . import store  # noqa: E402

LISTS = {"easylist": "https://easylist.to/easylist/easylist.txt",
         "easyprivacy": "https://easylist.to/easylist/easyprivacy.txt"}
MAX_AGE = 7 * 86400
DIR = Path.home() / ".local/share/arc-overlay/webkit/adblock"
WEBKIT_MAX = 150_000          # WebKit refuses lists above this many rules

TYPES = {"script": ["script"], "image": ["image"], "stylesheet": ["style-sheet"],
         "xmlhttprequest": ["raw"], "subdocument": ["document"], "media": ["media"],
         "object": ["media"], "font": ["font"], "popup": ["popup"], "websocket": ["raw"],
         "ping": ["raw"], "other": ["raw"]}
ALL_TYPES = sorted({t for v in TYPES.values() for t in v} | {"svg-document"})
IGNORED_OPTS = {"match-case", "~match-case", "important", "~important", "1p", "3p",
                "first-party", "~first-party", "all", "document"}
BAD_CSS = (":-abp-", ":has(", ":has-text", ":xpath", ":upward", ":remove", ":style",
           ":matches-", ":min-text", ":watch", ":contains", "contains(", ":nth-ancestor",
           ":if(", ":if-not", ":not(:has")

log = print


# ---- conversion -------------------------------------------------------------
def _pattern(p):
    """ABP network pattern -> WebKit url-filter regex (no '|' alternation,
    no {n} counts, ASCII only - WebKit's regex subset)."""
    if not p or not p.isascii():
        return None
    if p.startswith("/") and p.endswith("/") and len(p) > 1:
        return None                                  # raw regex rule: not portable
    out = ""
    if p.startswith("||"):
        out, p = r"^[^:]+://+([^:/]+\.)?", p[2:]
    elif p.startswith("|"):
        out, p = "^", p[1:]
    end = ""
    if p.endswith("|"):
        end, p = "$", p[:-1]
    for ch in p:
        if ch == "*":
            out += ".*"
        elif ch == "^":
            out += "[/:?=&]"
        elif ch in r".+?()[]{}\|$":
            out += "\\" + ch
        else:
            out += ch
    if out.endswith("[/:?=&]") and not end:
        out = out[: -len("[/:?=&]")]                 # trailing ^ also matches end-of-URL
    return (out + end) or None


def _options(opts):
    """ABP $options -> (trigger extras) or None if a rule must be skipped."""
    trig, types, neg_types = {}, [], []
    for o in filter(None, opts.split(",")):
        o = o.strip()
        if o.startswith("domain="):
            ds = o[7:].split("|")
            inc = ["*" + d for d in ds if d and not d.startswith("~")]
            exc = ["*" + d[1:] for d in ds if d.startswith("~")]
            if inc and exc:
                exc = []                             # WebKit can't mix: keep the positive set
            if not all(d.isascii() for d in inc + exc):
                return None
            if inc:
                trig["if-domain"] = inc
            elif exc:
                trig["unless-domain"] = exc
        elif o in ("third-party", "3p"):
            trig["load-type"] = ["third-party"]
        elif o in ("~third-party", "first-party", "1p"):
            trig["load-type"] = ["first-party"]
        elif o in TYPES:
            types += TYPES[o]
        elif o.startswith("~") and o[1:] in TYPES:
            neg_types += TYPES[o[1:]]
        elif o in IGNORED_OPTS:
            continue
        else:
            return None                              # csp, redirect, removeparam, rewrite, badfilter...
    if types:
        trig["resource-type"] = sorted(set(types))
    elif neg_types:
        trig["resource-type"] = [t for t in ALL_TYPES if t not in neg_types]
    return trig


def _network(line):
    exc = line.startswith("@@")
    body = line[2:] if exc else line
    pat, _, opts = body.partition("$")
    if "$" in pat:
        return None
    rx = _pattern(pat)
    if rx is None:
        return None
    trig = _options(opts) if opts else {}
    if trig is None:
        return None
    trig = {"url-filter": rx, **trig}
    return exc, {"trigger": trig, "action": {"type": "ignore-previous-rules" if exc else "block"}}


def _css_ok(sel):
    return sel.isascii() and not any(b in sel for b in BAD_CSS) and "{" not in sel


def convert(texts):
    """[ABP list text] -> (WebKit rules list, stats)."""
    blocks, excepts, generic, by_domain = [], [], [], {}
    st = {"lines": 0, "network": 0, "exceptions": 0, "cosmetic": 0, "skipped": 0}
    for text in texts:
        for raw in text.splitlines():
            line = raw.strip()
            if not line or line[0] in "![":
                continue
            st["lines"] += 1
            if "#@#" in line or "#?#" in line or "#$#" in line or "#%#" in line:
                st["skipped"] += 1
                continue
            if "##" in line:
                doms, _, sel = line.partition("##")
                if not _css_ok(sel):
                    st["skipped"] += 1
                    continue
                if not doms:
                    generic.append(sel)
                else:
                    ds = doms.split(",")
                    if any(d.startswith("~") or not d.isascii() for d in ds):
                        st["skipped"] += 1
                        continue
                    by_domain.setdefault(tuple(sorted(ds)), []).append(sel)
                st["cosmetic"] += 1
                continue
            r = _network(line)
            if r is None:
                st["skipped"] += 1
                continue
            exc, rule = r
            (excepts if exc else blocks).append(rule)
            st["exceptions" if exc else "network"] += 1
    cosmetic = []
    for i in range(0, len(generic), 400):            # generic selectors: in chunks
        cosmetic.append({"trigger": {"url-filter": ".*"},
                         "action": {"type": "css-display-none", "selector": ", ".join(generic[i:i + 400])}})
    for ds, sels in by_domain.items():
        cosmetic.append({"trigger": {"url-filter": ".*", "if-domain": ["*" + d for d in ds]},
                         "action": {"type": "css-display-none", "selector": ", ".join(sels)}})
    # exceptions must come AFTER the rules they override
    rules = cosmetic + blocks + excepts
    if len(rules) > WEBKIT_MAX:
        rules = cosmetic + blocks[: WEBKIT_MAX - len(cosmetic) - len(excepts)] + excepts
    st["rules"] = len(rules)
    return rules, st


# ---- fetch / compile / apply --------------------------------------------------
def _fetch(name, url):
    p = DIR / f"{name}.txt"
    if p.exists() and time.time() - p.stat().st_mtime < MAX_AGE:
        return p.read_text(errors="replace")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": store.UA})
        with urllib.request.urlopen(req, timeout=30) as r:
            text = r.read().decode("utf-8", "replace")
        if "[Adblock" not in text[:200]:
            raise ValueError("not an Adblock list")
        DIR.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")           # a crash mid-write must not leave half a list
        tmp.write_text(text)
        os.replace(tmp, p)
        return text
    except Exception as e:
        log(f"adblock: {name} refresh failed ({e}) - using the cached copy")
        return p.read_text(errors="replace") if p.exists() else ""


class Blocker:
    """Compiles once (cached by WebKit), then applies to any WebView."""

    def __init__(self):
        DIR.mkdir(parents=True, exist_ok=True)
        self.fstore = WebKit2.UserContentFilterStore.new(str(DIR / "compiled"))
        self.filter = None
        self.stats = None
        self.waiting = []
        self.failed = None

    def apply(self, view, ready_cb=None):
        """Add the filter to view (now, or once compiled). ready_cb(ok) is
        called once it is in place, or once it is known to have failed."""
        if self.filter is not None or self.failed:
            self._add(view, ready_cb)
        else:
            self.waiting.append((view, ready_cb))

    def _add(self, view, cb):
        if self.filter is not None:
            view.get_user_content_manager().add_filter(self.filter)
        if cb:
            cb(self.filter is not None)

    def start(self):
        threading.Thread(target=self._prepare, daemon=True).start()

    def _prepare(self):
        # Whatever goes wrong here, _done must run: the sync window waits on it.
        try:
            texts = [_fetch(n, u) for n, u in LISTS.items()]
            ident = "lists-" + hashlib.sha1("".join(texts).encode()).hexdigest()[:12]
        except Exception as e:
            log(f"adblock: prepare failed ({e!r}) - continuing without the blocker")
            GLib.idle_add(self._done, None, f"prepare failed: {e}")
            return
        if not any(texts):
            GLib.idle_add(self._done, None, "no filter lists available")
            return
        GLib.idle_add(self._load_or_compile, ident, texts)

    def _load_or_compile(self, ident, texts):
        def loaded(st, res):
            try:
                f = st.load_finish(res)
                try:
                    self.stats = json.loads((DIR / "current.json").read_text())
                except (OSError, ValueError):
                    pass
                self._done(f, None)
            except GLib.Error:                       # not compiled yet (or lists changed)
                threading.Thread(target=self._convert, args=(ident, texts), daemon=True).start()
        self.fstore.load(ident, None, loaded)
        return False

    def _convert(self, ident, texts):
        try:
            t = time.time()
            rules, st = convert(texts)
            st["convert_s"] = round(time.time() - t, 1)
            data = GLib.Bytes.new(json.dumps(rules, separators=(",", ":")).encode())
        except Exception as e:
            log(f"adblock: convert failed ({e!r}) - continuing without the blocker")
            GLib.idle_add(self._done, None, f"convert failed: {e}")
            return
        GLib.idle_add(self._compile, ident, data, st)

    def _compile(self, ident, data, st):
        t = time.time()

        def saved(fs, res):
            try:
                f = fs.save_finish(res)
                st["compile_s"] = round(time.time() - t, 1)
                self.stats = st
                log(f"adblock: compiled {st['rules']:,} rules "
                    f"({st['network']:,} block, {st['exceptions']:,} allow, {st['cosmetic']:,} hide; "
                    f"{st['skipped']:,} skipped) in {st['convert_s']}+{st['compile_s']} s")
                (DIR / "current.json").write_text(json.dumps({"id": ident, **st}))
                self._prune(ident)
                self._done(f, None)
            except GLib.Error as e:
                self._done(None, f"WebKit rejected the list: {e.message}")
        self.fstore.save(ident, data, None, saved)
        return False

    def _prune(self, keep):
        def got(fs, res):
            for i in fs.fetch_identifiers_finish(res) or []:
                if i != keep:
                    # the callback is required: without one WebKit refused the call
                    # ("assertion 'callback' failed") and old filter sets were never removed
                    fs.remove(i, None, lambda s, r: s.remove_finish(r))
        self.fstore.fetch_identifiers(None, got)

    def _done(self, f, err):
        self.filter, self.failed = f, err
        if err:
            log(f"adblock: OFF - {err}")
        for view, cb in self.waiting:
            self._add(view, cb)
        self.waiting = []
        return False


_blocker = None


def blocker():
    """The shared Blocker (compiled at most once per process)."""
    global _blocker
    if _blocker is None:
        _blocker = Blocker()
        _blocker.start()
    return _blocker

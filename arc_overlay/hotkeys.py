"""Global hotkeys via passive X key grabs on the root window.

Replaces Keybinder, which never fires for <Shift> combinations here (verified
2026-10-03: <Alt>j and <Control><Alt>j fire, <Shift><Alt>j does not, while a
raw X grab of the same combo receives it). Runs its own X connection on a
worker thread and hands matches to the GTK main loop.

A grab only steals the exact combo, so the game still gets plain E, Shift+E...
but it never sees Alt+E while the overlay runs.
"""
import os
import queue
import select
import threading
import time

from gi.repository import Gdk, GLib, Gtk
from Xlib import X, display, error

# Lock (Caps) and Mod2 (NumLock) must not stop a hotkey from matching.
IGNORED = (0, X.LockMask, X.Mod2Mask, X.LockMask | X.Mod2Mask)
RELEVANT = X.ShiftMask | X.ControlMask | X.Mod1Mask | X.Mod4Mask
DEBOUNCE = 0.25        # s - swallow X autorepeat while a combo is held
_SUPER_MASKS = 1 << 26         # Gdk's SUPER_MASK; the X core mask for it is Mod4


def parse(accel):
    """(keysym, X modifier mask) for a Gtk accelerator string, or None if unparseable.
    Gdk modifier bits equal the X core masks except Super, which Gtk parses as a
    virtual bit outside RELEVANT (a bare-key grab if it were masked off)."""
    if not accel:
        return None
    keyval, mods = Gtk.accelerator_parse(accel)
    if not keyval:
        return None
    mods = int(mods)
    if mods & _SUPER_MASKS:
        mods |= X.Mod4Mask
    return keyval, mods & RELEVANT


def pretty(accel):
    """"<Alt>m" -> "Alt+M" (what a person reads); "" -> ""."""
    p = parse(accel)
    if not p:
        return accel or ""
    keyval, mods = p
    name = Gtk.accelerator_name(keyval, 0)
    out = "".join(t + "+" for bit, t in ((X.ShiftMask, "Shift"), (X.ControlMask, "Ctrl"),
                                         (X.Mod1Mask, "Alt"), (X.Mod4Mask, "Super")) if mods & bit)
    return out + (name.upper() if len(name) == 1 else name)


class Hotkeys:
    def __init__(self):
        self.d = display.Display()
        self.root = self.d.screen().root
        self.binds = []        # [accel, keysym, mods, callback, keycode]
        self.last = {}
        self._lock = threading.RLock()
        self._jobs = queue.Queue()      # work for the listener thread (python-xlib is not thread-safe here)
        self._wake_r, self._wake_w = os.pipe()
        os.set_blocking(self._wake_r, False)
        os.set_blocking(self._wake_w, False)
        self._listener = None
        self._suspended = False
        self.failed = []       # same list object for good: app.hotkey_failures points at it
        self._unparsed = []    # accelerators Gtk could not parse (kept across regrabs)

    def bind(self, accel, callback):
        """Queue a binding (Gtk accelerator syntax, e.g. "<Alt><Shift>e")."""
        p = parse(accel)
        if not p:
            self._unparsed.append(accel)
            self.failed.append(accel)
            return
        # Gdk keyvals equal X keysyms.
        self.binds.append([accel, p[0], p[1], callback, 0])

    def start(self):
        """Grab everything bound so far; returns the accelerators that could not be grabbed."""
        self._grab_all()
        self._listener = threading.Thread(target=self._loop, daemon=True)
        self._listener.start()
        return self.failed

    def _grab_one(self, keycode, mods):
        """Grab keycode+mods (every Lock/NumLock variant); True if all succeeded. X thread only."""
        errs = []
        catch = lambda *a, errs=errs: errs.append(a)
        for extra in IGNORED:
            self.root.grab_key(keycode, mods | extra, True, X.GrabModeAsync, X.GrabModeAsync, onerror=catch)
        self.d.sync()
        if errs:                   # BadAccess: another client already grabbed it
            for extra in IGNORED:  # drop the variants that did succeed
                self.root.ungrab_key(keycode, mods | extra)
            self.d.sync()
            return False
        return True

    def _ungrab_one(self, keycode, mods):
        for extra in IGNORED:
            self.root.ungrab_key(keycode, mods | extra)

    def _grab_all(self):
        with self._lock:
            self.failed[:] = self._unparsed
            for b in self.binds:
                accel, keysym, mods, _cb, old = b
                if old:
                    self._ungrab_one(old, mods)
                b[4] = self.d.keysym_to_keycode(keysym)
                if self._suspended:
                    continue
                if not b[4] or not self._grab_one(b[4], mods):
                    self.failed.append(accel)

    # ---- live changes (any thread) --------------------------------------------------
    def _on_listener(self, fn, timeout=5.0):
        """Run fn on the listener thread (the only one allowed to talk to X once
        it runs) and return its result. Before start() / on the listener itself: direct."""
        if self._listener is None or threading.current_thread() is self._listener:
            return fn()
        if not self._listener.is_alive():
            raise RuntimeError("hotkeys are off (the listener stopped)")
        done = threading.Event()
        box = []
        self._jobs.put((fn, box, done))
        try:
            os.write(self._wake_w, b"x")
        except OSError:
            pass
        if not done.wait(timeout) or not box:
            raise TimeoutError("hotkey listener is not answering")
        if isinstance(box[0], BaseException):
            raise box[0]
        return box[0]

    def _run_jobs(self):
        while True:
            try:
                fn, box, done = self._jobs.get_nowait()
            except queue.Empty:
                return
            try:
                box.append(fn())
            except BaseException as ex:
                box.append(ex)
            done.set()

    def suspend(self):
        """Release every grab (the Settings window is about to capture a key press)."""
        def work():
            with self._lock:
                self._suspended = True
                for b in self.binds:
                    if b[4]:
                        self._ungrab_one(b[4], b[2])
                self.d.sync()
        self._on_listener(work)

    def resume(self):
        def work():
            self._suspended = False
            self._grab_all()
        self._on_listener(work)

    def rebind(self, old, new, callback=None):
        return not self.rebind_many([(old, new, callback)])

    def rebind_many(self, pairs):
        """Swap accelerators live, all or nothing. pairs: (old, new, callback); the
        callback is only used if `old` was never bound (unparseable). Returns the
        accelerators that could not be set ([] = success): unparseable, duplicate
        of another binding, or already grabbed by another program. On failure the
        old grabs are back in place."""
        try:
            return self._on_listener(lambda: self._rebind_many(pairs))
        except Exception as ex:
            print(f"arc-overlay: rebind failed {ex!r}", flush=True)
            return [n for _o, n, _c in pairs]

    def _rebind_many(self, pairs):
        with self._lock:
            olds, news = [], []
            for old, new, cb in pairs:
                b = next((x for x in self.binds if x[0] == old), None)
                if b is None and cb is None:
                    return [new]
                if new:
                    p = parse(new)
                    if not p:
                        return [new]
                    news.append((old, new, p, b, cb))
                else:
                    news.append((old, new, None, b, cb))
                if b is not None:
                    olds.append(b)
            low = lambda k, m: (Gdk.keyval_to_lower(k), m)       # noqa: E731
            final = [low(x[1], x[2]) for x in self.binds if not any(x is o for o in olds)]
            final += [low(*n[2]) for n in news if n[2]]
            if len(final) != len(set(final)):
                return [n[1] for n in news if n[2] and final.count(low(*n[2])) > 1]
            if not self._suspended:
                for b in olds:
                    if b[4]:
                        self._ungrab_one(b[4], b[2])
            grabbed, bad = [], []
            for old, new, p, b, cb in news:
                if not p:
                    continue
                kc = self.d.keysym_to_keycode(p[0])
                if not kc:
                    bad.append(new)
                elif self._suspended:
                    grabbed.append((new, kc))
                elif self._grab_one(kc, p[1]):
                    grabbed.append((new, kc))
                else:
                    bad.append(new)
            if bad:
                for new, kc in grabbed:
                    if not self._suspended:
                        self._ungrab_one(kc, next(n[2][1] for n in news if n[1] == new))
                if not self._suspended:
                    for b in olds:
                        if b[4]:
                            self._grab_one(b[4], b[2])
                self.d.sync()
                return bad
            kcs = dict(grabbed)
            for old, new, p, b, cb in news:
                if b is not None:
                    i = next(i for i, x in enumerate(self.binds) if x is b)
                    if p:
                        self.binds[i] = [new, p[0], p[1], b[3], kcs[new]]
                    else:
                        del self.binds[i]
                elif p:
                    self.binds.append([new, p[0], p[1], cb, kcs[new]])
                if old in self._unparsed:
                    self._unparsed.remove(old)
                for lst in (self.failed,):
                    while old in lst:
                        lst.remove(old)
            self.d.sync()
            return []

    def _handle(self, e):
        if e.type == X.MappingNotify:
            # Keymap changed (e.g. a different keyboard became active): re-resolve keycodes.
            self.d.refresh_keyboard_mapping(e)
            self._grab_all()
        elif e.type == X.KeyPress:
            state = e.state & RELEVANT
            for accel, _ks, mods, cb, kc in list(self.binds):
                if e.detail == kc and state == mods:
                    now = time.monotonic()
                    if now - self.last.get(accel, 0) > DEBOUNCE:
                        GLib.idle_add(lambda f=cb: (f(), False)[1])
                    self.last[accel] = now

    def _loop(self):
        delays = [1, 2, 5, 10, 30]          # reconnect backoff; then give up
        while True:
            try:
                self._run_jobs()
                while self.d.pending_events():
                    self._handle(self.d.next_event())
                r, _w, _x = select.select([self.d.fileno(), self._wake_r], [], [])
                if self._wake_r in r:
                    try:
                        os.read(self._wake_r, 4096)
                    except OSError:
                        pass
            except Exception as ex:
                print(f"arc-overlay: hotkey listener error {ex!r}", flush=True)
                if not self._reconnect(delays):
                    print("arc-overlay: hotkeys are OFF (could not reconnect to X)", flush=True)
                    return

    def _reconnect(self, delays):
        """New X connection + fresh grabs (the old connection's grabs died with it)."""
        for wait in delays:
            time.sleep(wait)
            try:
                try:
                    self.d.close()
                except Exception:
                    pass
                self.d = display.Display()
                self.root = self.d.screen().root
                for b in self.binds:
                    b[4] = 0
                self._grab_all()
                print("arc-overlay: hotkeys re-established", flush=True)
                return True
            except Exception as ex:
                print(f"arc-overlay: hotkey reconnect failed {ex!r}", flush=True)
        return False

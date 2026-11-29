"""`arc-overlay --watch`: start the overlay while Arc runs, stop it when Arc exits.

Run by arc-overlay.service. The overlay only lives while the game does
because its global hotkeys (Alt+E opens the Edit menu in most apps) would
otherwise steal those combos from the desktop all day.

Game detection reads the process list (/proc/*/cmdline, what pgrep reads) -
kernel metadata, not the game's memory. Only a process whose PROGRAM (argv[0])
is PioneerGame*.exe counts. Matching the string anywhere in a command line
also caught Steam's launch wrapper, the reaper, Proton and shells that merely
mention it, which can linger after the game window is gone - the overlay came
up with Arc closed (2026-10-04, 22:59-23:12).

Manual off: the tray's "Quit" / `arc-overlay --off` writes a suppress file
with the game PIDs of that moment; the watcher won't relaunch until Arc is
started again (new PIDs) or `arc-overlay --on`.
"""
import json
import os
import re
import signal
import subprocess
import sys
import time

GAME_RE = re.compile(r"(^|[\\/])pioneergame[^\\/]*\.exe$", re.I)
POLL_S = 3
QUICK_DEATH_S = 30    # an overlay that exits this soon after launch is crashing at startup
HEALTHY_S = 60        # ...and one that ran this long resets the backoff
BACKOFF_MAX_S = 120
GRACE_S = 15          # Arc restarting / brief cmdline gaps should not bounce the overlay


def suppress_path():
    from . import config
    return config.CACHE_DIR / "suppressed.json"


def suppressed_pids():
    try:
        return set(json.load(open(suppress_path())))
    except (OSError, ValueError):
        return None                     # no suppress file: not suppressed


def suppress(pids):
    p = suppress_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w") as f:                   # closed, and never a half-written file
        json.dump(sorted(pids), f)
    os.replace(tmp, p)


def unsuppress():
    suppress_path().unlink(missing_ok=True)


def log(msg):
    print(time.strftime("%H:%M:%S"), "watch:", msg, file=sys.stderr, flush=True)


def game_pids():
    """{pid: argv0} of processes whose program is PioneerGame*.exe."""
    found = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/comm") as f:
                comm = f.read().strip()            # "PioneerGame.exe" for the game (15 chars)
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                argv0 = f.read().split(b"\0", 1)[0].decode(errors="replace").strip()
        except OSError:
            continue
        if comm.lower().startswith("pioneergame") or GAME_RE.search(argv0):
            found[int(pid)] = argv0 or comm
    return found


def game_running():
    return bool(game_pids())


def overlay_running():
    from . import app
    return app.is_running()


def session_env():
    """Environment for the overlay, with the desktop's DISPLAY etc. The service
    can start at login before Cinnamon has imported DISPLAY into the systemd
    user environment; it then inherits none and every launch failed with
    "cannot open display" (seen 2026-10-04 after a reboot). So re-read the
    systemd user environment at launch time, falling back to :0."""
    env = dict(os.environ)
    try:
        out = subprocess.run(["systemctl", "--user", "show-environment"],
                             capture_output=True, text=True, timeout=5).stdout
        for line in out.splitlines():
            k, _, v = line.partition("=")
            if k in ("DISPLAY", "XAUTHORITY", "DBUS_SESSION_BUS_ADDRESS", "XDG_RUNTIME_DIR",
                     "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP") and v:
                env[k] = v
    except (OSError, subprocess.SubprocessError):
        pass
    env.setdefault("DISPLAY", ":0")
    if not env.get("DISPLAY"):
        env["DISPLAY"] = ":0"
    xauth = os.path.expanduser("~/.Xauthority")
    if not env.get("XAUTHORITY") and os.path.exists(xauth):
        env["XAUTHORITY"] = xauth
    return env


def stop(child):
    from . import app
    try:
        if overlay_running():
            app.remote("quit")
    except Exception as e:          # on systemctl stop the overlay may already be gone
        log(f"stop: {e}")
    if child and child.poll() is None:
        try:
            child.wait(5)
        except subprocess.TimeoutExpired:
            child.terminate()


def run(cli_path):
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))     # systemctl stop -> finally: stop()
    log("waiting for Arc Raiders")
    child, gone_since = None, None
    started, delay, retry_at = None, 0, 0.0      # restart backoff for an overlay that dies at startup
    try:
        while True:
            pids = game_pids()
            sup = suppressed_pids()
            if sup is not None and (not pids or not set(pids) <= sup):
                unsuppress()                    # game exited or relaunched: manual off ends
                sup = None
            if pids and sup is None:
                gone_since = None
                if child is not None and child.poll() is not None and started is not None:
                    lived = time.monotonic() - started
                    started = None                  # account for each exit once
                    if lived < QUICK_DEATH_S:
                        delay = min(max(delay * 2, POLL_S), BACKOFF_MAX_S)
                        retry_at = time.monotonic() + delay
                        log(f"overlay exited {lived:.0f} s after starting - retrying in {delay} s")
                    elif lived > HEALTHY_S:
                        delay, retry_at = 0, 0.0
                if (not overlay_running() and (child is None or child.poll() is not None)
                        and time.monotonic() >= retry_at):
                    env = session_env()
                    pid, argv0 = next(iter(pids.items()))
                    log(f"Arc is running (pid {pid}: {argv0}) - starting the overlay "
                        f"(DISPLAY={env.get('DISPLAY')})")
                    child = subprocess.Popen([sys.executable, cli_path, "--run"], env=env)
                    started = time.monotonic()
            elif overlay_running() or (child and child.poll() is None):
                gone_since = gone_since or time.monotonic()
                if time.monotonic() - gone_since >= GRACE_S:
                    log("Arc has exited - stopping the overlay")
                    stop(child)
                    child, gone_since = None, None
                    started, delay, retry_at = None, 0, 0.0
            time.sleep(POLL_S)
    except KeyboardInterrupt:
        pass
    finally:
        stop(child)

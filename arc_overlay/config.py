"""Paths and the user config file (~/.config/arc-overlay/config.toml, mode 600)."""
import os
from pathlib import Path

try:
    import tomllib
except ModuleNotFoundError:          # Python 3.10: tomllib arrived in 3.11
    import tomli as tomllib

CONFIG_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "arc-overlay"
CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "arc-overlay"
CONFIG_FILE = CONFIG_DIR / "config.toml"


class ConfigError(Exception):
    pass


def load():
    try:
        with open(CONFIG_FILE, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        return {}
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{CONFIG_FILE}: {e}")


def arctracker_keys():
    """(app_key, user_key) or raise ConfigError naming what is missing."""
    at = load().get("arctracker", {})
    app, user = at.get("app_key", ""), at.get("user_key", "")
    missing = [n for n, v in (("app_key", app), ("user_key", user)) if not v]
    if missing:
        raise ConfigError(
            f"ArcTracker {' and '.join(missing)} not set in {CONFIG_FILE} "
            "(app key: arctracker.io/developers/apps, user key: Settings -> Developer Access)")
    return app, user


def arctracker_state():
    """(has_app_key, has_user_key) without ever returning the values."""
    try:
        at = load().get("arctracker", {})
    except ConfigError:
        return False, False
    return bool(at.get("app_key")), bool(at.get("user_key"))


def write_arctracker_keys(app_key=None, user_key=None):
    """Set the ArcTracker keys in config.toml (None / "" = leave that one unchanged).

    Only the [arctracker] table is edited, as text, so comments and every other
    section survive byte for byte. The result is re-parsed and must equal the old
    content plus the new keys, else nothing is written (ConfigError: edit by hand).
    The file is replaced atomically and is mode 600. Key values never appear in
    errors or logs.
    """
    import json
    import re
    import tempfile

    new = {k: v.strip() for k, v in (("app_key", app_key), ("user_key", user_key)) if v and v.strip()}
    if not new:
        return
    for v in new.values():
        if any(ord(c) < 32 or ord(c) == 127 for c in v):
            raise ConfigError("a key contains a control character (paste only the key itself)")
    try:
        text = CONFIG_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        text = ""
    old = load()                          # raises ConfigError if the file is already invalid
    lines = text.splitlines(keepends=True)
    head = re.compile(r"^\s*\[\s*arctracker\s*\]\s*(#.*)?$")
    anyhead = re.compile(r"^\s*\[")
    start = next((i for i, ln in enumerate(lines) if head.match(ln)), None)
    if start is None and "arctracker" in old:
        raise ConfigError(f"the arctracker settings in {CONFIG_FILE} are written in a form this window "
                          "cannot edit; change them by hand")
    entries = {k: f"{k} = {json.dumps(v)}\n" for k, v in new.items()}
    if start is None:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        if lines and lines[-1].strip():
            lines.append("\n")
        lines += ["[arctracker]\n"] + list(entries.values())
    else:
        end = next((i for i in range(start + 1, len(lines)) if anyhead.match(lines[i])), len(lines))
        if lines[start + 1:end] and not lines[end - 1].endswith("\n"):
            lines[end - 1] += "\n"
        for k, line in entries.items():
            pat = re.compile(rf"^\s*{k}\s*=")
            at = next((i for i in range(start + 1, end) if pat.match(lines[i])), None)
            if at is None:
                lines.insert(end, line)       # after the table's last line
                end += 1
            else:
                lines[at] = line
    out = "".join(lines)
    try:
        parsed = tomllib.loads(out)
    except tomllib.TOMLDecodeError:
        raise ConfigError(f"could not edit {CONFIG_FILE} safely; edit it by hand")
    want = {**old, "arctracker": {**old.get("arctracker", {}), **new}}
    if parsed != want:
        raise ConfigError(f"could not edit {CONFIG_FILE} safely; edit it by hand")
    CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, tmp = tempfile.mkstemp(dir=CONFIG_DIR, prefix="config.", suffix=".tmp")    # created 0600
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(out)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG_FILE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise

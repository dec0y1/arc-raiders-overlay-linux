# Arc Raiders Overlay for Linux

A Linux stand-in for [MetaForge's Overwolf overlay](https://metaforge.app/arc-raiders) for
**Arc Raiders**, which Overwolf cannot run on Linux. It runs next to the game (Steam / Proton)
and shows event timers, an interactive map, needed items and an item scanner.

> **Not a cheat.** No ESP, no aim assist, no wallhacks, no memory reading, no injection.
> It shows public map and event data and reads only what is already on your screen.

It only takes screenshots and listens for global hotkeys. It never reads or modifies the
game process or game files, and it does no automation.

## Features

| Hotkey | What it does |
|---|---|
| Alt+E | Event timers panel, with toast alerts before events you ticked (Settings -> Event alerts) |
| Alt+M | Map window: all maps, filters and presets, quests, pins and loot routes, raid clock |
| Alt+N | Needed items, stash cleanup and blueprints (needs ArcTracker keys) |
| Alt+R | Raid prep for the map you picked, and raid history (needs ArcTracker keys) |
| Alt+F | Item search: value, recycling, who needs it |
| Alt+X | Scan the item under the cursor and show its card |
| Alt+S | ArcTracker sync window |
| Alt+O | Draw markers on Arc's own map while it is open |

Add **Shift** to a panel key (Alt+Shift+E / N / M ...) to move that panel to the other screen.
A tray icon opens Settings and quits the overlay. There is also a command line:
`arc-overlay --events`, `--item TEXT`, `--needed`, `--status`, `--help`.

The overlay starts when Arc starts and stops when Arc exits, so its hotkeys do not take
Alt+E and friends away from the rest of your desktop.

## Screenshots

![Map window: MetaForge's Buried City map with loot markers, filters and presets](docs/screenshots/map.png)

| Event timers | Shortcuts are changed in Settings |
|---|---|
| ![Events panel: events running now and coming up, per map](docs/screenshots/events.png) | ![Settings: click a shortcut and press new keys](docs/screenshots/settings-hotkeys.png) |

![Item search: where to find an item, who sells it, MetaForge's guide](docs/screenshots/item-search.png)

## Requirements and limits

- **An X11 session. Wayland does not work**: global hotkeys, screen capture and the overlay
  windows use X11 APIs.
- Arc Raiders through Steam / Proton, in borderless or windowed-fullscreen mode, on your
  **primary monitor**.
- Arc's UI at **16:9**. Ultrawide and 16:10 are not supported.
- **English game client.** Map titles, events and item names are read with OCR.
- Python 3.10 or newer; installed by your distro.

The installer handles the packages on Debian / Ubuntu / Mint / Pop, Fedora, Arch and
openSUSE families. Only the apt package names have been tested; the others are best-effort.

## Install

```sh
git clone https://github.com/dec0y1/arc-raiders-overlay-linux.git arc-overlay
cd arc-overlay
./install.sh
```

It installs distro packages (asks for sudo), creates a virtualenv under
`~/.local/share/arc-overlay/venv`, builds a tiny helper library, adds the launcher
`~/.local/bin/arc-overlay`, an "arc-overlay settings" menu entry, and a systemd user service
that starts the overlay with the game. The app runs from the cloned folder, so updating is
`git pull && systemctl --user restart arc-overlay`.

Options: `--dry-run` (print what it would do), `--no-packages`, `--no-service`, `--force`
(continue in a Wayland session), `--help`.

## One monitor or two

- **Two monitors:** the game goes on the primary one. Panels live on the second screen and
  stay open.
- **One monitor:** panels pop over the game when you press their hotkey. A hint bar at the
  bottom of the screen lists the shortcuts while Alt is held (Settings -> Hotkeys & screens
  to change when it shows).

## Changing shortcuts

Settings -> **Hotkeys & screens**: click a shortcut, press the new keys. Esc cancels. If a
shortcut shows **taken**, another program already owns that combination: pick a different one.

## ArcTracker account (optional)

Needed items, stash, blueprints, raid history and sync need your own free
[ArcTracker](https://arctracker.io) account and keys (an app key and a user key; get both
from your ArcTracker account) and ARC Tracker Link to sync your progress. Enter the keys in
Settings. Everything else (events, map, item search, scanner) works without them.

## Troubleshooting

- **Nothing happens / "Wayland" message:** log out and choose the X11 / Xorg session at the
  login screen (for example "GNOME on Xorg", "Plasma (X11)"). Some distros no longer ship one.
- **Overlay does not appear:** it only runs while Arc runs. Check
  `journalctl --user -u arc-overlay -f` and `systemctl --user status arc-overlay`. If the log
  says it cannot open a display, log out and back in so the user service sees `DISPLAY`.
- **A hotkey does nothing / shows "taken":** another program grabbed it. Change it in Settings.
- **Scanner finds nothing, or the log says `nofpe.so missing`:** `tesseract` or its English data
  is missing (`tesseract --list-langs` must list `eng`), or the helper library was not built.
  Re-run `./install.sh`.
- **No tray icon on GNOME:** install the "AppIndicator and KStatusNotifierItem Support"
  extension. The overlay works without the icon; open Settings from the app menu entry.
- **Sync window blank / missing:** the WebKit2GTK 4.1 package is not installed. Re-run
  `./install.sh` without `--no-packages`, or install it from your distro.
- **No alert sound:** `paplay` is missing (pulseaudio-utils / libpulse).

## Uninstall

```sh
./install.sh --uninstall           # service, launcher, menu entry, venv
./install.sh --uninstall --purge   # also settings, ArcTracker keys and cache
```

Delete the cloned folder afterwards if you like.

## Data sources

Game data, maps and events from [MetaForge](https://metaforge.app/arc-raiders) -
https://metaforge.app/arc-raiders. Player progress from [ArcTracker](https://arctracker.io) -
https://arctracker.io. Data is cached locally and fetched sparingly. Thanks to both.

`arc_overlay/mf_style.json` holds MetaForge's map marker categories, names, colours and
icon file names, copied from metaforge.app so markers look the same as on their map (the
icons themselves are loaded from MetaForge). It belongs to MetaForge and **will be removed
if MetaForge asks** - contact me, [dec0y1](https://github.com/dec0y1).

## Safety

The overlay uses screen capture and global hotkeys only. It never reads or modifies the game
process or files, and automates nothing. It is still a third-party tool used alongside a game
with anti-cheat: **use it at your own risk**. Not affiliated with or endorsed by Embark Studios,
MetaForge or ArcTracker.

## License

MIT - see [LICENSE](LICENSE). Game data, maps and events belong to their sources (see above).

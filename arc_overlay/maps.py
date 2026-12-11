"""Per-map tile sources and MetaForge's world -> pixel transform.

Copied 2026-10-03 from MetaForge's `MapConfigs`, refreshed 2026-10-08 (Pendola
Pass added, tiles moved to "-q85" versions, ARC Frigate / Redirection events) (JS chunk on
metaforge.app/arc-raiders/map/*). The tile URLs carry a version date that
changes when a map is re-rendered; if tiles start 404ing, re-read the config
(load the map page, find `MapConfigs` in the _app/immutable chunks).

Transform, as MetaForge's Leaflet CRS does it: from the two extents derive
scale/offset per axis (tile = world * scale + offset), then
pixel(z) = 2**z * (scaleX * lng + offsetX, scaleY * lat + offsetY).
Markers carry `zlayers`, a bitmask over the map's layer list (bit j = layer j).
"""
from dataclasses import dataclass

TILES = "https://static.metaforge.app"


@dataclass(frozen=True)
class Layer:
    name: str
    url: str            # format with z, x, y


@dataclass(frozen=True)
class MapDef:
    id: str
    name: str
    layers: tuple       # index order = zlayers bit order
    base_layer: int
    tile_size: int
    min_zoom: int
    max_zoom: int
    world: tuple        # worldExtent  (lat1, lng1, lat2, lng2)
    tile: tuple         # tileExtent   (y1, x1, y2, x2) in zoom-0 pixels

    def transform(self):
        (wlat1, wlng1, wlat2, wlng2), (tlat1, tlng1, tlat2, tlng2) = self.world, self.tile
        sx = (tlng2 - tlng1) / (wlng2 - wlng1)
        sy = (tlat2 - tlat1) / (wlat2 - wlat1)
        return sx, tlng1 - sx * wlng1, sy, tlat1 - sy * wlat1

    def to_px(self, lat, lng, z):
        sx, ox, sy, oy = self.transform()
        s = 2 ** z
        return (sx * lng + ox) * s, (sy * lat + oy) * s

    def to_world(self, x, y, z):
        sx, ox, sy, oy = self.transform()
        s = 2 ** z
        return (y / s - oy) / sy, (x / s - ox) / sx      # (lat, lng)

    def bounds_px(self, z):
        """Pixel box of the playable area (tileExtent) at zoom z."""
        y1, x1, y2, x2 = self.tile
        s = 2 ** z
        return min(x1, x2) * s, min(y1, y2) * s, max(x1, x2) * s, max(y1, y2) * s


MAPS = {m.id: m for m in [
    MapDef("dam", "Dam", (Layer("Surface", f"{TILES}/arc-raiders/maps/dam/20260112-q85/{{z}}/{{x}}/{{y}}.webp"),),
           0, 256, 0, 5,
           (1634.8691424096007, 5260.799310066582, 3292.914501442535, 2848.1510404315172),
           (1509.4971770749603 / 32, 4864.125 / 32, 3048.3572746351233 / 32, 2625.3233572578824 / 32)),
    MapDef("spaceport", "Spaceport",
           (Layer("Tunnels", f"{TILES}/arc-raiders/maps/spaceport/20260114-q85/underground/{{z}}/{{x}}/{{y}}.webp"),
            Layer("Surface", f"{TILES}/arc-raiders/maps/spaceport/20260114-q85/{{z}}/{{x}}/{{y}}.webp")),
           1, 512, 1, 5,
           (1781.4843302764823, 2424.75, 3421.448788892414, 5104.75),
           (3416.484711417113 / 32, 4478.25 / 32, 6437.712566726013 / 32, 9413.25 / 32)),
    MapDef("buried-city", "Buried City",
           (Layer("Surface", f"{TILES}/arc-raiders/maps/buried-city/20260112-q85/{{z}}/{{x}}/{{y}}.webp"),),
           0, 512, 1, 5, (0, 0, 512 * 32, 512 * 32), (0, 0, 512, 512)),
    MapDef("blue-gate", "Blue Gate",
           (Layer("Underground", f"{TILES}/arc-raiders/maps/blue-gate/20260112-q85/underground/{{z}}/{{x}}/{{y}}.webp"),
            Layer("Surface", f"{TILES}/arc-raiders/maps/blue-gate/20260112-q85/{{z}}/{{x}}/{{y}}.webp")),
           1, 512, 1, 5,
           (7416, 6553.450942288329, 3439.2663383876925, 9597.991683705897),
           (7456.756734878541 / 32, 6538.616405632005 / 32, 3438.0041235046288 / 32, 9613.10436501387 / 32)),
    MapDef("stella-montis", "Stella Montis",
           (Layer("Bottom floor", f"{TILES}/arc-raiders/maps/stella-montis/v3/b1/{{z}}/{{x}}_{{y}}.webp"),
            Layer("Top floor", f"{TILES}/arc-raiders/maps/stella-montis/v3/default/{{z}}/{{x}}_{{y}}.webp")),
           1, 256, 1, 5,
           (3412, 2206, 1362, 4874),
           (3599 / 32, 2071 / 32, 1288 / 32, 5081 / 32)),
    MapDef("riven-tides", "Riven Tides",
           (Layer("Surface", f"{TILES}/arc-raiders/maps/riven-tides/20260428-q85/{{z}}/{{x}}/{{y}}.webp"),),
           0, 512, 1, 5, (0, 0, 512 * 32, 512 * 32), (0, 0, 512, 512)),
    MapDef("pendola-pass", "Pendola Pass",
           (Layer("Surface", f"{TILES}/arc-raiders/maps/pendola-pass/20261005b-satellite/{{z}}/{{x}}/{{y}}.webp"),),
           0, 512, 1, 5, (0, 0, 512 * 32, 512 * 32), (0, 0, 512, 512)),
]}

# MetaForge `eventConditions`: event name -> bit index in a marker's
# eventConditionMask. Per map - the same event has different bits on different
# maps. Bit 0 is "No Event"; a marker with no mask appears always.
EVENT_BITS = {
    "dam": {"ARC Frigate": 16, "Prospecting Probes": 1, "Harvester": 2, "Uncovered Caches": 3, "Husk Graveyard": 4,
            "Electromagnetic Storm": 5, "Lush Blooms": 6, "Night Raid": 7, "Matriarch": 8,
            "Cold Snap": 9, "Hurricane": 12, "Close Scrutiny": 14},
    "spaceport": {"ARC Frigate": 16, "Prospecting Probes": 1, "Harvester": 2, "Uncovered Caches": 3, "Husk Graveyard": 4,
                  "Launch Tower Loot": 5, "Lush Blooms": 6, "Night Raid": 7, "Electromagnetic Storm": 8,
                  "Hidden Bunker": 9, "Matriarch": 10, "Cold Snap": 11, "Hurricane": 12, "Close Scrutiny": 14},
    "buried-city": {"ARC Frigate": 16, "Prospecting Probes": 1, "Uncovered Caches": 3, "Husk Graveyard": 4, "Lush Blooms": 6,
                    "Night Raid": 7, "Cold Snap": 8, "Hurricane": 12, "Close Scrutiny": 14},
    "blue-gate": {"ARC Frigate": 16, "Harvester": 2, "Uncovered Caches": 3, "Husk Graveyard": 4, "Lush Blooms": 6, "Night Raid": 7,
                  "Electromagnetic Storm": 8, "Cold Snap": 9, "Matriarch": 10, "Hurricane": 12,
                  "Locked Gate": 13, "Close Scrutiny": 14},
    "stella-montis": {"Night Raid": 7},
    "riven-tides": {"Night Raid": 7, "Beachcombing": 15},
    "pendola-pass": {"Night Raid": 7, "ARC Frigate": 16, "Redirection": 17, "Snowblind": 18},
}


# Marker types that exist only during one event, on the maps that have that
# event, whatever their eventConditionMask says. Most of MetaForge's snow-pile
# spots (its own, not the community's) carry no mask, which would read as "always
# there" - 113 on Buried City outside any Cold Snap. Pendola Pass is snowy all the
# time and has no Cold Snap bit, so its snow piles are left alone.
EVENT_ONLY = {"snow_pile": "Cold Snap"}


def event_only_mask(mid, d):
    """The mask to use for marker d on map mid: d's own, or the event's bit alone
    for an EVENT_ONLY type."""
    ev = EVENT_ONLY.get(d.get("subcategory"))
    bit = EVENT_BITS.get(mid, {}).get(ev) if ev else None
    return d.get("eventConditionMask") if bit is None else 1 << bit


def visible_in(mask, active_bits):
    """Does a marker with this eventConditionMask exist right now?"""
    if mask is None:
        return True
    return bool(mask & 1) or any(mask & (1 << b) for b in active_bits)

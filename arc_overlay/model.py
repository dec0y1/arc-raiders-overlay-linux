"""Joins reference data with your progress: item lookup, needed items, events."""
import difflib
import math
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from . import store


def en(v):
    """ArcTracker text fields are {lang: text}; MetaForge's are plain strings."""
    return v.get("en", next(iter(v.values()), "")) if isinstance(v, dict) else (v or "")


def rows(v):
    """ArcTracker returns some collections as lists and some as {id: obj}."""
    return list(v.values()) if isinstance(v, dict) else v


def dur(seconds):
    """Compact duration: 45s, 12m, 1h05m, 3d."""
    s = max(int(seconds), 0)
    if s < 90:
        return f"{s}s"
    if s < 5400:
        return f"{s // 60}m"
    if s < 172800:
        return f"{s // 3600}h{s % 3600 // 60:02d}m"
    return f"{s // 86400}d"


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def ts(iso):
    """ArcTracker ISO time ("2026-10-30T00:16:26.000Z") -> epoch seconds, or None."""
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()
    except (AttributeError, ValueError):
        return None


# Stash cleanup only judges loot. Everything you equip, use or open a door with
# is your call, so it is counted but never told to go.
JUDGED = {"Trinket", "Recyclable", "Topside Material", "Basic Material", "Refined Material",
          "Nature", "Misc", "Blueprint", "Research"}

# ArcTracker round map ids -> MetaForge map ids (the rest are identical)
ROUND_MAPS = {"dam-battleground": "dam", "the-spaceport": "spaceport"}

LOW_DURABILITY = 40       # % - below this the loadout check says repair


@dataclass
class StashRow:
    item_id: str
    name: str
    have: int
    slots: int           # stash slots it uses now
    stack: int
    action: str          # recycle | sell | spare | keep | learn | gear
    qty: int             # how many the action applies to
    reason: str
    needs: list = field(default_factory=list)

    def slots_freed(self):
        """Slots freed by acting on `qty`, once what is left is stacked."""
        left = self.have - self.qty
        return max(self.slots - math.ceil(left / max(self.stack, 1)), 0)


@dataclass
class Need:
    qty: int
    kind: str      # quest | hideout | project
    source: str    # human-readable, e.g. "Gear Bench L2"
    now: bool      # actionable right now (quest unlocked / next level / current phase)


class Data:
    def __init__(self, offline=False):
        self.offline = offline
        self.results = {}

    def _get(self, name):
        if name not in self.results:
            self.results[name] = store.get(name, offline=self.offline)
        return self.results[name].data

    # ---- items -----------------------------------------------------------
    @property
    def items(self):
        if not hasattr(self, "_items"):
            self._items = {i["id"]: i for i in rows(self._get("items")["items"])}
            self._by_norm = {norm(en(i["name"])): i["id"] for i in self._items.values()}
        return self._items

    @property
    def names(self):
        """{normalised English name: item id} - what the scanner matches against."""
        self.items
        return self._by_norm

    def name(self, item_id):
        it = self.items.get(item_id)
        return en(it["name"]) if it else item_id

    def find(self, text, limit=5):
        """Best item ids for free text (typed or OCR'd), best first."""
        self.items
        q = norm(text)
        if q in self._by_norm:
            return [self._by_norm[q]]
        names = list(self._by_norm)
        hits = [n for n in names if q and q in n]
        hits.sort(key=len)
        for n in difflib.get_close_matches(q, names, n=limit, cutoff=0.6):
            if n not in hits:
                hits.append(n)
        return [self._by_norm[n] for n in hits[:limit]]

    # ---- progress --------------------------------------------------------
    @property
    def stash(self):
        """item_id -> quantity held."""
        have = defaultdict(int)
        for it in self._get("my_stash")["items"]:
            have[it["itemId"]] += it.get("quantity", 1)
        return have

    def needed(self):
        """item_id -> [Need] across unfinished quests, hideout levels and project phases."""
        out = defaultdict(list)

        done = {q["id"] for q in self._get("my_quests")["quests"] if q["completed"]}
        for q in rows(self._get("quests")["quests"]):
            if q["id"] in done:
                continue
            unlocked = all(p in done for p in q.get("previousQuestIds", []))
            for r in q.get("requiredItemIds", []):
                out[r["itemId"]].append(Need(r["quantity"], "quest", en(q["name"]), unlocked))

        level = {m["id"]: m["currentLevel"] for m in self._get("my_hideout")["modules"]}
        for m in rows(self._get("hideout")["hideoutModules"]):
            cur = level.get(m["id"], 0)
            for lv in m["levels"]:
                if lv["level"] <= cur:
                    continue
                for r in lv.get("requirementItemIds", []):
                    out[r["itemId"]].append(
                        Need(r["quantity"], "hideout", f"{en(m['name'])} L{lv['level']}",
                             lv["level"] == cur + 1))

        now = time.time()
        live = {p["id"] for p in rows(self._get("projects")["projects"])
                if not p.get("disabled") and p.get("startDate", 0) <= now <= p.get("endDate", now)}
        for p in self._get("my_projects")["projects"]:
            if p.get("fullyCompleted") or p["id"] not in live:
                continue
            first_open = True
            for ph in p["phases"]:
                if ph["completed"]:
                    continue
                # Some phases are tasks, not items ("categoryRequirements": take a
                # photo, complete objectives - Sheltered Retreat, 2026-10). No items.
                for r in ph.get("requirements", []):
                    left = r["required"] - r.get("submitted", 0)
                    if left > 0:
                        out[r["itemId"]].append(
                            Need(left, "project", f"{p['name']} P{ph['phase']}", first_open))
                first_open = False
        return out

    @property
    def blueprints(self):
        return self._get("my_blueprints")["blueprints"]

    # ---- stash cleanup ---------------------------------------------------
    def worth(self, parts):
        """Sell value of a {item_id: qty} bundle (recycle output)."""
        return sum(q * self.items.get(i, {}).get("value", 0) for i, q in (parts or {}).items())

    def ingredient_uses(self):
        """item_id -> names of what it crafts, upgrades or repairs."""
        if not hasattr(self, "_uses"):
            uses = defaultdict(set)
            for it in self.items.values():
                for key in ("recipe", "upgradeCost", "repairCost"):
                    v = it.get(key)
                    for iid in (v if isinstance(v, dict) else {}):
                        uses[iid].add(en(it["name"]))
            self._uses = uses
        return self._uses

    def stash_plan(self):
        """[StashRow] - what in the stash to sell, recycle or keep, and why.

        Per item: the amount still needed (quests, hideout, projects - all of
        them, not just the next step) is kept. The rest is "spare". Spare loot
        that crafts, upgrades or repairs something is left to you; spare loot
        that doesn't is sold or recycled, whichever pays more, or recycled if it
        breaks down into something you're still short of."""
        needed = self.needed()
        have = self.stash
        slots = defaultdict(int)
        for s in self._get("my_stash")["items"]:
            slots[s["itemId"]] += 1
        short = {i for i, ns in needed.items() if sum(n.qty for n in ns) > have.get(i, 0)}
        learned = {b["id"]: b["learned"] for b in self.blueprints}
        uses = self.ingredient_uses()
        out = []
        for iid, n in have.items():
            it = self.items.get(iid, {})
            row = dict(item_id=iid, name=self.name(iid), have=n, slots=slots[iid],
                       stack=it.get("stackSize") or 1)
            need = needed.get(iid, [])
            keep = min(sum(x.qty for x in need), n)
            spare = n - keep
            kind = it.get("type", "")
            if kind == "Blueprint":
                if learned.get(iid) is False:
                    out.append(StashRow(**row, action="learn", qty=n, reason="not learned yet"))
                else:
                    out.append(StashRow(**row, action="sell", qty=n,
                                        reason=f"already learned · sell {it.get('value', 0):,} each"))
                continue
            if kind not in JUDGED:
                out.append(StashRow(**row, action="gear", qty=n, reason=kind or "unknown"))
                continue
            if keep:
                out.append(StashRow(**row, action="keep", qty=keep, reason="", needs=need))
            if not spare:
                continue
            if iid in uses:
                names = sorted(uses[iid])
                out.append(StashRow(**row, action="spare", qty=spare,
                                    reason=f"crafts {len(names)}: " + ", ".join(names[:4])
                                    + ("…" if len(names) > 4 else "")))
                continue
            if it.get("researchPoints"):
                rp = it["researchPoints"][0]
                out.append(StashRow(**row, action="spare", qty=spare,
                                    reason=f"{rp['points']} research points each at the "
                                           f"{rp['station'].replace('_', ' ')}"))
                continue
            sell = it.get("value", 0)
            rec = it.get("recyclesInto") or {}
            gets = [i for i in rec if i in short]
            parts = ", ".join(f"{q} {self.name(i)}" for i, q in rec.items())
            if gets:
                out.append(StashRow(**row, action="recycle", qty=spare,
                                    reason=f"→ {parts} · gives {', '.join(self.name(i) for i in gets)}, "
                                           f"which you're short of"))
            elif rec and self.worth(rec) > sell:
                out.append(StashRow(**row, action="recycle", qty=spare,
                                    reason=f"→ {parts} · +{self.worth(rec) - sell:,} each vs selling"))
            else:
                out.append(StashRow(**row, action="sell", qty=spare,
                                    reason=f"sell {sell:,} each" + (f" (recycling gives {self.worth(rec):,})"
                                                                     if rec else "")))
        return out

    # ---- raid history ----------------------------------------------------
    @property
    def rounds(self):
        """Every synced raid, newest first, with `mid` = MetaForge map id and `t` = end time."""
        out = []
        for r in self._get("my_rounds"):
            r = dict(r, mid=ROUND_MAPS.get(r["map"], r["map"]), t=ts(r.get("roundEndedAt")) or 0)
            out.append(r)
        return out

    @staticmethod
    def round_stats(rounds):
        """Totals for a list of rounds (dict), or None if it is empty."""
        if not rounds:
            return None
        n = len(rounds)
        out = sum(1 for r in rounds if r["outcome"] == "extracted")
        net = sum(r.get("netValue") or 0 for r in rounds)
        ms = sum(r.get("durationMs") or 0 for r in rounds)
        return {"n": n, "extracted": out, "died": n - out, "rate": out / n, "net": net,
                "avg": net / n, "per_hour": net / (ms / 3_600_000) if ms else 0,
                "avg_min": ms / n / 60_000, "arc_kills": sum(r.get("arcKills") or 0 for r in rounds),
                "player_kills": sum(r.get("playerKills") or 0 for r in rounds),
                "lost": -sum(r.get("netValue") or 0 for r in rounds if r["outcome"] != "extracted")}

    # ---- loadout ---------------------------------------------------------
    @property
    def loadout(self):
        """(loadout dict, synced_at epoch) as last synced."""
        d = self._get("my_loadout")
        return d.get("loadout") or {}, ts(d.get("syncedAt")), d.get("value") or 0

    def loadout_check(self):
        """[(level, text)] warnings about the synced loadout; level is warn | note."""
        lo, _synced, value = self.loadout
        if not lo:
            return [("warn", "no loadout synced")]
        out = []
        weapons = [w for w in (lo.get("weapon1"), lo.get("weapon2")) if w]
        carried = defaultdict(int)
        for slot in ("backpack", "quickItems", "safePocket", "augmentedSlots", "other"):
            for x in lo.get(slot) or []:
                carried[x["itemId"]] += x.get("quantity", 1)
        if not weapons:
            out.append(("warn", "no weapon equipped"))
        for w in weapons:
            mech = (self.items.get(w["itemId"], {}).get("mechanics") or {}).get("weapon") or {}
            ammo = mech.get("ammoItem")
            if ammo and not carried.get(ammo):
                out.append(("warn", f"{w['name']}: no {self.name(ammo)} packed"))
            elif ammo:
                mag = (mech.get("base") or {}).get("clipSize")
                n = carried[ammo]
                out.append(("note", f"{w['name']}: {n} {self.name(ammo)}"
                                    + (f" ({n // mag} reloads)" if mag else "")))
        gear = weapons + [g for g in (lo.get("shield"), lo.get("augment")) if g] \
            + list(lo.get("safePocket") or []) + list(lo.get("quickItems") or [])
        for g in gear:
            d = g.get("durabilityPercent")
            if d is not None and d < LOW_DURABILITY:
                out.append(("warn", f"{g['name']} at {d}% durability - repair it"))
        if not lo.get("shield"):
            out.append(("warn", "no shield"))
        # Needed items packed where a death loses them (safe pocket keeps them).
        needed = self.needed()
        pocket = {x["itemId"] for x in lo.get("safePocket") or []}
        for slot in ("backpack", "quickItems"):
            for x in lo.get(slot) or []:
                if x["itemId"] in needed and x["itemId"] not in pocket:
                    ns = needed[x["itemId"]]
                    out.append(("warn", f"{x['name']} is packed outside the safe pocket - "
                                        f"{ns[0].kind}: {ns[0].source} still needs it"))
        if value:
            out.append(("note", f"kit worth {value:,} - what a death costs"))
        return out

    # ---- events ----------------------------------------------------------
    def events(self, hours=6):
        """[(event, active_now)] that are running now or start within `hours`."""
        now = time.time() * 1000
        horizon = now + hours * 3600 * 1000
        evs = [e for e in self._get("events")["data"] if e["endTime"] > now and e["startTime"] < horizon]
        evs.sort(key=lambda e: (e["startTime"], e["map"]))
        return [(e, e["startTime"] <= now) for e in evs]

    def stale(self):
        """Sources this instance used that are serving an old copy."""
        return {n: r for n, r in self.results.items() if r.stale}

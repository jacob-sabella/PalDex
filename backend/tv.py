"""Compact live state for the TV page (frontend/assets/tv/index.html).

/api/tv?who=<nickname> returns the followed player's position, what is still
worth catching around them, the next stop on the catch route and a log of
progress. Progress comes from the player's .sav, which the game writes every
AutoSaveSpan (30s); position is as live as /api/players."""

import base64
import hashlib
import json
import math
import re
import threading
import time
import urllib.request
from pathlib import Path

from flask import jsonify, request

import refresh
import restapi
from coord import locate
from parse import (
    load_collected_effigy_ids,
    load_defeated_boss_spawner_ids,
    load_defeated_tower_flags,
    load_pal_capture_counts,
    load_unlocked_fasttravel_ids,
)

ROUTE = json.loads((Path(__file__).resolve().parent / "tv_route.json").read_text())
XP = json.loads((Path(__file__).resolve().parent / "tv_xp.json").read_text())
PAGES = Path(__file__).resolve().parent.parent / "frontend" / "assets" / "tv"
# Changes with the page files, so open pages know to reload.
BUILD = hashlib.sha1(b"".join((PAGES / f).read_bytes() for f in ("index.html", "phone.html", "logic.js"))).hexdigest()[:10]
EVENTS_FILE = refresh.OUTPUT.parent / "tv_events.json"
BONUS_CATCHES = 5  # PalCaptureBonusCount never goes above this
HERE_RADIUS = 170  # map pixels, about 300 m
LEVEL_MARGIN = 3  # pals up to this far above the player's level are suggested
ALPHA_MARGIN = -2  # alphas hit harder, so only from two levels below the player
ALPHA_XP = 10  # alphas give ten times the XP of a normal pal
FRESH_RADIUS = 450  # look this far (about 800 m) for places not explored yet
TOWER_REACH = 500  # suggest a tower only this close (about 900 m) to an unlocked fast travel point
CELL = 64  # explored areas are remembered in squares of about 110 m
SEEN_FILE = refresh.OUTPUT.parent / "tv_seen.json"
_lock = threading.Lock()
_progress: dict = {}  # uid -> {"mtime", "data"}
_wild_lock = threading.Lock()
_wild: dict = {"at": 0.0, "pals": None, "players": {}}


def _wild_pals() -> tuple[list[dict] | None, dict]:
    """Wild pals spawned right now, from the server's /game-data (needs the
    -enable-gamedata-api launch argument). None when it is unavailable. The
    server only spawns wild pals around players. Also returns where each player
    on the main map is in that same snapshot, by lowercase name."""
    with _wild_lock:
        if time.time() - _wild["at"] < 0.5:
            return _wild["pals"], _wild["players"]
        try:
            token = base64.b64encode(f"admin:{restapi.PASSWORD}".encode()).decode()
            req = urllib.request.Request(f"http://{restapi.HOST}:{restapi.PORT}/v1/api/game-data",
                                         headers={"Authorization": f"Basic {token}"})
            with urllib.request.urlopen(req, timeout=3) as resp:
                actors = json.loads(resp.read())["ActorData"]
            # Settlement pals are also reported as WildPal, but they share a group with
            # the townspeople and cannot be caught; owned pals carry a guild or trainer.
            owners = {a.get("GuildID") for a in actors
                      if a.get("UnitType") in ("NPC", "Player", "BaseCampPal", "OtomoPal") or a["Type"] == "PalBox"} - {"", None}
            found, players = [], {}
            for a in actors:
                if a.get("UnitType") == "Player":
                    area, x, y = locate(a["LocationX"], a["LocationY"])
                    if area == "main":
                        players[(a.get("NickName") or "").lower()] = (x, y)
                    continue
                if (a.get("UnitType") != "WildPal" or a.get("HP", 1) <= 0 or a.get("GuildID") in owners
                        or a.get("TrainerInstanceID") or a.get("GuildName") or "CityLife" in a.get("AI_Action", "")):
                    continue
                area, x, y = locate(a["LocationX"], a["LocationY"])
                if area == "main":
                    cls = a["Class"].removeprefix("BP_").removesuffix("_C").lower()
                    found.append({"id": a["InstanceID"].split(" ")[-1], "x": x, "y": y, "level": a["level"],
                                  "alpha": cls.endswith("_boss"), "name": (a.get("NickName") or "").strip(), "cls": re.sub(r"_(boss|skin\d+)$", "", cls)})
            _wild["pals"], _wild["players"] = found, players
        except (OSError, ValueError, KeyError):
            _wild["pals"], _wild["players"] = None, {}
        _wild["at"] = time.time()
        return _wild["pals"], _wild["players"]


def _worth(k: str, pal_level: float, level: int, bonus_catches: int, bonus: bool = True, alpha: bool = False) -> float:
    """XP of one catch, where 1 is a pal of the player's own level that still
    gives the catch bonus."""
    drop = lambda n: XP["drop"][max(1, min(100, round(n))) - 1]
    extra = XP["bonus"][min(bonus_catches, len(XP["bonus"]) - 1)]
    # Alphas already carry the raised rate, so a species ratio is not added on top.
    ratio = ALPHA_XP if alpha else XP["ratio"].get(k, 1)
    return round((drop(pal_level) * ratio + (extra if bonus else 0)) / (drop(level) + extra), 2)


def _cell(x: float, y: float) -> str:
    return f"{int(x // CELL)},{int(y // CELL)}"


_seen_lock = threading.Lock()
_seen: dict = {}  # uid -> set of explored cells


def _explored(uid: str, x: float, y: float, here: bool) -> set[str]:
    """Cells this player has been in while the guide was running."""
    with _seen_lock:
        if not _seen:
            try:
                _seen.update({u: set(c) for u, c in json.loads(SEEN_FILE.read_text()).items()})
            except (OSError, ValueError):
                pass
        cells = _seen.setdefault(uid, set())
        if here and _cell(x, y) not in cells:
            cells.add(_cell(x, y))
            tmp = SEEN_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps({u: sorted(c) for u, c in _seen.items()}))
            tmp.replace(SEEN_FILE)
        return set(cells)


def _read_progress(sav: Path) -> dict:
    return {
        # Lowercase: the save's spelling varies in case (Sheepball / SheepBall).
        "counts": {k.lower(): n for k, n in load_pal_capture_counts(sav).items()},
        "bosses": sorted(load_defeated_boss_spawner_ids(sav)),
        "towers": sorted(load_defeated_tower_flags(sav)),
        "relics": sorted(load_collected_effigy_ids(sav)),
        "ft": sorted(load_unlocked_fasttravel_ids(sav)),
    }


def _load_store() -> dict:
    try:
        return json.loads(EVENTS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _diff(old: dict, new: dict, names: dict) -> list[dict]:
    out = []
    before_counts = {k.lower(): n for k, n in old["counts"].items()}
    for k, n in new["counts"].items():
        before = before_counts.get(k, 0)
        if n > before and k in names["pals"]:
            out.append({"type": "catch", "name": names["pals"][k]["name"], "icon": names["pals"][k]["icon"],
                        "added": n - before, "count": n})
    for kind, label in (("bosses", "boss"), ("towers", "tower"), ("relics", "relic"), ("ft", "travel")):
        for i in set(new[kind]) - set(old[kind]):
            if i in names[kind]:
                out.append({"type": label, "name": names[kind][i]})
    return out


BASE_NAMES = {"734c": "Quarry", "6e5e": "Main", "7617": "Ranch", "f0d1": "Oil", "4460": "Factory"}
_kit: dict = {"mtime": None, "data": {}}


def _load_kit() -> dict:
    try:
        mtime = refresh.KIT_OUTPUT.stat().st_mtime
        if _kit["mtime"] != mtime:
            _kit["data"], _kit["mtime"] = json.loads(refresh.KIT_OUTPUT.read_text()), mtime
    except (OSError, ValueError):
        pass
    return _kit["data"]


def _gear(mine: dict, chests: list) -> list[tuple[str, dict | None]]:
    """Unlocked upgrades over what is worn: (name, the chest holding one, if any)."""
    worn, tech = mine["worn"], set(mine["tech"])

    def chest(*starts):
        return next((c for c in chests if any(i.startswith(starts) for i in c["items"])), None)

    out = []
    if "Battle_RangeWeapon_HandGun" in tech and any(w.startswith("MakeshiftHandgun") for w in worn):
        out.append(("Handgun", None))
    if "Shield_02" in tech and not any(w.startswith("Shield_") and w[:9] >= "Shield_02" for w in worn):
        out.append(("shield", chest("Shield_02")))
    if "Battle_Armor_Grade_02_Fur" in tech and not any("Armor" in w for w in worn):
        out.append(("armor", chest("FurArmor")))
    if "Battle_Glider_Grade_02" in tech and (not any(w.startswith("Glider_") for w in worn) or "Glider_Old" in worn):
        out.append(("glider", chest("Glider_Good")))
    return out


def _goals(me: dict, level: int, x: float, y: float, towers: list, beaten: set, names: dict, opened: list) -> list[dict]:
    """Upkeep and progress worth doing, most pressing first. Each has a stable key."""
    kit = _load_kit()
    mine = kit.get("players", {}).get(me["uid"].lower())
    out = []
    if mine:
        home = next((b for b in kit["bases"] if b["map"] == me["map"] and math.hypot(b["x"] - x, b["y"] - y) <= 80), None)
        label = lambda p: names.get(p["id"].lower().removeprefix("boss_"), "a pal")
        down = [label(p) for p in mine["party"] if p["down"]]
        if down:
            out.append({"key": "down", "title": f"Swap out {' and '.join(down[:2])}",
                        "note": "Knocked out. Rest them in the Palbox."})
        empty = [label(p) for p in mine["party"] if not p["down"] and p["food"] <= 0]
        if empty:
            out.append({"key": "feed", "title": f"Feed {' and '.join(empty[:2])}", "note": "No food left"})
        gear = _gear(mine, home["chests"] if home else [])
        points = mine["tech_points"] or 0
        if home:
            for name, c in gear:
                out.append({"key": "gear:" + name, "title": f"Put on the better {name}" if c else f"Craft a better {name}" if name != "Handgun" else "Craft the Handgun",
                            "note": "In a chest" if c else "You have it unlocked", **({"x": c["x"], "y": c["y"]} if c else {})})
            if home["incubators"] and any(i.startswith("PalEgg_") for c in home["chests"] for i in c["items"]):
                out.append({"key": "egg", "title": "Start an egg", "note": f"{home['incubators']} empty here, eggs in the chests"})
        elif gear:
            out.append({"key": "gear", "title": "Upgrade gear at base", "note": "Unlocked: " + ", ".join(n for n, _ in gear)})
        if points >= 5:
            out.append({"key": "tech", "title": f"Spend {points} tech points", "note": "Armor, shield and weapon first"})
        if mine["stat_points"]:
            n = mine["stat_points"]
            out.append({"key": "stat", "title": f"Spend {n} stat point{'s' if n > 1 else ''}", "note": "HP and Attack help most"})
    tower = min((t for t in towers if t["defeat_flag_key"] not in beaten and (t["level"] or 999) <= level
                  and any(math.hypot(t["pixel_x"] - f["pixel_x"], t["pixel_y"] - f["pixel_y"]) <= TOWER_REACH for f in opened)),
                key=lambda t: t["level"], default=None)
    if tower:
        out.append({"key": "tower", "title": f"Beat {tower['boss_name']}",
                    "note": f"Tower, level {tower['level']}" + (f", weak to {' and '.join(tower['weaknesses'])}" if tower["weaknesses"] else "")})
    if mine and mine["bag_food"] >= 100:
        for b in kit["bases"]:
            if b["workers"] and not b["food"] and b["hungry"] * 2 >= b["workers"]:
                out.append({"key": "base:" + b["id"], "title": f"Feed the {BASE_NAMES.get(b['id'], 'hungry')} base",
                            "note": f"{b['hungry']} of {b['workers']} starving, and you have food"})
    return out


def _merge_forms(pals: dict) -> dict:
    """One entry per displayed name. Forms such as PlantSlime_Flower are listed
    separately in the spawn data but are not counted separately in the saves."""
    out, first = {}, {}
    for k, v in sorted(pals.items(), key=lambda i: len(i[0])):
        base = first.setdefault(v["name"].lower(), k)
        if base == k:
            out[k] = v
        else:
            out[base] = {**out[base], "locations": out[base]["locations"] + v["locations"]}
    return out


def register(app, sav_path, pals, bosses, bounties, towers, relics, travel):
    kit_names = {k.lower(): v["name"] for k, v in pals.items()}
    pals = _merge_forms(pals)
    route = [{**s, "pals": [k for k in s["pals"] if k in pals]} for s in ROUTE]
    for s in route:  # levels each pal spawns at around the stop
        s["levels"] = {k: [(l["level_min"], l["level_max"]) for l in pals[k]["locations"]
                           if math.hypot(l["pixel_x"] - s["x"], l["pixel_y"] - s["y"]) <= 230] or [(1, 1)] for k in s["pals"]}
    names = {
        "pals": {k.lower(): v for k, v in pals.items()},
        "bosses": {b["spawner_id"].upper(): b["name"] for b in [*bosses, *bounties]},
        "towers": {t["defeat_flag_key"]: t["boss_name"] for t in towers},
        "relics": {r["id"]: r["label"] for r in relics},
        "ft": {f["id"]: f["name"] for f in travel},
    }

    by_class = {k.lower(): k for k in pals}
    by_name = {}
    for k, v in pals.items():
        by_name.setdefault(v["name"].lower(), k)

    def progress(uid: str, level):
        sav = sav_path(uid)
        mtime = sav.stat().st_mtime
        with _lock:
            cached = _progress.get(uid)
            if cached and cached["mtime"] == mtime and cached["level"] == level:
                return cached
            data = cached["data"] if cached and cached["mtime"] == mtime else _read_progress(sav)
            store = _load_store()
            mine = store.setdefault(uid, {"last": None, "level": level, "events": []})
            fresh = _diff(mine["last"], data, names) if mine["last"] else []
            if level and mine["level"] and level > mine["level"]:
                fresh.append({"type": "level", "name": f"Level {level}"})
            for e in fresh:
                e["at"] = time.time()
            mine["events"] = (fresh + mine["events"])[:60]
            mine["last"], mine["level"] = data, level or mine["level"]
            tmp = EVENTS_FILE.with_suffix(".tmp")
            tmp.write_text(json.dumps(store))
            tmp.replace(EVENTS_FILE)
            _progress[uid] = {"mtime": mtime, "level": level, "data": data, "events": mine["events"]}
            return _progress[uid]

    @app.route("/api/tv")
    def api_tv():
        who = request.args.get("who", "Vertigo").lower()
        for attempt in range(3):  # players.json is rewritten in place every second
            try:
                live = json.loads(refresh.OUTPUT.read_text())
                break
            except (OSError, ValueError):
                time.sleep(0.05)
        else:
            return jsonify({"error": "no player data yet"}), 503
        me = next((p for p in live["players"] if (p["nickname"] or "").lower() == who), None)
        if me is None:
            return jsonify({"error": "unknown player"}), 404
        prog = progress(me["uid"], me["level"])
        d = prog["data"]
        x, y, level = me["pixel_x"], me["pixel_y"], me["level"] or 1
        on_main = me["map"] == "main"
        live_wild, spots = _wild_pals() if me["online"] and on_main else (None, {})
        x, y = spots.get(who, (x, y))

        def need(k):
            return BONUS_CATCHES - min(BONUS_CATCHES, d["counts"].get(k.lower(), 0))

        # The catch bonus grows with every bonus catch so far, whatever the species.
        bonus_catches = sum(min(BONUS_CATCHES, n) for k, n in d["counts"].items() if k in names["pals"])

        def worth(k, pal_level, alpha=False):
            return _worth(k, pal_level, level, bonus_catches, need(k) > 0, alpha)

        def at_stop(s, k):
            """Average worth at the spawns there that are not too high for the player."""
            top = level + LEVEL_MARGIN
            mids = [(lo + min(hi, top)) / 2 for lo, hi in s["levels"][k] if lo <= top]
            return {"ok": bool(mids), "xp": worth(k, sum(mids) / len(mids)) if mids else 0}

        def pal(k):
            return {"k": k, "name": pals[k]["name"], "icon": pals[k]["icon"], "have": BONUS_CATCHES - need(k)}

        # Collected effigies and unlocked fast travel points also prove a visit.
        seen = _explored(me["uid"], x, y, bool(me["online"]) and on_main)
        got_relics, got_ft = set(d["relics"]), set(d["ft"])
        seen |= {_cell(r["pixel_x"], r["pixel_y"]) for r in relics if r["map"] == "main" and r["id"] in got_relics}
        seen |= {_cell(f["pixel_x"], f["pixel_y"]) for f in travel if f["map"] == "main" and f["id"] in got_ft}

        here, fresh = [], []
        for k, s in pals.items():
            if not on_main or not need(k):
                continue
            pts = [l for l in s["locations"]
                   if l["pixel_y"] <= 8192 and l["level_max"] <= level + LEVEL_MARGIN
                   and math.hypot(l["pixel_x"] - x, l["pixel_y"] - y) <= HERE_RADIUS]
            if pts:
                here.append({**pal(k), "lo": min(p["level_min"] for p in pts), "hi": max(p["level_max"] for p in pts),
                             "xp": worth(k, sum(p["level_min"] + p["level_max"] for p in pts) / len(pts) / 2),
                             "pts": [[p["pixel_x"], p["pixel_y"], int(_cell(p["pixel_x"], p["pixel_y"]) in seen)]
                                     for p in pts]})
            new = [l for l in s["locations"]
                   if l["pixel_y"] <= 8192 and l["level_max"] <= level + LEVEL_MARGIN
                   and HERE_RADIUS < math.hypot(l["pixel_x"] - x, l["pixel_y"] - y) <= FRESH_RADIUS
                   and _cell(l["pixel_x"], l["pixel_y"]) not in seen]
            if new:
                fresh.append({**pal(k), "lo": min(p["level_min"] for p in new), "hi": max(p["level_max"] for p in new),
                              "xp": worth(k, sum(p["level_min"] + p["level_max"] for p in new) / len(new) / 2),
                              "pts": [[p["pixel_x"], p["pixel_y"], 0] for p in new]})
        wild = None
        if live_wild is not None:
            wild = []
            for w in live_wild:
                # The live class can differ from the species id (Alpaca_Normal), so fall
                # back to the displayed name, then to the live data alone.
                k = by_class.get(w["cls"]) or by_name.get(w["name"].lower())
                if k:
                    info = pal(k)
                else:
                    info = {"k": w["cls"], "name": w["name"], "icon": "",
                            "have": min(BONUS_CATCHES, d["counts"].get(w["cls"], 0))}
                # An alpha is worth it even after the five bonus catches.
                if (info["name"] and (info["have"] < BONUS_CATCHES or w["alpha"])
                        and w["level"] <= level + (ALPHA_MARGIN if w["alpha"] else LEVEL_MARGIN)
                        and math.hypot(w["x"] - x, w["y"] - y) <= HERE_RADIUS):
                    wild.append({**info, "id": w["id"], "x": w["x"], "y": w["y"],
                                 "level": w["level"], "alpha": w["alpha"],
                                 "xp": worth(info["k"], w["level"], w["alpha"])})
        unlocked = set(d["ft"])
        open_names = {f["name"] for f in travel if f["id"] in unlocked}
        beaten = set(d["bosses"])
        alphas = [b for b in bosses if b["map"] == "main" and b["spawner_id"].upper() not in beaten
                  and b["level"] <= level + ALPHA_MARGIN]
        boss_xp = lambda b: _worth("", b["level"], level, bonus_catches, False, True)
        stops = [{"name": s["name"], "x": s["x"], "y": s["y"], "total": len(s["pals"]) * BONUS_CATCHES,
                  "left": sum(need(k) for k in s["pals"]),
                  "open": s["ft"].startswith("BASE") or s["ft"] in open_names,
                  "gear": s.get("gear", ""),
                  "alphas": [boss_xp(b) for b in alphas if math.hypot(b["pixel_x"] - s["x"], b["pixel_y"] - s["y"]) <= 230],
                  "pals": sorted(({**pal(k), **at_stop(s, k)} for k in s["pals"] if need(k)), key=lambda p: -p["xp"])} for s in route]
        got = set(d["relics"])
        near = []
        if on_main:
            def close(items, reach, most):
                hits = sorted((math.hypot(i["pixel_x"] - x, i["pixel_y"] - y), n) for n, i in enumerate(items))
                return [items[n] for dist, n in hits if dist <= reach][:most]

            near += [{"key": "boss:" + b["spawner_id"], "title": b["name"], "icon": b["icon"], "x": b["pixel_x"], "y": b["pixel_y"],
                      "note": f"Alpha, level {b['level']}" + (f", weak to {b['weaknesses'][0]}" if b["weaknesses"] else "")
                      + (f". XP of {round(boss_xp(b))} catches" if boss_xp(b) >= 2 else "")}
                     for b in close([b for b in alphas if b["level"] >= level - 15], 285, 2)]
            near += [{"key": "relic:" + r["id"], "title": "Effigy", "note": "Makes catching easier", "x": r["pixel_x"], "y": r["pixel_y"]}
                     for r in close([r for r in relics if r["map"] == "main" and r["id"] not in got], 140, 3)]
            near += [{"key": "ft:" + f["id"], "title": f["name"], "note": "New fast travel point", "x": f["pixel_x"], "y": f["pixel_y"]}
                     for f in close([f for f in travel if f["map"] == "main" and f["id"] not in unlocked], 225, 2)]
        main = lambda i: i["map"] == "main"
        return jsonify({
            "build": BUILD, "now": time.time(), "saved": prog["mtime"], "night": (live.get("game_time") or {}).get("is_night"),
            "me": {"name": me["nickname"], "level": me["level"], "online": bool(me["online"]), "x": x, "y": y, "main": on_main},
            "mates": [{"name": p["nickname"], "x": p["pixel_x"], "y": p["pixel_y"]}
                      for p in live["players"] if p["online"] and p is not me and p["map"] == "main"],
            "here": here, "fresh": fresh, "wild": wild, "stops": stops,
            "bosses": [{"name": b["name"], "level": b["level"], "x": b["pixel_x"], "y": b["pixel_y"], "icon": b["icon"],
                        "weak": b["weaknesses"], "ok": b["level"] <= level + ALPHA_MARGIN} for b in bosses
                       if main(b) and b["spawner_id"].upper() not in beaten and b["level"] <= level + 8],
            "relics": [[r["pixel_x"], r["pixel_y"]] for r in relics if main(r) and r["id"] not in got],
            "travel": [[f["pixel_x"], f["pixel_y"], int(f["id"] in unlocked), f["name"]] for f in travel if main(f)],
            "events": prog["events"][:12],
            "near": near, "goals": _goals(me, level, x, y, towers, set(d["towers"]), kit_names,
                            [f for f in travel if main(f) and f["id"] in unlocked]),
        })

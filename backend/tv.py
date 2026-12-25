"""Compact live state for the TV page (frontend/assets/tv/index.html).

/api/tv?who=<nickname> returns the followed player's position, what is still
worth catching around them, the next stop on the catch route and a log of
progress. Progress comes from the player's .sav, which the game writes every
AutoSaveSpan (30s); position is as live as /api/players."""

import base64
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
EVENTS_FILE = refresh.OUTPUT.parent / "tv_events.json"
BONUS_CATCHES = 5  # PalCaptureBonusCount never goes above this
HERE_RADIUS = 170  # map pixels, about 300 m
LEVEL_MARGIN = 5
FRESH_RADIUS = 450  # look this far (about 800 m) for places not explored yet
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
    pals = _merge_forms(pals)
    route = [{**s, "pals": [k for k in s["pals"] if k in pals]} for s in ROUTE]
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
                             "pts": [[p["pixel_x"], p["pixel_y"], int(_cell(p["pixel_x"], p["pixel_y"]) in seen)]
                                     for p in pts]})
            new = [l for l in s["locations"]
                   if l["pixel_y"] <= 8192 and l["level_max"] <= level + LEVEL_MARGIN
                   and HERE_RADIUS < math.hypot(l["pixel_x"] - x, l["pixel_y"] - y) <= FRESH_RADIUS
                   and _cell(l["pixel_x"], l["pixel_y"]) not in seen]
            if new:
                fresh.append({**pal(k), "lo": min(p["level_min"] for p in new), "hi": max(p["level_max"] for p in new),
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
                if (info["name"] and info["have"] < BONUS_CATCHES and w["level"] <= level + LEVEL_MARGIN + 3
                        and math.hypot(w["x"] - x, w["y"] - y) <= HERE_RADIUS):
                    wild.append({**info, "id": w["id"], "x": w["x"], "y": w["y"],
                                 "level": w["level"], "alpha": w["alpha"]})
        unlocked = set(d["ft"])
        open_names = {f["name"] for f in travel if f["id"] in unlocked}
        stops = [{"name": s["name"], "x": s["x"], "y": s["y"], "total": len(s["pals"]) * BONUS_CATCHES,
                  "left": sum(need(k) for k in s["pals"]),
                  "open": s["ft"].startswith("BASE") or s["ft"] in open_names,
                  "pals": [pal(k) for k in s["pals"] if need(k)]} for s in route]
        beaten = set(d["bosses"])
        got = set(d["relics"])
        main = lambda i: i["map"] == "main"
        return jsonify({
            "now": time.time(), "saved": prog["mtime"], "night": (live.get("game_time") or {}).get("is_night"),
            "me": {"name": me["nickname"], "level": me["level"], "online": bool(me["online"]), "x": x, "y": y, "main": on_main},
            "mates": [{"name": p["nickname"], "x": p["pixel_x"], "y": p["pixel_y"]}
                      for p in live["players"] if p["online"] and p is not me and p["map"] == "main"],
            "here": here, "fresh": fresh, "wild": wild, "stops": stops,
            "bosses": [{"name": b["name"], "level": b["level"], "x": b["pixel_x"], "y": b["pixel_y"], "icon": b["icon"],
                        "weak": b["weaknesses"]} for b in bosses
                       if main(b) and b["spawner_id"].upper() not in beaten and b["level"] <= level + 8],
            "relics": [[r["pixel_x"], r["pixel_y"]] for r in relics if main(r) and r["id"] not in got],
            "travel": [[f["pixel_x"], f["pixel_y"], int(f["id"] in unlocked), f["name"]] for f in travel if main(f)],
            "events": prog["events"][:12],
        })

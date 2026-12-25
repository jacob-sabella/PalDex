"""What each player carries and what their guild's bases need, for the TV guide.
Built from the world save refresh.run() has already parsed."""
import json
from collections import Counter
from pathlib import Path

from coord import locate
from parse import _read_gvas

FEED = {"PalFoodBox", "CoolerPalFoodBox"}


def _val(x):
    while isinstance(x, dict) and "value" in x:
        x = x["value"]
    return x


def _slot_container(p: dict) -> str:
    return str(_val(p.get("SlotId", {}).get("value", {}).get("ContainerId", {}).get("value", {}).get("ID", {})))


def build(world: dict, save_dir: Path, containers: dict) -> dict:
    by_container: dict[str, list] = {}
    people = {}
    for e in world["CharacterSaveParameterMap"]["value"]:
        p = e["value"]["RawData"]["value"]["object"].get("SaveParameter", {}).get("value", {})
        if _val(p.get("IsPlayer", False)):
            people[str(e["key"]["PlayerUId"]["value"]).lower()] = p
        else:
            by_container.setdefault(_slot_container(p), []).append(p)

    bases = {}
    for b in world["BaseCampSaveData"]["value"]:
        director = b["value"]["WorkerDirector"]["value"]["RawData"]["value"]
        workers = by_container.get(str(director.get("container_id")), [])
        at = b["value"]["RawData"]["value"]["transform"]["translation"]
        area, x, y = locate(at["x"], at["y"])
        bases[str(b["key"])] = {"id": str(b["key"])[:4], "map": area, "x": x, "y": y, "workers": len(workers),
                                "hungry": sum(float(_val(p.get("FullStomach", 0)) or 0) <= 0 for p in workers),
                                "food": 0, "chests": [], "incubators": 0}
    for o in world["MapObjectSaveData"]["value"]["values"]:
        m = o["Model"]["value"]["RawData"]["value"]
        base = bases.get(str(m["base_camp_id_belong_to"]))
        if base is None:
            continue
        name = o["MapObjectId"]["value"]
        concrete = o["ConcreteModel"]["value"]
        raw = concrete["RawData"]["value"]
        if name.startswith("HatchingPalEgg"):
            empty = isinstance(raw, dict) and not raw.get("hatched_character_save_parameter")
            held = any(containers.get(str(q["value"]["RawData"]["value"].get("target_container_id")))
                       for q in concrete["ModuleMap"]["value"] if "ItemContainer" in q["key"])
            base["incubators"] += bool(empty and not held)
            continue
        for q in concrete["ModuleMap"]["value"]:
            if "ItemContainer" not in q["key"]:
                continue
            items = containers.get(str(q["value"]["RawData"]["value"].get("target_container_id"))) or {}
            if name in FEED:
                base["food"] += sum(items.values())
            elif "Chest" in name or "Box0" in name or "Container0" in name:
                at = m["initital_transform_cache"]["translation"]
                _, x, y = locate(at["x"], at["y"])
                keep = {k: n for k, n in items.items()
                        if k.startswith(("Shield_", "Glider_", "PalEgg_")) or "Armor" in k}
                if keep:
                    base["chests"].append({"x": x, "y": y, "items": keep})

    players = {}
    for sav in (save_dir / "Players").glob("*.sav"):
        if sav.stem.endswith("_dps"):
            continue
        s = _read_gvas(sav)["properties"]["SaveData"]["value"]
        uid = str(s["PlayerUId"]["value"]).lower()
        info = s["InventoryInfo"]["value"]
        worn = Counter()
        for part in ("WeaponLoadOutContainerId", "PlayerEquipArmorContainerId"):
            worn.update(containers.get(str(_val(info[part]["value"]["ID"])), {}))
        bag = containers.get(str(_val(info["CommonContainerId"]["value"]["ID"])), {})
        party = [{"id": str(_val(p["CharacterID"])), "level": _val(p.get("Level", 1)),
                  "down": not _val(p.get("Hp", 0)), "food": float(_val(p.get("FullStomach", 0)) or 0)}
                 for p in by_container.get(str(_val(s["OtomoCharacterContainerId"]["value"]["ID"])), [])]
        names = s.get("UnlockedRecipeTechnologyNames", {}).get("value", {}).get("values", [])
        players[uid] = {"worn": sorted(worn), "party": party, "tech": sorted(map(str, names)),
                        "tech_points": s.get("TechnologyPoint", {}).get("value", 0),
                        "stat_points": _val(people.get(uid, {}).get("UnusedStatusPoint", 0)),
                        "bag_food": sum(bag.get(k, 0) for k in ("Berries", "Salad", "Baked_Berries"))}
    return {"players": players, "bases": list(bases.values())}


def write(world: dict, save_dir: Path, containers: dict, out: Path) -> None:
    tmp = out.with_suffix(".tmp")
    tmp.write_text(json.dumps(build(world, save_dir, containers), default=str))
    tmp.replace(out)

#!/usr/bin/env python3
import argparse
import json
import zipfile
from collections import Counter
from copy import deepcopy
from pathlib import Path
from lxml import etree

parser = argparse.ArgumentParser()
parser.add_argument("--input", required=True)
parser.add_argument("--out-dir", required=True)
args = parser.parse_args()

input_zip = Path(args.input)
out_dir = Path(args.out_dir)
out_dir.mkdir(parents=True, exist_ok=True)

with zipfile.ZipFile(input_zip) as source:
    candidates = [n for n in source.namelist() if n.lower().endswith(".rws")]
    if not candidates:
        raise RuntimeError("No .rws file in source archive")
    source_name = max(candidates, key=lambda n: source.getinfo(n).file_size)
    xml_bytes = source.read(source_name)

tree = etree.ElementTree(etree.fromstring(
    xml_bytes, etree.XMLParser(huge_tree=True, remove_blank_text=False)
))
root = tree.getroot()
if root.tag != "savegame":
    raise RuntimeError("Unexpected save root: " + root.tag)

def text(el, path):
    node = el.find(path)
    return (node.text or "").strip() if node is not None and node.text else ""

def set_text(el, name, value):
    node = el.find(name)
    if node is None:
        node = etree.SubElement(el, name)
    node.text = str(value)
    return node

def set_null(el, name):
    node = el.find(name)
    if node is None:
        node = etree.SubElement(el, name)
    for child in list(node):
        node.remove(child)
    node.attrib.clear()
    node.set("IsNull", "True")
    node.text = None
    return node

def pawn_name(pawn):
    name = pawn.find("name")
    if name is None:
        return ""
    return " ".join(filter(None, [text(name, "first"), text(name, "nick"), text(name, "last")]))

world_pawns = root.find(".//worldPawns")
if world_pawns is None:
    raise RuntimeError("Could not find worldPawns")

# Build the full Pawn index, including pawns stored inside containers and all
# four world-pawn buckets. These IDs are used to validate social references.
bucket_names = (
    "pawnsForcefullyKeptAsWorldPawns",
    "pawnsAlive",
    "pawnsMothballed",
    "pawnsDead",
)
def all_pawn_records():
    records = list(root.xpath('.//*[@Class="Pawn"]'))
    for bucket_name in bucket_names:
        bucket = world_pawns.find(bucket_name)
        if bucket is not None:
            records.extend(bucket.xpath("./li[id]"))
    unique = []
    seen_objects = set()
    for pawn in records:
        if id(pawn) not in seen_objects:
            seen_objects.add(id(pawn))
            unique.append(pawn)
    return unique

pawns = all_pawn_records()
id_counts = Counter(text(pawn, "id") for pawn in pawns)
if any(not pawn_id for pawn_id in id_counts):
    raise RuntimeError("Pawn record without an ID")
duplicates = {pawn_id: count for pawn_id, count in id_counts.items() if count > 1}
if duplicates:
    raise RuntimeError("Duplicate Pawn IDs: " + repr(duplicates))
pawn_ids = set(id_counts)

# Remove only directRelations entries whose referenced Pawn no longer exists.
relations_before = 0
removed_relations = []
for pawn in pawns:
    owner_id = text(pawn, "id")
    for relation in pawn.xpath("./social/directRelations/li"):
        relations_before += 1
        target = text(relation, "otherPawn")
        relation_def = text(relation, "def")
        if not target.startswith("Thing_"):
            raise RuntimeError(f"Unexpected relation link: owner={owner_id}, target={target!r}")
        target_id = target[len("Thing_"):]
        if target_id not in pawn_ids:
            removed_relations.append({
                "owner_pawn_id": owner_id,
                "relation": relation_def,
                "missing_pawn_id": target_id,
            })
            relation.getparent().remove(relation)

expected_mechanoid_links = {
    ("Human310275", "Thing_Milian_Mechanoid_PawnI4556753"),
    ("Human2489718", "Thing_Wolfein_Mechanoid_DroneArmed4494208"),
    ("Human3412934", "Thing_Wolfein_Mechanoid_DroneArmed4626973"),
    ("Human4268894", "Thing_Wolfein_Mechanoid_DroneArmed4643793"),
}

# Deaths that failed in Pawn.Kill during phase 3 in debugLog.txt.
# Pawns already unspawned are moved to pawnsDead only; active map Pawns also
# receive a Corpse Thing at their current position.
death_targets = [
    {"id": "AEXP_GermanShepherd4373937", "log_name": "AEXP_GermanShepherd4373937", "bucket": "mapPawn"},
    {"id": "Human4529535", "log_name": "Bormar", "bucket": "pawnsMothballed"},
    {"id": "Human2729821", "log_name": "Rysheott", "bucket": "pawnsMothballed"},
    {"id": "LabradorRetriever4632935", "log_name": "LabradorRetriever4632935", "bucket": "mapPawn"},
    {"id": "Human65854", "log_name": "Asdus", "bucket": "pawnsMothballed"},
    {"id": "Human4767068", "log_name": "Rok Kefox", "bucket": "mapPawn"},
]

tick_node = root.find(".//game/tickManager/ticksGame")
if tick_node is None:
    raise RuntimeError("Could not find game tick counter")
current_tick = int(tick_node.text)

pawns_dead = world_pawns.find("pawnsDead")
pawns_mothballed = world_pawns.find("pawnsMothballed")
if pawns_dead is None or pawns_mothballed is None:
    raise RuntimeError("WorldPawn buckets are incomplete")
maps = root.xpath(".//game/maps/li")
if len(maps) != 1:
    raise RuntimeError(f"Expected one active map, found {len(maps)}")
map_things = maps[0].find("things")
if map_things is None:
    raise RuntimeError("Active map has no things list")

corpse_things = root.xpath('.//*[@Class="Corpse"]')
human_corpse_template = next(
    (x for x in corpse_things if text(x, "def") == "Corpse_Human" and text(x, "map") == "0"),
    None,
)
animal_corpse_template = next(
    (x for x in corpse_things if text(x, "def") == "Corpse_Wolf_Timber" and text(x, "map") == "0"),
    None,
)
if human_corpse_template is None or animal_corpse_template is None:
    raise RuntimeError("Could not locate human and animal corpse templates")

all_thing_ids = {x.text.strip() for x in root.xpath(".//id") if x.text and x.text.strip()}
load_ids = [int(x.text.strip()) for x in root.xpath(".//loadID") if x.text and x.text.strip().isdigit()]
next_load_id = max(load_ids or [0]) + 1

def find_world_pawn(pawn_id):
    for bucket_name in bucket_names:
        bucket = world_pawns.find(bucket_name)
        if bucket is not None:
            matches = bucket.xpath(f'./li[id="{pawn_id}"]')
            if matches:
                return bucket_name, matches[0]
    return None, None

def add_rok_missing_torso(pawn_record):
    global next_load_id
    hediffs = pawn_record.find("healthTracker/hediffSet/hediffs")
    if hediffs is None:
        raise RuntimeError("Rok has no health hediff list")
    existing = hediffs.xpath('./li[@Class="Hediff_MissingPart"][def="MissingBodyPart"][part/index="0"]')
    if existing:
        return False
    missing = etree.SubElement(hediffs, "li")
    missing.set("Class", "Hediff_MissingPart")
    for key, value in (
        ("loadID", next_load_id),
        ("ageTicks", 1),
        ("tickAdded", current_tick),
        ("visible", "True"),
        ("severity", "0.5"),
        ("canBeThreateningToPart", "True"),
        ("def", "MissingBodyPart"),
    ):
        etree.SubElement(missing, key).text = str(value)
    next_load_id += 1
    part = etree.SubElement(missing, "part")
    etree.SubElement(part, "body").text = "Human"
    etree.SubElement(part, "index").text = "0"
    etree.SubElement(missing, "combatLogEntry").text = "null"
    etree.SubElement(missing, "abilities").set("IsNull", "True")
    etree.SubElement(missing, "lastInjury").text = "Gunshot"
    return True

def make_corpse(pawn_id, pawn_def, position, rotation):
    is_human = pawn_def == "Human"
    corpse = deepcopy(human_corpse_template if is_human else animal_corpse_template)
    corpse.set("Class", "Corpse")
    corpse_id = f"Corpse_{pawn_def}{pawn_id[len(pawn_def):]}" if pawn_id.startswith(pawn_def) else f"Corpse_{pawn_id}"
    if corpse_id in all_thing_ids:
        corpse_id = f"{corpse_id}_Death{current_tick}"
    all_thing_ids.add(corpse_id)
    set_text(corpse, "def", f"Corpse_{pawn_def}")
    set_text(corpse, "id", corpse_id)
    set_text(corpse, "map", "0")
    set_text(corpse, "pos", position)
    if rotation:
        set_text(corpse, "rot", rotation)
    set_text(corpse, "health", "100" if is_human else "20")
    set_text(corpse, "spawnedTick", current_tick)
    set_text(corpse, "despawnedTick", "-1")
    set_text(corpse, "forbidden", "True")
    set_text(corpse, "rotProg", "0")
    set_text(corpse, "ticksToReset", "2147483647")
    set_text(corpse, "lastKeepDisplayTick", "-9999")
    set_text(corpse, "timeOfDeath", current_tick)
    set_text(corpse, "vanishAfterTimestamp", "-1")
    next_spawn = corpse.find("nextSpawnTimestamp")
    if next_spawn is not None:
        corpse.remove(next_spawn)
    container = corpse.find("innerContainer")
    if container is None:
        container = etree.SubElement(corpse, "innerContainer")
    inner_list = container.find("innerList")
    if inner_list is None:
        inner_list = etree.SubElement(container, "innerList")
    for child in list(inner_list):
        inner_list.remove(child)
    etree.SubElement(inner_list, "li").text = f"Thing_{pawn_id}"
    return corpse

death_results = []
for target in death_targets:
    pawn_id = target["id"]
    map_matches = map_things.xpath(f'./thing[@Class="Pawn"][id="{pawn_id}"]')
    bucket_name, world_match = find_world_pawn(pawn_id)
    found = []
    if map_matches:
        found.append(("mapPawn", map_matches[0]))
    if world_match is not None:
        found.append((bucket_name, world_match))
    if len(found) > 1:
        raise RuntimeError(f"Duplicate target Pawn {pawn_id}")
    if not found:
        already_dead = pawns_dead.xpath(f'./li[id="{pawn_id}"]')
        if already_dead:
            death_results.append({"id": pawn_id, "status": "already_dead"})
            continue
        raise RuntimeError(f"Failed-kill Pawn not found: {pawn_id}")
    source_bucket, pawn = found[0]
    if source_bucket != target["bucket"]:
        raise RuntimeError(f"Unexpected bucket for {pawn_id}: {source_bucket}")
    if target["log_name"] == "Rok Kefox" and pawn_name(pawn) != "Rok Kefox":
        raise RuntimeError("Rok Pawn name does not match the save")
    position = text(pawn, "pos")
    rotation = text(pawn, "rot")
    pawn_def = text(pawn, "def")
    if not pawn_def:
        raise RuntimeError(f"Pawn {pawn_id} has no def")
    if source_bucket == "mapPawn" and (not position or text(pawn, "map") != "0"):
        raise RuntimeError(f"Active map Pawn {pawn_id} has invalid map/position")

    # Preserve the Pawn data, but serialize it as a dead world pawn.
    pawn_dead = deepcopy(pawn)
    pawn_dead.tag = "li"
    pawn_dead.attrib.pop("Class", None)
    set_text(pawn_dead, "map", "-2")
    set_text(pawn_dead, "despawnedTick", current_tick)
    for field in ("tickDelta", "spawnedTick", "beenRevealed"):
        node = pawn_dead.find(field)
        if node is not None:
            pawn_dead.remove(node)
    health = pawn_dead.find("healthTracker")
    if health is None:
        health = etree.SubElement(pawn_dead, "healthTracker")
    health_state = health.find("healthState")
    if health_state is None:
        health_state = etree.Element("healthState")
        health.insert(0, health_state)
    health_state.text = "Dead"
    for field in ("mindState", "jobs", "stances", "pather"):
        set_null(pawn_dead, field)

    torso_missing_added = False
    if pawn_id == "Human4767068":
        # Combat records for Rok repeatedly identify his core torso as hit;
        # the previous save had injury records but no MissingBodyPart record.
        torso_missing_added = add_rok_missing_torso(pawn_dead)

    if source_bucket == "mapPawn":
        map_things.append(make_corpse(pawn_id, pawn_def, position, rotation))
    pawn.getparent().remove(pawn)
    pawns_dead.append(pawn_dead)
    death_results.append({
        "id": pawn_id,
        "log_name": target["log_name"],
        "source_bucket": source_bucket,
        "name_in_save": pawn_name(pawn_dead),
        "pawn_def": pawn_def,
        "map_position": position or None,
        "corpse_created": source_bucket == "mapPawn",
        "torso_missing_part_added": torso_missing_added,
        "health_state": text(pawn_dead, "healthTracker/healthState"),
    })

# Sissy is absent from all Pawn records; do not invent an identity/corpse.
sissy_records = []
for pawn in all_pawn_records():
    if "Sissy" in pawn_name(pawn):
        sissy_records.append({"id": text(pawn, "id"), "name": pawn_name(pawn)})
if sissy_records:
    raise RuntimeError("Unexpected Sissy Pawn record found: " + repr(sissy_records))

# Validate all Pawn IDs after moves and ensure every death target is in pawnsDead.
pawns_after = all_pawn_records()
pawn_id_list = [text(pawn, "id") for pawn in pawns_after]
if len(pawn_id_list) != len(set(pawn_id_list)):
    raise RuntimeError("Duplicate Pawn IDs after death normalization")
pawn_id_set = set(pawn_id_list)

for target in death_targets:
    dead = pawns_dead.xpath(f'./li[id="{target["id"]}"]')
    if len(dead) != 1 or text(dead[0], "healthTracker/healthState") != "Dead":
        raise RuntimeError(f'{target["id"]} is not registered dead')

# All Corpse containers must resolve to a Pawn in pawnsDead.
dead_ids = {text(pawn, "id") for pawn in pawns_dead if text(pawn, "id")}
bad_corpse_refs = []
for corpse in root.xpath('.//*[@Class="Corpse"]'):
    for reference in corpse.xpath("./innerContainer/innerList/li/text()"):
        pawn_id = reference.removeprefix("Thing_")
        if pawn_id not in dead_ids:
            bad_corpse_refs.append((text(corpse, "id"), reference))
if bad_corpse_refs:
    raise RuntimeError("Corpse references without dead Pawn records: " + repr(bad_corpse_refs[:20]))

# Recheck every direct relation after adding the death records.
relations_after = 0
unresolved = []
for pawn in pawns_after:
    owner_id = text(pawn, "id")
    for relation in pawn.xpath("./social/directRelations/li"):
        relations_after += 1
        target_ref = text(relation, "otherPawn")
        if not target_ref.startswith("Thing_") or target_ref[6:] not in pawn_id_set:
            unresolved.append((owner_id, text(relation, "def"), target_ref))
if unresolved:
    raise RuntimeError("Unresolved directRelations remain: " + repr(unresolved[:20]))

found_mechanoid_links = set()
for pawn in pawns_after:
    owner_id = text(pawn, "id")
    for relation in pawn.xpath("./social/directRelations/li"):
        link = (owner_id, text(relation, "otherPawn"))
        if link in expected_mechanoid_links:
            found_mechanoid_links.add(link)
if found_mechanoid_links != expected_mechanoid_links:
    raise RuntimeError("Existing pawn-mechanoid relationships were changed")

save_name = Path(source_name).name.replace(".rws", "_REPAIRED.rws")
out_rws = out_dir / save_name
tree.write(str(out_rws), encoding="UTF-8", xml_declaration=False, pretty_print=False)
etree.parse(str(out_rws), etree.XMLParser(huge_tree=True, recover=False))

out_zip = out_dir / (save_name + ".zip")
with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
    archive.write(out_rws, arcname=save_name)
with zipfile.ZipFile(out_zip) as archive:
    if archive.testzip() is not None:
        raise RuntimeError("Repaired ZIP failed CRC validation")
    etree.fromstring(archive.read(save_name), etree.XMLParser(huge_tree=True, recover=False))

report = {
    "source_archive": input_zip.name,
    "source_save_member": source_name,
    "repaired_save": save_name,
    "game_tick": current_tick,
    "pawn_records": len(pawns_after),
    "unique_pawn_ids": len(pawn_id_set),
    "direct_relations_before": relations_before,
    "removed_unresolved_relations": len(removed_relations),
    "direct_relations_after": relations_after,
    "unresolved_relations_after": len(unresolved),
    "verified_pawn_mechanoid_links_preserved": len(found_mechanoid_links),
    "removed_relations": removed_relations,
    "failed_kill_events_in_log": 7,
    "failed_kill_pawns_normalized": len(death_results),
    "death_results": death_results,
    "sissy": "No Pawn record exists in map or world-pawn buckets; no synthetic pawn/corpse created.",
    "unspawned_world_pawns_not_given_map_corpses": [
        "Human4529535", "Human2729821", "Human65854"
    ],
    "additional_candidate_left_unchanged": {
        "pawn_id": "Kiiro_Race2761164",
        "name": "Siloh Kerli",
        "reason": "One missing right lung is recorded, but there is no failed-kill event for this pawn in debugLog.txt."
    },
    "corpse_count": len(root.xpath('.//*[@Class="Corpse"]')),
    "bad_corpse_references": len(bad_corpse_refs),
    "repaired_rws_bytes": out_rws.stat().st_size,
    "repaired_zip_bytes": out_zip.stat().st_size,
}
(out_dir / "repair-report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps(report, ensure_ascii=False, indent=2))

#!/usr/bin/env python3
import argparse
import json
import zipfile
from collections import Counter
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

# Pawns may be map Things, inside a container (such as a cryptosleep casket),
# or stored in one of the three world-pawn collections.
records = list(root.xpath('.//*[@Class="Pawn"]'))
for bucket in ("pawnsAlive", "pawnsDead", "pawnsMothballed"):
    records.extend(root.xpath(f".//worldPawns/{bucket}/li[id]"))

seen = set()
pawns = []
for pawn in records:
    identity = id(pawn)
    if identity not in seen:
        seen.add(identity)
        pawns.append(pawn)

id_counts = Counter((pawn.findtext("id") or "").strip() for pawn in pawns)
if any(not pawn_id for pawn_id in id_counts):
    raise RuntimeError("Pawn record without an ID")
duplicates = {pawn_id: count for pawn_id, count in id_counts.items() if count > 1}
if duplicates:
    raise RuntimeError("Duplicate Pawn IDs: " + repr(duplicates))
pawn_ids = set(id_counts)

before = 0
removed = []
for pawn in pawns:
    owner_id = (pawn.findtext("id") or "").strip()
    for relation in pawn.xpath("./social/directRelations/li"):
        before += 1
        target = (relation.findtext("otherPawn") or "").strip()
        relation_def = (relation.findtext("def") or "").strip()
        if not target.startswith("Thing_"):
            raise RuntimeError(f"Unexpected relation link: owner={owner_id}, target={target!r}")
        target_id = target[len("Thing_"):]
        if target_id not in pawn_ids:
            removed.append({
                "owner_pawn_id": owner_id,
                "relation": relation_def,
                "missing_pawn_id": target_id,
            })
            relation.getparent().remove(relation)

after = 0
unresolved = []
for pawn in pawns:
    owner_id = (pawn.findtext("id") or "").strip()
    for relation in pawn.xpath("./social/directRelations/li"):
        after += 1
        target = (relation.findtext("otherPawn") or "").strip()
        if not target.startswith("Thing_") or target[len("Thing_"):] not in pawn_ids:
            unresolved.append((owner_id, relation.findtext("def"), target))
if unresolved:
    raise RuntimeError("Unresolved relations remain: " + repr(unresolved))

expected_mechanoid_links = {
    ("Human310275", "Thing_Milian_Mechanoid_PawnI4556753"),
    ("Human2489718", "Thing_Wolfein_Mechanoid_DroneArmed4494208"),
    ("Human3412934", "Thing_Wolfein_Mechanoid_DroneArmed4626973"),
    ("Human4268894", "Thing_Wolfein_Mechanoid_DroneArmed4643793"),
}
found_mechanoid_links = set()
for pawn in pawns:
    owner_id = (pawn.findtext("id") or "").strip()
    for relation in pawn.xpath("./social/directRelations/li"):
        link = (owner_id, (relation.findtext("otherPawn") or "").strip())
        if link in expected_mechanoid_links:
            found_mechanoid_links.add(link)
if found_mechanoid_links != expected_mechanoid_links:
    raise RuntimeError("Expected pawn/mechanoid relations were changed")

save_name = Path(source_name).name.replace(".rws", "_REPAIRED.rws")
out_rws = out_dir / save_name
out_rws.write_bytes(etree.tostring(
    tree, encoding="UTF-8", xml_declaration=False, pretty_print=False
))
# Reparse the written save to validate XML before packaging.
etree.parse(str(out_rws), etree.XMLParser(huge_tree=True, remove_blank_text=False))

out_zip = out_dir / (save_name + ".zip")
with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
    archive.write(out_rws, arcname=save_name)
with zipfile.ZipFile(out_zip) as archive:
    if archive.testzip() is not None:
        raise RuntimeError("Repaired ZIP failed CRC validation")
    etree.fromstring(archive.read(save_name), etree.XMLParser(huge_tree=True))

report = {
    "source_archive": input_zip.name,
    "source_save_member": source_name,
    "repaired_save": save_name,
    "pawn_records": len(pawns),
    "unique_pawn_ids": len(pawn_ids),
    "direct_relations_before": before,
    "removed_unresolved_relations": len(removed),
    "direct_relations_after": after,
    "unresolved_relations_after": len(unresolved),
    "verified_pawn_mechanoid_links_preserved": len(found_mechanoid_links),
    "removed_relations": removed,
    "repaired_rws_bytes": out_rws.stat().st_size,
    "repaired_zip_bytes": out_zip.stat().st_size,
}
(out_dir / "repair-report.json").write_text(
    json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(json.dumps(report, ensure_ascii=False, indent=2))

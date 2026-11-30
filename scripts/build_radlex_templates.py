# /// script
# requires-python = ">=3.11"
# dependencies = ["rdflib"]
# ///
"""Build the ROBOT template table that adds new Anatomic Locations classes to RadLex.

Compares data/body_parts.json with a RadLex.owl file and writes, to --out:

  new-classes.tsv                  ROBOT template: one row per entry RadLex lacks
  already-in-radlex.tsv            combined IDs left out because RadLex has the class
  new-class-ids.tsv                combined ID -> new RID
  review-notes.tsv                 things a reviewer should look at; not ROBOT input

Row 1 of the template is the column name and row 2 the ROBOT template string.
Columns with an empty row 2 are for reviewers; ROBOT ignores them.

Only what belongs to the new class itself is written: names, definition, parent
class, and codes. Containment and part-whole relationships, and every change to
a class RadLex already has, are left for a later table.

Uses the property names RadLex adopted in PR #39: oboInOwl:hasExactSynonym for
synonyms and obo:IAO_0000115 for definitions.

    uv run scripts/build_radlex_templates.py --radlex-owl PATH/RadLex.owl --out radlex-import
"""

import argparse
import collections
import csv
import json
import re
from pathlib import Path

from rdflib import OWL, RDF, RDFS, Graph, Literal, URIRef

RID = "http://www.radlex.org/RID/"
OIO = "http://www.geneontology.org/formats/oboInOwl#"
DEFINITION = "http://purl.obolibrary.org/obo/IAO_0000115"
SYNONYM = OIO + "hasExactSynonym"
ACRONYM = RID + "Acronym"
XREF = RID + "ExternalRefID"
OBSOLETE_ROOT = "RID15849"

# Anatomic Locations code system -> prefix used in RID:ExternalRefID. FMA and UMLS are RadLex's
# existing prefixes; the others are new to RadLex.
XREF_PREFIX = {"FMA": "FMA", "UMLS": "UMLS", "SNOMED": "SNOMEDCT", "TA2": "TA2", "MESH": "MESH"}
# Prefix for the entry's own Anatomic Locations ID, such as ANAT_LOC:RID7651_RID5824.
ANAT_LOC_PREFIX = "ANAT_LOC"

# Parents for new classes that have no unsided entry and whose first ID
# component is not a kind the entry belongs to.
PARENT_OVERRIDES = {
    "RID28591": "RID2471",  # "set of ribs" + level -> rib
    "RID6383_RID9080": "RID32949",  # cranial cavity -> anatomical compartment space
    "RID34530_RID2993": "RID34532",  # interphalangeal joint of great toe -> interphalangeal joint of toe
    "RID6389_RID6434": "RID13853",  # supratentorial brain -> segment of brain
    "RID6381_RID6434": "RID13853",  # infratentorial brain -> segment of brain
    # Left and right halves of a single midline structure: parts of it, not kinds of it
    # (RadLex PR #55 review). These replace the unsided entry as the parent.
    "RID9993_RID5824": "RID13259",  # half of pharyngeal tonsil -> organ region
    "RID9993_RID5825": "RID13259",
    "RID10008_RID5824": "RID13259",  # lingual tonsil -> organ region
    "RID10008_RID5825": "RID13259",
    "RID7565_RID5824": "RID13217",  # retropharyngeal space -> anatomical space
    "RID7565_RID5825": "RID13217",
    "RID7572_RID5824": "RID13217",  # perivertebral space -> anatomical space
    "RID7572_RID5825": "RID13217",
}

# RIDs given out in an earlier draft of the table to entries later found to be in RadLex
# already (the sided posterior compartments of the leg). Never reuse them.
UNUSED_RIDS = {"RID51032", "RID51033", "RID51034", "RID51035"}

TOOTH, DECIDUOUS_TOOTH, PERMANENT_TOOTH = "RID9125", "RID9131", "RID9132"

# Synonyms left out because they are not exact names for the entry (RadLex PR #55 review).
# They should be fixed in data/body_parts.json; once they are, remove them here.
DROPPED_SYNONYMS = {
    "RID2952": "medial tubercle",  # of talus; other bones have one
    "RID3016": "posterior tibiotalar ligament",  # entry is the deep one
    "RID3167": "abductor digiti minimi muscle",  # of foot; the hand has one
    "RID9993": "pharyngeal tonsil",  # entry is half of it
    "RID9853": "depressor labii inferior muscle",  # misspelling of inferioris
}
# Tooth numbers such as "tooth 8" and "ADA 8" are left out until RadLex can record the
# numbering system with each one (RadLex issue #59): the same number names a different
# tooth in the ISO 3950 (FDI) system.
TOOTH_NUMBER_RE = re.compile(r"(tooth|ADA) (\d{1,2}|[A-T])")

# Combined IDs kept out of the table until a question about them is settled.
P3_QUESTION = (
    "RadLex puts the {side} lateral occipital artery under P3 segment and gives P3 the synonym "
    "arteria occipitalis lateralis; Anatomic Locations lists both. Same structure or not?"
)
HELD_BACK = {
    "RID818_RID5824": ("RID44763", P3_QUESTION.format(side="left")),
    "RID818_RID5825": ("RID44762", P3_QUESTION.format(side="right")),
}

# FMA codes Anatomic Locations lacks, found in review of the table and checked against
# FMA 5.1.0. To be added to the data file itself in its next release.
EXTRA_FMA = {
    "RID3015_RID5824": "44069", "RID3015_RID5825": "44068",  # anterior tibiotalar ligament
    "RID3020_RID5824": "44073", "RID3020_RID5825": "44072",  # tibionavicular ligament
    "RID3018_RID5824": "44075", "RID3018_RID5825": "44074",  # tibiocalcaneal ligament
    "RID2934_RID5824": "45176", "RID2934_RID5825": "45175",  # deep posterior compartment of leg
    "RID2933_RID5824": "45182", "RID2933_RID5825": "45180",  # superficial posterior compartment of leg
    "RID6389_RID6434": "322211",  # supratentorial brain
    "RID6381_RID6434": "322212",  # infratentorial brain
    "RID50392_RID6183": "13896", "RID50392_RID6184": "13897", "RID50392_RID6185": "13898",  # C3/C4 to C5/C6 disks
    "RID50392_RID6186": "13899", "RID50392_RID6187": "13900",  # C6/C7 and C7/T1 disks
    "RID28830_RID6202": "16033", "RID28830_RID6203": "16034", "RID28830_RID6204": "16035",  # L1/L2 to L3/L4 disks
    "RID28830_RID6205": "16036", "RID28830_RID6206": "16037",  # L4/L5 and L5/S1 disks
}  # fmt: skip

ACRONYM_RE = re.compile(r"[A-Z0-9][A-Z0-9/\-]{1,6}")


def head_noun(label):
    """The noun a label is about: "proximal phalanx of great toe" -> "phalanx"."""
    return label.split(" of ")[0].split()[-1].lower() if label else ""


def norm(text):
    return re.sub(r"\s+", " ", text.strip().lower())


def load_radlex(path):
    graph = Graph()
    graph.parse(path, format="xml")
    classes = {}
    for cls in graph.subjects(RDF.type, OWL.Class):
        if not isinstance(cls, URIRef) or not str(cls).startswith(RID):
            continue
        entry = {"ann": collections.defaultdict(list), "parents": []}
        for pred, obj in graph.predicate_objects(cls):
            if pred == RDFS.subClassOf:
                if isinstance(obj, URIRef):
                    entry["parents"].append(str(obj).removeprefix(RID))
            elif isinstance(obj, Literal):
                entry["ann"][str(pred)].append((str(obj), obj.language))
        classes[str(cls).removeprefix(RID)] = entry
    return classes


class Builder:
    def __init__(self, data, radlex, first_rid, version, source):
        self.entries = {e["radlexId"]: e for e in data["bodyParts"]}
        self.radlex = radlex
        self.version = version
        self.source = source
        self.notes = []
        self.obsolete = {r for r in radlex if OBSOLETE_ROOT in self.ancestors(r)}
        self.existing = []  # rows of already-in-radlex.tsv
        self.alias = self.find_aliases()
        self.new_ids = {}
        number = first_rid
        for entry_id in self.entries:
            if entry_id not in radlex and entry_id not in self.alias and entry_id not in HELD_BACK:
                while f"RID{number}" in radlex or f"RID{number}" in UNUSED_RIDS:
                    number += 1
                self.new_ids[entry_id] = f"RID{number}"
                number += 1

    def ancestors(self, rid, seen=None):
        seen = set() if seen is None else seen
        for parent in self.radlex.get(rid, {}).get("parents", []):
            if parent not in seen:
                seen.add(parent)
                self.ancestors(parent, seen)
        return seen

    def en_label(self, rid):
        labels = [v for v, lang in self.radlex.get(rid, {}).get("ann", {}).get(str(RDFS.label), []) if lang == "en"]
        return labels[0] if labels else ""

    def find_aliases(self):
        """Combined IDs that are already a live RadLex class under another RID.

        Found by a shared name, then by a shared FMA code.
        """
        by_name, by_fma = collections.defaultdict(set), collections.defaultdict(set)
        for rid, entry in self.radlex.items():
            if rid in self.obsolete or rid in self.entries:
                continue
            for prop in (str(RDFS.label), SYNONYM):
                for value, lang in entry["ann"].get(prop, []):
                    if lang in ("en", None):
                        by_name[norm(value)].add(rid)
            for value, _ in entry["ann"].get(XREF, []):
                if value.startswith("FMA:"):
                    by_fma[value.removeprefix("FMA:")].add(rid)
        alias = {}
        for entry_id, entry in self.entries.items():
            if entry_id in self.radlex:
                continue
            names = [entry["description"], *entry.get("synonyms", [])]
            fma = [c["code"] for c in entry.get("codes", []) if c["system"] == "FMA"]
            if entry_id in EXTRA_FMA:
                fma.append(EXTRA_FMA[entry_id])
            if entry_id in HELD_BACK:
                self.record_existing(entry_id, entry, HELD_BACK[entry_id][0], "held back: " + HELD_BACK[entry_id][1])
                continue
            for basis, hits in (
                ("same name", {rid for name in names for rid in by_name.get(norm(name), ())}),
                ("same FMA code", {rid for code in fma for rid in by_fma.get(code, ())}),
            ):
                if len(hits) == 1:
                    alias[entry_id] = hits.pop()
                    self.record_existing(entry_id, entry, alias[entry_id], basis)
                    break
                if hits:
                    self.note(entry_id, "", "ambiguous-match", f"{basis} as several RadLex classes: {sorted(hits)}")
        return alias

    def record_existing(self, entry_id, entry, rid, basis):
        codes = lambda values: "|".join(sorted(v for v in values if v.startswith("FMA:")))
        unsided = entry.get("unsidedId", "")
        self.existing.append({
            "Anatomic Locations ID": entry_id,
            "Anatomic Locations label": entry["description"],
            "Anatomic Locations FMA code": codes(f"FMA:{c['code']}" for c in entry.get("codes", []) if c["system"] == "FMA"),
            "RadLex ID": rid,
            "RadLex label": self.en_label(rid),
            "RadLex FMA code": codes(v for v, _ in self.radlex[rid]["ann"].get(XREF, [])),
            "RadLex parent": "|".join(f"{p} ({self.en_label(p)})" for p in self.radlex[rid]["parents"]),
            "Under the same unsided class": ("yes" if unsided in self.ancestors(rid) else "no") if unsided else "",
            "Basis": basis,
        })  # fmt: skip

    def note(self, entry_id, rid, kind, text):
        self.notes.append({"Anatomic Locations ID": entry_id, "RadLex ID": rid, "Kind": kind, "Note": text})

    def rid(self, entry_id):
        if entry_id in self.radlex:
            return entry_id
        return self.alias.get(entry_id) or self.new_ids[entry_id]

    def names(self, entry_id, entry):
        synonyms, acronyms = [], []
        dropped = DROPPED_SYNONYMS.get(entry_id.split("_")[0])
        for name in entry.get("synonyms", []):
            if dropped and "_" in entry_id and name in (f"left {dropped}", f"right {dropped}"):
                continue
            if TOOTH_NUMBER_RE.fullmatch(name):
                continue
            (acronyms if ACRONYM_RE.fullmatch(name) else synonyms).append(name)
        return synonyms, acronyms

    def codes(self, entry):
        out = collections.defaultdict(list)
        skipped = 0
        for code in entry.get("codes", []):
            if not re.fullmatch(r"[A-Za-z0-9]+", code["code"]):
                skipped += 1  # a SNOMED CT laterality expression, not a code
                continue
            out[code["system"]].append(code["code"])
        return out, skipped

    def new_parent(self, entry_id, entry):
        parts = entry_id.split("_")
        override = PARENT_OVERRIDES.get(entry_id)
        if not override and "unsidedId" in entry:
            return [self.rid(entry["unsidedId"])], "unsided entry"
        override = override or PARENT_OVERRIDES.get(parts[0])
        if override:
            self.note(entry_id, self.new_ids[entry_id], "parent-chosen-by-hand",
                      f"parent set to {override} ({self.en_label(override)})")  # fmt: skip
            return [override], "chosen by hand"
        # The parent is the part of the combined ID that names the same kind of
        # thing as the entry: "first metatarsal" is a metatarsal, not a great toe.
        # Matched on the head noun, never on position. Several parts can match:
        # a deciduous incisor is both an incisor tooth and a deciduous tooth.
        head = head_noun(entry["description"])
        same_kind = [p for p in parts if "RID3" in self.ancestors(p) and head_noun(self.en_label(p)) == head]
        if not same_kind:
            names = ", ".join(f"{p} ({self.en_label(p)})" for p in parts)
            raise ValueError(f"no parent for {entry_id} {entry['description']!r} among {names}; "
                             "add it to PARENT_OVERRIDES")  # fmt: skip
        # A tooth not marked deciduous is a permanent tooth.
        if DECIDUOUS_TOOTH not in same_kind and any(TOOTH in self.ancestors(p) for p in same_kind):
            same_kind.append(PERMANENT_TOOTH)
        return same_kind, "same kind of structure"

    def build(self):
        rows = []
        skipped_expressions = 0
        for entry_id, rid in self.new_ids.items():
            entry = self.entries[entry_id]
            synonyms, acronyms = self.names(entry_id, entry)
            codes, skipped = self.codes(entry)
            skipped_expressions += skipped
            parents, why = self.new_parent(entry_id, entry)
            xrefs = [f"{ANAT_LOC_PREFIX}:{entry_id}"]
            if entry_id in EXTRA_FMA:
                if "FMA" in codes:
                    raise ValueError(f"{entry_id} now has an FMA code in the data file; remove it from EXTRA_FMA")
                codes = {"FMA": [EXTRA_FMA[entry_id]], **codes}
            for system, values in codes.items():
                xrefs += [f"{XREF_PREFIX[system]}:{v}" for v in values]
            rows.append({
                "ID": f"RID:{rid}",
                "Anatomic Locations ID": entry_id,
                "Label": entry["description"],
                "RadLexID": rid,
                "Parent": "|".join(f"RID:{p}" for p in parents),
                "Parent label": f"{'|'.join(self.label_of_rid(p) for p in parents)} [{why}]",
                "Synonyms": "|".join(synonyms),
                "Acronyms": "|".join(acronyms),
                "Definition": entry.get("definition", ""),
                "Codes": "|".join(xrefs),
                "Version": f"{self.version} new",
                "Source": self.source,
            })  # fmt: skip
        if skipped_expressions:
            self.note(
                "", "", "summary", f"{skipped_expressions} SNOMED CT laterality expressions not exported as codes"
            )
        return rows

    def label_of_rid(self, rid):
        if rid in self.radlex:
            return self.en_label(rid)
        for entry_id, new in self.new_ids.items():
            if new == rid:
                return self.entries[entry_id]["description"]
        return ""


COLUMNS = [
    ("ID", "ID"), ("Anatomic Locations ID", ""),
    ("Label", "AL rdfs:label@en"),
    ("RadLexID", "AL RID:RadLexID@en"),
    ("Parent", "SC % SPLIT=|"), ("Parent label", ""),
    ("Synonyms", "AL oboInOwl:hasExactSynonym@en SPLIT=|"),
    ("Acronyms", "AL RID:Acronym@en SPLIT=|"),
    ("Definition", "A obo:IAO_0000115"),
    ("Codes", "A RID:ExternalRefID SPLIT=|"),
    ("Version", "A RID:Radlex_version_of_class_change"),
    ("Source", "A RID:Source"),
]  # fmt: skip


def write_template(path, columns, rows):
    for row in rows:
        for value in row.values():
            if "\t" in value:
                raise ValueError(f"tab in {row['ID']}: {value!r}")
    with open(path, "w", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow([name for name, _ in columns])
        writer.writerow([template for _, template in columns])
        for row in rows:
            writer.writerow([row.get(name, "") for name, _ in columns])


def main():
    parser = argparse.ArgumentParser(description="Build ROBOT template tables from Anatomic Locations")
    parser.add_argument("--data", default="data/body_parts.json")
    parser.add_argument("--radlex-owl", required=True)
    parser.add_argument("--out", default="radlex-import")
    parser.add_argument("--first-rid", type=int, default=51000, help="number of the first new RID")
    parser.add_argument("--radlex-version", default="4.4", help="release that introduces the new classes")
    args = parser.parse_args()

    data = json.loads(Path(args.data).read_text())
    builder = Builder(data, load_radlex(args.radlex_owl), args.first_rid, args.radlex_version,
                      f"Anatomic Locations Index {data['$version']}")  # fmt: skip
    rows = builder.build()
    for entry in data["bodyParts"]:
        if any("|" in name for name in [entry["description"], *entry.get("synonyms", [])]):
            raise ValueError(f"'|' in a name of {entry['radlexId']}; it is the list separator")

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    write_template(out / "new-classes.tsv", COLUMNS, rows)
    with open(out / "new-class-ids.tsv", "w", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(["Anatomic Locations ID", "Provisional RID", "Label"])
        for entry_id, rid in builder.new_ids.items():
            writer.writerow([entry_id, rid, builder.entries[entry_id]["description"]])
    with open(out / "already-in-radlex.tsv", "w", newline="") as handle:
        writer = csv.DictWriter(handle, list(builder.existing[0]), delimiter="\t", lineterminator="\n")
        writer.writeheader()
        writer.writerows(builder.existing)
    with open(out / "review-notes.tsv", "w", newline="") as handle:
        writer = csv.DictWriter(
            handle, ["Kind", "Anatomic Locations ID", "RadLex ID", "Note"], delimiter="\t", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(sorted(builder.notes, key=lambda n: n["Kind"]))

    def count(rows, column):
        return sum(len(r[column].split("|")) for r in rows if r.get(column))

    print(f"Anatomic Locations {data['$version']}: {len(builder.entries)} entries")
    print(
        f"  existing RadLex classes: {len(builder.entries) - len(builder.new_ids) - len(HELD_BACK)} "
        f"({len(builder.alias)} under another RID); held back: {len(HELD_BACK)}"
    )
    print(
        f"  new classes: {len(builder.new_ids)}, RID{args.first_rid} to {max(builder.new_ids.values(), key=lambda r: int(r[3:]))}"
    )
    print(f"new-classes.tsv: {len(rows)} rows")
    for name, template in COLUMNS[1:]:
        if template and count(rows, name):
            print(f"  {name}: {count(rows, name)}")
    print("already in RadLex:", dict(collections.Counter(r["Basis"].split(":")[0] for r in builder.existing)))
    unused = set(EXTRA_FMA) - set(builder.new_ids) - set(builder.alias)
    if unused:
        raise ValueError(f"EXTRA_FMA entries that are not new classes: {sorted(unused)}")
    print("notes:", dict(collections.Counter(n["Kind"] for n in builder.notes)))


if __name__ == "__main__":
    main()

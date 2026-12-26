#!/usr/bin/env python3
"""Extract the OCPI data model (objects, fields, types, cardinality, enum
values) from the specification sources into model/ocpi-<version>.json.

    tools/fetch_spec.sh            # puts the spec sources in spec-src/
    tools/extract_model.py         # writes model/*.json
    tools/gen.py                   # writes gen/*.am and the C tables

Only the facts needed to check messages are kept: property names, their
type, length and cardinality, and enum values. No description text.

Each version's model: {"objects": {Name: [[field, type, card], ...]},
"enums": {Name: [values]}} where type is "string:N", "cistring:N", "url",
"datetime", "number", "int", "boolean", "decimal", or the name of an
object or enum (resolved by gen.py), and card is "1", "?", "*" or "+".
"""
import json, os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "spec-src")
OUT = os.path.join(ROOT, "model")

FILES_ADOC = ["types", "version_information_endpoint", "credentials", "mod_locations",
              "mod_sessions", "mod_cdrs", "mod_tariffs", "mod_tokens", "mod_commands",
              "mod_charging_profiles"]
FILES_MD = ["types", "version_information_endpoint", "credentials", "mod_locations",
            "mod_sessions", "mod_cdrs", "mod_tariffs", "mod_tokens", "mod_commands"]


def clean_type(cell):
    """'<<x,CiString>>(36)' -> ('CiString', 36); '[CiString](types.md#..)(36)' too."""
    cell = cell.strip().strip("*_ ")
    m = re.search(r"<<[^,>]*,\s*([^>]+?)\s*>>\s*(\((\d+)\))?", cell)
    if m:
        return m.group(1).strip("_* "), int(m.group(3)) if m.group(3) else None
    m = re.search(r"\[([^\]]+)\]\([^)]*\)\s*(\((\d+)\))?", cell)
    if m:
        return m.group(1).strip("_* "), int(m.group(3)) if m.group(3) else None
    m = re.match(r"([A-Za-z][A-Za-z0-9 _]*?)\s*(\((\d+)\))?\s*$", cell)
    if m:
        return m.group(1).strip("_* "), int(m.group(3)) if m.group(3) else None
    return cell, None


BASE = {"cistring": "cistring", "string": "string", "url": "url", "datetime": "datetime",
        "number": "number", "decimal": "number", "int": "int", "integer": "int",
        "boolean": "boolean", "bool": "boolean"}


def norm_type(name, length):
    key = name.lower().replace(" ", "")
    if key in BASE:
        t = BASE[key]
        if t in ("string", "cistring") and length:
            return "%s:%d" % (t, length)
        return t
    return name.replace(" ", "")


def norm_card(c):
    c = c.strip().strip("` ")
    if re.match(r"^\*\*[^*]+\*\*$", c):
        c = c[2:-2]
    if c in ("1", "?", "*", "+"):
        return c
    if c.startswith("1") and "*" in c:
        return "+"
    if c.startswith("0") and "*" in c:
        return "*"
    if c.startswith("0"):
        return "?"
    return "1"


def section_name(title):
    """'==== _Location_ Object' / '==== Capability _enum_' -> (name, kind)."""
    t = re.sub(r"[*_`]", "", title).strip()
    t = re.sub(r"^\d+(\.\d+)*\s+", "", t)
    kind = None
    low = t.lower()
    for k in ("object", "class", "openenum", "enum", "type"):
        if low.endswith(" " + k):
            kind = "openenum" if k == "openenum" else k
            t = t[: -len(k) - 1].strip()
            break
    return t.replace(" ", ""), kind


def parse_adoc(text, model):
    lines = text.splitlines()
    name, kind = None, None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if re.match(r"^={2,5} ", ln):
            name, kind = section_name(ln.lstrip("= "))
        if ln.strip() == "|===" and name and kind:
            j = i + 1
            rows = []
            cur = None
            while j < len(lines) and lines[j].strip() != "|===":
                l2 = lines[j]
                if l2.startswith("|"):
                    if cur is not None:
                        rows.append(cur)
                    cur = l2
                elif cur is not None:
                    cur += " " + l2
                j += 1
            if cur is not None:
                rows.append(cur)
            add_rows(model, name, kind, rows, "|")
            name, kind = None, None
            i = j
        i += 1


def parse_md(text, model):
    lines = text.splitlines()
    name, kind = None, None
    i = 0
    while i < len(lines):
        ln = lines[i]
        if re.match(r"^#{2,5} ", ln):
            name, kind = section_name(ln.lstrip("# "))
        if ln.startswith("|") and name and kind and i + 1 < len(lines) and re.match(r"^\|[-\s|:]+\|\s*$", lines[i + 1]):
            rows = [ln]
            j = i + 2
            while j < len(lines) and lines[j].startswith("|"):
                rows.append(lines[j])
                j += 1
            add_rows(model, name, kind, rows, "|")
            name, kind = None, None
            i = j
            continue
        i += 1


def cells(row):
    parts = [p.strip() for p in row.strip().strip("|").split("|")]
    return parts


def add_rows(model, name, kind, rows, sep):
    if not rows:
        return
    head = [c.lower() for c in cells(rows[0])]
    body = rows[1:]
    if head and head[0] in ("value",) and kind in ("enum", "openenum", "type"):
        vals = []
        for r in body:
            c = cells(r)
            if c and re.match(r"^[A-Z0-9_]+$", c[0].strip("*` ")):
                vals.append(c[0].strip("*` "))
        if vals:
            model["enums"][name] = vals
            if kind == "openenum":
                model.setdefault("open_enums", []).append(name)
        return
    if head and head[0] in ("property", "field name", "name") and len(head) >= 3:
        fields = []
        for r in body:
            c = cells(r)
            if len(c) < 3:
                continue
            fname = c[0].strip("*` ")
            if not re.match(r"^[a-z][a-z0-9_]*$", fname):
                continue
            tname, length = clean_type(c[1])
            fields.append([fname, norm_type(tname, length), norm_card(c[2])])
        if fields:
            model["objects"][name] = fields


def main():
    os.makedirs(OUT, exist_ok=True)
    for v, d, fmt in (("2.1.1", "211", "md"), ("2.2.1", "221", "adoc"), ("2.3.0", "230", "adoc")):
        model = {"version": v, "objects": {}, "enums": {}}
        files = FILES_MD if fmt == "md" else FILES_ADOC
        for f in files:
            p = os.path.join(SRC, d, f + (".md" if fmt == "md" else ".asciidoc"))
            if not os.path.exists(p):
                print("missing", p, file=sys.stderr)
                continue
            text = open(p, encoding="utf-8").read()
            (parse_md if fmt == "md" else parse_adoc)(text, model)
        with open(os.path.join(OUT, "ocpi-%s.json" % v), "w", encoding="utf-8") as fh:
            json.dump(model, fh, indent=1, sort_keys=True)
            fh.write("\n")
        print(v, len(model["objects"]), "objects", len(model["enums"]), "enums")


main()

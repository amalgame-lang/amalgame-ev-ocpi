#!/usr/bin/env python3
"""Generate the OCPI model code from model/ocpi-<version>.json.

Outputs:
  runtime/Amalgame_Ev_Ocpi_Model.h   the three models as compact JSON
                                     strings, read by OcpiValidator
  gen/model.am                       one typed class per OCPI object
                                     (the 2.2.1 / 2.3.0 shape, union of
                                     both versions)
  amalgame.toml                      the [stdlib] class list between the
                                     BEGIN / END GENERATED markers

model/*.json is produced by tools/extract_model.py from the specification
text (see SPEC.md). Run from the repository root: python3 tools/gen.py
"""

import hashlib
import json
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSIONS = ["2.1.1", "2.2.1", "2.3.0"]


def load(v):
    with open(os.path.join(ROOT, "model", "ocpi-%s.json" % v), encoding="utf-8") as f:
        return json.load(f)


def compact(m):
    return {"o": m["objects"], "e": m["enums"], "x": sorted(m.get("open_enums", []))}


def c_string_chunks(text, width=100):
    esc = text.replace("\\", "\\\\").replace('"', '\\"')
    out = []
    i = 0
    while i < len(esc):
        j = min(i + width, len(esc))
        while j < len(esc) and esc[j - 1] == "\\":
            j += 1
        out.append('    "' + esc[i:j] + '"')
        i = j
    return out


def pascal(name):
    return "".join(p[:1].upper() + p[1:] for p in re.split(r"[_\s]+", name) if p)


SCALAR = {"int": "int", "number": "float", "boolean": "bool"}


def field_kind(t, objects):
    base = t.split(":")[0]
    if base in objects:
        return "object", base
    if base in SCALAR:
        return SCALAR[base], base
    return "string", base


def merged_objects(m221, m230):
    """2.2.1 objects and fields (the stored shape), plus the objects and
    fields 2.3.0 adds (marked "2.3.0 only"). Where 2.3.0 changed a field
    (Price, Tariff.min_price) the 2.2.1 form is kept: OcpiValidator.Project
    converts it for 2.3.0 parties."""
    objs = {}
    for name, fields in m221["objects"].items():
        objs[name] = [list(f) + [""] for f in fields]
    for name, fields in m230["objects"].items():
        cur = objs.setdefault(name, [])
        for f in fields:
            if not any(g[0] == f[0] for g in cur):
                cur.append(list(f) + ["2.3.0"])
    return objs


def order(objs):
    seen, out = set(), []

    def visit(n):
        if n in seen:
            return
        seen.add(n)
        for f in objs[n]:
            b = f[1].split(":")[0]
            if b in objs and b != n:
                visit(b)
        out.append(n)

    for n in sorted(objs):
        visit(n)
    return out


def emit_class(name, fields, objects, out):
    cls = "Ocpi" + name
    out.append("// %s (OCPI 2.2.1, with the fields 2.3.0 adds)" % name)
    out.append("public class %s {" % cls)
    out.append("    public Raw: JsonValue")
    out.append("")
    out.append("    public %s() { this.Raw = OcpiJson.NewObject() }" % cls)
    out.append("    public static %s Of(JsonValue j) {" % cls)
    out.append("        let m = new %s()" % cls)
    out.append("        if (j != null) { m.Raw = j }")
    out.append("        return m")
    out.append("    }")
    out.append("    public static %s Parse(string text) { return %s.Of(OcpiJson.Parse(text)) }" % (cls, cls))
    out.append("    public string ToJson() { return Json.Encode(this.Raw) }")
    used = {"Raw", "Of", "Parse", "ToJson"}
    for fname, ftype, card, only in fields:
        kind, base = field_kind(ftype, objects)
        p = pascal(fname)
        if p in used:
            p = p + "Field"
        used.add(p)
        note = {"1": "required", "?": "optional", "*": "list", "+": "list, at least one"}[card]
        if ftype.split(":")[0] != base or ":" in ftype:
            note += ", " + ftype.replace(":", " max ")
        else:
            note += ", " + ftype
        if only:
            note += ", %s only" % only
        out.append("")
        out.append("    // %s — %s" % (fname, note))
        out.append('    public bool Has%s() { return this.Raw.Has("%s") }' % (p, fname))
        if card in ("*", "+"):
            out.append('    public int %sCount() { return OcpiJson.Count(this.Raw, "%s") }' % (p, fname))
            if kind == "object":
                ocls = "Ocpi" + base
                out.append('    public %s %sAt(int i) { return %s.Of(OcpiJson.At(this.Raw, "%s", i)) }' % (ocls, p, ocls, fname))
                out.append('    public %s Add%s(%s v) { OcpiJson.Add(this.Raw, "%s", v.Raw); return this }' % (cls, p, ocls, fname))
            elif kind == "string":
                out.append('    public string %sAt(int i) { return OcpiJson.StrAt(this.Raw, "%s", i) }' % (p, fname))
                out.append('    public %s Add%s(string v) { OcpiJson.AddStr(this.Raw, "%s", v); return this }' % (cls, p, fname))
            elif kind == "int":
                out.append('    public int %sAt(int i) { return OcpiJson.IntAt(this.Raw, "%s", i) }' % (p, fname))
                out.append('    public %s Add%s(int v) { OcpiJson.AddInt(this.Raw, "%s", v); return this }' % (cls, p, fname))
            elif kind == "float":
                out.append('    public float %sAt(int i) { return OcpiJson.NumAt(this.Raw, "%s", i) }' % (p, fname))
                out.append('    public %s Add%s(float v) { OcpiJson.AddNum(this.Raw, "%s", v); return this }' % (cls, p, fname))
            else:
                out.append('    public bool %sAt(int i) { return OcpiJson.BoolAt(this.Raw, "%s", i) }' % (p, fname))
                out.append('    public %s Add%s(bool v) { OcpiJson.AddBool(this.Raw, "%s", v); return this }' % (cls, p, fname))
            if kind == "object":
                out.append('    public %s Clear%s() { OcpiJson.Put(this.Raw, "%s", OcpiJson.NewArray()); return this }' % (cls, p, fname))
            continue
        if kind == "object":
            ocls = "Ocpi" + base
            out.append('    public %s %s() { return %s.Of(OcpiJson.Obj(this.Raw, "%s")) }' % (ocls, p, ocls, fname))
            out.append('    public %s Set%s(%s v) { OcpiJson.Put(this.Raw, "%s", v.Raw); return this }' % (cls, p, ocls, fname))
        elif kind == "string":
            out.append('    public string %s() { return OcpiJson.Str(this.Raw, "%s") }' % (p, fname))
            out.append('    public %s Set%s(string v) { OcpiJson.PutStr(this.Raw, "%s", v); return this }' % (cls, p, fname))
        elif kind == "int":
            out.append('    public int %s() { return OcpiJson.Int(this.Raw, "%s") }' % (p, fname))
            out.append('    public %s Set%s(int v) { OcpiJson.PutInt(this.Raw, "%s", v); return this }' % (cls, p, fname))
        elif kind == "float":
            out.append('    public float %s() { return OcpiJson.Num(this.Raw, "%s") }' % (p, fname))
            out.append('    public %s Set%s(float v) { OcpiJson.PutNum(this.Raw, "%s", v); return this }' % (cls, p, fname))
        else:
            out.append('    public bool %s() { return OcpiJson.Bool(this.Raw, "%s") }' % (p, fname))
            out.append('    public %s Set%s(bool v) { OcpiJson.PutBool(this.Raw, "%s", v); return this }' % (cls, p, fname))
    out.append("}")
    out.append("")


def main():
    models = {v: load(v) for v in VERSIONS}
    digest = hashlib.sha256()
    for v in VERSIONS:
        digest.update(json.dumps(models[v], sort_keys=True).encode())

    # 1. C header with the models
    h = ["/* GENERATED by tools/gen.py — do not edit.",
         " * OCPI data model (objects, field types, lengths, cardinality, enum values)",
         " * extracted from the OCPI specification text by tools/extract_model.py.",
         " * Facts only, no specification prose; see SPEC.md for the source and licence.",
         " * model sha256 %s" % digest.hexdigest(),
         " */",
         "#ifndef AMALGAME_EV_OCPI_MODEL_H",
         "#define AMALGAME_EV_OCPI_MODEL_H",
         ""]
    for v in VERSIONS:
        text = json.dumps(compact(models[v]), sort_keys=True, separators=(",", ":"))
        h.append("static const char amocpi_model_v%s[] =" % v.replace(".", ""))
        h.extend(c_string_chunks(text))
        h[-1] += ";"
        h.append("")
    h.append("static inline const char* amocpi_model_text(int64_t key) {")
    h.append("    switch (key) {")
    for i, v in enumerate(VERSIONS):
        h.append("    case %d: return amocpi_model_v%s;" % (i, v.replace(".", "")))
    h.append("    }")
    h.append('    return "{}";')
    h.append("}")
    h.append("")
    h.append("#endif")
    with open(os.path.join(ROOT, "runtime", "Amalgame_Ev_Ocpi_Model.h"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(h) + "\n")

    # 2. typed classes
    objs = merged_objects(models["2.2.1"], models["2.3.0"])
    names = order(objs)
    out = ["// GENERATED by tools/gen.py from the OCPI 2.2.1 and 2.3.0 data model — do not edit.",
           "// One class per OCPI object, in the 2.2.1 shape plus the fields 2.3.0",
           "// adds (marked \"2.3.0 only\", dropped when talking 2.2.1; prices are",
           "// converted for 2.3.0 by OcpiValidator.Project).",
           "// Getters read the JSON object (Raw), setters write it. OCPI 2.1.1",
           "// objects are converted to and from this shape by Ocpi211.",
           "",
           "namespace Amalgame.Ev.Ocpi",
           "",
           "import Amalgame.Formats.Json",
           ""]
    for n in names:
        emit_class(n, objs[n], objs, out)
    os.makedirs(os.path.join(ROOT, "gen"), exist_ok=True)
    with open(os.path.join(ROOT, "gen", "model.am"), "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(out))

    # 3. class list in amalgame.toml
    p = os.path.join(ROOT, "amalgame.toml")
    with open(p, encoding="utf-8") as f:
        toml = f.read()
    begin = "    # BEGIN GENERATED CLASSES (tools/gen.py)\n"
    end = "    # END GENERATED CLASSES\n"
    a, b = toml.index(begin) + len(begin), toml.index(end)
    toml = toml[:a] + "".join('    "Ocpi%s",\n' % n for n in names) + toml[b:]
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(toml)
    print("classes", len(names), "model sha256", digest.hexdigest()[:16])


main()

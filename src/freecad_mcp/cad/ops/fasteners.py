"""Standard fasteners from the Fasteners add-on: browse the catalog, and make sized parts.

The catalog is a tree: standard (``ISO``) / category (``Hex head``) / part (``ISO 4017``) /
size (``M8``) / length. A fastener becomes a small part file next to the assembly, one per
size, so an assembly, its bill of materials and its drawings treat it like any other part.
"""

from __future__ import annotations

import os
import re
import tempfile

from ...util.result import ToolError
from ..session import PART, TYPE_KEY, app
from ..window import provide
from . import documents
from .addins import require_addon

ADDON = "fasteners"
FOLDER = "Fasteners"
_MAX_LISTED = 40


def _commands():
    return require_addon(ADDON, "FastenersCmd", "Standard fasteners")


def _key(text) -> str:
    return re.sub(r"[^a-z0-9#/.]", "", str(text).lower())


def _natural(text) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", str(text))]


def _listing(names) -> str:
    names = sorted(dict.fromkeys(names), key=lambda n: _natural(str(n).strip("()")))
    more = f", ... ({len(names)} in all)" if len(names) > _MAX_LISTED else ""
    return ", ".join(names[:_MAX_LISTED]) + more


def _catalog() -> list[dict]:
    """Every fastener type: standard, category, short name and description."""
    module = _commands()
    out = []
    for kind, row in module.FSScrewCommandTable.items():
        standard = module.FSGetStandardFromType(kind)
        number = kind[len(standard) :].lstrip("-") if kind.startswith(standard) else kind
        name = f"{standard} {number}" if kind.startswith(standard) else kind
        out.append(
            {
                "type": kind,
                "standard": "Other" if standard == "other" else standard,
                "category": str(row[module.CMD_GROUP]),
                "name": name,
                "title": str(row[module.CMD_HELP]),
            }
        )
    return out


def _pick(wanted: str, items: list[dict], keys, label, what: str, where: str = "") -> dict:
    """The one item whose keys equal ``wanted``, else the one whose keys contain it."""
    key = _key(wanted)
    for matches in (lambda k: k == key, lambda k: key in k):
        found = [i for i in items if key and any(matches(_key(k)) for k in keys(i))]
        if len(found) == 1:
            return found[0]
        if found:
            raise ToolError(
                "FASTENER_AMBIGUOUS",
                f"{what.capitalize()} {wanted!r} matches {len(found)} entries{where}.",
                hint=f"Use the full name. Matches: {_listing(label(i) for i in found)}.",
            )
    raise ToolError(
        "FASTENER_NOT_FOUND",
        f"There is no {what} {wanted!r}{where}.",
        hint=f"browse_fasteners lists them. Available: {_listing(label(i) for i in items)}.",
    )


def _choose_standard(rows: list[dict], wanted: str) -> str:
    names = [{"name": n} for n in dict.fromkeys(r["standard"] for r in rows)]
    alias = {"ansi": "ASME", "ansiinch": "ASME", "b18": "ASME"}.get(_key(wanted), wanted)
    return _pick(alias, names, lambda n: [n["name"]], lambda n: n["name"], "standard")["name"]


def _choose_category(rows: list[dict], wanted: str, standard: str) -> str:
    names = [{"name": n} for n in dict.fromkeys(r["category"] for r in rows)]
    # Singular and plural both work: nut/nuts, washer/washers.
    plain = re.sub(r"s$", "", str(wanted).strip(), flags=re.IGNORECASE)
    return _pick(plain, names, lambda n: [n["name"]], lambda n: n["name"], "category", f" in {standard}")[
        "name"
    ]


def _choose_part(rows: list[dict], wanted: str, category: str) -> dict:
    return _pick(
        wanted,
        rows,
        lambda r: [r["name"], r["type"], r["title"], f"{r['name']} {r['title']}"],
        lambda r: r["name"],
        "part",
        f" in {category}",
    )


# ---------------------------------------------------------------------------
# sizes and lengths
# ---------------------------------------------------------------------------


def _size_key(text) -> str:
    """``M8``, ``(M14)``, ``1/4in``, ``1/4"``, ``1/4-20`` in one comparable form."""
    key = re.sub(r'[()\s"″]', "", str(text).lower())
    key = re.sub(r"(?<=\d)-\d+$", "", key)
    return re.sub(r"in$", "", key)


def _sizes(kind: str) -> list[str]:
    return [str(d) for d in _commands().screwMaker.GetAllDiams(kind)]


def _choose_size(kind: str, wanted: str, name: str) -> str:
    sizes = _sizes(kind)
    found = [s for s in sizes if _size_key(s) == _size_key(wanted)]
    if not found:
        raise ToolError(
            "FASTENER_SIZE_UNAVAILABLE", f"{name} has no size {wanted!r}.", hint=f"Sizes: {_listing(sizes)}."
        )
    return found[0]


def _lengths(kind: str, size: str) -> dict[str, float]:
    """Catalog lengths of a size: the add-on's word -> millimetres."""
    module = _commands()
    if "Length" not in module.FSGetParams(kind):
        return {}
    try:
        words = module.screwMaker.GetAllLengths(kind, size, False)
    except KeyError:
        raise ToolError(
            "FASTENER_SIZE_UNAVAILABLE",
            f"The add-on lists no lengths for size {size}.",
            hint="Pick another size.",
        ) from None
    to_number = require_addon(ADDON, "FastenerBase", "Standard fasteners").LenStr2Num
    return {str(word): float(to_number(str(word))) for word in words if word}


def browse(session, standard=None, category=None, part=None, size=None) -> dict:
    """One level of the catalog: standards, then categories, parts, sizes, lengths."""
    given = {"standard": standard, "category": category, "part": part, "size": size}
    for before, name in (("standard", "category"), ("category", "part"), ("part", "size")):
        if given[name] is not None and given[before] is None:
            raise ToolError("MISSING_PARAMETER", f"{name} needs {before}.", hint=f"Pass {before} too.")
    rows = _catalog()
    if standard is None:
        return {"standards": list(dict.fromkeys(r["standard"] for r in rows))}
    name = _choose_standard(rows, standard)
    rows = [r for r in rows if r["standard"] == name]
    out: dict = {"standard": name}
    if category is None:
        return {**out, "categories": list(dict.fromkeys(r["category"] for r in rows))}
    out["category"] = _choose_category(rows, category, name)
    rows = [r for r in rows if r["category"] == out["category"]]
    if part is None:
        return {**out, "parts": [{"name": r["name"], "title": r["title"]} for r in rows]}
    chosen = _choose_part(rows, part, out["category"])
    out.update(part=chosen["name"], title=chosen["title"])
    if size is None:
        return {**out, "sizes": _sizes(chosen["type"])}
    out["size"] = _choose_size(chosen["type"], size, chosen["name"])
    lengths = _lengths(chosen["type"], out["size"])
    if lengths:
        out["lengths_mm"] = [round(v, 4) for v in lengths.values()]
    out["snippet"] = _snippet(out, lengths)
    return out


def _snippet(found: dict, lengths: dict) -> str:
    fields = [f"{key}: {_yaml(found[key])}" for key in ("standard", "category", "part", "size")]
    if lengths:
        values = list(lengths.values())
        fields.append(f"length: {values[len(values) // 2]:g} mm")
    return "- {id: screw, op: fastener, " + ", ".join(fields) + "}"


def _yaml(text) -> str:
    text = str(text)
    return text if re.fullmatch(r"[A-Za-z][\w .\-]*", text) else '"' + text.replace('"', '\\"') + '"'


# ---------------------------------------------------------------------------
# making the part
# ---------------------------------------------------------------------------


def _target_dir(session, target_dir: str | None) -> tuple[str, list[str]]:
    """``target_dir`` (relative to the assembly), or ``Fasteners`` next to it."""
    doc = app().ActiveDocument
    home = os.path.dirname(documents.path_of(doc)) if doc is not None and documents.path_of(doc) else None
    if target_dir and (os.path.isabs(target_dir) or home):
        return os.path.normpath(os.path.join(home or "", target_dir)), []
    if home:
        return os.path.join(home, FOLDER), []
    folder = os.path.join(os.path.realpath(tempfile.gettempdir()), "freecad-mcp-fasteners")
    return folder, [
        f"The assembly is not saved yet, so the fastener went to {folder}. Save the assembly first."
    ]


def prepare_fastener(
    session,
    *,
    standard: str,
    category: str,
    part: str,
    size: str,
    length: float | None = None,
    target_dir: str | None = None,
    threads: bool = False,
    unit: str | None = None,
    converter=None,
) -> dict:
    """The part file of one fastener size, ready to insert. An existing file is reused.

    ``threads`` models the real thread; without it the shank is a plain cylinder, which is
    much lighter in an assembly.
    """
    rows = _catalog()
    standard = _choose_standard(rows, standard)
    rows = [r for r in rows if r["standard"] == standard]
    category = _choose_category(rows, category, standard)
    found = _choose_part([r for r in rows if r["category"] == category], part, category)
    size = _choose_size(found["type"], size, found["name"])
    lengths = _lengths(found["type"], size)
    warnings = []
    word = None
    if lengths:
        word = _choose_length(lengths, length, converter, unit, f"{found['name']} {size}")
    elif length is not None:
        warnings.append(f"{found['name']} has no length; length was ignored.")
    folder, notes = _target_dir(session, target_dir)
    label = (
        f"{found['name']} - {size}"
        + (f" x {lengths[word]:g}" if word else "")
        + (" threaded" if threads else "")
    )
    path = os.path.join(folder, re.sub(r'[<>:"/\\|?*″]', "_", label) + ".FCStd")
    created = not os.path.isfile(path)
    if created:
        os.makedirs(folder, exist_ok=True)
        _build(found, size, word, label, path, threads)
    out = {
        "file_path": path,
        "configuration": "",
        "part": found["name"],
        "size": size,
        "length_mm": round(lengths[word], 6) if word else None,
        "standard": standard,
        "category": category,
        "created": created,
    }
    if notes or warnings:
        out["warnings"] = notes + warnings
    return out


def _choose_length(lengths: dict, length, converter, unit, what: str) -> str:
    known = f"Lengths (mm): {', '.join(f'{v:g}' for v in lengths.values())}."
    if length is None:
        raise ToolError("MISSING_PARAMETER", f"{what} needs a length.", hint=known)
    wanted = converter.to_mm(length, unit)
    for word, value in lengths.items():
        if abs(value - wanted) < 0.01:
            return word
    raise ToolError("FASTENER_SIZE_UNAVAILABLE", f"{what} is not made {wanted:g} mm long.", hint=known)


def _build(found: dict, size: str, length: str | None, label: str, path: str, threads: bool) -> None:
    module = _commands()
    fc = app()
    previous = fc.ActiveDocument
    doc = fc.newDocument("Fastener", hidden=True)
    try:
        obj = doc.addObject("Part::FeaturePython", "Fastener")
        module.FSScrewObject(obj, found["type"], None)
        provide(obj, module.__name__, "FSViewProviderTree")
        obj.Diameter = size
        doc.recompute()
        if length:
            obj.Length = length
        if hasattr(obj, "Thread"):
            obj.Thread = threads
        doc.recompute()
        if not obj.isValid() or obj.Shape.isNull() or not obj.Shape.Solids:
            raise ToolError("FEATURE_FAILED", f"The Fasteners add-on could not build {label}.")
        if str(obj.Diameter) != size or (length and str(obj.Length) != length):
            raise ToolError("FEATURE_FAILED", f"The Fasteners add-on built another size than {label}.")
        obj.Label = label
        doc.Label = label
        doc.Meta = {**(doc.Meta or {}), TYPE_KEY: PART}
        doc.Comment = found["title"]
        doc.saveAs(path)
    finally:
        fc.closeDocument(doc.Name)
        if previous is not None:
            fc.setActiveDocument(previous.Name)

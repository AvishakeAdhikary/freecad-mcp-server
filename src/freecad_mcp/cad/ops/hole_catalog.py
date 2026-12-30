"""What the hole plan ops accept: standards, fasteners and sizes, with their dimensions."""

from __future__ import annotations

from ...util.result import ToolError, one_of
from . import holes


def browse(session, hole_type=None, standard=None, fastener_type=None, limit: int = 300) -> dict:
    kind = one_of(hole_type, "hole_type", set(holes.HOLE_TYPES)) if hole_type else None
    if fastener_type and not standard:
        raise ToolError("MISSING_PARAMETER", "fastener_type needs standard.")
    if standard is None:
        return {
            "hole_types": list(holes.HOLE_TYPES),
            "end_conditions": [e for e in holes.END_CONDITIONS if e in holes._PLAIN_ENDS],
            "fits": list(holes.FITS),
            "standards": list(holes.STANDARDS),
            "options": list(holes.OPTION_KEYS),
        }
    short, families = holes.resolve_standard(standard)
    types = [kind] if kind else [t for t in holes.HOLE_TYPES if not t.endswith("_slot") and t != "legacy"]
    found = {t: holes.fasteners(short, t) for t in types}
    out: dict = {"standard": short, "thread_tables": list(families), "fastener_types": found}
    if not fastener_type and not kind:
        return out
    if not fastener_type and len(found[kind]) != 1:
        return out
    kind, name = _which(short, found, kind, fastener_type)
    rows = _sizes(short, families, kind, name)
    out = {"standard": short, "hole_type": kind, "fastener_type": name, "sizes": rows[:limit]}
    if len(rows) > limit:
        out["more"] = len(rows) - limit
    if rows:
        out["plan_snippet"] = (
            f"- {{id: Holes, op: hole_wizard, type: {kind}, on: {{normal: top}}, at: [[0, 0, 0]], standard: {short}, "
            f'fastener: {name}, size: "{rows[len(rows) // 3]["size"]}", end: through_all}}'
        )
    return out


def _which(standard: str, found: dict, kind, fastener_type) -> tuple[str, str]:
    problem = None
    for hole_type in found:
        try:
            return hole_type, holes.resolve_fastener(standard, hole_type, fastener_type)
        except ToolError as exc:
            problem = exc
    known = sorted({n for names in found.values() for n in names})
    raise ToolError(
        "INVALID_PARAMETER",
        f"Unknown fastener type {fastener_type!r} for {standard}.",
        hint=f"One of: {', '.join(known)}.",
    ) from problem


def _sizes(standard: str, families: tuple, kind: str, name: str) -> list[dict]:
    if name in ("DrillSizes", "DowelHole"):
        return [{"size": "6", "note": "any diameter: size is the diameter in mm, or a fraction of an inch"}]
    if kind == "pipe_tap" and families[0] not in ("NPT", "BSP"):
        families = ("BSP",) if name == "PipeTap" else ("NPT",)
    rows = []
    for family in families:
        for size in holes.sizes(family):
            data = holes.thread(family, size)
            row = {"size": size, "nominal_mm": data["nominal"]}
            if kind in ("tap", "pipe_tap") or name == "TapDrills":
                row["tap_drill_mm"] = data["tap_drill"]
            else:
                row["clearance_mm"] = data["clearance"]
                if kind in holes._HEADS:
                    try:
                        head = holes._head(kind, family, size, name, data)
                    except ToolError:
                        continue  # this screw is not made in that size
                    if "cbore" in head:
                        row["cbore_mm"] = [round(v, 4) for v in head["cbore"]]
                    else:
                        row["csink_mm_deg"] = [round(v, 4) for v in head["csink"]]
            if len(families) > 1:
                row["table"] = family
            rows.append(row)
    return rows

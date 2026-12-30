"""
Unit conversion at the tool boundary.

FreeCAD works in millimetres and degrees internally, and so does everything behind
the tool boundary here. Tool arguments carry an optional ``unit`` and the default is
configurable (``mm``), so an inch design never needs manual conversion and a typo in
a unit name is an error, never a silent fallback.
"""

from __future__ import annotations

from enum import Enum


class Unit(str, Enum):
    METER = "m"
    CENTIMETER = "cm"
    MILLIMETER = "mm"
    MICRON = "um"
    INCH = "in"
    FOOT = "ft"


#: Multiply a value in this unit by the factor to obtain millimetres.
TO_MM: dict[Unit, float] = {
    Unit.METER: 1000.0,
    Unit.CENTIMETER: 10.0,
    Unit.MILLIMETER: 1.0,
    Unit.MICRON: 1e-3,
    Unit.INCH: 25.4,
    Unit.FOOT: 304.8,
}

ALIASES: dict[str, Unit] = {
    "m": Unit.METER,
    "meter": Unit.METER,
    "meters": Unit.METER,
    "metre": Unit.METER,
    "metres": Unit.METER,
    "si": Unit.METER,
    "cm": Unit.CENTIMETER,
    "centimeter": Unit.CENTIMETER,
    "centimeters": Unit.CENTIMETER,
    "mm": Unit.MILLIMETER,
    "millimeter": Unit.MILLIMETER,
    "millimeters": Unit.MILLIMETER,
    "millimetre": Unit.MILLIMETER,
    "millimetres": Unit.MILLIMETER,
    "um": Unit.MICRON,
    "micron": Unit.MICRON,
    "microns": Unit.MICRON,
    "micrometer": Unit.MICRON,
    "in": Unit.INCH,
    "inch": Unit.INCH,
    "inches": Unit.INCH,
    '"': Unit.INCH,
    "ft": Unit.FOOT,
    "foot": Unit.FOOT,
    "feet": Unit.FOOT,
    "'": Unit.FOOT,
}


class UnknownUnitError(ValueError):
    """Raised for an unrecognised unit string.

    Deliberately loud: logging a warning and silently falling back to millimetres
    would turn a typo into wrong geometry.
    """

    def __init__(self, value):
        super().__init__(
            f"Unknown unit {value!r}. Supported: "
            + ", ".join(sorted({u.value for u in Unit}))
            + " (aliases such as 'inch', 'millimeters' also work)."
        )


def parse_unit(value: str | Unit | None, default: Unit = Unit.MILLIMETER) -> Unit:
    """Resolve a unit string to a :class:`Unit`, or raise :class:`UnknownUnitError`."""
    if value is None or value == "":
        return default
    if isinstance(value, Unit):
        return value
    try:
        return ALIASES[str(value).strip().lower()]
    except KeyError:
        raise UnknownUnitError(value) from None


class UnitConverter:
    """Converts between a caller-facing length unit and FreeCAD millimetres."""

    def __init__(self, default_unit: str | Unit = Unit.MILLIMETER):
        self._default = parse_unit(default_unit)

    @property
    def default(self) -> Unit:
        return self._default

    @default.setter
    def default(self, value: str | Unit) -> None:
        self._default = parse_unit(value)

    def to_mm(self, value: float, unit: str | Unit | None = None) -> float:
        """Convert a caller-supplied length to millimetres."""
        return float(value) * TO_MM[parse_unit(unit, self._default)]

    def from_mm(self, value: float, unit: str | Unit | None = None) -> float:
        """Convert a length in millimetres back to the display unit."""
        return float(value) / TO_MM[parse_unit(unit, self._default)]

    def points_to_mm(self, values, unit: str | Unit | None = None) -> list[float]:
        """Convert a flat coordinate sequence to millimetres, preserving order."""
        factor = TO_MM[parse_unit(unit, self._default)]
        return [float(v) * factor for v in values]

    def describe(self, millimeters: float, unit: str | Unit | None = None) -> dict:
        """Report a length in millimetres, plus the display unit when it differs."""
        resolved = parse_unit(unit, self._default)
        out = {"mm": round(float(millimeters), 9)}
        if resolved is not Unit.MILLIMETER:
            out.update(value=round(self.from_mm(millimeters, resolved), 9), unit=resolved.value)
        return out

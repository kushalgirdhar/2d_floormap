"""Integer half-inch measurement system (1 unit = 0.5 inch, 24 units = 1 foot).

All source coordinates, dimensions, wall thicknesses, and solver variables
are stored strictly as integer half-inch units to prevent floating-point drift.
Conversions to float (inches/points) occur only at the Shapely/SVG boundary.
"""

from __future__ import annotations

import re

UNITS_PER_INCH: int = 2
UNITS_PER_FOOT: int = 24

_FRACTION_HALF_MAP = {
    "½": 1,
    "1/2": 1,
    ".5": 1,
}

_IMPERIAL_PATTERN = re.compile(
    r"""^\s*
    (?:(?P<feet>\d+)\s*(?:'|ft\.?))?
    \s*-?\s*
    (?:(?P<inches>\d+)\s*(?P<half>½|\s+1/2|\.5)?\s*(?:\"|in\.?)?)?
    \s*$""",
    re.VERBOSE | re.IGNORECASE,
)


def feet_to_units(feet: int) -> int:
    """Convert whole feet to half-inch integer units."""
    if not isinstance(feet, int):
        raise TypeError(f"feet must be int, got {type(feet).__name__}")
    return feet * UNITS_PER_FOOT


def inches_to_units(inches: int | float) -> int:
    """Convert inches (must be a multiple of 0.5 inch) to half-inch units."""
    doubled = round(float(inches) * UNITS_PER_INCH)
    if abs(float(inches) * UNITS_PER_INCH - doubled) > 1e-6:
        raise ValueError(
            f"Measurement {inches!r} inches must be in 0.5-inch steps (for example: 4.5 or 9 inches)."
        )
    return int(doubled)


def feet_inches_to_units(feet: int, inches: int | float = 0) -> int:
    """Convert (feet, inches) into exact half-inch integer units."""
    return feet_to_units(feet) + inches_to_units(inches)


def parse_imperial(text: str) -> int:
    """Parse an imperial measurement string into integer half-inch units.

    Examples:
        "25'" -> 600
        "25'-0\"" -> 600
        "10'-9\"" -> 258
        "10'-10½\"" -> 261
        "10ft 9in" -> 258
    """
    cleaned = text.strip()
    if not cleaned:
        raise ValueError("Measurement cannot be empty (for example: 25' or 10'-9\").")

    # Handle explicit bare feet or inches like "25'" or "9\""
    match = _IMPERIAL_PATTERN.match(cleaned)
    if not match or (match.group("feet") is None and match.group("inches") is None):
        raise ValueError(
            f"Could not understand imperial measurement {text!r} (examples: 25', 10'-9\", 10'-10½\", or 10ft 9in)."
        )

    feet = int(match.group("feet")) if match.group("feet") is not None else 0
    inches = int(match.group("inches")) if match.group("inches") is not None else 0
    half_token = match.group("half")
    half_units = _FRACTION_HALF_MAP.get(half_token.strip(), 0) if half_token else 0

    return feet * UNITS_PER_FOOT + inches * UNITS_PER_INCH + half_units


def parse_dimension_pair(text: str) -> tuple[int, int]:
    """Parse a 'W x L' imperial dimension string into (width_units, length_units)."""
    parts = re.split(r"\s*[xX×]\s*", text.strip(), maxsplit=1)
    if len(parts) != 2:
        raise ValueError(
            f"Expected Width × Length dimensions, got {text!r} (for example: '25x50' or \"30'-0\\\" x 40'-0\\\"\")."
        )
    return parse_imperial(parts[0]), parse_imperial(parts[1])


def units_to_feet_inches(units: int) -> tuple[int, int, bool]:
    """Return (feet, whole_inches, has_half_inch) from integer half-inch units."""
    if not isinstance(units, int):
        raise TypeError(f"units must be int, got {type(units).__name__}")
    if units < 0:
        raise ValueError(f"units must be non-negative, got {units}")
    feet = units // UNITS_PER_FOOT
    rem = units % UNITS_PER_FOOT
    whole_inches = rem // UNITS_PER_INCH
    has_half = (rem % UNITS_PER_INCH) == 1
    return feet, whole_inches, has_half


def format_imperial(units: int, compact: bool = False) -> str:
    """Format integer half-inch units as CAD imperial string, e.g. 10'-9\" or 25'."""
    feet, whole_inches, has_half = units_to_feet_inches(units)
    if compact and whole_inches == 0 and not has_half:
        return f"{feet}'"
    half_str = "½" if has_half else ""
    return f"{feet}'-{whole_inches}{half_str}\""


def format_dimension_pair(width_units: int, length_units: int) -> str:
    """Format (width, length) as CAD label string like 10'-9\"X13'-9\"."""
    return f"{format_imperial(width_units)}X{format_imperial(length_units)}"


def units_to_inches(units: int) -> float:
    """Convert half-inch integer units to float inches (for Shapely/SVG boundary only)."""
    return units / float(UNITS_PER_INCH)


def units_to_sqft(width_units: int, length_units: int) -> float:
    """Compute area in square feet from integer half-inch dimensions."""
    return (width_units * length_units) / float(UNITS_PER_FOOT * UNITS_PER_FOOT)

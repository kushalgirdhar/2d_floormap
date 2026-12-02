"""Deterministic parser for user-provided plot dimensions and room names."""

from __future__ import annotations

import re

from floorplan_gen.schema import Orientation, PlotSpec, RoomRequirement, RoomType
from floorplan_gen.units import parse_dimension_pair

# Ordered from more-specific phrases to general keywords
_ROOM_ALIASES: list[tuple[str, RoomType, str]] = [
    ("master bedroom", RoomType.BEDROOM, "M.BEDROOM"),
    ("m.bedroom", RoomType.BEDROOM, "M.BEDROOM"),
    ("drawing room", RoomType.DRAWING_ROOM, "DRG.ROOM"),
    ("drg room", RoomType.DRAWING_ROOM, "DRG.ROOM"),
    ("drg.room", RoomType.DRAWING_ROOM, "DRG.ROOM"),
    ("living room", RoomType.LIVING_ROOM, "LIVING ROOM"),
    ("dining room", RoomType.DINING_ROOM, "DINING"),
    ("dining area", RoomType.DINING_ROOM, "DINING"),
    ("dining", RoomType.DINING_ROOM, "DINING"),
    ("store room", RoomType.STORE, "STORE"),
    ("store", RoomType.STORE, "STORE"),
    ("puja room", RoomType.PUJA, "POOJA"),
    ("pooja room", RoomType.PUJA, "POOJA"),
    ("pooja", RoomType.PUJA, "POOJA"),
    ("puja", RoomType.PUJA, "POOJA"),
    ("open to sky", RoomType.OTS, "O.T.S."),
    ("o.t.s.", RoomType.OTS, "O.T.S."),
    ("o.t.s", RoomType.OTS, "O.T.S."),
    ("ots", RoomType.OTS, "O.T.S."),
    ("front porch", RoomType.PORCH, "PORCH"),
    ("portico", RoomType.PORCH, "PORCH"),
    ("parking", RoomType.PORCH, "PORCH"),
    ("porch", RoomType.PORCH, "PORCH"),
    ("verandah", RoomType.VERANDAH, "VERANDHA"),
    ("verandha", RoomType.VERANDAH, "VERANDHA"),
    ("utility area", RoomType.UTILITY, "UTILITY"),
    ("wash area", RoomType.UTILITY, "UTILITY"),
    ("utility", RoomType.UTILITY, "UTILITY"),
    ("balcony", RoomType.BALCONY, "BALCONY"),
    ("wardrobe", RoomType.WARDROBE, "WARDROBE"),
    ("dress", RoomType.WARDROBE, "DRESS"),
    ("staircase", RoomType.STAIRCASE, "STAIRCASE"),
    ("stairs", RoomType.STAIRCASE, "STAIRCASE"),
    ("stair", RoomType.STAIRCASE, "STAIRCASE"),
    ("corridor", RoomType.CORRIDOR, "CORRIDOR"),
    ("passage", RoomType.CORRIDOR, "CORRIDOR"),
    ("bedroom", RoomType.BEDROOM, "BED ROOM"),
    ("bed room", RoomType.BEDROOM, "BED ROOM"),
    ("bed", RoomType.BEDROOM, "BED ROOM"),
    ("kitchen", RoomType.KITCHEN, "KITCHEN"),
    ("bathroom", RoomType.BATHROOM, "BATH"),
    ("bath room", RoomType.BATHROOM, "BATH"),
    ("bath", RoomType.BATHROOM, "BATH"),
    ("toilet", RoomType.TOILET, "TOILET"),
    ("wc", RoomType.TOILET, "TOILET"),
    ("lobby", RoomType.LOBBY, "LOBBY"),
    ("hall", RoomType.LOBBY, "HALL"),
]

_TOKEN_RE = re.compile(
    r"""^\s*
    (?:(?P<count>\d+)\s+)?
    (?P<name>[a-zA-Z.\s-]+?)
    (?:\s+(?P<dims>\d+['"\-½ftin.\s]+[xX×]\s*\d+['"\-½ftin.\s]+))?
    \s*$""",
    re.VERBOSE,
)


def parse_plot_dimensions(plot_text: str) -> tuple[int, int]:
    """Parse plot dimensions like '25x50', '25ft x 50ft', or \"25'-0\\\" x 50'-0\\\"\"."""
    normalized = plot_text.strip()
    if not re.search(r"['\"ft]", normalized, re.IGNORECASE):
        # Bare numbers like "25x50" or "25 x 50" default to feet
        parts = re.split(r"\s*[xX×]\s*", normalized, maxsplit=1)
        if len(parts) != 2:
            raise ValueError(f"Expected plot dimensions 'W x L', got {plot_text!r}")
        normalized = f"{parts[0].strip()}' x {parts[1].strip()}'"
    return parse_dimension_pair(normalized)


def _match_room_alias(name: str) -> tuple[RoomType, str]:
    low = re.sub(r"\s+", " ", name.strip().lower())
    # Strip trailing plural 's' for matching ("bedrooms" -> "bedroom")
    singular = low[:-1] if low.endswith("s") and not low.endswith("ots") else low
    for candidate in (low, singular):
        for alias, rtype, label in _ROOM_ALIASES:
            if alias == candidate or alias in candidate:
                return rtype, label
    raise ValueError(
        f"Unrecognized room name: {name!r}. Supported names include bedroom, kitchen, "
        "drawing room, living room, dining, lobby, hall, toilet, bath, store, puja, "
        "ots, porch, verandah, balcony, utility, corridor, staircase."
    )


def parse_room_names(rooms_text: str) -> list[RoomRequirement]:
    """Parse comma-separated room names (with optional counts and optional dimensions).

    Examples:
        "2 bedrooms, kitchen, lobby, 2 toilets, porch, staircase"
        "bedroom 12x13, bedroom, kitchen, hall, bath, ots, porch"
    """
    chunks = [c.strip() for c in re.split(r"[,;\n]+", rooms_text) if c.strip()]
    if not chunks:
        raise ValueError("Room list cannot be empty.")

    requirements: list[RoomRequirement] = []
    type_counts: dict[str, int] = {}

    for chunk in chunks:
        # Check for optional trailing "WxL" dimension pair (bare numbers = feet)
        dim_match = re.search(
            r"(\d+(?:'-\d+(?:½|\s*1/2)?\"?|'|ft)?\s*[xX×]\s*\d+(?:'-\d+(?:½|\s*1/2)?\"?|'|ft)?)\s*$",
            chunk,
            re.IGNORECASE,
        )
        tw: int | None = None
        tl: int | None = None
        head = chunk
        if dim_match:
            tw, tl = parse_plot_dimensions(dim_match.group(1))
            head = chunk[: dim_match.start()].strip()

        count_match = re.match(r"^(\d+)\s+(.+)$", head)
        if count_match:
            count = int(count_match.group(1))
            raw_name = count_match.group(2).strip()
        else:
            count = 1
            raw_name = head.strip()

        if count < 1:
            raise ValueError(f"Room count must be >= 1 in {chunk!r}")

        rtype, label = _match_room_alias(raw_name)
        for _ in range(count):
            idx = type_counts.get(rtype.value, 0) + 1
            type_counts[rtype.value] = idx
            room_id = rtype.value if (count == 1 and idx == 1) else f"{rtype.value}_{idx}"
            requirements.append(
                RoomRequirement(
                    id=room_id,
                    type=rtype,
                    label=label,
                    target_width=tw,
                    target_length=tl,
                    allow_dimension_flex=(tw is None or tl is None),
                )
            )

    # Ensure unique IDs even if e.g. "bedroom, bedroom" appeared as separate chunks
    seen: dict[str, int] = {}
    for req in requirements:
        if req.id in seen:
            seen[req.id] += 1
            req.id = f"{req.type.value}_{seen[req.id]}"
        else:
            seen[req.id] = 1

    return requirements


def build_spec_from_prompt(
    plot_dimensions: str,
    rooms_text: str,
    orientation: str | None = None,
    title: str | None = None,
    floor: str = "ground floor",
    spec_id: str = "custom_plan",
) -> PlotSpec:
    """Create a validated PlotSpec solely from plot dimensions and room names."""
    plot_w, plot_l = parse_plot_dimensions(plot_dimensions)
    rooms = parse_room_names(rooms_text)
    ori = Orientation(orientation.lower()) if orientation else None
    resolved_title = title or (f"{ori.value.upper()} FACING HOUSE" if ori else None)

    return PlotSpec(
        id=spec_id,
        width=plot_w,
        length=plot_l,
        orientation=ori,
        floor=floor,
        rooms=rooms,
        title=resolved_title,
    )

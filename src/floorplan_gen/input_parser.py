"""Deterministic parser for user-provided plot dimensions and room names."""

from __future__ import annotations

import re

from floorplan_gen.rules.catalog import RoomCatalog
from floorplan_gen.schema import PlotSide, PlotSpec, RoomRequirement
from floorplan_gen.units import parse_dimension_pair


def parse_plot_dimensions(plot_text: str) -> tuple[int, int]:
    """Parse imperial plot dimensions like '25x50', '25ft x 50ft', or \"25'-0\\\" x 50'-0\\\"\"."""
    normalized = plot_text.strip()
    if not re.search(r"['\"ft]", normalized, re.IGNORECASE):
        parts = re.split(r"\s*[xX×]\s*", normalized, maxsplit=1)
        if len(parts) != 2:
            raise ValueError(
                f"Could not read plot size {plot_text!r}. Use Width × Length in feet/inches "
                "(for example: '25x50' or \"30'-0\\\" x 40'-0\\\"\")."
            )
        normalized = f"{parts[0].strip()}' x {parts[1].strip()}'"
    return parse_dimension_pair(normalized)


def parse_room_names(
    rooms_text: str,
    catalog: RoomCatalog | None = None,
) -> list[RoomRequirement]:
    """Parse comma-separated room names (with optional counts and optional dimensions)."""
    active_catalog = catalog or RoomCatalog.from_file()
    chunks = [c.strip() for c in re.split(r"[,;\n]+", rooms_text) if c.strip()]
    if not chunks:
        raise ValueError(
            "Please enter at least one room name (for example: '2 bedrooms, kitchen, lobby, toilet, porch')."
        )

    requirements: list[RoomRequirement] = []
    type_counts: dict[str, int] = {}

    for chunk in chunks:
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
            raise ValueError(f"Room count must be 1 or more in {chunk!r} (for example: '2 bedrooms').")

        rtype, label = active_catalog.resolve_room_alias(raw_name)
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
    open_sides: list[PlotSide | str] | None = None,
    title: str | None = None,
    floor: str = "ground floor",
    spec_id: str = "custom_plan",
    catalog: RoomCatalog | None = None,
) -> PlotSpec:
    """Create a validated PlotSpec solely from plot dimensions and room names."""
    active_catalog = catalog or RoomCatalog.from_file()
    plot_w, plot_l = parse_plot_dimensions(plot_dimensions)
    rooms = parse_room_names(rooms_text, catalog=active_catalog)
    sides = (
        [s if isinstance(s, PlotSide) else PlotSide(s.lower()) for s in open_sides]
        if open_sides is not None
        else [PlotSide.FRONT]
    )

    return PlotSpec(
        id=spec_id,
        width=plot_w,
        length=plot_l,
        open_sides=sides,
        floor=floor,
        external_wall_thickness=active_catalog.external_wall_thickness,
        internal_wall_thickness=active_catalog.internal_wall_thickness,
        rooms=rooms,
        title=title or None,
    )

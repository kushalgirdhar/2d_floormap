"""Layout Validation Gate and Geometry Validation Gate."""

from __future__ import annotations

from shapely.geometry import box
from shapely.ops import unary_union

from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    GeometryModel,
    PlotSpec,
    SolvedLayout,
    ValidationReport,
)
from floorplan_gen.units import format_imperial, units_to_inches


class ValidationGateError(ValueError):
    """Raised when mandatory validation fails; prevents downstream rendering."""

    def __init__(self, stage: str, report: ValidationReport) -> None:
        self.stage = stage
        self.report = report
        details = " ".join(e.message for e in report.errors)
        super().__init__(details)


def validate_layout_gate(
    spec: PlotSpec,
    layout: SolvedLayout,
    rules_engine: ArchitecturalRulesEngine,
) -> ValidationReport:
    """Validate solved room coordinates before geometry construction."""
    report = rules_engine.validate_solved_layout(spec, layout)
    if not report.is_valid:
        raise ValidationGateError("Layout", report)
    return report


def validate_geometry_gate(
    geom_model: GeometryModel,
    enforce_required_windows: bool = False,
) -> ValidationReport:
    """Validate Shapely wall/room/opening consistency before symbol & SVG rendering."""
    report = ValidationReport()
    layout = geom_model.layout
    px1, py1, px2, py2 = geom_model.plot_bounds
    plot_box = box(
        units_to_inches(px1),
        units_to_inches(py1),
        units_to_inches(px2),
        units_to_inches(py2),
    )

    # 1. Room polygon validity, non-overlap, and plot containment
    room_polys = []
    for room in layout.rooms:
        poly = unary_union(
            [
                box(
                    units_to_inches(rc.x),
                    units_to_inches(rc.y),
                    units_to_inches(rc.x2),
                    units_to_inches(rc.y2),
                )
                for rc in room.all_rects
            ]
        )
        if not poly.is_valid or poly.is_empty:
            report.add_error(
                "INVALID_ROOM_POLYGON",
                f"Room '{room.id}' has an invalid shape (for example: zero width or length).",
                [room.id],
            )
        if not plot_box.covers(poly):
            report.add_error(
                "ROOM_OUTSIDE_PLOT",
                f"Room '{room.id}' steps outside the plot boundaries.",
                [room.id],
            )
        room_polys.append((room.id, poly))

    for i in range(len(room_polys)):
        id_a, pa = room_polys[i]
        for j in range(i + 1, len(room_polys)):
            id_b, pb = room_polys[j]
            inter = pa.intersection(pb)
            if inter.area > 1e-6:
                report.add_error(
                    "GEOMETRY_ROOM_OVERLAP",
                    f"Rooms '{id_a}' and '{id_b}' overlap by {round(inter.area / 144.0, 2)} sq.ft instead of leaving a wall gap.",
                    [id_a, id_b],
                )

    # 2. Wall validity & duplicate shared wall check
    wall_map = {w.id: w for w in geom_model.walls}
    seen_shared_keys: set[tuple] = set()
    for w in geom_model.walls:
        if w.x2 <= w.x1 or w.y2 <= w.y1:
            report.add_error("INVALID_WALL_BOUNDS", f"Wall '{w.id}' has zero thickness or length.")
            continue
        wpoly = box(
            units_to_inches(w.x1),
            units_to_inches(w.y1),
            units_to_inches(w.x2),
            units_to_inches(w.y2),
        )
        if not wpoly.is_valid:
            report.add_error("INVALID_WALL_POLYGON", f"Wall '{w.id}' formed an invalid geometry.")

        key = (w.orientation, w.x1, w.y1, w.x2, w.y2)
        if key in seen_shared_keys:
            report.add_error("DUPLICATE_WALL", f"Two overlapping wall segments were created at the exact same location.")
        seen_shared_keys.add(key)

    # 3. Doors & windows must fit strictly inside host walls and not collide on same wall
    openings_by_wall: dict[str, list[tuple[str, int, int]]] = {}
    for door in geom_model.doors:
        w = wall_map.get(door.wall_id)
        if not w:
            report.add_error(
                "ORPHAN_DOOR",
                f"Door '{door.id}' between '{door.connected_rooms[0]}' and '{door.connected_rooms[1]}' has no host wall.",
            )
            continue
        wall_len = (w.x2 - w.x1) if w.orientation == "horizontal" else (w.y2 - w.y1)
        if door.position_along_wall < 0 or door.position_along_wall + door.width > wall_len:
            report.add_error(
                "DOOR_OUTSIDE_WALL",
                f"Door '{door.id}' ({format_imperial(door.width)} wide) between '{door.connected_rooms[0]}' and "
                f"'{door.connected_rooms[1]}' extends past its {format_imperial(wall_len)} wall.",
                list(door.connected_rooms),
            )
        openings_by_wall.setdefault(w.id, []).append(
            (door.id, door.position_along_wall, door.position_along_wall + door.width)
        )

    for win in geom_model.windows:
        w = wall_map.get(win.wall_id)
        if not w:
            report.add_error("ORPHAN_WINDOW", f"Window '{win.id}' for '{win.room_id}' has no host wall.")
            continue
        wall_len = (w.x2 - w.x1) if w.orientation == "horizontal" else (w.y2 - w.y1)
        if win.position_along_wall < 0 or win.position_along_wall + win.width > wall_len:
            report.add_error(
                "WINDOW_OUTSIDE_WALL",
                f"Window '{win.id}' ({format_imperial(win.width)} wide) for '{win.room_id}' extends past its "
                f"{format_imperial(wall_len)} wall.",
                [win.room_id],
            )
        openings_by_wall.setdefault(w.id, []).append(
            (win.id, win.position_along_wall, win.position_along_wall + win.width)
        )

    # Opening collision check per wall
    for wid, spans in openings_by_wall.items():
        sorted_spans = sorted(spans, key=lambda item: item[1])
        for idx in range(len(sorted_spans) - 1):
            id1, _, end1 = sorted_spans[idx]
            id2, start2, _ = sorted_spans[idx + 1]
            if end1 > start2:
                report.add_error(
                    "OPENING_COLLISION",
                    f"Openings '{id1}' and '{id2}' collide on the same wall "
                    "(for example: a door and window trying to sit in the same spot).",
                )

    # 4. Mandatory doors & required windows
    for src, dst in geom_model.unplaced_door_connections:
        report.add_error(
            "MISSING_MANDATORY_DOOR",
            f"Could not fit a doorway between '{src}' and '{dst}' because their shared wall is shorter than a standard door "
            "(for example: rooms need at least 2'-6\" of shared contact to place a door).",
            [src, dst],
        )

    for rid in geom_model.unplaced_required_windows:
        msg = (
            f"Could not place a window or ventilator for '{rid}' because its open wall space is blocked by a door "
            "or faces neighbor walls (for example: widen its porch/O.T.S. wall or check Rear/Left/Right if open)."
        )
        if enforce_required_windows:
            report.add_error("MISSING_REQUIRED_WINDOW", msg, [rid])
        else:
            report.add_warning("MISSING_REQUIRED_WINDOW", msg, [rid])

    if not report.is_valid:
        raise ValidationGateError("Geometry", report)
    return report

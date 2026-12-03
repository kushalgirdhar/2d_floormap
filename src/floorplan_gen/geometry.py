"""Shapely-based Wall, Junction, Door, and Window Geometry Generator.

Converts an integer SolvedLayout into an authoritative GeometryModel without
modifying room dimensions, mutating the input layout, or silently dropping
mandatory openings.
"""

from __future__ import annotations

from dataclasses import dataclass

from shapely.geometry import box
from shapely.ops import unary_union

from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    DoorOpening,
    GeometryModel,
    PlotSide,
    RelationshipType,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    WallKind,
    WallSegment,
    WindowOpening,
)
from floorplan_gen.units import units_to_inches


@dataclass
class PolygonWithHoles:
    exterior: list[tuple[float, float]]
    interiors: list[list[tuple[float, float]]]


@dataclass
class GeometryArtifacts:
    """GeometryModel plus derived Shapely polygons (in inches) for CAD rendering."""

    model: GeometryModel
    wall_solid_polygons: list[PolygonWithHoles]
    room_polygons: dict[str, list[tuple[float, float]]]


class GeometryBuilder:
    """Constructs unified walls (no duplicates), doors, and windows from SolvedLayout."""

    def __init__(self, rules_engine: ArchitecturalRulesEngine) -> None:
        self.rules_engine = rules_engine

    def build(self, layout: SolvedLayout) -> GeometryArtifacts:
        """Build walls, openings, and Shapely-validated wall polygons without mutating input."""
        layout_copy = layout.model_copy(deep=True)
        walls = self._build_deduplicated_walls(layout_copy)
        doors, unplaced_doors = self._place_doors(layout_copy, walls)
        windows, unplaced_windows = self._place_windows(layout_copy, walls, doors)

        room_map = {r.id: r for r in layout_copy.rooms}
        for r in layout_copy.rooms:
            r.wall_ids = []
            r.door_ids = []
            r.window_ids = []

        for w in walls:
            for rid in w.room_ids:
                if rid in room_map and w.id not in room_map[rid].wall_ids:
                    room_map[rid].wall_ids.append(w.id)
        for d in doors:
            for rid in d.connected_rooms:
                if rid in room_map and d.id not in room_map[rid].door_ids:
                    room_map[rid].door_ids.append(d.id)
        for win in windows:
            if win.room_id in room_map and win.id not in room_map[win.room_id].window_ids:
                room_map[win.room_id].window_ids.append(win.id)

        geom_model = GeometryModel(
            layout=layout_copy,
            walls=walls,
            doors=doors,
            windows=windows,
            plot_bounds=(0, 0, layout_copy.plot_width, layout_copy.plot_length),
            unplaced_door_connections=unplaced_doors,
            unplaced_required_windows=unplaced_windows,
        )

        wall_boxes = [
            box(
                units_to_inches(w.x1),
                units_to_inches(w.y1),
                units_to_inches(w.x2),
                units_to_inches(w.y2),
            )
            for w in walls
            if not w.is_dashed and w.thickness > 0
        ]

        carved_polys: list[PolygonWithHoles] = []
        if wall_boxes:
            merged_walls = unary_union(wall_boxes)
            opening_cuts = [
                box(
                    units_to_inches(d.x1),
                    units_to_inches(d.y1),
                    units_to_inches(d.x2),
                    units_to_inches(d.y2),
                )
                for d in doors
            ] + [
                box(
                    units_to_inches(win.x1),
                    units_to_inches(win.y1),
                    units_to_inches(win.x2),
                    units_to_inches(win.y2),
                )
                for win in windows
            ]
            if opening_cuts:
                merged_walls = merged_walls.difference(unary_union(opening_cuts))

            geoms = (
                list(merged_walls.geoms)
                if hasattr(merged_walls, "geoms")
                else [merged_walls]
            )
            for g in geoms:
                if not g.is_empty and g.area > 1e-4:
                    carved_polys.append(
                        PolygonWithHoles(
                            exterior=[(float(x), float(y)) for x, y in g.exterior.coords],
                            interiors=[
                                [(float(x), float(y)) for x, y in ring.coords]
                                for ring in g.interiors
                            ],
                        )
                    )

        room_poly_coords = {
            r.id: [
                (units_to_inches(r.x), units_to_inches(r.y)),
                (units_to_inches(r.x2), units_to_inches(r.y)),
                (units_to_inches(r.x2), units_to_inches(r.y2)),
                (units_to_inches(r.x), units_to_inches(r.y2)),
                (units_to_inches(r.x), units_to_inches(r.y)),
            ]
            for r in layout_copy.rooms
        }
        return GeometryArtifacts(
            model=geom_model,
            wall_solid_polygons=carved_polys,
            room_polygons=room_poly_coords,
        )

    def _build_deduplicated_walls(self, layout: SolvedLayout) -> list[WallSegment]:
        """Generate perimeter and shared partition walls with zero duplicates."""
        ext_t = layout.external_wall_thickness
        int_t = layout.internal_wall_thickness
        plot_w = layout.plot_width
        plot_l = layout.plot_length
        front_open_types = set(self.rules_engine.catalog.solver_config.front_open_room_types)

        walls: list[WallSegment] = []
        seen_keys: set[tuple[str, int, int, int, int]] = set()
        wall_idx = 0

        def _add_wall(
            kind: WallKind,
            orientation: str,
            x1: int,
            y1: int,
            x2: int,
            y2: int,
            thickness: int,
            room_ids: list[str],
            exterior_side: PlotSide | None = None,
            is_dashed: bool = False,
        ) -> None:
            nonlocal wall_idx
            if x2 <= x1 or y2 <= y1:
                return
            key = (orientation, x1, y1, x2, y2)
            if key in seen_keys:
                return
            seen_keys.add(key)
            wall_idx += 1
            walls.append(
                WallSegment(
                    id=f"W_{wall_idx:03d}",
                    kind=kind,
                    orientation=orientation,  # type: ignore[arg-type]
                    x1=x1,
                    y1=y1,
                    x2=x2,
                    y2=y2,
                    thickness=thickness,
                    room_ids=room_ids,
                    exterior_side=exterior_side,
                    is_dashed=is_dashed,
                )
            )

        def _add_shared_edge(a: SolvedRoom, b: SolvedRoom) -> None:
            # Vertical shared wall (left/right adjacency)
            for left_r, right_r in ((a, b), (b, a)):
                if left_r.x2 + int_t == right_r.x or left_r.x2 == right_r.x:
                    wx1, wx2 = left_r.x2, right_r.x
                    oy1, oy2 = max(left_r.y, right_r.y), min(left_r.y2, right_r.y2)
                    if oy2 > oy1:
                        if wx2 == wx1:
                            _add_wall(WallKind.OPEN_THRESHOLD, "vertical", wx1 - 1, oy1, wx1 + 1, oy2, 2, [a.id, b.id], is_dashed=True)
                        else:
                            _add_wall(WallKind.SHARED, "vertical", wx1, max(0, oy1 - int_t), wx2, min(plot_l, oy2 + int_t), wx2 - wx1, [a.id, b.id])
            # Horizontal shared wall (top/bottom adjacency)
            for top_r, bot_r in ((a, b), (b, a)):
                if top_r.y2 + int_t == bot_r.y or top_r.y2 == bot_r.y:
                    wy1, wy2 = top_r.y2, bot_r.y
                    ox1, ox2 = max(top_r.x, bot_r.x), min(top_r.x2, bot_r.x2)
                    if ox2 > ox1:
                        if wy2 == wy1:
                            _add_wall(WallKind.OPEN_THRESHOLD, "horizontal", ox1, wy1 - 1, ox2, wy1 + 1, 2, [a.id, b.id], is_dashed=True)
                        else:
                            _add_wall(WallKind.SHARED, "horizontal", max(0, ox1 - int_t), wy1, min(plot_w, ox2 + int_t), wy2, wy2 - wy1, [a.id, b.id])

        rooms = layout.rooms
        # 1. Single shared wall entity per adjacent room pair
        for i in range(len(rooms)):
            for j in range(i + 1, len(rooms)):
                _add_shared_edge(rooms[i], rooms[j])

        # 2. Room perimeter walls for sides not covered by a shared wall
        for r in rooms:
            is_open_front = r.type in front_open_types

            # Left edge
            if r.x == ext_t:
                _add_wall(WallKind.EXTERNAL, "vertical", 0, max(0, r.y - ext_t), ext_t, min(plot_l, r.y2 + ext_t), ext_t, [r.id], exterior_side=PlotSide.LEFT)
            elif not _has_covering_wall(walls, "vertical", r.x - int_t, r.x, r.y, r.y2):
                # Inset wall exposed to exterior uses external thickness when space allows
                inset_t = ext_t if (r.x >= ext_t and not _room_on_other_side(rooms, r, "left", ext_t)) else int_t
                _add_wall(
                    WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                    "vertical",
                    max(0, r.x - inset_t),
                    max(0, r.y - inset_t),
                    r.x,
                    min(plot_l, r.y2 + inset_t),
                    inset_t,
                    [r.id],
                    exterior_side=PlotSide.LEFT if inset_t == ext_t else None,
                )

            # Right edge
            if r.x2 == plot_w - ext_t:
                _add_wall(WallKind.EXTERNAL, "vertical", plot_w - ext_t, max(0, r.y - ext_t), plot_w, min(plot_l, r.y2 + ext_t), ext_t, [r.id], exterior_side=PlotSide.RIGHT)
            elif not _has_covering_wall(walls, "vertical", r.x2, r.x2 + int_t, r.y, r.y2):
                inset_t = ext_t if (plot_w - r.x2 >= ext_t and not _room_on_other_side(rooms, r, "right", ext_t)) else int_t
                _add_wall(
                    WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                    "vertical",
                    r.x2,
                    max(0, r.y - inset_t),
                    min(plot_w, r.x2 + inset_t),
                    min(plot_l, r.y2 + inset_t),
                    inset_t,
                    [r.id],
                    exterior_side=PlotSide.RIGHT if inset_t == ext_t else None,
                )

            # Top / Rear edge
            if r.y == ext_t:
                _add_wall(WallKind.EXTERNAL, "horizontal", max(0, r.x - ext_t), 0, min(plot_w, r.x2 + ext_t), ext_t, ext_t, [r.id], exterior_side=PlotSide.REAR)
            elif not _has_covering_wall(walls, "horizontal", r.y - int_t, r.y, r.x, r.x2):
                inset_t = ext_t if (r.y >= ext_t and not _room_on_other_side(rooms, r, "top", ext_t)) else int_t
                _add_wall(
                    WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                    "horizontal",
                    max(0, r.x - inset_t),
                    max(0, r.y - inset_t),
                    min(plot_w, r.x2 + inset_t),
                    r.y,
                    inset_t,
                    [r.id],
                    exterior_side=PlotSide.REAR if inset_t == ext_t else None,
                )

            # Bottom / Front edge
            if r.y2 == plot_l - ext_t:
                _add_wall(
                    WallKind.EXTERNAL,
                    "horizontal",
                    max(0, r.x - ext_t),
                    plot_l - ext_t,
                    min(plot_w, r.x2 + ext_t),
                    plot_l,
                    ext_t,
                    [r.id],
                    exterior_side=PlotSide.FRONT,
                    is_dashed=(r.type == RoomType.PORCH),
                )
            elif r.y2 == plot_l:
                _add_wall(
                    WallKind.OPEN_THRESHOLD,
                    "horizontal",
                    r.x,
                    plot_l - 2,
                    r.x2,
                    plot_l,
                    2,
                    [r.id],
                    exterior_side=PlotSide.FRONT,
                    is_dashed=True,
                )
            elif not _has_covering_wall(walls, "horizontal", r.y2, r.y2 + int_t, r.x, r.x2):
                inset_t = ext_t if (plot_l - r.y2 >= ext_t and not _room_on_other_side(rooms, r, "bottom", ext_t)) else int_t
                _add_wall(
                    WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                    "horizontal",
                    max(0, r.x - inset_t),
                    r.y2,
                    min(plot_w, r.x2 + inset_t),
                    min(plot_l, r.y2 + inset_t),
                    inset_t,
                    [r.id],
                    exterior_side=PlotSide.FRONT if inset_t == ext_t else None,
                    is_dashed=is_open_front,
                )

        return walls

    def _place_doors(
        self,
        layout: SolvedLayout,
        walls: list[WallSegment],
    ) -> tuple[list[DoorOpening], list[tuple[str, str]]]:
        """Place DoorOpenings strictly inside shared walls; track any unplaced mandatory pairs."""
        room_map = {r.id: r for r in layout.rooms}
        catalog = self.rules_engine.catalog
        ocfg = catalog.openings
        margin = ocfg.door_jamb_margin
        doors: list[DoorOpening] = []
        unplaced: list[tuple[str, str]] = []
        used_spans: dict[str, list[tuple[int, int]]] = {}

        door_idx = 0
        for rel in layout.relationships:
            if rel.relationship not in {
                RelationshipType.DOOR_CONNECTION,
                RelationshipType.OPEN_ARCH_CONNECTION,
            }:
                continue
            ra = room_map.get(rel.source)
            rb = room_map.get(rel.target)
            if not ra or not rb:
                continue

            candidate_walls = [
                w for w in walls if ra.id in w.room_ids and rb.id in w.room_ids
            ]
            if not candidate_walls:
                if rel.mandatory:
                    unplaced.append((ra.id, rb.id))
                continue
            w = candidate_walls[0]

            if w.orientation == "horizontal":
                seg_start = max(ra.x, rb.x) - w.x1
                seg_end = min(ra.x2, rb.x2) - w.x1
                wall_len = w.x2 - w.x1
            else:
                seg_start = max(ra.y, rb.y) - w.y1
                seg_end = min(ra.y2, rb.y2) - w.y1
                wall_len = w.y2 - w.y1

            avail = seg_end - seg_start
            if avail <= 0:
                if rel.mandatory:
                    unplaced.append((ra.id, rb.id))
                continue

            is_arch = rel.relationship == RelationshipType.OPEN_ARCH_CONNECTION
            if rel.min_opening_width is not None:
                desired_w = rel.min_opening_width
            elif is_arch:
                desired_w = ocfg.arch_opening_width
            else:
                desired_w = min(
                    catalog.get(ra.type).door_width or ocfg.room_door_width,
                    catalog.get(rb.type).door_width or ocfg.room_door_width,
                )
            min_door = min(desired_w, ocfg.service_door_width)
            if avail < min_door:
                if rel.mandatory:
                    unplaced.append((ra.id, rb.id))
                continue
            door_w = max(min_door, min(desired_w, avail - 2 * margin))
            if door_w > avail:
                door_w = avail

            preferred = seg_start + min(margin, max(0, (avail - door_w) // 2))
            pos = _find_free_offset(
                seg_start=seg_start,
                preferred_start=preferred,
                seg_end=seg_end,
                width=door_w,
                occupied=used_spans.get(w.id, []),
                wall_len=wall_len,
                step=ocfg.offset_step,
            )
            if pos is None:
                if rel.mandatory:
                    unplaced.append((ra.id, rb.id))
                continue
            used_spans.setdefault(w.id, []).append((pos, pos + door_w))

            if w.orientation == "horizontal":
                dx1, dy1, dx2, dy2 = w.x1 + pos, w.y1, w.x1 + pos + door_w, w.y2
                open_dir = "south" if rb.y >= ra.y2 else "north"
                # Hinge toward closer perpendicular wall of target room rb
                hinge_at_end = (dx1 - rb.x) > (rb.x2 - dx2)
            else:
                dx1, dy1, dx2, dy2 = w.x1, w.y1 + pos, w.x2, w.y1 + pos + door_w
                open_dir = "east" if rb.x >= ra.x2 else "west"
                hinge_at_end = (dy1 - rb.y) > (rb.y2 - dy2)

            door_idx += 1
            tag = ocfg.arch_tag if is_arch else catalog.door_tag_for_width(door_w)
            doors.append(
                DoorOpening(
                    id=f"D_{door_idx:03d}",
                    tag=tag,
                    wall_id=w.id,
                    width=door_w,
                    position_along_wall=pos,
                    x1=dx1,
                    y1=dy1,
                    x2=dx2,
                    y2=dy2,
                    opening_direction=open_dir,  # type: ignore[arg-type]
                    hinge_at_end=hinge_at_end,
                    swing_direction="clockwise",
                    connected_rooms=(ra.id, rb.id),
                    is_arch=is_arch,
                )
            )
        return doors, unplaced

    def _place_windows(
        self,
        layout: SolvedLayout,
        walls: list[WallSegment],
        doors: list[DoorOpening],
    ) -> tuple[list[WindowOpening], list[str]]:
        """Place windows/ventilators strictly on open_sides external walls or O.T.S. walls."""
        catalog = self.rules_engine.catalog
        ocfg = catalog.openings
        open_set = set(layout.open_sides)
        vent_room_types = set(ocfg.ventilator_room_types)
        room_map = {r.id: r for r in layout.rooms}
        vent_providers = {r.id for r in layout.rooms if catalog.get(r.type).provides_ventilation}

        used_spans: dict[str, list[tuple[int, int]]] = {}
        for d in doors:
            used_spans.setdefault(d.wall_id, []).append(
                (d.position_along_wall, d.position_along_wall + d.width)
            )

        windows: list[WindowOpening] = []
        unplaced_required: list[str] = []
        win_idx = 0

        for room in layout.rooms:
            cfg = catalog.get(room.type)
            needs_win = cfg.requires_natural_light or cfg.requires_ventilation
            if not needs_win and cfg.window_width == 0:
                continue
            desired_w = cfg.window_width or ocfg.window_width
            is_vent = room.type in vent_room_types

            # Candidate walls: external walls on open_sides OR shared walls with open providers
            candidates = [
                w
                for w in walls
                if not w.is_dashed
                and room.id in w.room_ids
                and (
                    (w.kind == WallKind.EXTERNAL and w.exterior_side in open_set)
                    or any(other in vent_providers for other in w.room_ids if other != room.id)
                )
            ]

            placed = False
            for w in candidates:
                wall_len = (w.x2 - w.x1) if w.orientation == "horizontal" else (w.y2 - w.y1)
                if w.orientation == "horizontal":
                    seg_start = max(0, room.x - w.x1)
                    seg_end = min(wall_len, room.x2 - w.x1)
                else:
                    seg_start = max(0, room.y - w.y1)
                    seg_end = min(wall_len, room.y2 - w.y1)

                avail = seg_end - seg_start
                if avail < ocfg.min_opening_span:
                    continue
                win_w = min(
                    desired_w,
                    avail - ocfg.window_margin if avail >= ocfg.window_margin_threshold else avail,
                )
                center_start = seg_start + max(0, (avail - win_w) // 2)
                pos = _find_free_offset(
                    seg_start=seg_start,
                    preferred_start=center_start,
                    seg_end=seg_end,
                    width=win_w,
                    occupied=used_spans.get(w.id, []),
                    wall_len=wall_len,
                    step=ocfg.offset_step,
                )
                if pos is None:
                    continue
                used_spans.setdefault(w.id, []).append((pos, pos + win_w))

                if w.orientation == "horizontal":
                    wx1, wy1, wx2, wy2 = w.x1 + pos, w.y1, w.x1 + pos + win_w, w.y2
                else:
                    wx1, wy1, wx2, wy2 = w.x1, w.y1 + pos, w.x2, w.y1 + pos + win_w

                other_open = next(
                    (room_map[oid].id for oid in w.room_ids if oid != room.id and oid in vent_providers),
                    "exterior",
                )
                win_idx += 1
                tag = (
                    ocfg.ventilator_tag
                    if is_vent
                    else (ocfg.kitchen_window_tag if room.type == RoomType.KITCHEN else ocfg.default_window_tag)
                )
                windows.append(
                    WindowOpening(
                        id=f"WIN_{win_idx:03d}",
                        tag=tag,
                        wall_id=w.id,
                        width=win_w,
                        height=ocfg.ventilator_height if is_vent else ocfg.window_height,
                        position_along_wall=pos,
                        x1=wx1,
                        y1=wy1,
                        x2=wx2,
                        y2=wy2,
                        room_id=room.id,
                        exterior_or_ots=other_open,
                        is_ventilator=is_vent,
                    )
                )
                placed = True
                break

            if not placed and needs_win:
                unplaced_required.append(room.id)

        return windows, unplaced_required


def _room_on_other_side(
    rooms: list[SolvedRoom],
    room: SolvedRoom,
    side: str,
    probe: int,
) -> bool:
    """True if any other room overlaps the space immediately outside `room` on `side`."""
    for other in rooms:
        if other.id == room.id:
            continue
        if side == "left":
            if other.x2 > room.x - probe and other.x < room.x and other.y < room.y2 and other.y2 > room.y:
                return True
        elif side == "right":
            if other.x < room.x2 + probe and other.x2 > room.x2 and other.y < room.y2 and other.y2 > room.y:
                return True
        elif side == "top":
            if other.y2 > room.y - probe and other.y < room.y and other.x < room.x2 and other.x2 > room.x:
                return True
        elif side == "bottom":
            if other.y < room.y2 + probe and other.y2 > room.y2 and other.x < room.x2 and other.x2 > room.x:
                return True
    return False


def _has_covering_wall(
    walls: list[WallSegment],
    orientation: str,
    t1: int,
    t2: int,
    span_start: int,
    span_end: int,
) -> bool:
    for w in walls:
        if w.orientation != orientation:
            continue
        if orientation == "vertical" and w.x1 == t1 and w.x2 == t2:
            if w.y1 <= span_start and w.y2 >= span_end:
                return True
        if orientation == "horizontal" and w.y1 == t1 and w.y2 == t2:
            if w.x1 <= span_start and w.x2 >= span_end:
                return True
    return False


def _find_free_offset(
    seg_start: int,
    preferred_start: int,
    seg_end: int,
    width: int,
    occupied: list[tuple[int, int]],
    wall_len: int,
    step: int = 6,
) -> int | None:
    """Find a non-overlapping [pos, pos + width] strictly inside [seg_start, seg_end]."""
    candidates = [preferred_start]
    for delta in range(step, max(1, seg_end - seg_start) + 1, step):
        candidates.append(preferred_start - delta)
        candidates.append(preferred_start + delta)

    for pos in candidates:
        if pos < seg_start or pos < 0 or pos + width > wall_len or pos + width > seg_end:
            continue
        if all(pos + width <= occ_s or pos >= occ_e for occ_s, occ_e in occupied):
            return pos
    return None

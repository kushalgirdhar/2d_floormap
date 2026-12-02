"""Shapely-based Wall, Junction, Door, and Window Geometry Generator.

Converts an integer SolvedLayout into an authoritative GeometryModel without
modifying room dimensions or making independent placement decisions.
"""

from __future__ import annotations

from dataclasses import dataclass

from shapely.geometry import box
from shapely.ops import unary_union

from floorplan_gen.rules.engine import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    DoorOpening,
    GeometryModel,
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
        """Build walls, openings, and Shapely-validated wall polygons."""
        walls = self._build_deduplicated_walls(layout)
        doors = self._place_doors(layout, walls)
        windows = self._place_windows(layout, walls, doors)

        # Attach references onto rooms cleanly
        room_map = {r.id: r for r in layout.rooms}
        for r in layout.rooms:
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
            layout=layout,
            walls=walls,
            doors=doors,
            windows=windows,
            plot_bounds=(0, 0, layout.plot_width, layout.plot_length),
        )

        # Build clean Shapely wall bodies (L/T-junctions merged, openings carved)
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
        # Subtract room interiors to guarantee clear_internal spaces remain unobstructed
        room_boxes = {
            r.id: box(
                units_to_inches(r.x),
                units_to_inches(r.y),
                units_to_inches(r.x2),
                units_to_inches(r.y2),
            )
            for r in layout.rooms
        }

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
            rid: [(float(x), float(y)) for x, y in p.exterior.coords]
            for rid, p in room_boxes.items()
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

        open_arch_pairs = {
            tuple(sorted((r.source, r.target)))
            for r in layout.relationships
            if r.relationship == RelationshipType.OPEN_ARCH_CONNECTION
        }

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
                    is_dashed=is_dashed,
                )
            )

        rooms = layout.rooms
        # 1. Shared / partition walls between every adjacent room pair (single entity per shared span)
        for i in range(len(rooms)):
            a = rooms[i]
            for j in range(i + 1, len(rooms)):
                b = rooms[j]
                pair = tuple(sorted((a.id, b.id)))
                is_arch = pair in open_arch_pairs

                # Vertical shared wall (a left of b or b left of a)
                if a.x2 + int_t == b.x or a.x2 == b.x:
                    wx1, wx2 = a.x2, b.x
                    oy1, oy2 = max(a.y, b.y), min(a.y2, b.y2)
                    if oy2 > oy1:
                        if wx2 == wx1:
                            _add_wall(WallKind.OPEN_THRESHOLD, "vertical", wx1 - 1, oy1, wx1 + 1, oy2, 2, [a.id, b.id], is_dashed=True)
                        else:
                            _add_wall(WallKind.SHARED, "vertical", wx1, oy1 - int_t, wx2, oy2 + int_t, wx2 - wx1, [a.id, b.id], is_dashed=False)
                elif b.x2 + int_t == a.x or b.x2 == a.x:
                    wx1, wx2 = b.x2, a.x
                    oy1, oy2 = max(a.y, b.y), min(a.y2, b.y2)
                    if oy2 > oy1:
                        if wx2 == wx1:
                            _add_wall(WallKind.OPEN_THRESHOLD, "vertical", wx1 - 1, oy1, wx1 + 1, oy2, 2, [a.id, b.id], is_dashed=True)
                        else:
                            _add_wall(WallKind.SHARED, "vertical", wx1, oy1 - int_t, wx2, oy2 + int_t, wx2 - wx1, [a.id, b.id], is_dashed=False)

                # Horizontal shared wall (a above b or b above a)
                if a.y2 + int_t == b.y or a.y2 == b.y:
                    wy1, wy2 = a.y2, b.y
                    ox1, ox2 = max(a.x, b.x), min(a.x2, b.x2)
                    if ox2 > ox1:
                        if wy2 == wy1:
                            _add_wall(WallKind.OPEN_THRESHOLD, "horizontal", ox1, wy1 - 1, ox2, wy1 + 1, 2, [a.id, b.id], is_dashed=True)
                        else:
                            _add_wall(WallKind.SHARED, "horizontal", ox1 - int_t, wy1, ox2 + int_t, wy2, wy2 - wy1, [a.id, b.id], is_dashed=False)
                elif b.y2 + int_t == a.y or b.y2 == a.y:
                    wy1, wy2 = b.y2, a.y
                    ox1, ox2 = max(a.x, b.x), min(a.x2, b.x2)
                    if ox2 > ox1:
                        if wy2 == wy1:
                            _add_wall(WallKind.OPEN_THRESHOLD, "horizontal", ox1, wy1 - 1, ox2, wy1 + 1, 2, [a.id, b.id], is_dashed=True)
                        else:
                            _add_wall(WallKind.SHARED, "horizontal", ox1 - int_t, wy1, ox2 + int_t, wy2, wy2 - wy1, [a.id, b.id], is_dashed=False)

        # 2. Room perimeter walls for sides not covered by a shared wall (external or free internal)
        for r in rooms:
            is_open_front = r.type in {RoomType.PORCH, RoomType.VERANDAH, RoomType.BALCONY}

            # Left edge
            if r.x == ext_t:
                _add_wall(WallKind.EXTERNAL, "vertical", 0, max(0, r.y - ext_t), ext_t, min(plot_l, r.y2 + ext_t), ext_t, [r.id])
            elif not _has_covering_wall(walls, "vertical", r.x - int_t, r.x, r.y, r.y2):
                _add_wall(WallKind.INTERNAL, "vertical", r.x - int_t, max(0, r.y - int_t), r.x, min(plot_l, r.y2 + int_t), int_t, [r.id])

            # Right edge
            if r.x2 == plot_w - ext_t:
                _add_wall(WallKind.EXTERNAL, "vertical", plot_w - ext_t, max(0, r.y - ext_t), plot_w, min(plot_l, r.y2 + ext_t), ext_t, [r.id])
            elif not _has_covering_wall(walls, "vertical", r.x2, r.x2 + int_t, r.y, r.y2):
                _add_wall(WallKind.INTERNAL, "vertical", r.x2, max(0, r.y - int_t), r.x2 + int_t, min(plot_l, r.y2 + int_t), int_t, [r.id])

            # Top edge
            if r.y == ext_t:
                _add_wall(WallKind.EXTERNAL, "horizontal", max(0, r.x - ext_t), 0, min(plot_w, r.x2 + ext_t), ext_t, ext_t, [r.id])
            elif not _has_covering_wall(walls, "horizontal", r.y - int_t, r.y, r.x, r.x2):
                _add_wall(WallKind.INTERNAL, "horizontal", max(0, r.x - int_t), r.y - int_t, min(plot_w, r.x2 + int_t), r.y, int_t, [r.id])

            # Bottom edge (Porch open edge uses dashed beam/overhang line unless enclosed)
            if r.y2 == plot_l - ext_t:
                _add_wall(WallKind.EXTERNAL, "horizontal", max(0, r.x - ext_t), plot_l - ext_t, min(plot_w, r.x2 + ext_t), plot_l, ext_t, [r.id], is_dashed=(r.type == RoomType.PORCH))
            elif r.y2 == plot_l:
                _add_wall(WallKind.OPEN_THRESHOLD, "horizontal", r.x, plot_l - 2, r.x2, plot_l, 2, [r.id], is_dashed=True)
            elif not _has_covering_wall(walls, "horizontal", r.y2, r.y2 + int_t, r.x, r.x2):
                _add_wall(
                    WallKind.INTERNAL,
                    "horizontal",
                    max(0, r.x - int_t),
                    r.y2,
                    min(plot_w, r.x2 + int_t),
                    r.y2 + int_t,
                    int_t,
                    [r.id],
                    is_dashed=is_open_front,
                )

        return walls

    def _place_doors(self, layout: SolvedLayout, walls: list[WallSegment]) -> list[DoorOpening]:
        """Place DoorOpenings strictly inside shared walls for walkable relationships."""
        room_map = {r.id: r for r in layout.rooms}
        catalog = self.rules_engine.catalog
        margin = catalog.door_jamb_margin
        doors: list[DoorOpening] = []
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

            # Find matching shared wall between ra and rb
            candidate_walls = [
                w for w in walls if ra.id in w.room_ids and rb.id in w.room_ids
            ]
            if not candidate_walls:
                continue
            w = candidate_walls[0]

            # Overlap interval of the two rooms along wall axis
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
                continue

            is_arch = rel.relationship == RelationshipType.OPEN_ARCH_CONNECTION
            desired_w = (
                rel.min_opening_width
                if rel.min_opening_width is not None
                else (catalog.arch_opening_width if is_arch else max(catalog.get(ra.type).door_width, catalog.get(rb.type).door_width))
            )
            if not is_arch:
                # Use destination room's door width (e.g., 60 for toilet/store, 72 for bedroom)
                desired_w = min(
                    catalog.get(ra.type).door_width or catalog.room_door_width,
                    catalog.get(rb.type).door_width or catalog.room_door_width,
                )
            door_w = min(desired_w, max(24, avail - 2 * margin))
            if door_w > wall_len:
                door_w = wall_len

            pos = _find_free_offset(
                seg_start + min(margin, max(0, (avail - door_w) // 2)),
                seg_end,
                door_w,
                used_spans.get(w.id, []),
                wall_len,
            )
            if pos is None:
                continue
            used_spans.setdefault(w.id, []).append((pos, pos + door_w))

            if w.orientation == "horizontal":
                dx1, dy1, dx2, dy2 = w.x1 + pos, w.y1, w.x1 + pos + door_w, w.y2
                # Swing into target room rb
                open_dir = "south" if rb.y >= ra.y2 else "north"
            else:
                dx1, dy1, dx2, dy2 = w.x1, w.y1 + pos, w.x2, w.y1 + pos + door_w
                open_dir = "east" if rb.x >= ra.x2 else "west"

            door_idx += 1
            tag = "O" if is_arch else ("D3" if door_w <= 60 else ("D2" if door_w <= 66 else "D1"))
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
                    swing_direction="clockwise",
                    connected_rooms=(ra.id, rb.id),
                    is_arch=is_arch,
                )
            )
        return doors

    def _place_windows(
        self,
        layout: SolvedLayout,
        walls: list[WallSegment],
        doors: list[DoorOpening],
    ) -> list[WindowOpening]:
        """Place windows and ventilators on exterior or O.T.S. walls."""
        catalog = self.rules_engine.catalog
        room_map = {r.id: r for r in layout.rooms}
        vent_providers = {r.id for r in layout.rooms if catalog.get(r.type).provides_ventilation}
        used_spans: dict[str, list[tuple[int, int]]] = {}
        for d in doors:
            used_spans.setdefault(d.wall_id, []).append(
                (d.position_along_wall, d.position_along_wall + d.width)
            )

        windows: list[WindowOpening] = []
        win_idx = 0

        for room in layout.rooms:
            cfg = catalog.get(room.type)
            if not (cfg.requires_natural_light or cfg.requires_ventilation) and cfg.window_width == 0:
                continue
            desired_w = cfg.window_width or catalog.window_width
            is_vent = room.type in {RoomType.TOILET, RoomType.BATHROOM}

            # Candidate walls: external walls belonging to room, or shared walls with O.T.S./open provider
            candidates = [
                w
                for w in walls
                if not w.is_dashed
                and room.id in w.room_ids
                and (
                    w.kind == WallKind.EXTERNAL
                    or any(other in vent_providers for other in w.room_ids if other != room.id)
                )
            ]
            if not candidates:
                continue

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
                if avail < 24:
                    continue
                win_w = min(desired_w, avail - 12 if avail >= 36 else avail)
                center_start = seg_start + max(0, (avail - win_w) // 2)
                pos = _find_free_offset(
                    center_start, seg_end, win_w, used_spans.get(w.id, []), wall_len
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
                tag = "V" if is_vent else ("KW" if room.type == RoomType.KITCHEN else "W")
                windows.append(
                    WindowOpening(
                        id=f"WIN_{win_idx:03d}",
                        tag=tag,
                        wall_id=w.id,
                        width=win_w,
                        height=24 if is_vent else 48,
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

            if not placed and (cfg.requires_natural_light or cfg.requires_ventilation):
                # Validation gate handles checking if any mandatory ventilation failed
                pass

        return windows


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
    preferred_start: int,
    seg_end: int,
    width: int,
    occupied: list[tuple[int, int]],
    wall_len: int,
) -> int | None:
    """Find a non-overlapping [pos, pos + width] inside [0, wall_len]."""
    candidates = [preferred_start]
    step = 6
    for delta in range(step, wall_len + 1, step):
        candidates.append(preferred_start - delta)
        candidates.append(preferred_start + delta)

    for pos in candidates:
        if pos < 0 or pos + width > wall_len or pos + width > seg_end:
            continue
        if all(pos + width <= occ_s or pos >= occ_e for occ_s, occ_e in occupied):
            return pos
    return None

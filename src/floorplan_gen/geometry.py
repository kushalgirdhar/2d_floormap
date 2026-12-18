"""Shapely-based Wall, Junction, Door, and Window Geometry Generator.

Converts an integer SolvedLayout (including L-shaped/stepped multi-rect rooms)
into an authoritative GeometryModel without mutating room dimensions or
silently dropping mandatory openings.
"""

from __future__ import annotations

from dataclasses import dataclass

from shapely.geometry import Point, box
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
    StyleConfig,
    WallKind,
    WallSegment,
    WindowOpening,
)
from floorplan_gen.units import UNITS_PER_INCH, units_to_inches


def select_main_gate_span_units(
    layout: SolvedLayout,
    st: StyleConfig,
) -> tuple[SolvedRoom, int, int, int, int] | None:
    """Resolve front Main Gate host room and (gx1_u, gx2_u, gate_w_u, pillar_u) in half-inch units.

    Only rooms matching `st.main_gate_room_priority` (e.g. porch -> lobby -> living_room)
    on the front edge may host the Main Gate; private/service rooms are never selected.
    """
    if not st.show_main_gate or not layout.rooms:
        return None
    if layout.open_sides and PlotSide.FRONT not in set(layout.open_sides):
        return None

    front_threshold = layout.plot_length - layout.external_wall_thickness
    front_rooms = [r for r in layout.rooms if r.y2 >= front_threshold]
    if not front_rooms:
        return None

    gate_room: SolvedRoom | None = None
    for rtype in st.main_gate_room_priority:
        cand = [r for r in front_rooms if r.type == rtype]
        if cand:
            gate_room = max(cand, key=lambda r: r.width)
            break
    if gate_room is None:
        return None

    room_w_u = gate_room.x2 - gate_room.x
    pillar_u = min(
        int(round(st.main_gate_pillar_inches * UNITS_PER_INCH)),
        max(3 * UNITS_PER_INCH, int(round(room_w_u * 0.08))),
    )
    inner_u = max(12 * UNITS_PER_INCH, room_w_u - 2 * pillar_u)
    max_w_u = int(round(st.main_gate_max_width_inches * UNITS_PER_INCH))
    min_w_u = int(round(st.main_gate_min_width_inches * UNITS_PER_INCH))
    gate_w_u = min(max_w_u, max(min(inner_u, min_w_u), inner_u))
    mid_x_u = (gate_room.x + gate_room.x2) // 2
    gx1_u = mid_x_u - gate_w_u // 2
    gx2_u = gx1_u + gate_w_u
    return gate_room, gx1_u, gx2_u, gate_w_u, pillar_u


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


@dataclass(frozen=True)
class _BoundarySeg:
    """Single oriented boundary segment of a room polygon in half-inch units."""

    side: str  # "left", "right", "top", "bottom"
    fixed: int
    start: int
    end: int

    @property
    def orientation(self) -> str:
        return "vertical" if self.side in {"left", "right"} else "horizontal"


def _room_union_polygon(room: SolvedRoom):
    """Return Shapely union of all integer clear-internal rectangles of a room."""
    return unary_union([box(rc.x, rc.y, rc.x2, rc.y2) for rc in room.all_rects])


def _extract_room_boundary_segments(room: SolvedRoom, poly) -> list[_BoundarySeg]:
    """Extract merged orthogonal outer/hole boundary segments tagged by inward normal."""
    raw: list[_BoundarySeg] = []
    geoms = list(poly.geoms) if hasattr(poly, "geoms") else [poly]
    for g in geoms:
        if g.is_empty:
            continue
        for ring in [g.exterior, *g.interiors]:
            coords = list(ring.coords)
            for idx in range(len(coords) - 1):
                x1, y1 = int(round(coords[idx][0])), int(round(coords[idx][1]))
                x2, y2 = int(round(coords[idx + 1][0])), int(round(coords[idx + 1][1]))
                if x1 == x2 and y1 != y2:
                    s, e = min(y1, y2), max(y1, y2)
                    my = 0.5 * (s + e)
                    side = "left" if g.contains(Point(x1 + 0.25, my)) else "right"
                    raw.append(_BoundarySeg(side=side, fixed=x1, start=s, end=e))
                elif y1 == y2 and x1 != x2:
                    s, e = min(x1, x2), max(x1, x2)
                    mx = 0.5 * (s + e)
                    side = "top" if g.contains(Point(mx, y1 + 0.25)) else "bottom"
                    raw.append(_BoundarySeg(side=side, fixed=y1, start=s, end=e))

    # Merge any contiguous collinear segments with the same side & fixed coordinate
    merged: list[_BoundarySeg] = []
    by_key: dict[tuple[str, int], list[tuple[int, int]]] = {}
    for seg in raw:
        by_key.setdefault((seg.side, seg.fixed), []).append((seg.start, seg.end))
    for (side, fixed), spans in by_key.items():
        spans.sort()
        cur_s, cur_e = spans[0]
        for s, e in spans[1:]:
            if s <= cur_e:
                cur_e = max(cur_e, e)
            else:
                merged.append(_BoundarySeg(side=side, fixed=fixed, start=cur_s, end=cur_e))
                cur_s, cur_e = s, e
        merged.append(_BoundarySeg(side=side, fixed=fixed, start=cur_s, end=cur_e))
    return merged


class GeometryBuilder:
    """Constructs unified walls (no duplicates), doors, and windows from SolvedLayout."""

    def __init__(self, rules_engine: ArchitecturalRulesEngine) -> None:
        self.rules_engine = rules_engine

    def build(self, layout: SolvedLayout) -> GeometryArtifacts:
        """Build walls, openings, and Shapely-validated wall polygons without mutating input."""
        layout_copy = layout.model_copy(deep=True)
        room_polys_units = {r.id: _room_union_polygon(r) for r in layout_copy.rooms}
        room_segs = {
            r.id: _extract_room_boundary_segments(r, room_polys_units[r.id])
            for r in layout_copy.rooms
        }

        walls = self._build_deduplicated_walls(layout_copy, room_polys_units, room_segs)
        doors, unplaced_doors = self._place_doors(layout_copy, walls, room_segs)
        windows, unplaced_windows = self._place_windows(layout_copy, walls, doors, room_segs)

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
        room_clear_cuts = [
            box(
                units_to_inches(rc.x),
                units_to_inches(rc.y),
                units_to_inches(rc.x2),
                units_to_inches(rc.y2),
            )
            for r in layout_copy.rooms
            for rc in r.all_rects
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
            ] + room_clear_cuts
            gate_info = select_main_gate_span_units(layout_copy, self.rules_engine.catalog.style)
            front_open_types = set(self.rules_engine.catalog.solver_config.front_open_room_types)
            if gate_info is not None:
                gate_room, gx1_u, gx2_u, _, _ = gate_info
                if gate_room.type not in front_open_types:
                    opening_cuts.append(
                        box(
                            units_to_inches(gx1_u),
                            units_to_inches(layout_copy.plot_length - layout_copy.external_wall_thickness),
                            units_to_inches(gx2_u),
                            units_to_inches(layout_copy.plot_length),
                        )
                    )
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

        room_poly_coords: dict[str, list[tuple[float, float]]] = {}
        for r in layout_copy.rooms:
            upoly = room_polys_units[r.id]
            rep_poly = (
                max(upoly.geoms, key=lambda g: g.area)
                if hasattr(upoly, "geoms")
                else upoly
            )
            room_poly_coords[r.id] = [
                (units_to_inches(float(px)), units_to_inches(float(py)))
                for px, py in rep_poly.exterior.coords
            ]

        return GeometryArtifacts(
            model=geom_model,
            wall_solid_polygons=carved_polys,
            room_polygons=room_poly_coords,
        )

    def _build_deduplicated_walls(
        self,
        layout: SolvedLayout,
        room_polys_units: dict[str, object],
        room_segs: dict[str, list[_BoundarySeg]],
    ) -> list[WallSegment]:
        """Generate perimeter and shared partition walls across polygon rooms with zero duplicates."""
        ext_t = layout.external_wall_thickness
        int_t = layout.internal_wall_thickness
        plot_w = layout.plot_width
        plot_l = layout.plot_length
        scfg = self.rules_engine.catalog.solver_config
        threshold_t = max(1, self.rules_engine.catalog.open_threshold_thickness)
        threshold_half = threshold_t // 2
        front_open_types = set(scfg.front_open_room_types)
        open_stair_types = set(scfg.open_stair_threshold_types)
        room_map = {r.id: r for r in layout.rooms}
        stair_arch_pairs = {
            tuple(sorted((r.source, r.target)))
            for r in layout.relationships
            if r.relationship == RelationshipType.OPEN_ARCH_CONNECTION
        }
        stairs_with_arch = {
            rid
            for r in layout.relationships
            if r.relationship == RelationshipType.OPEN_ARCH_CONNECTION
            for rid in (r.source, r.target)
            if room_map.get(rid) and room_map[rid].type == RoomType.STAIRCASE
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
            exterior_side: PlotSide | None = None,
            is_dashed: bool = False,
        ) -> None:
            nonlocal wall_idx
            if not is_dashed:
                # Trim end-cap extensions cleanly so solid walls never protrude into another room's clear interior
                for room in layout.rooms:
                    for rc in room.all_rects:
                        if orientation == "horizontal" and rc.y <= y1 and rc.y2 >= y2:
                            if rc.x < x2 and rc.x2 > x1:
                                if rc.x <= x1 < rc.x2:
                                    x1 = rc.x2
                                elif rc.x < x2 <= rc.x2:
                                    x2 = rc.x
                        elif orientation == "vertical" and rc.x <= x1 and rc.x2 >= x2:
                            if rc.y < y2 and rc.y2 > y1:
                                if rc.y <= y1 < rc.y2:
                                    y1 = rc.y2
                                elif rc.y < y2 <= rc.y2:
                                    y2 = rc.y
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

        def _is_open_stair_pair(a: SolvedRoom, b: SolvedRoom) -> bool:
            if a.type == RoomType.STAIRCASE:
                stair_r, other_r = a, b
            elif b.type == RoomType.STAIRCASE:
                stair_r, other_r = b, a
            else:
                return False
            if stair_r.id in stairs_with_arch:
                return tuple(sorted((a.id, b.id))) in stair_arch_pairs
            return other_r.type in open_stair_types

        def _add_shared_edges(a: SolvedRoom, b: SolvedRoom) -> None:
            segs_a = room_segs[a.id]
            segs_b = room_segs[b.id]
            open_stair = _is_open_stair_pair(a, b)

            # Vertical shared segments
            for left_segs, right_segs in ((segs_a, segs_b), (segs_b, segs_a)):
                for ls in left_segs:
                    if ls.side != "right":
                        continue
                    for rs in right_segs:
                        if rs.side != "left":
                            continue
                        if ls.fixed + int_t == rs.fixed or ls.fixed == rs.fixed:
                            oy1 = max(ls.start, rs.start)
                            oy2 = min(ls.end, rs.end)
                            if oy2 <= oy1:
                                continue
                            wx1, wx2 = ls.fixed, rs.fixed
                            if wx2 == wx1 or open_stair:
                                mid = (wx1 + wx2) // 2
                                tx1 = mid - threshold_half
                                tx2 = tx1 + threshold_t
                                _add_wall(
                                    WallKind.OPEN_THRESHOLD,
                                    "vertical",
                                    tx1,
                                    oy1,
                                    tx2,
                                    oy2,
                                    threshold_t,
                                    [a.id, b.id],
                                    is_dashed=True,
                                )
                            else:
                                _add_wall(
                                    WallKind.SHARED,
                                    "vertical",
                                    wx1,
                                    max(0, oy1 - int_t),
                                    wx2,
                                    min(plot_l, oy2 + int_t),
                                    wx2 - wx1,
                                    [a.id, b.id],
                                )

            # Horizontal shared segments
            for top_segs, bot_segs in ((segs_a, segs_b), (segs_b, segs_a)):
                for ts in top_segs:
                    if ts.side != "bottom":
                        continue
                    for bs in bot_segs:
                        if bs.side != "top":
                            continue
                        if ts.fixed + int_t == bs.fixed or ts.fixed == bs.fixed:
                            ox1 = max(ts.start, bs.start)
                            ox2 = min(ts.end, bs.end)
                            if ox2 <= ox1:
                                continue
                            wy1, wy2 = ts.fixed, bs.fixed
                            if wy2 == wy1 or open_stair:
                                mid = (wy1 + wy2) // 2
                                ty1 = mid - threshold_half
                                ty2 = ty1 + threshold_t
                                _add_wall(
                                    WallKind.OPEN_THRESHOLD,
                                    "horizontal",
                                    ox1,
                                    ty1,
                                    ox2,
                                    ty2,
                                    threshold_t,
                                    [a.id, b.id],
                                    is_dashed=True,
                                )
                            else:
                                _add_wall(
                                    WallKind.SHARED,
                                    "horizontal",
                                    max(0, ox1 - int_t),
                                    wy1,
                                    min(plot_w, ox2 + int_t),
                                    wy2,
                                    wy2 - wy1,
                                    [a.id, b.id],
                                )

        rooms = layout.rooms
        open_set = set(layout.open_sides)
        padded_interior = unary_union(
            [
                box(rc.x - int_t, rc.y - int_t, rc.x2 + int_t, rc.y2 + int_t)
                for rm in rooms
                for rc in rm.all_rects
            ]
        ) if rooms else box(0, 0, 0, 0)
        interior_free = box(ext_t, ext_t, plot_w - ext_t, plot_l - ext_t).difference(padded_interior)
        free_comps = list(interior_free.geoms) if hasattr(interior_free, "geoms") else [interior_free]
        outdoor_geoms = [
            fg
            for fg in free_comps
            if not fg.is_empty
            and fg.area > 1.0
            and (
                (PlotSide.FRONT in open_set and fg.bounds[3] >= plot_l - ext_t - 1e-6)
                or (PlotSide.REAR in open_set and fg.bounds[1] <= ext_t + 1e-6)
                or (PlotSide.LEFT in open_set and fg.bounds[0] <= ext_t + 1e-6)
                or (PlotSide.RIGHT in open_set and fg.bounds[2] >= plot_w - ext_t - 1e-6)
            )
        ]

        def _is_outdoor_pocket(seg: _BoundarySeg) -> bool:
            if not outdoor_geoms:
                return False
            probe = ext_t + int_t
            if seg.side == "left":
                pbox = box(max(ext_t, seg.fixed - probe), seg.start, seg.fixed, seg.end)
            elif seg.side == "right":
                pbox = box(seg.fixed, seg.start, min(plot_w - ext_t, seg.fixed + probe), seg.end)
            elif seg.side == "top":
                pbox = box(seg.start, max(ext_t, seg.fixed - probe), seg.end, seg.fixed)
            else:
                pbox = box(seg.start, seg.fixed, seg.end, min(plot_l - ext_t, seg.fixed + probe))
            return any(og.intersects(pbox) and og.intersection(pbox).area > 1e-6 for og in outdoor_geoms)

        # 1. Shared edges across all room pairs
        for i in range(len(rooms)):
            for j in range(i + 1, len(rooms)):
                _add_shared_edges(rooms[i], rooms[j])

        # 2. Perimeter walls along uncovered outer/inset polygon boundary spans
        for r in rooms:
            is_open_front = r.type in front_open_types
            for seg in room_segs[r.id]:
                if seg.side == "left":
                    if seg.fixed == ext_t:
                        _add_wall(
                            WallKind.EXTERNAL,
                            "vertical",
                            0,
                            max(0, seg.start - ext_t),
                            ext_t,
                            min(plot_l, seg.end + ext_t),
                            ext_t,
                            [r.id],
                            exterior_side=PlotSide.LEFT,
                        )
                    else:
                        uncovered = _uncovered_spans(walls, "vertical", seg.fixed - int_t, seg.fixed, seg.start, seg.end)
                        if not uncovered:
                            continue
                        has_neighbor = _poly_on_other_side(room_polys_units, r.id, seg, ext_t)
                        inset_t = ext_t if (seg.fixed >= ext_t and not has_neighbor and _is_outdoor_pocket(seg)) else int_t
                        for us, ue in uncovered:
                            _add_wall(
                                WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                                "vertical",
                                max(0, seg.fixed - inset_t),
                                max(0, us - inset_t),
                                seg.fixed,
                                min(plot_l, ue + inset_t),
                                inset_t,
                                [r.id],
                                exterior_side=PlotSide.LEFT if inset_t == ext_t else None,
                            )

                elif seg.side == "right":
                    if seg.fixed == plot_w - ext_t:
                        _add_wall(
                            WallKind.EXTERNAL,
                            "vertical",
                            plot_w - ext_t,
                            max(0, seg.start - ext_t),
                            plot_w,
                            min(plot_l, seg.end + ext_t),
                            ext_t,
                            [r.id],
                            exterior_side=PlotSide.RIGHT,
                        )
                    else:
                        uncovered = _uncovered_spans(walls, "vertical", seg.fixed, seg.fixed + int_t, seg.start, seg.end)
                        if not uncovered:
                            continue
                        has_neighbor = _poly_on_other_side(room_polys_units, r.id, seg, ext_t)
                        inset_t = ext_t if (plot_w - seg.fixed >= ext_t and not has_neighbor and _is_outdoor_pocket(seg)) else int_t
                        for us, ue in uncovered:
                            _add_wall(
                                WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                                "vertical",
                                seg.fixed,
                                max(0, us - inset_t),
                                min(plot_w, seg.fixed + inset_t),
                                min(plot_l, ue + inset_t),
                                inset_t,
                                [r.id],
                                exterior_side=PlotSide.RIGHT if inset_t == ext_t else None,
                            )

                elif seg.side == "top":
                    if seg.fixed == ext_t:
                        _add_wall(
                            WallKind.EXTERNAL,
                            "horizontal",
                            max(0, seg.start - ext_t),
                            0,
                            min(plot_w, seg.end + ext_t),
                            ext_t,
                            ext_t,
                            [r.id],
                            exterior_side=PlotSide.REAR,
                        )
                    else:
                        uncovered = _uncovered_spans(walls, "horizontal", seg.fixed - int_t, seg.fixed, seg.start, seg.end)
                        if not uncovered:
                            continue
                        has_neighbor = _poly_on_other_side(room_polys_units, r.id, seg, ext_t)
                        inset_t = ext_t if (seg.fixed >= ext_t and not has_neighbor and _is_outdoor_pocket(seg)) else int_t
                        for us, ue in uncovered:
                            _add_wall(
                                WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                                "horizontal",
                                max(0, us - inset_t),
                                max(0, seg.fixed - inset_t),
                                min(plot_w, ue + inset_t),
                                seg.fixed,
                                inset_t,
                                [r.id],
                                exterior_side=PlotSide.REAR if inset_t == ext_t else None,
                            )

                elif seg.side == "bottom":
                    if seg.fixed == plot_l - ext_t:
                        _add_wall(
                            WallKind.EXTERNAL,
                            "horizontal",
                            max(0, seg.start - ext_t),
                            plot_l - ext_t,
                            min(plot_w, seg.end + ext_t),
                            plot_l,
                            ext_t,
                            [r.id],
                            exterior_side=PlotSide.FRONT,
                            is_dashed=is_open_front,
                        )
                    elif seg.fixed == plot_l:
                        _add_wall(
                            WallKind.OPEN_THRESHOLD,
                            "horizontal",
                            seg.start,
                            max(0, plot_l - threshold_t),
                            seg.end,
                            plot_l,
                            threshold_t,
                            [r.id],
                            exterior_side=PlotSide.FRONT,
                            is_dashed=True,
                        )
                    else:
                        uncovered = _uncovered_spans(walls, "horizontal", seg.fixed, seg.fixed + int_t, seg.start, seg.end)
                        if not uncovered:
                            continue
                        has_neighbor = _poly_on_other_side(room_polys_units, r.id, seg, ext_t)
                        inset_t = ext_t if (plot_l - seg.fixed >= ext_t and not has_neighbor and _is_outdoor_pocket(seg)) else int_t
                        for us, ue in uncovered:
                            _add_wall(
                                WallKind.EXTERNAL if inset_t == ext_t else WallKind.INTERNAL,
                                "horizontal",
                                max(0, us - inset_t),
                                seg.fixed,
                                min(plot_w, ue + inset_t),
                                min(plot_l, seg.fixed + inset_t),
                                inset_t,
                                [r.id],
                                exterior_side=PlotSide.FRONT if inset_t == ext_t else None,
                                is_dashed=is_open_front,
                            )

        # Close interior gaps along non-open neighbor outer perimeter walls between true boundary segments
        open_set = set(layout.open_sides)
        for side, orient, fixed_lo, fixed_hi in (
            (PlotSide.LEFT, "vertical", 0, ext_t),
            (PlotSide.RIGHT, "vertical", plot_w - ext_t, plot_w),
            (PlotSide.REAR, "horizontal", 0, ext_t),
        ):
            if side in open_set:
                continue
            ext_side_walls = [
                w
                for w in walls
                if w.kind == WallKind.EXTERNAL
                and w.exterior_side == side
                and not w.is_dashed
                and (
                    (orient == "vertical" and w.x1 == fixed_lo and w.x2 == fixed_hi)
                    or (orient == "horizontal" and w.y1 == fixed_lo and w.y2 == fixed_hi)
                )
            ]
            if len(ext_side_walls) < 2:
                continue
            if orient == "vertical":
                span_lo = min(w.y1 for w in ext_side_walls)
                span_hi = max(w.y2 for w in ext_side_walls)
                gaps = _uncovered_spans(walls, "vertical", fixed_lo, fixed_hi, span_lo, span_hi)
                for gs, ge in gaps:
                    _add_wall(WallKind.EXTERNAL, "vertical", fixed_lo, gs, fixed_hi, ge, ext_t, [], exterior_side=side)
            else:
                span_lo = min(w.x1 for w in ext_side_walls)
                span_hi = max(w.x2 for w in ext_side_walls)
                gaps = _uncovered_spans(walls, "horizontal", fixed_lo, fixed_hi, span_lo, span_hi)
                for gs, ge in gaps:
                    _add_wall(WallKind.EXTERNAL, "horizontal", gs, fixed_lo, ge, fixed_hi, ext_t, [], exterior_side=side)

        return walls

    def _place_doors(
        self,
        layout: SolvedLayout,
        walls: list[WallSegment],
        room_segs: dict[str, list[_BoundarySeg]],
    ) -> tuple[list[DoorOpening], list[tuple[str, str]]]:
        """Place DoorOpenings strictly inside shared polygon walls; track unplaced mandatory pairs."""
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
            if {ra.type, rb.type} & {RoomType.PUJA} and {ra.type, rb.type} & {RoomType.BEDROOM, RoomType.TOILET}:
                continue
            if RoomType.OTS in {ra.type, rb.type}:
                continue
            if ra.type == RoomType.TOILET and rb.type == RoomType.TOILET:
                continue

            ext_t = layout.external_wall_thickness
            plot_w = layout.plot_width
            plot_l = layout.plot_length

            def _is_exterior_wall(w: WallSegment) -> bool:
                if w.kind == WallKind.EXTERNAL or w.exterior_side is not None:
                    return True
                if w.orientation == "horizontal":
                    return w.y2 <= ext_t or w.y1 >= plot_l - ext_t
                return w.x2 <= ext_t or w.x1 >= plot_w - ext_t

            def _has_usable_room_depth(room: SolvedRoom, w: WallSegment, seg_s: int, seg_e: int, min_depth: int = 48) -> bool:
                g_s = (w.x1 if w.orientation == "horizontal" else w.y1) + seg_s
                g_e = (w.x1 if w.orientation == "horizontal" else w.y1) + seg_e
                tol = max(w.thickness, layout.internal_wall_thickness)
                for rc in room.all_rects:
                    if w.orientation == "horizontal":
                        if rc.x < g_e and rc.x2 > g_s and (abs(rc.y2 - w.y1) <= tol or abs(rc.y - w.y2) <= tol):
                            if rc.length >= min_depth:
                                return True
                    else:
                        if rc.y < g_e and rc.y2 > g_s and (abs(rc.x2 - w.x1) <= tol or abs(rc.x - w.x2) <= tol):
                            if rc.width >= min_depth:
                                return True
                return False

            candidate_walls = [
                w for w in walls
                if ra.id in w.room_ids and rb.id in w.room_ids and not _is_exterior_wall(w)
            ]
            if not candidate_walls:
                if rel.mandatory:
                    unplaced.append((ra.id, rb.id))
                continue

            best_wall_choice: tuple[tuple[int, int], WallSegment, int, int, _BoundarySeg, _BoundarySeg] | None = None
            for cand_w in candidate_walls:
                match = _shared_contact_on_wall(
                    cand_w,
                    room_segs[ra.id],
                    room_segs[rb.id],
                    int_t=layout.internal_wall_thickness,
                )
                if match is None:
                    continue
                seg_s, seg_e, seg_a, seg_b = match
                if not (
                    _has_usable_room_depth(ra, cand_w, seg_s, seg_e)
                    and _has_usable_room_depth(rb, cand_w, seg_s, seg_e)
                ):
                    continue
                span_len = seg_e - seg_s
                is_clean_interior = 1 if (
                    cand_w.x1 > ext_t and cand_w.x2 < plot_w - ext_t
                    and cand_w.y1 > ext_t and cand_w.y2 < plot_l - ext_t
                ) else 0
                score = (is_clean_interior, span_len)
                if best_wall_choice is None or score > best_wall_choice[0]:
                    best_wall_choice = (score, cand_w, seg_s, seg_e, seg_a, seg_b)

            if best_wall_choice is None:
                if rel.mandatory:
                    unplaced.append((ra.id, rb.id))
                continue

            _, w, seg_start, seg_end, _seg_a, seg_b = best_wall_choice
            avail = seg_end - seg_start
            wall_len = (w.x2 - w.x1) if w.orientation == "horizontal" else (w.y2 - w.y1)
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
            min_door = (
                min(desired_w, ocfg.room_door_width)
                if (desired_w >= ocfg.room_door_width and avail >= ocfg.room_door_width)
                else min(desired_w, ocfg.service_door_width)
            )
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
                open_dir = "south" if seg_b.side == "top" else "north"
                hinge_at_end = (dx1 - seg_b.start) > (seg_b.end - dx2)
            else:
                dx1, dy1, dx2, dy2 = w.x1, w.y1 + pos, w.x2, w.y1 + pos + door_w
                open_dir = "east" if seg_b.side == "left" else "west"
                hinge_at_end = (dy1 - seg_b.start) > (seg_b.end - dy2)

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
        room_segs: dict[str, list[_BoundarySeg]],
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
        gate_info = select_main_gate_span_units(layout, catalog.style)
        front_open_types = set(catalog.solver_config.front_open_room_types)
        if gate_info is not None:
            gate_room, gx1_u, gx2_u, _, _ = gate_info
            if gate_room.type not in front_open_types:
                for w in walls:
                    if (
                        w.orientation == "horizontal"
                        and w.kind == WallKind.EXTERNAL
                        and w.exterior_side == PlotSide.FRONT
                        and gate_room.id in w.room_ids
                        and w.x1 < gx2_u
                        and w.x2 > gx1_u
                    ):
                        rel_s = max(0, gx1_u - w.x1 - ocfg.door_jamb_margin)
                        rel_e = min(w.x2 - w.x1, gx2_u - w.x1 + ocfg.door_jamb_margin)
                        if rel_e > rel_s:
                            used_spans.setdefault(w.id, []).append((rel_s, rel_e))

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
                spans = _room_spans_on_wall(w, room_segs[room.id])
                if not spans:
                    continue
                for seg_start, seg_end in sorted(spans, key=lambda sp: -(sp[1] - sp[0])):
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
                if placed:
                    break

            if not placed and needs_win:
                unplaced_required.append(room.id)

        return windows, unplaced_required


def _shared_contact_on_wall(
    w: WallSegment,
    segs_a: list[_BoundarySeg],
    segs_b: list[_BoundarySeg],
    int_t: int = 9,
) -> tuple[int, int, _BoundarySeg, _BoundarySeg] | None:
    """Return (seg_start, seg_end, seg_a, seg_b) in wall-local coords for touching sides on `w`."""
    best: tuple[int, int, int, _BoundarySeg, _BoundarySeg] | None = None
    w_start = w.x1 if w.orientation == "horizontal" else w.y1
    w_len = (w.x2 - w.x1) if w.orientation == "horizontal" else (w.y2 - w.y1)
    expected_pair = {("top", "bottom"), ("bottom", "top")} if w.orientation == "horizontal" else {("left", "right"), ("right", "left")}
    w_t1, w_t2 = (w.y1, w.y2) if w.orientation == "horizontal" else (w.x1, w.x2)

    for sa in segs_a:
        if sa.orientation != w.orientation:
            continue
        for sb in segs_b:
            if sb.orientation != w.orientation or (sa.side, sb.side) not in expected_pair:
                continue
            low_f, high_f = min(sa.fixed, sb.fixed), max(sa.fixed, sb.fixed)
            if high_f - low_f > int_t:
                continue
            open_thresh_tol = max(1, (w.thickness + 1) // 2)
            matches_thickness = (w_t1 <= low_f and high_f <= w_t2) or (
                w.kind == WallKind.OPEN_THRESHOLD and (low_f - open_thresh_tol) <= w_t1 and w_t2 <= (high_f + open_thresh_tol)
            )
            if not matches_thickness:
                continue
            ov1 = max(sa.start, sb.start) - w_start
            ov2 = min(sa.end, sb.end) - w_start
            ov1_c = max(0, ov1)
            ov2_c = min(w_len, ov2)
            span = ov2_c - ov1_c
            if span > 0 and (best is None or span > best[0]):
                best = (span, ov1_c, ov2_c, sa, sb)

    if best is None:
        return None
    return best[1], best[2], best[3], best[4]


def _room_spans_on_wall(
    w: WallSegment,
    segs: list[_BoundarySeg],
) -> list[tuple[int, int]]:
    """Return wall-local [start, end] spans where `segs` touch wall `w`."""
    w_start = w.x1 if w.orientation == "horizontal" else w.y1
    w_len = (w.x2 - w.x1) if w.orientation == "horizontal" else (w.y2 - w.y1)
    w_t1, w_t2 = (w.y1, w.y2) if w.orientation == "horizontal" else (w.x1, w.x2)
    spans: list[tuple[int, int]] = []
    for seg in segs:
        if seg.orientation != w.orientation:
            continue
        if seg.fixed in (w_t1, w_t2) or (w_t1 <= seg.fixed <= w_t2):
            s = max(0, seg.start - w_start)
            e = min(w_len, seg.end - w_start)
            if e > s:
                spans.append((s, e))
    return spans


def _poly_on_other_side(
    room_polys_units: dict[str, object],
    room_id: str,
    seg: _BoundarySeg,
    probe: int,
) -> bool:
    """True if any other room polygon overlaps the band `probe` outside boundary `seg`."""
    if seg.side == "left":
        pbox = box(seg.fixed - probe, seg.start, seg.fixed, seg.end)
    elif seg.side == "right":
        pbox = box(seg.fixed, seg.start, seg.fixed + probe, seg.end)
    elif seg.side == "top":
        pbox = box(seg.start, seg.fixed - probe, seg.end, seg.fixed)
    else:
        pbox = box(seg.start, seg.fixed, seg.end, seg.fixed + probe)

    for oid, opoly in room_polys_units.items():
        if oid == room_id:
            continue
        if opoly.intersects(pbox) and opoly.intersection(pbox).area > 1e-6:
            return True
    return False


def _uncovered_spans(
    walls: list[WallSegment],
    orientation: str,
    t1: int,
    t2: int,
    span_start: int,
    span_end: int,
) -> list[tuple[int, int]]:
    """Subtract existing walls (including perpendicular wall corners & open thresholds) covering [t1, t2]."""
    covered: list[tuple[int, int]] = []
    threshold_ends: set[int] = set()
    for w in walls:
        if orientation == "vertical":
            if w.orientation == "vertical":
                w_cov_t = (w.x1 <= t1 and w.x2 >= t2) or (
                    w.kind == WallKind.OPEN_THRESHOLD and w.x1 <= t2 and w.x2 >= t1
                )
                if w_cov_t and w.y2 > span_start and w.y1 < span_end:
                    s, e = max(span_start, w.y1), min(span_end, w.y2)
                    covered.append((s, e))
                    if w.kind == WallKind.OPEN_THRESHOLD:
                        threshold_ends.update((s, e))
            elif not w.is_dashed and w.x1 <= t1 and w.x2 >= t2 and w.y2 > span_start and w.y1 < span_end:
                covered.append((max(span_start, w.y1), min(span_end, w.y2)))
        else:
            if w.orientation == "horizontal":
                w_cov_t = (w.y1 <= t1 and w.y2 >= t2) or (
                    w.kind == WallKind.OPEN_THRESHOLD and w.y1 <= t2 and w.y2 >= t1
                )
                if w_cov_t and w.x2 > span_start and w.x1 < span_end:
                    s, e = max(span_start, w.x1), min(span_end, w.x2)
                    covered.append((s, e))
                    if w.kind == WallKind.OPEN_THRESHOLD:
                        threshold_ends.update((s, e))
            elif not w.is_dashed and w.y1 <= t1 and w.y2 >= t2 and w.x2 > span_start and w.x1 < span_end:
                covered.append((max(span_start, w.x1), min(span_end, w.x2)))

    if not covered:
        return [(span_start, span_end)]

    covered.sort()
    uncovered: list[tuple[int, int]] = []
    cur = span_start
    for cs, ce in covered:
        if cs > cur:
            uncovered.append((cur, cs))
        cur = max(cur, ce)
    if cur < span_end:
        uncovered.append((cur, span_end))

    strip_t = max(1, t2 - t1)
    return [
        (s, e)
        for s, e in uncovered
        if e > s and not ((e - s) <= strip_t and (s in threshold_ends or e in threshold_ends))
    ]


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

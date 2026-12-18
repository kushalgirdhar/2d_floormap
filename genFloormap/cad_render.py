"""CAD polygon geometry builder, symbol generators, SVG/DXF renderers, and export pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from pathlib import Path

import cairosvg
import drawsvg as draw
import ezdxf
from shapely.geometry import Point, box
from shapely.ops import unary_union

from models import (
    DoorOpening,
    GeometryModel,
    PlotSide,
    PlotSpec,
    RelationshipType,
    RoomRect,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    StaircaseSpec,
    StyleConfig,
    ValidationGateError,
    WallKind,
    WallSegment,
    WindowOpening,
    UNITS_PER_INCH,
    format_imperial,
    units_to_inches,
    units_to_sqft,
    validate_geometry_gate,
    validate_layout_gate,
)
from rules import ArchitecturalRulesEngine
from solver import LayoutSolver, TopologyBuilder, TopologyPlan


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


# ==============================================================================
# GEOMETRY BUILDER
# ==============================================================================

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

        # Seal small interior pockets between outer boundary walls on closed neighbor sides
        open_sides = set(layout.open_sides)
        for side, orient, fixed_lo, fixed_hi in (
            (PlotSide.LEFT, "vertical", 0, ext_t),
            (PlotSide.RIGHT, "vertical", plot_w - ext_t, plot_w),
            (PlotSide.REAR, "horizontal", 0, ext_t),
        ):
            if side in open_sides:
                continue
            ext_side_walls = sorted(
                (
                    w
                    for w in walls
                    if w.exterior_side == side
                    and w.orientation == orient
                    and (
                        w.x1 == fixed_lo and w.x2 == fixed_hi
                        if orient == "vertical"
                        else w.y1 == fixed_lo and w.y2 == fixed_hi
                    )
                ),
                key=lambda w: w.y1 if orient == "vertical" else w.x1,
            )
            if len(ext_side_walls) < 2:
                continue
            spans = [
                (w.y1, w.y2) if orient == "vertical" else (w.x1, w.x2)
                for w in ext_side_walls
            ]
            merged: list[tuple[int, int]] = []
            for s, e in spans:
                if merged and s <= merged[-1][1]:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], e))
                else:
                    merged.append((s, e))
            for idx in range(len(merged) - 1):
                gap_s = merged[idx][1]
                gap_e = merged[idx + 1][0]
                if gap_e <= gap_s:
                    continue
                if orient == "vertical":
                    _add_wall(WallKind.EXTERNAL, "vertical", fixed_lo, gap_s, fixed_hi, gap_e, ext_t, [], exterior_side=side)
                else:
                    _add_wall(WallKind.EXTERNAL, "horizontal", gap_s, fixed_lo, gap_e, fixed_hi, ext_t, [], exterior_side=side)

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
            # Never place a Pooja door into Bedroom/Toilet, never place a door into OTS, and never Toilet-to-Toilet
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
                # Prefer interior walls away from OTS/outer corners when multiple contacts exist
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


# ==============================================================================
# CAD SYMBOLS
# ==============================================================================

@dataclass(frozen=True)
class LinePrimitive:
    x1: float
    y1: float
    x2: float
    y2: float
    stroke: str = "#000000"
    stroke_width: float = 0.8
    dasharray: str | None = None
    layer: str = "SYMBOLS"


@dataclass(frozen=True)
class ArcPrimitive:
    center_x: float
    center_y: float
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    radius: float
    sweep_flag: int  # 0 or 1 in SVG Y-down coordinates
    stroke: str = "#7A2E28"
    stroke_width: float = 0.7
    layer: str = "DOORS"


@dataclass(frozen=True)
class TextPrimitive:
    x: float
    y: float
    text: str
    font_size: float = 9.0
    fill: str = "#000000"
    anchor: str = "middle"
    rotate_deg: float = 0.0
    bold: bool = False
    layer: str = "LABELS"


@dataclass(frozen=True)
class SymbolBundle:
    doors: list[LinePrimitive | ArcPrimitive | TextPrimitive]
    windows: list[LinePrimitive | TextPrimitive]
    stairs: list[LinePrimitive | TextPrimitive]
    dimensions: list[LinePrimitive | TextPrimitive]
    labels: list[TextPrimitive]
    extras: list[LinePrimitive | ArcPrimitive | TextPrimitive]


def build_door_symbols(
    doors: list[DoorOpening],
    style: StyleConfig | None = None,
    show_tags: bool = True,
    room_map: dict[str, SolvedRoom] | None = None,
) -> list[LinePrimitive | ArcPrimitive | TextPrimitive]:
    """Generate CAD door leaf + 90-degree swing arc (or dashed arch)."""
    st = style or StyleConfig()
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive] = []

    for d in doors:
        x1 = units_to_inches(d.x1)
        y1 = units_to_inches(d.y1)
        x2 = units_to_inches(d.x2)
        y2 = units_to_inches(d.y2)
        w = units_to_inches(d.width)

        if d.is_arch:
            cx1, cy1 = x1, (y1 + y2) / 2.0
            cx2, cy2 = x2, (y1 + y2) / 2.0
            if (y2 - y1) > (x2 - x1):
                cx1, cy1 = (x1 + x2) / 2.0, y1
                cx2, cy2 = (x1 + x2) / 2.0, y2
            out.append(
                LinePrimitive(
                    cx1, cy1, cx2, cy2,
                    stroke=st.arch_color,
                    stroke_width=0.9,
                    dasharray=st.arch_dasharray,
                    layer="DOORS",
                )
            )
            if show_tags and d.tag:
                out.append(
                    TextPrimitive(
                        (cx1 + cx2) / 2.0,
                        (cy1 + cy2) / 2.0 - 4.0,
                        d.tag,
                        font_size=st.stair_font_size,
                        fill=st.label_color,
                        bold=True,
                        layer="DOORS",
                    )
                )
            continue

        is_horizontal = (x2 - x1) >= (y2 - y1)
        swing_in_micro = False
        if room_map and len(d.connected_rooms) >= 2:
            # Flip door tag onto parent side when swinging into micro or compact utility/puja rooms
            target_r = room_map.get(d.connected_rooms[1])
            if target_r is not None:
                tw_in = units_to_inches(target_r.width)
                th_in = units_to_inches(target_r.length)
                if (tw_in < 44.0 and th_in < 44.0) or (
                    target_r.type in (RoomType.TOILET, RoomType.PUJA)
                    and min(tw_in, th_in) < 60.0
                    and max(tw_in, th_in) < 72.0
                ):
                    swing_in_micro = True
        if is_horizontal:
            hx = x2 if d.hinge_at_end else x1
            latch_x = x1 if d.hinge_at_end else x2
            hy = y2 if d.opening_direction == "south" else y1
            tip_x = hx
            tip_y = hy + w if d.opening_direction == "south" else hy - w
            latch_y = hy
            if d.opening_direction == "south":
                sweep = 1 if d.hinge_at_end else 0
            else:
                sweep = 0 if d.hinge_at_end else 1
            tag_x = (x1 + x2) / 2.0
            if swing_in_micro:
                tag_y = y1 - 6.0 if d.opening_direction == "south" else y2 + 9.0
            else:
                tag_y = hy + (11.0 if d.opening_direction == "south" else -7.0)
        else:
            hx = x2 if d.opening_direction == "east" else x1
            hy = y2 if d.hinge_at_end else y1
            latch_y = y1 if d.hinge_at_end else y2
            tip_x = hx + w if d.opening_direction == "east" else hx - w
            tip_y = hy
            latch_x = hx
            if d.opening_direction == "east":
                sweep = 0 if d.hinge_at_end else 1
            else:
                sweep = 1 if d.hinge_at_end else 0
            if swing_in_micro:
                tag_x = x1 - 9.0 if d.opening_direction == "east" else x2 + 9.0
            else:
                tag_x = hx + (12.0 if d.opening_direction == "east" else -12.0)
            tag_y = (y1 + y2) / 2.0

        out.append(
            LinePrimitive(hx, hy, tip_x, tip_y, stroke=st.door_color, stroke_width=st.door_leaf_width, layer="DOORS")
        )
        out.append(
            ArcPrimitive(
                center_x=hx,
                center_y=hy,
                start_x=tip_x,
                start_y=tip_y,
                end_x=latch_x,
                end_y=latch_y,
                radius=w,
                sweep_flag=sweep,
                stroke=st.door_color,
                stroke_width=st.door_arc_width,
                layer="DOORS",
            )
        )
        if show_tags and d.tag:
            out.append(
                TextPrimitive(tag_x, tag_y, d.tag, font_size=st.tag_font_size, fill=st.tag_color, bold=True, layer="DOORS")
            )

    return out


def build_window_symbols(
    windows: list[WindowOpening],
    style: StyleConfig | None = None,
    show_tags: bool = True,
    room_map: dict[str, SolvedRoom] | None = None,
) -> list[LinePrimitive | TextPrimitive]:
    """Generate CAD multi-line window and ventilator symbols."""
    st = style or StyleConfig()
    out: list[LinePrimitive | TextPrimitive] = []

    for win in windows:
        x1 = units_to_inches(win.x1)
        y1 = units_to_inches(win.y1)
        x2 = units_to_inches(win.x2)
        y2 = units_to_inches(win.y2)
        is_horizontal = (x2 - x1) >= (y2 - y1)
        host = room_map.get(win.room_id) if room_map else None
        other = room_map.get(win.exterior_or_ots) if (room_map and win.exterior_or_ots != "exterior") else None
        prefer_host_side = other is not None and other.type == RoomType.OTS

        if is_horizontal:
            ym = (y1 + y2) / 2.0
            for y_line in (y1 + 1.0, ym, y2 - 1.0):
                out.append(LinePrimitive(x1, y_line, x2, y_line, stroke=st.window_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x1, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x2, y1, x2, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            if show_tags:
                if host is not None:
                    host_cy = units_to_inches(host.y + host.y2) / 2.0
                    host_above = host_cy < ym
                    tag_y = (y1 - 4.0 if host_above else y2 + 9.0) if prefer_host_side else (y2 + 9.0 if host_above else y1 - 4.0)
                else:
                    tag_y = y1 - 4.0 if y1 <= 12.0 else y2 + 9.0
                out.append(TextPrimitive((x1 + x2) / 2.0, tag_y, win.tag, font_size=st.tag_font_size, fill=st.label_color, bold=True, layer="WINDOWS"))
        else:
            xm = (x1 + x2) / 2.0
            for x_line in (x1 + 1.0, xm, x2 - 1.0):
                out.append(LinePrimitive(x_line, y1, x_line, y2, stroke=st.window_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y1, x2, y1, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            out.append(LinePrimitive(x1, y2, x2, y2, stroke=st.window_jamb_color, stroke_width=st.window_stroke_width, layer="WINDOWS"))
            if show_tags:
                if host is not None:
                    host_cx = units_to_inches(host.x + host.x2) / 2.0
                    host_left = host_cx < xm
                    tag_x = (x1 - 7.0 if host_left else x2 + 7.0) if prefer_host_side else (x2 + 7.0 if host_left else x1 - 7.0)
                else:
                    tag_x = x1 - 7.0 if x1 <= 12.0 else x2 + 7.0
                out.append(TextPrimitive(tag_x, (y1 + y2) / 2.0 + 2.0, win.tag, font_size=st.tag_font_size, fill=st.label_color, bold=True, layer="WINDOWS"))

    return out


def build_staircase_symbols(
    rooms: list[SolvedRoom],
    staircases: list[StaircaseSpec],
    style: StyleConfig | None = None,
) -> list[LinePrimitive | TextPrimitive]:
    """Draw adaptive straight, L-shaped, or U-shaped staircase treads based on room geometry."""
    st = style or StyleConfig()
    out: list[LinePrimitive | TextPrimitive] = []
    room_map = {r.id: r for r in rooms}

    for sc in staircases:
        r = room_map.get(sc.room_id)
        if not r:
            continue
        x1 = units_to_inches(r.x)
        y1 = units_to_inches(r.y)
        x2 = units_to_inches(r.x2)
        y2 = units_to_inches(r.y2)
        w = x2 - x1
        h = y2 - y1
        tread = min(units_to_inches(sc.tread_units), max(7.0, max(w, h) / 8.0))

        # 1. Straight-flight staircase for narrow shafts
        if w < st.narrow_stair_threshold_inches:
            y_cur = y1 + tread
            while y_cur < y2 - 2.0:
                out.append(LinePrimitive(x1, y_cur, x2, y_cur, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
                y_cur += tread
            cx = (x1 + x2) / 2.0
            out.append(LinePrimitive(cx, y2 - 6.0, cx, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(LinePrimitive(cx - 4.0, y1 + 14.0, cx, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(LinePrimitive(cx + 4.0, y1 + 14.0, cx, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(TextPrimitive(cx, y2 - 12.0, st.stair_up_label, font_size=st.stair_font_size, fill=st.label_color, bold=True, layer="STAIRS"))
            continue

        # 2. Wide shallow staircase -> L-shaped horizontal + turn
        if h < w * 0.85:
            landing_w = min(h * 0.65, w * 0.35)
            split_x = x2 - landing_w
            out.append(LinePrimitive(split_x, y1, split_x, y2, stroke=st.stair_stroke_color, stroke_width=0.8, layer="STAIRS"))
            x_cur = x1 + tread
            while x_cur < split_x - 2.0:
                out.append(LinePrimitive(x_cur, y1, x_cur, y2, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
                x_cur += tread
            ym = (y1 + y2) / 2.0
            out.append(LinePrimitive(x1 + 6.0, ym, split_x + landing_w * 0.5, ym, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            out.append(LinePrimitive(split_x + landing_w * 0.5, ym, split_x + landing_w * 0.5, y1 + 8.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
            up_x = min(split_x - 10.0, max(x1 + 22.0, (x1 + split_x) * 0.5))
            out.append(TextPrimitive(up_x, ym - 5.0, st.stair_up_label, font_size=st.stair_font_size, fill=st.label_color, bold=True, layer="STAIRS"))
            continue

        # 3. Classic U-shaped dog-leg / winder staircase
        landing_h = min(w * 0.45, h * 0.28)
        mid_x = (x1 + x2) / 2.0
        flight_bottom = y2
        flight_top = y1 + landing_h

        out.append(LinePrimitive(mid_x, flight_top, mid_x, flight_bottom, stroke=st.stair_stroke_color, stroke_width=0.9, layer="STAIRS"))
        out.append(LinePrimitive(x1, flight_top, x2, flight_top, stroke=st.stair_stroke_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(mid_x, flight_top, x1, y1, stroke=st.stair_stroke_color, stroke_width=0.7, layer="STAIRS"))
        out.append(LinePrimitive(mid_x, flight_top, x2, y1, stroke=st.stair_stroke_color, stroke_width=0.7, layer="STAIRS"))

        y_cur = flight_top + tread
        while y_cur < flight_bottom - 2.0:
            out.append(LinePrimitive(x1, y_cur, mid_x, y_cur, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
            out.append(LinePrimitive(mid_x, y_cur, x2, y_cur, stroke=st.stair_stroke_color, stroke_width=0.65, layer="STAIRS"))
            y_cur += tread

        rx_mid = (mid_x + x2) / 2.0
        lx_mid = (x1 + mid_x) / 2.0
        arrow_top = y1 + landing_h * 0.5
        out.append(LinePrimitive(rx_mid, flight_bottom - 6.0, rx_mid, arrow_top, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(rx_mid, arrow_top, lx_mid, arrow_top, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid, arrow_top, lx_mid, flight_bottom - 12.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid - 4.0, flight_bottom - 18.0, lx_mid, flight_bottom - 12.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(LinePrimitive(lx_mid + 4.0, flight_bottom - 18.0, lx_mid, flight_bottom - 12.0, stroke=st.stair_arrow_color, stroke_width=0.8, layer="STAIRS"))
        out.append(TextPrimitive(rx_mid, flight_bottom - 10.0, st.stair_up_label, font_size=st.stair_font_size, fill=st.label_color, bold=True, layer="STAIRS"))

    return out


def build_dimension_lines(
    geom: GeometryModel,
    style: StyleConfig | None = None,
) -> list[LinePrimitive | TextPrimitive]:
    """Generate plot-scaled outer dimension chains (width on top, depth on right)."""
    st = style or StyleConfig()
    out: list[LinePrimitive | TextPrimitive] = []
    pw = units_to_inches(geom.layout.plot_width)
    pl = units_to_inches(geom.layout.plot_length)

    offset = min(st.dim_offset_max, max(st.dim_offset_min, min(pw, pl) * st.dim_offset_factor))
    tick = st.dim_tick_inches
    dim_font = min(14.0, max(9.0, min(pw, pl) * 0.03))

    dy = -offset
    out.append(LinePrimitive(0.0, 0.0, 0.0, dy - 6.0, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw, 0.0, pw, dy - 6.0, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(0.0, dy, pw, dy, stroke=st.dim_color, stroke_width=0.8, layer="DIMENSIONS"))
    out.append(LinePrimitive(-tick, dy + tick, tick, dy - tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw - tick, dy + tick, pw + tick, dy - tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    if st.show_outer_dimensions:
        out.append(
            TextPrimitive(
                pw / 2.0,
                dy - 5.0,
                format_imperial(geom.layout.plot_width, compact=True),
                font_size=dim_font,
                fill=st.dim_text_color,
                layer="DIMENSIONS",
            )
        )

    dx = pw + offset
    out.append(LinePrimitive(pw, 0.0, dx + 6.0, 0.0, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(pw, pl, dx + 6.0, pl, stroke=st.dim_color, stroke_width=0.6, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx, 0.0, dx, pl, stroke=st.dim_color, stroke_width=0.8, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx - tick, tick, dx + tick, -tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    out.append(LinePrimitive(dx - tick, pl + tick, dx + tick, pl - tick, stroke=st.dim_color, stroke_width=0.9, layer="DIMENSIONS"))
    if st.show_outer_dimensions:
        out.append(
            TextPrimitive(
                dx + dim_font * 1.1,
                pl / 2.0,
                format_imperial(geom.layout.plot_length, compact=True),
                font_size=dim_font,
                fill=st.dim_text_color,
                rotate_deg=-90.0,
                layer="DIMENSIONS",
            )
        )

    return out


def build_room_labels(
    rooms: list[SolvedRoom],
    style: StyleConfig | None = None,
    gate_room_id: str | None = None,
    gate_leaf_len: float = 0.0,
    doors: list[DoorOpening] | None = None,
    windows: list[WindowOpening] | None = None,
) -> list[TextPrimitive]:
    """Generate centered serif room labels auto-fitted inside clear room boundaries."""
    st = style or StyleConfig()
    out: list[TextPrimitive] = []
    room_map = {rm.id: rm for rm in rooms}
    for r in rooms:
        if r.type == RoomType.STAIRCASE:
            continue
        rx1 = units_to_inches(r.x)
        ry1 = units_to_inches(r.y)
        rx2 = units_to_inches(r.x2)
        ry2 = units_to_inches(r.y2)
        cx = (rx1 + rx2) / 2.0
        cy = (ry1 + ry2) / 2.0
        w_in = units_to_inches(r.width)
        h_in = units_to_inches(r.length)

        # Nudge room labels in compact rooms clear of intruding inward door swings and O.T.S. window tags
        clear_w_in = w_in
        clear_h_in = h_in
        if (doors or windows) and (w_in < 110.0 or h_in < 90.0):
            clear_x1, clear_x2 = rx1 + 4.0, rx2 - 4.0
            clear_y1, clear_y2 = ry1 + 4.0, ry2 - 4.0
            for d in (doors or ()):
                if d.is_arch or r.id not in d.connected_rooms:
                    continue
                dx1, dy1 = units_to_inches(d.x1), units_to_inches(d.y1)
                dx2, dy2 = units_to_inches(d.x2), units_to_inches(d.y2)
                dw = units_to_inches(d.width)
                if d.opening_direction == "south":
                    sx1, sy1, sx2, sy2 = dx1, dy2, dx2, dy2 + dw
                elif d.opening_direction == "north":
                    sx1, sy1, sx2, sy2 = dx1, dy1 - dw, dx2, dy1
                elif d.opening_direction == "east":
                    sx1, sy1, sx2, sy2 = dx2, dy1, dx2 + dw, dy2
                else:
                    sx1, sy1, sx2, sy2 = dx1 - dw, dy1, dx1, dy2
                ix1, iy1 = max(rx1, sx1), max(ry1, sy1)
                ix2, iy2 = min(rx2, sx2), min(ry2, sy2)
                if ix2 - ix1 <= 4.0 or iy2 - iy1 <= 4.0:
                    continue
                left_free = sx1 - rx1
                right_free = rx2 - sx2
                top_free = sy1 - ry1
                bot_free = ry2 - sy2
                best_horiz = max(left_free, right_free)
                best_vert = max(top_free, bot_free)
                if best_horiz >= best_vert and best_horiz >= 14.0:
                    if right_free >= left_free:
                        clear_x1 = max(clear_x1, sx2 + 2.0)
                    else:
                        clear_x2 = min(clear_x2, sx1 - 2.0)
                elif best_vert >= 12.0:
                    if bot_free >= top_free:
                        clear_y1 = max(clear_y1, sy2 + 2.0)
                    else:
                        clear_y2 = min(clear_y2, sy1 - 2.0)
            for win in (windows or ()):
                if win.room_id != r.id or win.exterior_or_ots == "exterior":
                    continue
                other_r = room_map.get(win.exterior_or_ots)
                if other_r is None or other_r.type != RoomType.OTS:
                    continue
                wx1, wy1 = units_to_inches(win.x1), units_to_inches(win.y1)
                wx2, wy2 = units_to_inches(win.x2), units_to_inches(win.y2)
                if (wx2 - wx1) >= (wy2 - wy1):
                    if cy < (wy1 + wy2) / 2.0:
                        clear_y2 = min(clear_y2, wy1 - 12.0)
                    else:
                        clear_y1 = max(clear_y1, wy2 + 12.0)
                else:
                    if cx < (wx1 + wx2) / 2.0:
                        clear_x2 = min(clear_x2, wx1 - 12.0)
                    else:
                        clear_x1 = max(clear_x1, wx2 + 12.0)
            if clear_x2 - clear_x1 >= 14.0:
                cx = (clear_x1 + clear_x2) / 2.0
                clear_w_in = clear_x2 - clear_x1
            if clear_y2 - clear_y1 >= 12.0:
                cy = (clear_y1 + clear_y2) / 2.0
                clear_h_in = clear_y2 - clear_y1

        avail_w = max(16.0, clear_w_in * 0.85)
        lines = r.label.split("\n")
        title_len = len(lines[0]) if lines else 8
        dim_len = max((len(l) for l in lines[1:]), default=title_len)
        height_cap = max(st.base_font_min * 0.85, clear_h_in * 0.25)
        font_sz = min(
            st.base_font_max,
            max(st.base_font_min * 0.9, avail_w / max(1, title_len * 0.58)),
            height_cap,
        )
        dim_sz = min(
            font_sz * 0.95,
            max(st.base_font_min * 0.8, avail_w / max(1, dim_len * 0.56)),
            height_cap * 0.95,
        )

        # Keep front entrance room label cleanly above inward Main Gate swing arcs
        if gate_room_id is not None and r.id == gate_room_id and gate_leaf_len > 0.0:
            clear_h = h_in - min(h_in * 0.65, gate_leaf_len)
            if clear_h >= font_sz * 2.8 and (cy + font_sz * 1.2) > (units_to_inches(r.y2) - gate_leaf_len):
                cy = units_to_inches(r.y) + clear_h / 2.0

        if len(lines) == 1:
            out.append(TextPrimitive(cx, cy + font_sz * 0.35, lines[0], font_size=font_sz, fill=st.label_color, layer="LABELS"))
        else:
            out.append(TextPrimitive(cx, cy - font_sz * 0.25, lines[0], font_size=font_sz, fill=st.label_color, layer="LABELS"))
            out.append(TextPrimitive(cx, cy + font_sz * 1.0, lines[1], font_size=dim_sz, fill=st.label_color, layer="LABELS"))

    return out


def build_extra_cad_symbols(
    geom: GeometryModel,
    style: StyleConfig | None = None,
) -> list[LinePrimitive | ArcPrimitive | TextPrimitive]:
    """Generate O.T.S. cross dashes, front Main Gate + driveway ramp, optional title, and area footer."""
    st = style or StyleConfig()
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive] = []
    pw = units_to_inches(geom.layout.plot_width)
    pl = units_to_inches(geom.layout.plot_length)

    for r in geom.layout.rooms:
        if r.type == RoomType.OTS:
            x1 = units_to_inches(r.x) + 4.0
            y1 = units_to_inches(r.y) + 4.0
            x2 = units_to_inches(r.x2) - 4.0
            y2 = units_to_inches(r.y2) - 4.0
            if x2 > x1 and y2 > y1:
                out.append(LinePrimitive(x1, y1, x2, y2, stroke=st.ots_cross_color, stroke_width=st.ots_cross_width, dasharray="4,4", layer="EXTRAS"))
                out.append(LinePrimitive(x1, y2, x2, y1, stroke=st.ots_cross_color, stroke_width=st.ots_cross_width, dasharray="4,4", layer="EXTRAS"))

    if geom.layout.title:
        title_font = min(st.title_font_max, max(st.title_font_min, min(pw, pl) * 0.04))
        out.append(
            TextPrimitive(
                pw / 2.0,
                -42.0,
                geom.layout.title.upper(),
                font_size=title_font,
                fill=st.label_color,
                bold=True,
                layer="EXTRAS",
            )
        )

    extra_footer_drop = _add_main_gate_and_ramp(geom, st, out)

    area_sqft = units_to_sqft(geom.layout.plot_width, geom.layout.plot_length)
    footer_font = min(st.footer_font_max, max(st.footer_font_min, min(pw, pl) * 0.03))
    out.append(
        TextPrimitive(
            pw / 2.0,
            pl + st.footer_base_offset_inches + extra_footer_drop,
            st.area_footer_template.format(area_sqft=area_sqft, floor=geom.layout.floor.upper()),
            font_size=footer_font,
            fill=st.label_color,
            bold=True,
            layer="EXTRAS",
        )
    )
    return out


def _select_main_gate_geometry(
    geom: GeometryModel,
    st: StyleConfig,
) -> tuple[SolvedRoom, float, float, float, float, float, float] | None:
    """Resolve front Main Gate room and (gx1, gx2, gy, gate_w, leaf_len, pillar) in inches."""
    gate_units = select_main_gate_span_units(geom.layout, st)
    if gate_units is None:
        return None
    gate_room, gx1_u, gx2_u, gate_w_u, pillar_u = gate_units
    pl = units_to_inches(geom.layout.plot_length)
    gate_w = units_to_inches(gate_w_u)
    return (
        gate_room,
        units_to_inches(gx1_u),
        units_to_inches(gx2_u),
        pl,
        gate_w,
        gate_w / 2.0,
        units_to_inches(pillar_u),
    )


def _add_main_gate_and_ramp(
    geom: GeometryModel,
    st: StyleConfig,
    out: list[LinePrimitive | ArcPrimitive | TextPrimitive],
) -> float:
    """Draw front Main Gate (pillars + double-leaf inward swing) and driveway Ramp; return footer Y offset."""
    gate_geom = _select_main_gate_geometry(geom, st)
    if gate_geom is None:
        return 0.0

    gate_room, gx1, gx2, gy, gate_w, leaf_len, pillar = gate_geom
    rx1 = units_to_inches(gate_room.x)
    rx2 = units_to_inches(gate_room.x2)
    mid_x = (gx1 + gx2) / 2.0

    # Gate pillars at jambs
    p_l = max(rx1, gx1 - pillar)
    p_r = min(rx2, gx2 + pillar)
    for px1, px2 in ((p_l, gx1), (gx2, p_r)):
        if px2 - px1 > 0.5:
            out.append(LinePrimitive(px1, gy - pillar, px2, gy - pillar, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))
            out.append(LinePrimitive(px1, gy, px2, gy, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))
            out.append(LinePrimitive(px1, gy - pillar, px1, gy, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))
            out.append(LinePrimitive(px2, gy - pillar, px2, gy, stroke=st.main_gate_color, stroke_width=1.1, layer="SYMBOLS"))

    # Double-leaf inward gate panels + 90-degree swing arcs
    out.append(LinePrimitive(gx1, gy, gx1, gy - leaf_len, stroke=st.main_gate_arc_color, stroke_width=st.door_leaf_width, layer="DOORS"))
    out.append(
        ArcPrimitive(
            center_x=gx1,
            center_y=gy,
            start_x=gx1,
            start_y=gy - leaf_len,
            end_x=mid_x,
            end_y=gy,
            radius=leaf_len,
            sweep_flag=1,
            stroke=st.main_gate_arc_color,
            stroke_width=st.door_arc_width,
            layer="DOORS",
        )
    )
    out.append(LinePrimitive(gx2, gy, gx2, gy - leaf_len, stroke=st.main_gate_arc_color, stroke_width=st.door_leaf_width, layer="DOORS"))
    out.append(
        ArcPrimitive(
            center_x=gx2,
            center_y=gy,
            start_x=gx2,
            start_y=gy - leaf_len,
            end_x=mid_x,
            end_y=gy,
            radius=leaf_len,
            sweep_flag=0,
            stroke=st.main_gate_arc_color,
            stroke_width=st.door_arc_width,
            layer="DOORS",
        )
    )

    ramp_d = 0.0
    if st.show_main_gate_ramp and st.main_gate_ramp_depth_inches > 0:
        ramp_d = st.main_gate_ramp_depth_inches
        ry_end = gy + ramp_d
        # Ramp side kerbs and road base
        out.append(LinePrimitive(gx1, gy, gx1, ry_end, stroke=st.main_gate_color, stroke_width=0.9, layer="EXTRAS"))
        out.append(LinePrimitive(gx2, gy, gx2, ry_end, stroke=st.main_gate_color, stroke_width=0.9, layer="EXTRAS"))
        out.append(LinePrimitive(gx1, ry_end, gx2, ry_end, stroke=st.main_gate_color, stroke_width=0.9, layer="EXTRAS"))

        # Subtle ramp slope lines
        step = max(4.0, st.main_gate_ramp_step_inches)
        y_line = gy + step
        while y_line < ry_end - 2.0:
            out.append(LinePrimitive(gx1 + 1.5, y_line, gx2 - 1.5, y_line, stroke=st.main_gate_ramp_color, stroke_width=0.45, dasharray="3,3", layer="EXTRAS"))
            y_line += step

        # Upward slope arrow (road -> porch)
        arr_y1 = ry_end - 4.0
        arr_y2 = gy + 4.0
        out.append(LinePrimitive(mid_x, arr_y1, mid_x, arr_y2, stroke=st.main_gate_color, stroke_width=0.95, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x - 3.5, arr_y2 + 6.0, mid_x, arr_y2, stroke=st.main_gate_color, stroke_width=0.95, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x + 3.5, arr_y2 + 6.0, mid_x, arr_y2, stroke=st.main_gate_color, stroke_width=0.95, layer="SYMBOLS"))

        ramp_font = min(8.0, max(5.5, gate_w * 0.07))
        ramp_mid_y = (gy + ry_end) / 2.0 + ramp_font * 0.35
        ramp_lbl_dx = max(11.0, gate_w * 0.20)
        parts = st.main_gate_ramp_label.split(None, 1)
        if len(parts) == 2:
            out.append(TextPrimitive(mid_x - ramp_lbl_dx, ramp_mid_y, parts[0], font_size=ramp_font, fill=st.main_gate_color, bold=True, layer="LABELS"))
            out.append(TextPrimitive(mid_x + ramp_lbl_dx, ramp_mid_y, parts[1], font_size=ramp_font, fill=st.main_gate_color, bold=True, layer="LABELS"))
        else:
            out.append(TextPrimitive(mid_x - ramp_lbl_dx, ramp_mid_y, st.main_gate_ramp_label, font_size=ramp_font, fill=st.main_gate_color, bold=True, layer="LABELS"))
    else:
        # Inward entry arrow when ramp is disabled
        out.append(LinePrimitive(mid_x, gy + 10.0, mid_x, gy - 8.0, stroke=st.main_gate_color, stroke_width=0.9, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x - 3.5, gy - 2.0, mid_x, gy - 8.0, stroke=st.main_gate_color, stroke_width=0.9, layer="SYMBOLS"))
        out.append(LinePrimitive(mid_x + 3.5, gy - 2.0, mid_x, gy - 8.0, stroke=st.main_gate_color, stroke_width=0.9, layer="SYMBOLS"))

    gate_font = min(9.5, max(6.5, gate_w * 0.08))
    label_y = gy + ramp_d + 13.0
    out.append(
        TextPrimitive(
            mid_x,
            label_y,
            st.main_gate_label,
            font_size=gate_font,
            fill=st.label_color,
            bold=True,
            layer="LABELS",
        )
    )
    return ramp_d + st.footer_gate_clearance_inches


def build_all_symbols(
    geom: GeometryModel,
    style: StyleConfig | None = None,
    show_tags: bool = True,
) -> SymbolBundle:
    """Assemble complete symbol layers from a finalized GeometryModel."""
    st = style or StyleConfig()
    gate_geom = _select_main_gate_geometry(geom, st)
    gate_room_id = gate_geom[0].id if gate_geom is not None else None
    gate_leaf_len = gate_geom[5] if gate_geom is not None else 0.0
    room_map = {r.id: r for r in geom.layout.rooms}
    return SymbolBundle(
        doors=build_door_symbols(geom.doors, style=st, show_tags=show_tags, room_map=room_map),
        windows=build_window_symbols(geom.windows, style=st, show_tags=show_tags, room_map=room_map),
        stairs=build_staircase_symbols(geom.layout.rooms, geom.layout.staircases, style=st),
        dimensions=build_dimension_lines(geom, style=st),
        labels=build_room_labels(
            geom.layout.rooms,
            style=st,
            gate_room_id=gate_room_id,
            gate_leaf_len=gate_leaf_len,
            doors=geom.doors,
            windows=geom.windows,
        ),
        extras=build_extra_cad_symbols(geom, style=st),
    )


# ==============================================================================
# SVG RENDERER
# ==============================================================================

class SVGRenderer:
    """Renders finalized CAD geometry and symbols into clean vector SVG."""

    def __init__(self, style: StyleConfig | None = None) -> None:
        self.style = style or StyleConfig()

    def render(self, artifacts: GeometryArtifacts, symbols: SymbolBundle) -> draw.Drawing:
        st = self.style
        geom = artifacts.model
        pw = units_to_inches(geom.layout.plot_width)
        pl = units_to_inches(geom.layout.plot_length)

        gate_pad = (
            (st.main_gate_ramp_depth_inches if st.show_main_gate_ramp else 0.0)
            + st.footer_base_offset_inches
            + st.footer_gate_clearance_inches
            + 20.0
            if st.show_main_gate
            else st.min_padding_inches
        )
        padding = min(
            st.max_padding_inches,
            max(st.min_padding_inches, gate_pad, max(pw, pl) * st.padding_factor),
        )
        total_w = pw + 2.0 * padding
        total_h = pl + 2.0 * padding
        canvas_w = total_w * st.scale_px_per_inch
        canvas_h = total_h * st.scale_px_per_inch

        d = draw.Drawing(
            canvas_w,
            canvas_h,
            origin=(-padding, -padding),
            viewBox=f"{-padding} {-padding} {total_w} {total_h}",
        )

        # Layer 1: Pure paper background
        d.append(draw.Rectangle(-padding, -padding, total_w, total_h, fill=st.paper_color))

        # Layer 2: Shapely-merged hollow CAD walls (holes preserved)
        for poly in artifacts.wall_solid_polygons:
            if len(poly.exterior) < 3:
                continue
            path = draw.Path(
                fill=st.wall_fill_color,
                fill_rule="evenodd",
                stroke=st.wall_stroke_color,
                stroke_width=st.wall_stroke_width,
                stroke_linejoin="miter",
            )
            _append_ring(path, poly.exterior)
            for hole in poly.interiors:
                if len(hole) >= 3:
                    _append_ring(path, hole)
            d.append(path)

        # Dashed threshold / overhang walls
        for w in geom.walls:
            if not w.is_dashed:
                continue
            x1 = units_to_inches(w.x1)
            y1 = units_to_inches(w.y1)
            x2 = units_to_inches(w.x2)
            y2 = units_to_inches(w.y2)
            if w.orientation == "horizontal":
                ym = (y1 + y2) / 2.0
                d.append(
                    draw.Line(
                        x1, ym, x2, ym,
                        stroke=st.dashed_wall_color,
                        stroke_width=st.dashed_wall_width,
                        stroke_dasharray=st.dashed_wall_pattern,
                    )
                )
            else:
                xm = (x1 + x2) / 2.0
                d.append(
                    draw.Line(
                        xm, y1, xm, y2,
                        stroke=st.dashed_wall_color,
                        stroke_width=st.dashed_wall_width,
                        stroke_dasharray=st.dashed_wall_pattern,
                    )
                )

        # Layers 3..7: Symbol primitives
        for prim in (
            symbols.extras
            + symbols.stairs
            + symbols.windows
            + symbols.doors
            + symbols.dimensions
            + symbols.labels
        ):
            self._append_primitive(d, prim, st.font_family)

        return d

    @staticmethod
    def _append_primitive(
        d: draw.Drawing,
        prim: LinePrimitive | ArcPrimitive | TextPrimitive,
        font_family: str,
    ) -> None:
        if isinstance(prim, LinePrimitive):
            kwargs = {"stroke": prim.stroke, "stroke_width": prim.stroke_width}
            if prim.dasharray:
                kwargs["stroke_dasharray"] = prim.dasharray
            d.append(draw.Line(prim.x1, prim.y1, prim.x2, prim.y2, **kwargs))
        elif isinstance(prim, ArcPrimitive):
            path = draw.Path(fill="none", stroke=prim.stroke, stroke_width=prim.stroke_width)
            path.M(prim.start_x, prim.start_y)
            path.A(prim.radius, prim.radius, 0, 0, prim.sweep_flag, prim.end_x, prim.end_y)
            d.append(path)
        elif isinstance(prim, TextPrimitive):
            kwargs = {
                "fill": prim.fill,
                "text_anchor": prim.anchor,
                "font_family": font_family,
            }
            if prim.bold:
                kwargs["font_weight"] = "bold"
            if abs(prim.rotate_deg) > 1e-3:
                kwargs["transform"] = f"rotate({prim.rotate_deg}, {prim.x}, {prim.y})"
            d.append(draw.Text(prim.text, prim.font_size, prim.x, prim.y, **kwargs))


def _append_ring(path: draw.Path, ring: list[tuple[float, float]]) -> None:
    path.M(ring[0][0], ring[0][1])
    for x, y in ring[1:]:
        path.L(x, y)
    path.Z()


# ==============================================================================
# DXF RENDERER
# ==============================================================================

class DXFRenderer:
    """Exports GeometryArtifacts and SymbolBundle to an AutoCAD R2010 DXF document."""

    def __init__(self, style: StyleConfig | None = None) -> None:
        self.style = style or StyleConfig()

    def build_document(
        self,
        artifacts: GeometryArtifacts,
        symbols: SymbolBundle | None = None,
    ) -> ezdxf.document.Drawing:
        doc = ezdxf.new(dxfversion="R2010")
        msp = doc.modelspace()
        geom = artifacts.model
        sym = symbols or build_all_symbols(geom, style=self.style)
        pl = units_to_inches(geom.layout.plot_length)

        for lname, color in self.style.dxf_layer_colors.items():
            if lname not in doc.layers:
                doc.layers.add(lname, color=color)

        def _pt(x_in: float, y_in: float) -> tuple[float, float]:
            return (x_in, pl - y_in)

        # Solid wall polygons (exterior + inner hole loops)
        for poly in artifacts.wall_solid_polygons:
            if len(poly.exterior) >= 3:
                msp.add_lwpolyline([_pt(x, y) for x, y in poly.exterior], close=True, dxfattribs={"layer": "WALLS"})
            for hole in poly.interiors:
                if len(hole) >= 3:
                    msp.add_lwpolyline([_pt(x, y) for x, y in hole], close=True, dxfattribs={"layer": "WALLS"})

        # Dashed threshold walls
        for w in geom.walls:
            if not w.is_dashed:
                continue
            x1, y1 = units_to_inches(w.x1), units_to_inches(w.y1)
            x2, y2 = units_to_inches(w.x2), units_to_inches(w.y2)
            if w.orientation == "horizontal":
                ym = (y1 + y2) / 2.0
                msp.add_line(_pt(x1, ym), _pt(x2, ym), dxfattribs={"layer": "WALLS"})
            else:
                xm = (x1 + x2) / 2.0
                msp.add_line(_pt(xm, y1), _pt(xm, y2), dxfattribs={"layer": "WALLS"})

        # Export all SymbolBundle primitives (doors, windows, stairs, dimensions, labels, extras)
        for prim in (
            sym.extras
            + sym.stairs
            + sym.windows
            + sym.doors
            + sym.dimensions
            + sym.labels
        ):
            layer = prim.layer if prim.layer in self.style.dxf_layer_colors else "SYMBOLS"
            if isinstance(prim, LinePrimitive):
                msp.add_line(_pt(prim.x1, prim.y1), _pt(prim.x2, prim.y2), dxfattribs={"layer": layer})
            elif isinstance(prim, ArcPrimitive):
                cx, cy = _pt(prim.center_x, prim.center_y)
                sx, sy = _pt(prim.start_x, prim.start_y)
                ex, ey = _pt(prim.end_x, prim.end_y)
                a1 = math.degrees(math.atan2(sy - cy, sx - cx)) % 360.0
                a2 = math.degrees(math.atan2(ey - cy, ex - cx)) % 360.0
                # SVG sweep_flag=1 in Y-down corresponds to clockwise in Y-up (swap angles for CCW DXF arc)
                start_a, end_a = (a2, a1) if prim.sweep_flag == 1 else (a1, a2)
                msp.add_arc(
                    (cx, cy),
                    radius=prim.radius,
                    start_angle=start_a,
                    end_angle=end_a,
                    dxfattribs={"layer": layer},
                )
            elif isinstance(prim, TextPrimitive):
                msp.add_text(
                    prim.text,
                    dxfattribs={
                        "layer": layer,
                        "height": prim.font_size,
                        "rotation": -prim.rotate_deg,
                    },
                ).set_placement(_pt(prim.x, prim.y))

        return doc

    def export(
        self,
        artifacts: GeometryArtifacts,
        path: Path | str,
        symbols: SymbolBundle | None = None,
    ) -> Path:
        out_path = Path(path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc = self.build_document(artifacts, symbols=symbols)
        doc.saveas(str(out_path))
        return out_path


# ==============================================================================
# PIPELINE & MULTI-FORMAT EXPORTER
# ==============================================================================

@dataclass
class PipelineResult:
    spec: PlotSpec
    topology: TopologyPlan
    layout: SolvedLayout
    artifacts: GeometryArtifacts
    symbols: SymbolBundle
    svg_drawing: draw.Drawing
    warnings: list[str]


class FloorPlanPipeline:
    """Strictly layered 9-stage deterministic floor plan generation pipeline."""

    def __init__(
        self,
        rules_engine: ArchitecturalRulesEngine | None = None,
        timeout_seconds: float | None = None,
    ) -> None:
        self.rules_engine = rules_engine or ArchitecturalRulesEngine()
        style = self.rules_engine.catalog.style
        self.topology_builder = TopologyBuilder(self.rules_engine)
        self.solver = LayoutSolver(self.rules_engine, timeout_seconds=timeout_seconds)
        self.geometry_builder = GeometryBuilder(self.rules_engine)
        self.svg_renderer = SVGRenderer(style=style)
        self.dxf_renderer = DXFRenderer(style=style)

    def run(self, spec: PlotSpec, show_tags: bool = True) -> PipelineResult:
        """Execute all 9 pipeline stages; raise ValidationGateError on mandatory failure."""
        warnings: list[str] = []

        # Stage 1 & 2: Input & Rules Validation
        input_report = self.rules_engine.validate_input_spec(spec)
        warnings.extend(w.message for w in input_report.warnings)
        if not input_report.is_valid:
            raise ValidationGateError("InputRules", input_report)

        # Stage 3: NetworkX Topology
        topology, topo_report = self.topology_builder.build(spec)
        warnings.extend(w.message for w in topo_report.warnings)
        if not topo_report.is_valid:
            raise ValidationGateError("Topology", topo_report)

        # Stage 4: OR-Tools Layout Solver
        layout = self.solver.solve(spec, topology)

        # Stage 5: Layout Validation Gate
        layout_report = validate_layout_gate(spec, layout, self.rules_engine)
        warnings.extend(w.message for w in layout_report.warnings)
        vent_warned_rooms = {
            rid
            for w in layout_report.warnings
            if w.code == "VENTILATION_MISSING"
            for rid in w.room_ids
        }

        # Stage 6: Shapely Geometry Generation + Geometry Validation Gate
        artifacts = self.geometry_builder.build(layout)
        geom_report = validate_geometry_gate(
            artifacts.model,
            enforce_required_windows=self.rules_engine.catalog.openings.enforce_window_constraints,
        )
        for gw in geom_report.warnings:
            if gw.code == "MISSING_REQUIRED_WINDOW" and gw.room_ids and all(r in vent_warned_rooms for r in gw.room_ids):
                continue
            warnings.append(gw.message)

        # Stage 7: Architectural Symbols
        symbols = build_all_symbols(
            artifacts.model,
            style=self.rules_engine.catalog.style,
            show_tags=show_tags,
        )

        # Stage 8: Pure SVG Rendering
        svg_drawing = self.svg_renderer.render(artifacts, symbols)

        return PipelineResult(
            spec=spec,
            topology=topology,
            layout=layout,
            artifacts=artifacts,
            symbols=symbols,
            svg_drawing=svg_drawing,
            warnings=warnings,
        )

    def export_all(
        self,
        result: PipelineResult,
        out_dir: Path | str,
        stem: str,
        formats: tuple[str, ...] = ("svg", "png", "pdf", "dxf"),
        png_scale: float | None = None,
    ) -> dict[str, Path]:
        """Stage 9: Export SVG, PNG, PDF, and optional DXF from the exact same model."""
        out_root = Path(out_dir)
        out_root.mkdir(parents=True, exist_ok=True)
        exported: dict[str, Path] = {}
        effective_png_scale = (
            png_scale if png_scale is not None else self.rules_engine.catalog.style.png_scale
        )

        svg_str = result.svg_drawing.as_svg()
        svg_bytes = svg_str.encode("utf-8")

        if "svg" in formats:
            p = out_root / f"{stem}.svg"
            p.write_text(svg_str, encoding="utf-8")
            exported["svg"] = p

        if "png" in formats:
            p = out_root / f"{stem}.png"
            cairosvg.svg2png(
                bytestring=svg_bytes,
                write_to=str(p),
                background_color=self.rules_engine.catalog.style.paper_color,
                scale=effective_png_scale,
            )
            exported["png"] = p

        if "pdf" in formats:
            p = out_root / f"{stem}.pdf"
            cairosvg.svg2pdf(bytestring=svg_bytes, write_to=str(p))
            exported["pdf"] = p

        if "dxf" in formats:
            p = out_root / f"{stem}.dxf"
            self.dxf_renderer.export(result.artifacts, p, symbols=result.symbols)
            exported["dxf"] = p

        return exported

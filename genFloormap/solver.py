"""Topology planning, OR-Tools CP-SAT room solver, and L-shape void shaping."""

from __future__ import annotations

from dataclasses import dataclass
import math

import networkx as nx
from ortools.sat.python import cp_model
from shapely.geometry import box
from shapely.ops import unary_union

from models import (
    UNITS_PER_FOOT,
    WALKABLE_RELATIONSHIPS,
    PlotSide,
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomCategory,
    RoomRect,
    RoomRequirement,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    StaircaseSpec,
    ValidationReport,
    ZoneName,
    format_dimension_pair,
    format_imperial,
    units_to_sqft,
)
from rules import ArchitecturalRulesEngine, _shared_wall_span, evaluate_zone_bounds


# ==============================================================================
# TOPOLOGY
# ==============================================================================

VENTILATION_RELATIONSHIPS = {
    RelationshipType.WINDOW_CONNECTION,
    RelationshipType.VENTILATION_CONNECTION,
}


@dataclass
class TopologyPlan:
    """Structured output of the NetworkX room-relationship analysis."""

    full_graph: nx.MultiGraph
    walkable_graph: nx.Graph
    relationships: list[RelationshipRule]
    entry_room_ids: list[str]
    unreachable_room_ids: list[str]


class TopologyBuilder:
    """Builds and validates room connectivity and circulation graphs."""

    def __init__(self, rules_engine: ArchitecturalRulesEngine) -> None:
        self.rules_engine = rules_engine

    def build(self, spec: PlotSpec) -> tuple[TopologyPlan, ValidationReport]:
        """Construct relationship graphs and verify physical accessibility."""
        report = ValidationReport()
        relationships = self.rules_engine.resolved_relationships(spec)

        full_graph = nx.MultiGraph()
        walkable_graph = nx.Graph()

        for req in spec.rooms:
            cfg = self.rules_engine.catalog.get(req.type)
            full_graph.add_node(req.id, room_type=req.type, category=cfg.category)
            walkable_graph.add_node(req.id, room_type=req.type, category=cfg.category)

        for rel in relationships:
            if rel.source not in full_graph or rel.target not in full_graph:
                report.add_error(
                    "TOPOLOGY_UNKNOWN_NODE",
                    f"Connection '{rel.source} → {rel.target}' refers to a room not present in your room list "
                    "(for example: check spelling like 'bedroom_1').",
                )
                continue

            full_graph.add_edge(
                rel.source,
                rel.target,
                relationship=rel.relationship,
                mandatory=rel.mandatory,
            )
            if rel.relationship in WALKABLE_RELATIONSHIPS:
                walkable_graph.add_edge(
                    rel.source,
                    rel.target,
                    relationship=rel.relationship,
                    mandatory=rel.mandatory,
                )

        # Determine primary entrance room from config priority
        tmpl = self.rules_engine.catalog.relationship_templates
        entry_priority = list(tmpl.entrance_types) + list(tmpl.reception_types) + list(tmpl.hub_types)
        entry_ids: list[str] = []
        for rt in entry_priority:
            match = next((r.id for r in spec.rooms if r.type == rt), None)
            if match:
                entry_ids = [match]
                break
        if not entry_ids and spec.rooms:
            entry_ids = [spec.rooms[0].id]

        # Check physical walkability ONLY over DOOR_CONNECTION / OPEN_ARCH_CONNECTION
        reachable: set[str] = set()
        for entry in entry_ids:
            if entry in walkable_graph:
                reachable.update(nx.node_connected_component(walkable_graph, entry))

        unreachable: list[str] = []
        for req in spec.rooms:
            cfg = self.rules_engine.catalog.get(req.type)
            if cfg.requires_access and req.id not in reachable:
                unreachable.append(req.id)
                report.add_error(
                    "ROOM_UNREACHABLE",
                    f"Room '{req.id}' has no door or arch path from the entrance, so you cannot walk into it "
                    "(for example: add a 'lobby' or 'hall', or connect it via a doorway).",
                    [req.id],
                )

        plan = TopologyPlan(
            full_graph=full_graph,
            walkable_graph=walkable_graph,
            relationships=relationships,
            entry_room_ids=entry_ids,
            unreachable_room_ids=unreachable,
        )
        return plan, report


# ==============================================================================
# VOID SHAPING
# ==============================================================================

def shape_layout_voids(
    spec: PlotSpec,
    layout: SolvedLayout,
    rules_engine: ArchitecturalRulesEngine,
    allow_dim_relax: bool = False,
) -> SolvedLayout:
    """Apply sliver flattening and L-shape void absorption cleanly onto `layout`."""
    scfg = rules_engine.catalog.solver_config
    if not scfg.enable_void_shaping or not layout.rooms:
        return layout

    req_by_id = {r.id: r for r in spec.rooms}
    for room in layout.rooms:
        if not room.rects:
            room.rects = [RoomRect(x=room.x, y=room.y, width=room.width, length=room.length)]

    # Pass 1: Flatten narrow slivers (< min_extension_width_units) cleanly
    _widen_rooms_flat(
        layout=layout,
        req_by_id=req_by_id,
        rules_engine=rules_engine,
        max_expand_step=max(1, scfg.min_extension_width_units - 1),
    )

    # Pass 1b: Expand O.T.S. lightwells flat within max_dimension so L-wings don't block daylight
    _widen_rooms_flat(
        layout=layout,
        req_by_id=req_by_id,
        rules_engine=rules_engine,
        max_expand_step=None,
        only_open_to_sky=True,
    )

    # Pass 2: Absorb usable leftover pockets (>= min_extension_width_units) into L-shape wings
    _absorb_voids_into_wings(
        layout=layout,
        rules_engine=rules_engine,
    )

    # Pass 3: Rectangular edge mop-up for any remaining unclaimed pockets adjacent to full walls
    _widen_rooms_flat(
        layout=layout,
        req_by_id=req_by_id,
        rules_engine=rules_engine,
        max_expand_step=None,
        allow_dim_relax=allow_dim_relax,
    )

    # Pass 4: Eliminate any trapped interior dead pockets strictly into existing requested rooms
    _eliminate_interior_holes(
        layout=layout,
        req_by_id=req_by_id,
        rules_engine=rules_engine,
    )

    return layout


def _update_core_rect_and_label(room: SolvedRoom, rect: RoomRect) -> None:
    """Keep primary core rect and room.x/y/width/length/label synchronized."""
    old_prefix = room.label.split("\n", 1)[0] if "\n" in room.label else room.label
    room.x = rect.x
    room.y = rect.y
    room.width = rect.width
    room.length = rect.length
    if room.rects:
        room.rects[0] = rect
    else:
        room.rects = [rect]
    room.label = f"{old_prefix}\n{format_dimension_pair(rect.width, rect.length)}"


def _can_flex_core(req: RoomRequirement | None) -> bool:
    """True when solver/post-pass may grow room's core rectangle outward."""
    if req is None:
        return False
    if req.allow_dimension_flex:
        return True
    return req.target_width is None and req.target_length is None


def _within_room_size_limits(
    room: SolvedRoom,
    req: RoomRequirement | None,
    cand_w: int,
    cand_l: int,
    rules_engine: ArchitecturalRulesEngine,
    allow_trap_relax: bool = False,
    layout: SolvedLayout | None = None,
    allow_dim_relax: bool = False,
    outer_sliver_relax: int = 0,
    hole_cap_slack: int = 0,
) -> bool:
    """Verify candidate core rectangle respects catalog max_dimension, plot-width ratio, & aspect bounds."""
    min_w, min_l, cfg = rules_engine.effective_room_bounds(req) if req else (
        rules_engine.catalog.get(room.type).minimum_width,
        rules_engine.catalog.get(room.type).minimum_length,
        rules_engine.catalog.get(room.type),
    )
    scfg = rules_engine.catalog.solver_config
    if room.type == RoomType.STAIRCASE and (req is None or req.target_width is None):
        if cand_w > scfg.staircase_max_width or cand_l > scfg.staircase_max_length:
            return False
    can_cap = req is None or (req.target_width is None and req.target_length is None)
    if cfg.max_dimension is not None and can_cap:
        # Always enforce max_dimension on secondary/utility rooms; relax habitable rooms on sparse plots
        strict_secondary = room.type in scfg.secondary_expandable_room_types or cfg.is_open_to_sky
        base_cap = max(cfg.max_dimension, min_w, min_l)
        if allow_dim_relax and layout is not None:
            # Allow bounded proportional scaling on large/sparse plots so side & top walls reach flush edges
            plot_scale = max(1.0, min(2.0, (layout.plot_width * layout.plot_length / (1200 * 576)) ** 0.5))
            base_cap = int(base_cap * plot_scale)
        if strict_secondary or not (allow_trap_relax and allow_dim_relax):
            cap = base_cap + hole_cap_slack
            if cand_w > cap or cand_l > cap:
                return False
    if layout is not None and can_cap and not (allow_trap_relax and allow_dim_relax):
        ratio_cap = rules_engine.effective_width_plot_cap(
            cfg,
            layout.plot_width,
            layout.external_wall_thickness,
            min_w,
            min_l,
            len(layout.rooms),
        )
        if ratio_cap is not None:
            eff_cap = ratio_cap
            slack = max(outer_sliver_relax, hole_cap_slack)
            if slack > 0 and layout.plot_width > 2 * layout.external_wall_thickness:
                inner_w = layout.plot_width - 2 * layout.external_wall_thickness
                eff_cap = min(ratio_cap + slack, int(0.78 * inner_w))
            if cand_w > eff_cap:
                return False
    ar_cap = (
        scfg.trap_aspect_ratio_max
        if ((allow_trap_relax and allow_dim_relax) or hole_cap_slack > 0)
        else max(scfg.min_aspect_ratio_floor, cfg.preferred_aspect_ratio_max)
    )
    old_ratio = max(room.width / max(1, room.length), room.length / max(1, room.width))
    new_ratio = max(cand_w / max(1, cand_l), cand_l / max(1, cand_w))
    if new_ratio > max(ar_cap, old_ratio):
        return False
    return True


def _violates_same_type_gap(
    room: SolvedRoom,
    cand_rect: RoomRect,
    layout: SolvedLayout,
    rules_engine: ArchitecturalRulesEngine,
    allow_same_type: bool = False,
) -> bool:
    """Prevent expanding a wet/restricted room adjacent to forbidden same-type or paired rooms."""
    scfg = rules_engine.catalog.solver_config
    tmpl = rules_engine.catalog.relationship_templates
    non_adj = set(tmpl.non_adjacent_same_types)
    non_adj_pairs = {
        (a, b) for a, b in tmpl.non_adjacent_pairs
    } | {
        (b, a) for a, b in tmpl.non_adjacent_pairs
    }
    probe = room.model_copy(
        update={"x": cand_rect.x, "y": cand_rect.y, "width": cand_rect.width, "length": cand_rect.length, "rects": [cand_rect]}
    )
    for other in layout.rooms:
        if other.id == room.id:
            continue
        is_same = (not allow_same_type) and other.type == room.type and room.type in non_adj
        is_pair = (room.type, other.type) in non_adj_pairs
        if not is_same and not is_pair:
            continue
        min_sep = layout.internal_wall_thickness + (scfg.min_non_adjacent_gap_units if is_same else 1)
        for orc in other.all_rects:
            if _shared_wall_span(probe, other, layout.internal_wall_thickness) > 0:
                return True
            y_ov = min(cand_rect.y2, orc.y2) - max(cand_rect.y, orc.y)
            x_ov = min(cand_rect.x2, orc.x2) - max(cand_rect.x, orc.x)
            if y_ov > 0:
                x_gap = max(orc.x - cand_rect.x2, cand_rect.x - orc.x2)
                if x_gap < min_sep:
                    return True
            if x_ov > 0:
                y_gap = max(orc.y - cand_rect.y2, cand_rect.y - orc.y2)
                if y_gap < min_sep:
                    return True
    return False


def _bridge_violates_gap(
    room: SolvedRoom,
    new_rects: list[RoomRect],
    layout: SolvedLayout,
    rules_engine: ArchitecturalRulesEngine,
    allow_same_type: bool = False,
) -> bool:
    """True if any bridged wing rectangle violates restricted same-type or non-adjacent pair gaps."""
    return any(
        _violates_same_type_gap(room, rc, layout, rules_engine, allow_same_type=allow_same_type)
        for rc in new_rects
    )


def _widen_rooms_flat(
    layout: SolvedLayout,
    req_by_id: dict[str, RoomRequirement],
    rules_engine: ArchitecturalRulesEngine,
    max_expand_step: int | None,
    only_open_to_sky: bool = False,
    allow_dim_relax: bool = False,
) -> None:
    """Expand room core rectangles along clear outer sides to remove flat slivers/gaps."""
    ext_t = layout.external_wall_thickness
    int_t = layout.internal_wall_thickness
    plot_w = layout.plot_width
    plot_l = layout.plot_length
    scfg = rules_engine.catalog.solver_config
    front_open_types = set(scfg.front_open_room_types)

    # Order: hubs & open bays first, then smaller habitable rooms first (balanced sizing), then secondary & OTS
    def _priority(room: SolvedRoom) -> tuple[int, int]:
        if room.type in scfg.shape_flexible_room_types:
            tier = 0
            area_key = -(room.width * room.length)
        elif room.type in scfg.expandable_room_types:
            tier = 1
            # Expand smaller bedrooms/living rooms first so they absorb adjacent gaps before larger siblings
            area_key = room.width * room.length
        elif room.type in scfg.secondary_expandable_room_types:
            tier = 2
            area_key = room.width * room.length
        else:
            tier = 3
            area_key = -(room.width * room.length)
        return (tier, area_key)

    rooms_ordered = sorted(layout.rooms, key=_priority)

    max_passes = max(1, scfg.void_shaping_max_passes)
    changed = True
    iters = 0
    while changed and iters < max_passes:
        changed = False
        iters += 1
        for room in rooms_ordered:
            if only_open_to_sky and not rules_engine.catalog.get(room.type).is_open_to_sky:
                continue
            req = req_by_id.get(room.id)
            if not _can_flex_core(req):
                continue
            # Only widen core directly if it still consists of a single core rect
            if len(room.all_rects) != 1:
                continue

            all_other_rects = [
                orc
                for other in layout.rooms
                if other.id != room.id
                for orc in other.all_rects
            ]
            max_y_plot = plot_l if (room.type in front_open_types and room.y2 == plot_l) else (plot_l - ext_t)

            # Check each of the 4 directions for maximum obstacle-free flat slide
            for side in ("right", "left", "bottom", "top"):
                rc = room.all_rects[0]
                outer_relax_for_cand = 0
                if side == "right":
                    limit = plot_w - ext_t
                    for orc in all_other_rects:
                        if orc.y < rc.y2 + int_t and orc.y2 > rc.y - int_t and orc.x >= rc.x2:
                            limit = min(limit, orc.x - int_t)
                    delta = limit - rc.x2
                    if delta <= 0:
                        continue
                    touches_outer_x = limit == plot_w - ext_t
                    step_cap = (
                        max(max_expand_step, scfg.outer_edge_sliver_relax_units)
                        if (max_expand_step is not None and touches_outer_x)
                        else max_expand_step
                    )
                    if step_cap is not None and delta > step_cap:
                        continue
                    if touches_outer_x and delta <= scfg.outer_edge_sliver_relax_units:
                        outer_relax_for_cand = scfg.outer_edge_sliver_relax_units
                    cand = RoomRect(x=rc.x, y=rc.y, width=rc.width + delta, length=rc.length)
                elif side == "left":
                    limit = ext_t
                    for orc in all_other_rects:
                        if orc.y < rc.y2 + int_t and orc.y2 > rc.y - int_t and orc.x2 <= rc.x:
                            limit = max(limit, orc.x2 + int_t)
                    delta = rc.x - limit
                    if delta <= 0:
                        continue
                    touches_outer_x = limit == ext_t
                    step_cap = (
                        max(max_expand_step, scfg.outer_edge_sliver_relax_units)
                        if (max_expand_step is not None and touches_outer_x)
                        else max_expand_step
                    )
                    if step_cap is not None and delta > step_cap:
                        continue
                    if touches_outer_x and delta <= scfg.outer_edge_sliver_relax_units:
                        outer_relax_for_cand = scfg.outer_edge_sliver_relax_units
                    cand = RoomRect(x=limit, y=rc.y, width=rc.width + delta, length=rc.length)
                elif side == "bottom":
                    limit = max_y_plot
                    for orc in all_other_rects:
                        if orc.x < rc.x2 + int_t and orc.x2 > rc.x - int_t and orc.y >= rc.y2:
                            limit = min(limit, orc.y - int_t)
                    delta = limit - rc.y2
                    if delta <= 0:
                        continue
                    if max_expand_step is not None and delta > max_expand_step:
                        continue
                    cand = RoomRect(x=rc.x, y=rc.y, width=rc.width, length=rc.length + delta)
                else:  # top
                    limit = ext_t
                    for orc in all_other_rects:
                        if orc.x < rc.x2 + int_t and orc.x2 > rc.x - int_t and orc.y2 <= rc.y:
                            limit = max(limit, orc.y2 + int_t)
                    delta = rc.y - limit
                    if delta <= 0:
                        continue
                    if max_expand_step is not None and delta > max_expand_step:
                        continue
                    cand = RoomRect(x=rc.x, y=limit, width=rc.width, length=rc.length + delta)

                # For non-sliver Pass 3, do not swallow spaces >= min_ext that border a shape_flexible room
                if not only_open_to_sky and max_expand_step is None and room.type not in scfg.shape_flexible_room_types and delta >= scfg.min_extension_width_units:
                    if _void_touches_flexible_room(cand, rc, side, int_t, layout, set(scfg.shape_flexible_room_types)):
                        continue

                if not _within_room_size_limits(
                    room,
                    req,
                    cand.width,
                    cand.length,
                    rules_engine,
                    allow_trap_relax=(max_expand_step is None and not only_open_to_sky),
                    layout=layout,
                    allow_dim_relax=allow_dim_relax,
                    outer_sliver_relax=outer_relax_for_cand,
                ):
                    continue
                if _violates_same_type_gap(room, cand, layout, rules_engine):
                    continue
                _update_core_rect_and_label(room, cand)
                changed = True


def _void_touches_flexible_room(
    cand: RoomRect,
    old_rc: RoomRect,
    side: str,
    int_t: int,
    layout: SolvedLayout,
    flex_types: set[RoomType],
) -> bool:
    """True if the newly claimed slab touches an L-shape-eligible room across int_t."""
    if side == "right":
        slab = RoomRect(x=old_rc.x2 + int_t, y=old_rc.y, width=max(1, cand.x2 - old_rc.x2 - int_t), length=old_rc.length)
    elif side == "left":
        slab = RoomRect(x=cand.x, y=old_rc.y, width=max(1, old_rc.x - cand.x - int_t), length=old_rc.length)
    elif side == "bottom":
        slab = RoomRect(x=old_rc.x, y=old_rc.y2 + int_t, width=old_rc.width, length=max(1, cand.y2 - old_rc.y2 - int_t))
    else:
        slab = RoomRect(x=old_rc.x, y=cand.y, width=old_rc.width, length=max(1, old_rc.y - cand.y - int_t))

    for other in layout.rooms:
        if other.type not in flex_types:
            continue
        for orc in other.all_rects:
            x_ov = min(slab.x2, orc.x2) - max(slab.x, orc.x)
            y_ov = min(slab.y2, orc.y2) - max(slab.y, orc.y)
            if (orc.x2 + int_t == slab.x or slab.x2 + int_t == orc.x) and y_ov > 0:
                return True
            if (orc.y2 + int_t == slab.y or slab.y2 + int_t == orc.y) and x_ov > 0:
                return True
    return False


def _decompose_polygon_to_rects(poly) -> list[RoomRect]:
    """Decompose an orthogonal Shapely polygon cleanly into disjoint maximal integer RoomRects."""
    if poly.is_empty or poly.area < 1.0:
        return []
    geoms = list(poly.geoms) if hasattr(poly, "geoms") else [poly]
    out: list[RoomRect] = []
    for g in geoms:
        if g.is_empty or g.area < 1.0:
            continue
        xs_set: set[int] = set()
        ys_set: set[int] = set()
        for ring in [g.exterior, *g.interiors]:
            for px, py in ring.coords:
                xs_set.add(int(round(px)))
                ys_set.add(int(round(py)))
        xs = sorted(xs_set)
        ys = sorted(ys_set)
        if len(xs) < 2 or len(ys) < 2:
            continue
        nx, ny = len(xs) - 1, len(ys) - 1
        active = [[False] * ny for _ in range(nx)]
        for i in range(nx):
            cx = 0.5 * (xs[i] + xs[i + 1])
            for j in range(ny):
                cy = 0.5 * (ys[j] + ys[j + 1])
                if g.contains(box(cx - 0.1, cy - 0.1, cx + 0.1, cy + 0.1)):
                    active[i][j] = True

        while True:
            best_area = 0
            best_box: tuple[int, int, int, int] | None = None
            for i0 in range(nx):
                for j0 in range(ny):
                    if not active[i0][j0]:
                        continue
                    max_j = ny
                    for i1 in range(i0, nx):
                        if not active[i1][j0]:
                            break
                        j1 = j0
                        while j1 < max_j and active[i1][j1]:
                            j1 += 1
                        max_j = min(max_j, j1)
                        area = (xs[i1 + 1] - xs[i0]) * (ys[max_j] - ys[j0])
                        if area > best_area:
                            best_area = area
                            best_box = (i0, j0, i1 + 1, max_j)
            if best_box is None:
                break
            i0, j0, i1, j1 = best_box
            for ii in range(i0, i1):
                for jj in range(j0, j1):
                    active[ii][jj] = False
            out.append(
                RoomRect(
                    x=xs[i0],
                    y=ys[j0],
                    width=xs[i1] - xs[i0],
                    length=ys[j1] - ys[j0],
                )
            )
    return out


def _absorb_voids_into_wings(
    layout: SolvedLayout,
    rules_engine: ArchitecturalRulesEngine,
) -> None:
    """Attach usable leftover interior pockets (>= min_ext) as L/stepped wings on flexible spaces."""
    ext_t = layout.external_wall_thickness
    int_t = layout.internal_wall_thickness
    plot_w = layout.plot_width
    plot_l = layout.plot_length
    scfg = rules_engine.catalog.solver_config
    flex_types = set(scfg.shape_flexible_room_types)
    min_ext = scfg.min_extension_width_units
    min_wing_ext = min(min_ext, scfg.min_perimeter_wing_width_units)

    if not flex_types:
        return

    interior_poly = box(ext_t, ext_t, plot_w - ext_t, plot_l - ext_t)

    def _is_outer_pocket(vr: RoomRect) -> bool:
        return vr.x == ext_t or vr.x2 == plot_w - ext_t or vr.y == ext_t or vr.y2 == plot_l - ext_t

    wing_priority_types = set(scfg.wing_host_priority_types)
    max_passes = max(1, scfg.void_shaping_max_passes)
    open_arch_neighbors: dict[str, set[str]] = {}
    for rel in layout.relationships:
        if rel.relationship.value == "OPEN_ARCH_CONNECTION":
            open_arch_neighbors.setdefault(rel.source, set()).add(rel.target)
            open_arch_neighbors.setdefault(rel.target, set()).add(rel.source)

    # Iterate until no more adjacent void blocks can attach to a shape_flexible room
    for _pass in range(max_passes):
        padded = [
            box(rc.x - int_t, rc.y - int_t, rc.x2 + int_t, rc.y2 + int_t)
            for r in layout.rooms
            for rc in r.all_rects
        ]
        if not padded:
            break
        leftover = interior_poly.difference(unary_union(padded))
        void_rects = [
            vr
            for vr in _decompose_polygon_to_rects(leftover)
            if (vr.width >= min_ext and vr.length >= min_ext)
            or (_is_outer_pocket(vr) and vr.width >= min_wing_ext and vr.length >= min_wing_ext)
        ]
        if not void_rects:
            break

        # Prioritize outer perimeter pockets first, then largest area
        void_rects.sort(key=lambda v: (0 if _is_outer_pocket(v) else 1, -(v.width * v.length)))
        attached_any = False

        for vr in void_rects:
            req_bridge_min = min_wing_ext if _is_outer_pocket(vr) else min_ext
            best_candidate: tuple[tuple[int, int, int], SolvedRoom, list[RoomRect]] | None = None
            for room in layout.rooms:
                if room.type not in flex_types:
                    continue
                for hrc in room.all_rects:
                    new_rects = _try_bridge_rect(
                        hrc,
                        vr,
                        int_t,
                        req_bridge_min,
                        layout,
                        room.id,
                        open_arch_neighbors.get(room.id, set()),
                    )
                    if new_rects is None:
                        continue
                    if _bridge_violates_gap(room, new_rects, layout, rules_engine):
                        continue
                    # Score: prefer full-edge flush match, larger bridge span, hub/porch priority
                    span = max(
                        min(hrc.y2, vr.y2) - max(hrc.y, vr.y)
                        if (hrc.x2 + int_t == vr.x or vr.x2 + int_t == hrc.x)
                        else 0,
                        min(hrc.x2, vr.x2) - max(hrc.x, vr.x)
                        if (hrc.y2 + int_t == vr.y or vr.y2 + int_t == hrc.y)
                        else 0,
                    )
                    full_flush = 1 if (span == vr.length or span == vr.width) else 0
                    hub_pref = 2 if room.type in wing_priority_types else 1
                    score = (full_flush, hub_pref, span)
                    if best_candidate is None or score > best_candidate[0]:
                        best_candidate = (score, room, new_rects)

            if best_candidate is not None:
                _, host_room, add_rects = best_candidate
                host_room.rects = [*host_room.all_rects, *add_rects]
                attached_any = True
                break

        if not attached_any:
            break


def _try_bridge_rect(
    host_rc: RoomRect,
    void_rc: RoomRect,
    int_t: int,
    min_ext: int,
    layout: SolvedLayout,
    host_id: str,
    open_arch_ids: set[str] | None = None,
) -> list[RoomRect] | None:
    """Return bridge + void RoomRects if host_rc cleanly touches void_rc across int_t."""
    bridge: RoomRect | None = None
    if host_rc.x2 + int_t == void_rc.x or void_rc.x2 + int_t == host_rc.x:
        oy1 = max(host_rc.y, void_rc.y)
        oy2 = min(host_rc.y2, void_rc.y2)
        if oy2 - oy1 >= min_ext:
            bx = host_rc.x2 if host_rc.x2 + int_t == void_rc.x else void_rc.x2
            bridge = RoomRect(x=bx, y=oy1, width=int_t, length=oy2 - oy1)
    elif host_rc.y2 + int_t == void_rc.y or void_rc.y2 + int_t == host_rc.y:
        ox1 = max(host_rc.x, void_rc.x)
        ox2 = min(host_rc.x2, void_rc.x2)
        if ox2 - ox1 >= min_ext:
            by = host_rc.y2 if host_rc.y2 + int_t == void_rc.y else void_rc.y2
            bridge = RoomRect(x=ox1, y=by, width=ox2 - ox1, length=int_t)

    if bridge is None:
        return None

    # Verify the bridge strip never invades another room's interior or required internal wall thickness
    b_box = box(bridge.x, bridge.y, bridge.x2, bridge.y2)
    open_set = open_arch_ids or set()
    for other in layout.rooms:
        if other.id == host_id:
            continue
        pad = 0 if other.id in open_set else int_t
        for orc in other.all_rects:
            if b_box.overlaps(box(orc.x - pad, orc.y - pad, orc.x2 + pad, orc.y2 + pad)):
                return None

    return [bridge, void_rc]


def _enclosed_hole_rects(layout: SolvedLayout) -> list[RoomRect]:
    """Return trapped/non-open-air leftover pockets inside the building footprint."""
    ext_t = layout.external_wall_thickness
    int_t = layout.internal_wall_thickness
    plot_w = layout.plot_width
    plot_l = layout.plot_length
    interior_poly = box(ext_t, ext_t, plot_w - ext_t, plot_l - ext_t)
    padded = [
        box(rc.x - int_t, rc.y - int_t, rc.x2 + int_t, rc.y2 + int_t)
        for r in layout.rooms
        for rc in r.all_rects
    ]
    if not padded:
        return []
    leftover = interior_poly.difference(unary_union(padded))
    if leftover.is_empty or leftover.area < 1.0:
        return []

    open_set = set(layout.open_sides)
    comps = list(leftover.geoms) if hasattr(leftover, "geoms") else [leftover]
    trapped = []
    for g in comps:
        if g.is_empty or g.area < 1.0:
            continue
        gx1, gy1, gx2, gy2 = g.bounds
        touches_open = (
            (PlotSide.FRONT in open_set and gy2 >= plot_l - ext_t - 1e-6)
            or (PlotSide.REAR in open_set and gy1 <= ext_t + 1e-6)
            or (PlotSide.LEFT in open_set and gx1 <= ext_t + 1e-6)
            or (PlotSide.RIGHT in open_set and gx2 >= plot_w - ext_t - 1e-6)
        )
        if not touches_open:
            trapped.append(g)
    if not trapped:
        return []
    return _decompose_polygon_to_rects(unary_union(trapped))


def _flat_merge_candidate(
    rc: RoomRect,
    vr: RoomRect,
    int_t: int,
    layout: SolvedLayout,
    room_id: str,
    open_arch_ids: set[str],
) -> RoomRect | None:
    """Return expanded single rectangle when `rc` aligns full-edge with `vr` across `int_t`."""
    cand: RoomRect | None = None
    if rc.x2 + int_t == vr.x and rc.y == vr.y and rc.y2 == vr.y2:
        cand = RoomRect(x=rc.x, y=rc.y, width=vr.x2 - rc.x, length=rc.length)
    elif vr.x2 + int_t == rc.x and rc.y == vr.y and rc.y2 == vr.y2:
        cand = RoomRect(x=vr.x, y=rc.y, width=rc.x2 - vr.x, length=rc.length)
    elif rc.y2 + int_t == vr.y and rc.x == vr.x and rc.x2 == vr.x2:
        cand = RoomRect(x=rc.x, y=rc.y, width=rc.width, length=vr.y2 - rc.y)
    elif vr.y2 + int_t == rc.y and rc.x == vr.x and rc.x2 == vr.x2:
        cand = RoomRect(x=rc.x, y=vr.y, width=rc.width, length=rc.y2 - vr.y)
    if cand is None:
        return None

    c_box = box(cand.x, cand.y, cand.x2, cand.y2)
    for other in layout.rooms:
        if other.id == room_id:
            continue
        pad = 0 if other.id in open_arch_ids else int_t
        for orc in other.all_rects:
            if c_box.overlaps(box(orc.x - pad, orc.y - pad, orc.x2 + pad, orc.y2 + pad)):
                return None
    return cand


def _eliminate_interior_holes(
    layout: SolvedLayout,
    req_by_id: dict[str, RoomRequirement],
    rules_engine: ArchitecturalRulesEngine,
) -> None:
    """Absorb trapped dead holes strictly into adjacent requested rooms (zero invented rooms)."""
    int_t = layout.internal_wall_thickness
    scfg = rules_engine.catalog.solver_config
    flex_types = set(scfg.shape_flexible_room_types)
    open_arch_neighbors: dict[str, set[str]] = {}
    for rel in layout.relationships:
        if rel.relationship.value == "OPEN_ARCH_CONNECTION":
            open_arch_neighbors.setdefault(rel.source, set()).add(rel.target)
            open_arch_neighbors.setdefault(rel.target, set()).add(rel.source)

    max_iters = max(6, len(layout.rooms) * 2)
    for _ in range(max_iters):
        void_rects = _enclosed_hole_rects(layout)
        if not void_rects:
            break
        void_rects.sort(key=lambda v: (v.width * v.length))
        absorbed = False

        for vr in void_rects:
            # Tier 1: Seamless wing absorption into Lobby / Living / Porch (cap Porch to 1 clean L-wing)
            min_usable_wing = 72  # >= 3'-0" (72 units) to prevent maze/sliver bridges
            if min(vr.width, vr.length) >= min_usable_wing:
                for room in layout.rooms:
                    max_rects = 3 if room.type == RoomType.PORCH else 4
                    if room.type not in flex_types or len(room.all_rects) >= max_rects:
                        continue
                    for hrc in room.all_rects:
                        span_min = max(min_usable_wing, min(vr.width, vr.length))
                        new_rects = _try_bridge_rect(
                            hrc, vr, int_t, span_min, layout, room.id, open_arch_neighbors.get(room.id, set())
                        )
                        if new_rects is None:
                            continue
                        if not _bridge_violates_gap(room, new_rects, layout, rules_engine):
                            room.rects = [*room.all_rects, *new_rects]
                            absorbed = True
                            break
                    if absorbed:
                        break
                if absorbed:
                    break

            # Tier 2: Full-edge flat merge into adjacent room (no thin-sliver bridging on non-flex rooms)
            for relax_same_gap in (False, True):
                candidate_passes = (False, True) if not relax_same_gap else (False,)
                for allow_open in candidate_passes:
                    for room in layout.rooms:
                        cfg = rules_engine.catalog.get(room.type)
                        if cfg.is_open_to_sky != allow_open or room.type == RoomType.STAIRCASE or len(room.all_rects) != 1:
                            continue
                        req = req_by_id.get(room.id)
                        if not _can_flex_core(req):
                            continue
                        cand = _flat_merge_candidate(
                            room.all_rects[0], vr, int_t, layout, room.id, open_arch_neighbors.get(room.id, set())
                        )
                        if cand is None:
                            continue
                        if not _within_room_size_limits(
                            room, req, cand.width, cand.length, rules_engine,
                            allow_trap_relax=True, layout=layout, allow_dim_relax=True, hole_cap_slack=96,
                        ):
                            continue
                        if _violates_same_type_gap(room, cand, layout, rules_engine, allow_same_type=relax_same_gap):
                            continue
                        _update_core_rect_and_label(room, cand)
                        absorbed = True
                        break
                    if absorbed:
                        break
                if absorbed:
                    break

                # Tier 3: Full-edge flush rectangular bay on single-rect non-bedroom room (never thin partial slivers)
                if not relax_same_gap:
                    for room in layout.rooms:
                        cfg = rules_engine.catalog.get(room.type)
                        if cfg.is_open_to_sky or room.type in (RoomType.STAIRCASE, RoomType.BEDROOM) or len(room.all_rects) != 1:
                            continue
                        if min(vr.width, vr.length) < 36 and max(vr.width, vr.length) < 48:
                            continue
                        hrc = room.all_rects[0]
                        for candidate_span in (vr.width, vr.length):
                            if candidate_span < 36:
                                continue
                            new_rects = _try_bridge_rect(
                                hrc, vr, int_t, candidate_span, layout, room.id, open_arch_neighbors.get(room.id, set())
                            )
                            if new_rects is None:
                                continue
                            if not _bridge_violates_gap(room, new_rects, layout, rules_engine):
                                room.rects = [*room.all_rects, *new_rects]
                                absorbed = True
                                break
                        if absorbed:
                            break
                if absorbed:
                    break
            if absorbed:
                break

            # Tier 4: Last resort — flush rectangular bridge only for usable-width pockets (keep Bedrooms rectangular)
            if min(vr.width, vr.length) >= min_usable_wing:
                for room in layout.rooms:
                    cfg = rules_engine.catalog.get(room.type)
                    if cfg.is_open_to_sky or room.type in (RoomType.STAIRCASE, RoomType.PUJA, RoomType.BEDROOM) or len(room.all_rects) >= 2:
                        continue
                    for hrc in room.all_rects:
                        new_rects = _try_bridge_rect(
                            hrc, vr, int_t, min(vr.width, vr.length), layout, room.id, open_arch_neighbors.get(room.id, set())
                        )
                        if new_rects is not None and not _bridge_violates_gap(
                            room, new_rects, layout, rules_engine, allow_same_type=True
                        ):
                            room.rects = [*room.all_rects, *new_rects]
                            absorbed = True
                            break
                    if absorbed:
                        break
                if absorbed:
                    break

        if not absorbed:
            break


# ==============================================================================
# CP-SAT LAYOUT SOLVER
# ==============================================================================

class SolverError(RuntimeError):
    """Raised when OR-Tools cannot find a feasible architectural layout."""

    def __init__(
        self,
        message: str,
        *,
        code: str = "SOLVER_INFEASIBLE",
        suggestions: tuple[str, ...] = (),
    ) -> None:
        super().__init__(message)
        self.code = code
        self.suggestions = suggestions


@dataclass
class _RoomVars:
    x: cp_model.IntVar
    y: cp_model.IntVar
    w: cp_model.IntVar
    l: cp_model.IntVar
    rot: cp_model.IntVar | None


class LayoutSolver:
    """Constraint-based 2D residential layout solver using OR-Tools CP-SAT."""

    def __init__(
        self,
        rules_engine: ArchitecturalRulesEngine,
        timeout_seconds: float | None = None,
    ) -> None:
        self.rules_engine = rules_engine
        self.timeout_seconds = (
            timeout_seconds
            if timeout_seconds is not None
            else rules_engine.catalog.solver_config.timeout_seconds
        )

    def solve(self, spec: PlotSpec, topology: TopologyPlan) -> SolvedLayout:
        """Solve non-overlapping room coordinates and dimensions in half-inch units."""
        model = cp_model.CpModel()
        plot_w = spec.width
        plot_l = spec.length
        ext_t = spec.external_wall_thickness
        int_t = spec.internal_wall_thickness

        catalog = self.rules_engine.catalog
        scfg = catalog.solver_config
        weights = scfg.weights
        front_open_types = set(scfg.front_open_room_types)
        expandable_types = set(scfg.expandable_room_types)
        secondary_expandable_types = set(scfg.secondary_expandable_room_types)
        prop_sizes = scfg.default_proportional_sizes
        sqft_divisor = UNITS_PER_FOOT * UNITS_PER_FOOT

        rvars: dict[str, _RoomVars] = {}
        objective_terms: list[cp_model.LinearExpr] = []

        # Proportional auto-target scaling when user omits room dimensions
        nominal_total_area = sum(
            (req.target_width * req.target_length)
            if (req.target_width and req.target_length)
            else (
                prop_sizes.get(req.type, (192, 192))[0]
                * prop_sizes.get(req.type, (192, 192))[1]
            )
            for req in spec.rooms
        )
        usable_area = max(1, (plot_w - 2 * ext_t) * (plot_l - ext_t) * scfg.usable_area_factor)
        raw_scale = (usable_area / max(1, nominal_total_area)) ** 0.5
        area_scale = min(scfg.area_scale_max, max(scfg.area_scale_min, raw_scale))

        inner_w = max(1, plot_w - 2 * ext_t)
        inner_l = max(1, plot_l - ext_t)
        inner_area = inner_w * inner_l

        # Precompute universal dimension & plot-width ratio caps, falling back softly on sparse plots
        room_caps: dict[str, tuple[int | None, int | None]] = {}
        total_dim_cap_area = 0
        total_ratio_cap_area = 0
        for req in spec.rooms:
            min_w, min_l, cfg = self.rules_engine.effective_room_bounds(req)
            if req.target_width is not None and req.target_length is not None and not req.allow_dimension_flex:
                room_caps[req.id] = (req.target_width, req.target_length)
                total_dim_cap_area += req.target_width * req.target_length
                total_ratio_cap_area += req.target_width * req.target_length
                continue
            dim_cap = (
                max(cfg.max_dimension, min_w, min_l)
                if cfg.max_dimension is not None and req.target_width is None and req.target_length is None
                else None
            )
            ratio_w = (
                self.rules_engine.effective_width_plot_cap(
                    cfg, plot_w, ext_t, min_w, min_l, len(spec.rooms)
                )
                if req.target_width is None and req.target_length is None
                else None
            )
            room_caps[req.id] = (dim_cap, ratio_w)
            max_w_dim = min(inner_w, dim_cap) if dim_cap is not None else min(inner_w, max(min_w * 2, int(inner_w * 0.45)))
            max_l_dim = min(inner_l, dim_cap) if dim_cap is not None else min(inner_l, max(min_l * 2, int(inner_l * 0.55)))
            max_w_rat = min(inner_w, ratio_w) if ratio_w is not None else inner_w
            if req.type == RoomType.STAIRCASE and req.target_width is None:
                max_w_dim = min(max_w_dim, scfg.staircase_max_width)
                max_l_dim = min(max_l_dim, scfg.staircase_max_length)
                max_w_rat = min(max_w_rat, scfg.staircase_max_width)
            total_dim_cap_area += max_w_dim * max_l_dim
            total_ratio_cap_area += max_w_rat * inner_l

        is_large_plot = inner_area >= 2400 * 576
        hard_dim_cap = False if is_large_plot else (total_dim_cap_area >= int(inner_area * 1.15))
        hard_ratio_cap = False if plot_w <= 528 else (total_ratio_cap_area >= int(inner_area * 1.10))
        plot_scale = max(1.0, min(2.0, (inner_area / (1200 * 576)) ** 0.5)) if is_large_plot else 1.0
        sparse_scale = (
            max(plot_scale, math.sqrt(inner_area / max(1, total_dim_cap_area)))
            if not hard_dim_cap
            else plot_scale
        )
        sqft_vars: dict[str, cp_model.IntVar] = {}
        max_plot_sqft = (inner_w * inner_l) // sqft_divisor + 1

        # 1. Room decision variables & boundary constraints
        for req in spec.rooms:
            min_w, min_l, cfg = self.rules_engine.effective_room_bounds(req)
            is_front_open = req.type in front_open_types
            x_min = ext_t
            x_max = plot_w - ext_t
            y_min = ext_t
            y_max = plot_l if is_front_open else (plot_l - ext_t)

            x = model.NewIntVar(x_min, x_max, f"x_{req.id}")
            y = model.NewIntVar(y_min, y_max, f"y_{req.id}")

            rot_var: cp_model.IntVar | None = None
            has_fixed_target = (
                req.target_width is not None
                and req.target_length is not None
                and not req.allow_dimension_flex
            )
            if has_fixed_target:
                tw, tl = req.target_width, req.target_length
                assert tw is not None and tl is not None
                if tw == tl or not req.allow_rotation:
                    w = model.NewIntVar(tw, tw, f"w_{req.id}")
                    l = model.NewIntVar(tl, tl, f"l_{req.id}")
                else:
                    rot_var = model.NewBoolVar(f"rot_{req.id}")
                    w = model.NewIntVar(min(tw, tl), max(tw, tl), f"w_{req.id}")
                    l = model.NewIntVar(min(tw, tl), max(tw, tl), f"l_{req.id}")
                    model.Add(w == tw).OnlyEnforceIf(rot_var.Not())
                    model.Add(l == tl).OnlyEnforceIf(rot_var.Not())
                    model.Add(w == tl).OnlyEnforceIf(rot_var)
                    model.Add(l == tw).OnlyEnforceIf(rot_var)
                    objective_terms.append(rot_var * weights.rotation_penalty)
            else:
                low_dim = min(min_w, min_l)
                dim_cap, ratio_w = room_caps[req.id]
                max_w_bound = (
                    min(plot_w - 2 * ext_t, int(scfg.staircase_max_width * plot_scale))
                    if req.type == RoomType.STAIRCASE and req.target_width is None
                    else (plot_w - 2 * ext_t)
                )
                max_l_bound = (
                    min(plot_l - ext_t, int(scfg.staircase_max_length * plot_scale))
                    if req.type == RoomType.STAIRCASE and req.target_length is None
                    else (plot_l - ext_t)
                )
                is_strict_secondary = req.type in secondary_expandable_types or cfg.is_open_to_sky
                if hard_dim_cap and dim_cap is not None:
                    max_w_bound = min(max_w_bound, dim_cap)
                    max_l_bound = min(max_l_bound, dim_cap)
                elif dim_cap is not None and (is_strict_secondary or is_large_plot):
                    # Proportionally scale room caps on large/sparse plots so no single room hogs 30%+ of plot
                    cap_mult = min(2.0, sparse_scale) if is_strict_secondary else min(1.65, sparse_scale)
                    scaled_cap = int(dim_cap * cap_mult)
                    max_w_bound = min(max_w_bound, scaled_cap)
                    max_l_bound = min(max_l_bound, scaled_cap)
                if hard_ratio_cap and ratio_w is not None:
                    max_w_bound = min(max_w_bound, ratio_w)
                w = model.NewIntVar(low_dim, max_w_bound, f"w_{req.id}")
                l = model.NewIntVar(low_dim, max_l_bound, f"l_{req.id}")

                ori = model.NewBoolVar(f"ori_{req.id}")
                model.Add(w >= min_w).OnlyEnforceIf(ori.Not())
                model.Add(l >= min_l).OnlyEnforceIf(ori.Not())
                model.Add(w >= min_l).OnlyEnforceIf(ori)
                model.Add(l >= min_w).OnlyEnforceIf(ori)
                if is_large_plot and req.type in {RoomType.TOILET, RoomType.STORE, RoomType.PUJA, RoomType.OTS} and req.target_width is None:
                    model.Add(w >= 96)
                    model.Add(l >= 96)

                ar_num = max(2, int(round(cfg.preferred_aspect_ratio_max * 2)))
                model.Add(2 * w <= ar_num * l)
                model.Add(2 * l <= ar_num * w)

                # Soft guard against cramped rooms & proportional scaling of ALL rooms on large plots
                if (
                    req.target_width is None
                    and req.target_length is None
                    and weights.comfort_dimension_penalty > 0
                ):
                    snap_u = max(1, scfg.snap_units)
                    soft_w = min_w
                    soft_l = min_l
                    if req.type in scfg.min_comfort_dimension_room_types and plot_w >= 480:
                        comfort_u = scfg.min_comfort_dimension_units
                        if plot_w * plot_l >= scfg.large_plot_comfort_min_area:
                            comfort_u = max(comfort_u, scfg.large_plot_comfort_dimension_units)
                        soft_w = max(soft_w, comfort_u)
                        soft_l = max(soft_l, comfort_u)
                    if req.type == RoomType.TOILET and plot_w >= 576:
                        soft_w = max(soft_w, 96)  # >= 4'-0" comfort toilet width on >= 24' plots
                    if req.type == RoomType.PORCH and plot_w >= 576:
                        soft_w = max(soft_w, 192)  # >= 8'-0" comfort porch width on >= 24' plots
                    if plot_scale > 1.05:
                        soft_w = max(soft_w, ((int(min_w * plot_scale) // snap_u) * snap_u))
                        soft_l = max(soft_l, ((int(min_l * plot_scale) // snap_u) * snap_u))
                    soft_w = min(soft_w, max_w_bound)
                    soft_l = min(soft_l, max_l_bound)
                    if soft_w > min_w or soft_l > min_l:
                        comf_wt = max(weights.comfort_dimension_penalty, 2500) if is_large_plot else weights.comfort_dimension_penalty
                        sw_comf = model.NewBoolVar(f"cw_{req.id}")
                        sl_comf = model.NewBoolVar(f"cl_{req.id}")
                        model.Add(w >= soft_w).OnlyEnforceIf(sw_comf)
                        model.Add(l >= soft_l).OnlyEnforceIf(sl_comf)
                        objective_terms.append(sw_comf.Not() * comf_wt)
                        objective_terms.append(sl_comf.Not() * comf_wt)

                # Soft width-ratio guard when sparse huge-plot prompts relax hard ratio caps
                if weights.over_cap_penalty > 0 and not hard_ratio_cap and ratio_w is not None and ratio_w < max_w_bound:
                    ov_w = model.NewIntVar(0, max_w_bound, f"ovw_{req.id}")
                    model.Add(ov_w >= w - ratio_w)
                    objective_terms.append(ov_w * weights.over_cap_penalty)

                if req.target_width is not None or req.target_length is not None:
                    if req.target_width is not None:
                        dw = model.NewIntVar(0, plot_w, f"dw_{req.id}")
                        model.AddAbsEquality(dw, w - req.target_width)
                        objective_terms.append(dw * weights.flex_target_deviation)
                    if req.target_length is not None:
                        dl = model.NewIntVar(0, plot_l, f"dl_{req.id}")
                        model.AddAbsEquality(dl, l - req.target_length)
                        objective_terms.append(dl * weights.flex_target_deviation)
                else:
                    base_w, base_l = prop_sizes.get(req.type, (min_w, min_l))
                    snap = max(1, scfg.snap_units)
                    auto_w = min(max_w_bound, max(min_w, int(round((base_w * area_scale) / snap) * snap)))
                    auto_l = min(max_l_bound, max(min_l, int(round((base_l * area_scale) / snap) * snap)))
                    dw = model.NewIntVar(0, plot_w, f"adw_{req.id}")
                    dl = model.NewIntVar(0, plot_l, f"adl_{req.id}")
                    model.AddAbsEquality(dw, w - auto_w)
                    model.AddAbsEquality(dl, l - auto_l)
                    objective_terms.append(dw * weights.auto_target_deviation)
                    objective_terms.append(dl * weights.auto_target_deviation)
                    fill_weight = (
                        weights.space_fill_reward
                        if req.type in expandable_types
                        else (
                            weights.secondary_space_fill_reward
                            if req.type in secondary_expandable_types
                            else (
                                weights.ots_space_fill_reward
                                if cfg.is_open_to_sky
                                else 0
                            )
                        )
                    )
                    area_raw = model.NewIntVar(0, max_w_bound * max_l_bound, f"ar_{req.id}")
                    max_sqft = (max_w_bound * max_l_bound) // sqft_divisor + 1
                    sqft_var = model.NewIntVar(0, max_sqft, f"sf_{req.id}")
                    model.AddMultiplicationEquality(area_raw, [w, l])
                    model.AddDivisionEquality(sqft_var, area_raw, sqft_divisor)
                    sqft_vars[req.id] = sqft_var
                    if is_large_plot and req.type != RoomType.LOBBY:
                        room_area_cap = max(1, min(max_sqft, max(int(max_plot_sqft * 0.22), (auto_w * auto_l) // sqft_divisor * 2)))
                        model.Add(sqft_var <= room_area_cap)
                    if fill_weight > 0:
                        target_sf = max(1, (auto_w * auto_l) // sqft_divisor)
                        cap_sqft = max(1, min(max_sqft, int(round(target_sf * scfg.fill_reward_target_multiplier))))
                        capped_sf = model.NewIntVar(0, cap_sqft, f"csf_{req.id}")
                        model.Add(capped_sf <= sqft_var)
                        objective_terms.append(-capped_sf * fill_weight)
                        objective_terms.append(-sqft_var * max(1, fill_weight // 3))

            model.Add(x + w <= x_max)
            model.Add(y + l <= y_max)

            # Zoning constraints from ArchitecturalRulesEngine
            mandatory_zones, preferred_zones = self.rules_engine.effective_zones(req)
            for z in mandatory_zones:
                z_min, z_max = evaluate_zone_bounds(z, plot_l, self.rules_engine.zone_config)
                model.Add(2 * y + l >= 2 * z_min)
                model.Add(2 * y + l <= 2 * z_max)

            if preferred_zones:
                z_bounds = [
                    evaluate_zone_bounds(z, plot_l, self.rules_engine.zone_config)
                    for z in preferred_zones
                ]
                pref_min = min(b[0] for b in z_bounds)
                pref_max = max(b[1] for b in z_bounds)
                in_pref = model.NewBoolVar(f"in_pref_{req.id}")
                model.Add(2 * y + l >= 2 * pref_min).OnlyEnforceIf(in_pref)
                model.Add(2 * y + l <= 2 * pref_max).OnlyEnforceIf(in_pref)
                objective_terms.append(in_pref.Not() * weights.zone_miss_penalty)

            rvars[req.id] = _RoomVars(x=x, y=y, w=w, l=l, rot=rot_var)

        # 1b. Balance sibling auto-sized habitable rooms (e.g. multiple bedrooms)
        if weights.sibling_area_balance_weight > 0:
            by_type_ids: dict[RoomType, list[str]] = {}
            for req in spec.rooms:
                if req.id in sqft_vars and req.type in {RoomType.BEDROOM, RoomType.LIVING_ROOM, RoomType.DINING_ROOM}:
                    by_type_ids.setdefault(req.type, []).append(req.id)
            for rtype, ids in by_type_ids.items():
                for idx in range(len(ids) - 1):
                    id_a, id_b = ids[idx], ids[idx + 1]
                    diff_sf = model.NewIntVar(0, max_plot_sqft, f"sib_sf_{id_a}_{id_b}")
                    model.AddAbsEquality(diff_sf, sqft_vars[id_a] - sqft_vars[id_b])
                    objective_terms.append(diff_sf * weights.sibling_area_balance_weight)
                if is_large_plot and rtype == RoomType.BEDROOM and len(ids) >= 2:
                    for i in range(len(ids)):
                        for j in range(i + 1, len(ids)):
                            # Option A: enforce <= 1.8x max/min bedroom area ratio on large plots
                            model.Add(5 * sqft_vars[ids[i]] <= 9 * sqft_vars[ids[j]])
                            model.Add(5 * sqft_vars[ids[j]] <= 9 * sqft_vars[ids[i]])

        # 2. Pairwise Non-Overlap with exact clear_internal wall-gap accounting
        open_arch_pairs = {
            tuple(sorted((r.source, r.target)))
            for r in topology.relationships
            if r.relationship == RelationshipType.OPEN_ARCH_CONNECTION
        }
        rel_by_pair: dict[tuple[str, str], list[RelationshipRule]] = {}
        for rel in topology.relationships:
            rel_by_pair.setdefault(tuple(sorted((rel.source, rel.target))), []).append(rel)

        tmpl = catalog.relationship_templates
        spine_types = set(tmpl.entrance_types) | set(tmpl.reception_types) | set(tmpl.hub_types)
        non_adj_same_types = set(tmpl.non_adjacent_same_types)
        non_adj_pairs = {(a, b) for a, b in tmpl.non_adjacent_pairs} | {(b, a) for a, b in tmpl.non_adjacent_pairs}
        req_by_id = {r.id: r for r in spec.rooms}
        room_ids = [r.id for r in spec.rooms]
        for i in range(len(room_ids)):
            req_a = spec.rooms[i]
            for j in range(i + 1, len(room_ids)):
                req_b = spec.rooms[j]
                id_a, id_b = room_ids[i], room_ids[j]
                pair_key = tuple(sorted((id_a, id_b)))
                gap = 0 if pair_key in open_arch_pairs else int_t
                a, b = rvars[id_a], rvars[id_b]

                b_left = model.NewBoolVar(f"left_{id_a}_{id_b}")
                b_right = model.NewBoolVar(f"right_{id_a}_{id_b}")
                b_above = model.NewBoolVar(f"above_{id_a}_{id_b}")
                b_below = model.NewBoolVar(f"below_{id_a}_{id_b}")

                model.Add(a.x + a.w + gap <= b.x).OnlyEnforceIf(b_left)
                model.Add(b.x + b.w + gap <= a.x).OnlyEnforceIf(b_right)
                model.Add(a.y + a.l + gap <= b.y).OnlyEnforceIf(b_above)
                model.Add(b.y + b.l + gap <= a.y).OnlyEnforceIf(b_below)
                model.AddBoolOr([b_left, b_right, b_above, b_below])

                rels = rel_by_pair.get(pair_key, [])
                if rels:
                    is_entrance_link = (
                        plot_w >= 480
                        and (req_a.type in tmpl.entrance_types or req_b.type in tmpl.entrance_types)
                        and req_a.type in spine_types
                        and req_b.type in spine_types
                    )
                    is_habitable_door = (
                        plot_w >= 480
                        and catalog.get(req_a.type).door_width >= catalog.openings.room_door_width
                        and catalog.get(req_b.type).door_width >= catalog.openings.room_door_width
                    )
                    min_door_span = (
                        scfg.min_entrance_overlap_units
                        if is_entrance_link
                        else (scfg.min_habitable_door_overlap_units if is_habitable_door else 0)
                    )
                    min_span = max(
                        (
                            r.min_opening_width
                            if r.min_opening_width is not None
                            else (
                                max(catalog.service_door_width, min_door_span)
                                if r.relationship
                                in {
                                    RelationshipType.DOOR_CONNECTION,
                                    RelationshipType.OPEN_ARCH_CONNECTION,
                                }
                                else scfg.min_adjacency_overlap_units
                            )
                        )
                        for r in rels
                    )
                    any_mandatory = any(r.mandatory for r in rels)
                    touch_ind = model.NewBoolVar(f"rel_touch_{id_a}_{id_b}")
                    self._add_touch_disjunction(
                        model=model,
                        a=a,
                        b=b,
                        prefix=f"rel_{id_a}_{id_b}",
                        gap=gap,
                        min_span=min_span,
                        plot_w=plot_w,
                        plot_l=plot_l,
                        indicator=touch_ind,
                        sep_literals=(b_left, b_right, b_above, b_below),
                    )
                    if any_mandatory:
                        model.Add(touch_ind == 1)
                    else:
                        objective_terms.append(touch_ind.Not() * weights.preferred_rel_penalty)

                # Strongly prevent same-type pairs in non_adjacent_same_types from sharing any wall
                if (
                    req_a.type == req_b.type
                    and req_a.type in non_adj_same_types
                    and weights.same_type_touch_penalty > 0
                ):
                    same_touch = model.NewBoolVar(f"same_touch_{id_a}_{id_b}")
                    self._forbid_shared_wall_unless_indicator(
                        model=model,
                        a=a,
                        b=b,
                        sep_gap=int_t + scfg.min_non_adjacent_gap_units,
                        prefix=f"no_seq_{id_a}_{id_b}",
                        allow_touch_ind=same_touch,
                    )
                    objective_terms.append(same_touch * weights.same_type_touch_penalty)
                elif (req_a.type, req_b.type) in non_adj_pairs and (
                    weights.non_adjacent_pair_penalty > 0
                    or {req_a.type, req_b.type} == {RoomType.OTS, RoomType.PORCH}
                ):
                    pair_touch = model.NewBoolVar(f"pair_touch_{id_a}_{id_b}")
                    self._forbid_shared_wall_unless_indicator(
                        model=model,
                        a=a,
                        b=b,
                        sep_gap=int_t + 1,
                        prefix=f"no_pair_{id_a}_{id_b}",
                        allow_touch_ind=pair_touch,
                    )
                    if {req_a.type, req_b.type} == {RoomType.OTS, RoomType.PORCH} and not rels:
                        min_ots = min(catalog.get(RoomType.OTS).minimum_width, catalog.get(RoomType.OTS).minimum_length)
                        min_porch = min(catalog.get(RoomType.PORCH).minimum_width, catalog.get(RoomType.PORCH).minimum_length)
                        if max(plot_w, plot_l) >= (2 * ext_t + min_ots + min_porch + int_t + 1):
                            model.Add(pair_touch == 0)
                    if weights.non_adjacent_pair_penalty > 0:
                        objective_terms.append(pair_touch * weights.non_adjacent_pair_penalty)

        # 3. Ventilation / Natural Light strictly on open_sides OR O.T.S./open provider
        open_set = set(spec.open_sides)
        req_by_id = {r.id: r for r in spec.rooms}

        def _open_side_touches(r_id: str, r_type: RoomType, prefix: str) -> list[cp_model.IntVar]:
            rv_r = rvars[r_id]
            lits: list[cp_model.IntVar] = []
            if PlotSide.LEFT in open_set:
                lit = model.NewBoolVar(f"{prefix}_l_{r_id}")
                model.Add(rv_r.x == ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            if PlotSide.RIGHT in open_set:
                lit = model.NewBoolVar(f"{prefix}_r_{r_id}")
                model.Add(rv_r.x + rv_r.w == plot_w - ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            if PlotSide.REAR in open_set:
                lit = model.NewBoolVar(f"{prefix}_t_{r_id}")
                model.Add(rv_r.y == ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            if PlotSide.FRONT in open_set:
                lit = model.NewBoolVar(f"{prefix}_b_{r_id}")
                if r_type in front_open_types:
                    model.Add(rv_r.y + rv_r.l >= plot_l - ext_t).OnlyEnforceIf(lit)
                else:
                    model.Add(rv_r.y + rv_r.l == plot_l - ext_t).OnlyEnforceIf(lit)
                lits.append(lit)
            return lits

        present_types = {r.type for r in spec.rooms}
        active_front_anchor: RoomType | None = next(
            (rt for rt in scfg.front_anchored_room_types if rt in present_types),
            None,
        )
        # Highest-priority entry room (porch -> lobby -> living_room) stays on front road, never trapped in rear
        if active_front_anchor is not None:
            is_open_front_anchor = active_front_anchor in front_open_types
            for req in spec.rooms:
                if req.type != active_front_anchor:
                    continue
                rv_p = rvars[req.id]
                if PlotSide.FRONT in open_set:
                    if is_open_front_anchor:
                        model.Add(rv_p.y + rv_p.l >= plot_l - ext_t)
                    else:
                        model.Add(rv_p.y + rv_p.l == plot_l - ext_t)
                elif open_set:
                    model.AddBoolOr(_open_side_touches(req.id, req.type, "front_anchor_ext"))

        vent_providers = [
            r.id for r in spec.rooms if catalog.get(r.type).provides_ventilation
        ]
        # Roofed open spaces (porch/verandah/balcony) only ventilate neighbors if open to an open_side
        vp_open_lits: dict[str, list[cp_model.IntVar]] = {}
        for vp_id in vent_providers:
            vp_req = req_by_id[vp_id]
            if not catalog.get(vp_req.type).is_open_to_sky:
                vp_open_lits[vp_id] = _open_side_touches(vp_id, vp_req.type, "vp_ext")

        for req in spec.rooms:
            cfg = catalog.get(req.type)
            if not (cfg.requires_natural_light or cfg.requires_ventilation):
                continue
            rv = rvars[req.id]
            touch_opts = _open_side_touches(req.id, req.type, "ext")

            for vp_id in vent_providers:
                if vp_id == req.id:
                    continue
                if vp_id in vp_open_lits and not vp_open_lits[vp_id]:
                    continue
                vp = rvars[vp_id]
                vp_touch = model.NewBoolVar(f"vent_{req.id}_{vp_id}")
                self._add_touch_disjunction(
                    model=model,
                    a=rv,
                    b=vp,
                    prefix=f"v_{req.id}_{vp_id}",
                    gap=int_t,
                    min_span=scfg.min_ventilation_overlap_units,
                    plot_w=plot_w,
                    plot_l=plot_l,
                    indicator=vp_touch,
                )
                if vp_id in vp_open_lits:
                    model.AddBoolOr([vp_touch.Not(), *vp_open_lits[vp_id]])
                touch_opts.append(vp_touch)

            if catalog.openings.enforce_window_constraints:
                if not touch_opts:
                    raise SolverError(
                        f"Room {req.id!r} requires light/ventilation, but plot has no usable open side or O.T.S."
                    )
                model.AddBoolOr(touch_opts)
            elif touch_opts:
                vent_ok = model.NewBoolVar(f"vent_ok_{req.id}")
                model.AddBoolOr(touch_opts).OnlyEnforceIf(vent_ok)
                objective_terms.append(vent_ok.Not() * weights.ventilation_miss_penalty)

        # 3b. Config-driven shared wall partners (e.g., Toilet must share wall with a Bedroom if possible)
        if weights.wall_partner_miss_penalty > 0:
            for child_type, partner_type in catalog.relationship_templates.wall_partner_rules.items():
                partners = [r for r in spec.rooms if r.type == partner_type]
                if not partners:
                    continue
                for req in spec.rooms:
                    if req.type != child_type:
                        continue
                    has_mandatory_partner = any(
                        r.mandatory
                        and (
                            (r.source == req.id and req_by_id.get(r.target) and req_by_id[r.target].type == partner_type)
                            or (r.target == req.id and req_by_id.get(r.source) and req_by_id[r.source].type == partner_type)
                        )
                        for r in topology.relationships
                    )
                    if has_mandatory_partner:
                        continue
                    rv = rvars[req.id]
                    partner_touches: list[cp_model.IntVar] = []
                    for p in partners:
                        if p.id == req.id:
                            continue
                        pt = model.NewBoolVar(f"wp_{req.id}_{p.id}")
                        pair_gap = 0 if tuple(sorted((req.id, p.id))) in open_arch_pairs else int_t
                        self._add_touch_disjunction(
                            model=model,
                            a=rv,
                            b=rvars[p.id],
                            prefix=f"wp_{req.id}_{p.id}",
                            gap=pair_gap,
                            min_span=scfg.min_adjacency_overlap_units,
                            plot_w=plot_w,
                            plot_l=plot_l,
                            indicator=pt,
                        )
                        partner_touches.append(pt)
                    if partner_touches:
                        any_partner = model.NewBoolVar(f"wp_any_{req.id}")
                        model.AddBoolOr(partner_touches).OnlyEnforceIf(any_partner)
                        objective_terms.append(any_partner.Not() * weights.wall_partner_miss_penalty)

        # 4. Zone-aligned anchoring + Center Hub + Flush Rectangular Outer Shell alignment
        flush_w = weights.flush_edge_reward
        hub_types = set(catalog.relationship_templates.hub_types)
        primary_labels = {lbl.upper() for lbl in catalog.relationship_templates.primary_hub_labels}
        avoid_front_types = set(scfg.avoid_front_edge_room_types)
        has_alt_vent_source = (
            bool(vent_providers and any(catalog.get(r.type).is_open_to_sky for r in spec.rooms))
            or len(open_set - {PlotSide.FRONT}) > 0
        )
        enclosed_front_types = {
            r.type
            for r in spec.rooms
            if ZoneName.FRONT in self.rules_engine.effective_zones(r)[1]
            and catalog.get(r.type).category == RoomCategory.ENCLOSED
        }
        rear_covered_widths: list[cp_model.IntVar] = []
        front_covered_widths: list[cp_model.IntVar] = []
        left_covered_lengths: list[cp_model.IntVar] = []
        right_covered_lengths: list[cp_model.IntVar] = []
        for req in spec.rooms:
            rv = rvars[req.id]
            cfg = catalog.get(req.type)
            _, pref_zones = self.rules_engine.effective_zones(req)
            is_front_anchored = (
                active_front_anchor is not None
                and req.type == active_front_anchor
                and PlotSide.FRONT in open_set
            )
            eff_front = is_front_anchored or (ZoneName.FRONT in pref_zones)
            is_central_hub = (
                (req.type in hub_types or (req.label or "").upper() in primary_labels)
                and ZoneName.CENTRAL in pref_zones
                and not eff_front
                and ZoneName.REAR not in pref_zones
            )
            if eff_front:
                objective_terms.append((plot_l - rv.y - rv.l) * weights.zone_anchor_weight)
            elif ZoneName.REAR in pref_zones and ZoneName.CENTRAL not in pref_zones:
                objective_terms.append(rv.y * weights.zone_anchor_weight)
            else:
                dist_mid_y = model.NewIntVar(0, plot_l, f"midy_{req.id}")
                model.AddAbsEquality(dist_mid_y, 2 * rv.y + rv.l - plot_l)
                w_center = weights.center_hub_weight if is_central_hub else 1
                objective_terms.append(dist_mid_y * w_center)
                if is_central_hub and weights.center_hub_weight > 0:
                    dist_mid_x = model.NewIntVar(0, plot_w, f"midx_{req.id}")
                    model.AddAbsEquality(dist_mid_x, 2 * rv.x + rv.w - plot_w)
                    objective_terms.append(dist_mid_x * weights.center_hub_weight)

            # Softly discourage service rooms (always) or private bedrooms (when public front room exists on deep plots) from FRONT
            has_other_front_enclosed = any(rt != req.type for rt in enclosed_front_types)
            should_avoid_front = (
                req.type in avoid_front_types
                and not is_front_anchored
                and PlotSide.FRONT in open_set
                and weights.avoid_front_edge_penalty > 0
                and (
                    (not cfg.requires_natural_light and has_alt_vent_source)
                    or (
                        cfg.requires_natural_light
                        and plot_l >= scfg.bedroom_off_front_min_plot_length
                        and has_other_front_enclosed
                    )
                )
            )
            if should_avoid_front:
                at_front = model.NewBoolVar(f"av_front_{req.id}")
                model.Add(rv.y + rv.l <= plot_l - ext_t - 1).OnlyEnforceIf(at_front.Not())
                objective_terms.append(at_front * weights.avoid_front_edge_penalty)

            # Encourage full rear & front width coverage by roofed rooms so outer shell stays rectangular without blank notches
            if weights.rear_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_rear_edge = model.NewBoolVar(f"rcov_{req.id}")
                model.Add(rv.y == ext_t).OnlyEnforceIf(at_rear_edge)
                rc_w = model.NewIntVar(0, inner_w, f"rcw_{req.id}")
                model.Add(rc_w <= rv.w)
                model.Add(rc_w == 0).OnlyEnforceIf(at_rear_edge.Not())
                rear_covered_widths.append(rc_w)
            if weights.front_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_front_edge = model.NewBoolVar(f"fcov_{req.id}")
                model.Add(rv.y + rv.l >= plot_l - ext_t).OnlyEnforceIf(at_front_edge)
                fc_w = model.NewIntVar(0, inner_w, f"fcw_{req.id}")
                model.Add(fc_w <= rv.w)
                model.Add(fc_w == 0).OnlyEnforceIf(at_front_edge.Not())
                front_covered_widths.append(fc_w)
            if weights.left_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_left_edge = model.NewBoolVar(f"lcov_{req.id}")
                model.Add(rv.x == ext_t).OnlyEnforceIf(at_left_edge)
                lc_l = model.NewIntVar(0, plot_l - ext_t, f"lcl_{req.id}")
                model.Add(lc_l <= rv.l)
                model.Add(lc_l == 0).OnlyEnforceIf(at_left_edge.Not())
                left_covered_lengths.append(lc_l)
            if weights.right_edge_fill_weight > 0 and not cfg.is_open_to_sky:
                at_right_edge = model.NewBoolVar(f"rcov_side_{req.id}")
                model.Add(rv.x + rv.w == plot_w - ext_t).OnlyEnforceIf(at_right_edge)
                rc_l = model.NewIntVar(0, plot_l - ext_t, f"rcl_{req.id}")
                model.Add(rc_l <= rv.l)
                model.Add(rc_l == 0).OnlyEnforceIf(at_right_edge.Not())
                right_covered_lengths.append(rc_l)

            # Encourage perimeter rooms (not central hall hubs) to snap flush to plot edges
            if flush_w > 0 and not is_central_hub:
                at_l = model.NewBoolVar(f"fl_l_{req.id}")
                at_r = model.NewBoolVar(f"fl_r_{req.id}")
                model.Add(rv.x == ext_t).OnlyEnforceIf(at_l)
                model.Add(rv.x + rv.w == plot_w - ext_t).OnlyEnforceIf(at_r)
                objective_terms.append(at_l.Not() * flush_w)
                objective_terms.append(at_r.Not() * flush_w)

                if ZoneName.REAR in pref_zones and not is_front_anchored:
                    at_t = model.NewBoolVar(f"fl_t_{req.id}")
                    model.Add(rv.y == ext_t).OnlyEnforceIf(at_t)
                    objective_terms.append(at_t.Not() * flush_w)
                if eff_front:
                    at_b = model.NewBoolVar(f"fl_b_{req.id}")
                    front_y = plot_l if req.type in front_open_types else (plot_l - ext_t)
                    model.Add(rv.y + rv.l == front_y).OnlyEnforceIf(at_b)
                    objective_terms.append(at_b.Not() * flush_w)

        if rear_covered_widths and weights.rear_edge_fill_weight > 0:
            objective_terms.append(-sum(rear_covered_widths) * weights.rear_edge_fill_weight)
        if front_covered_widths and weights.front_edge_fill_weight > 0:
            objective_terms.append(-sum(front_covered_widths) * weights.front_edge_fill_weight)
        if left_covered_lengths and weights.left_edge_fill_weight > 0:
            objective_terms.append(-sum(left_covered_lengths) * weights.left_edge_fill_weight)
        if right_covered_lengths and weights.right_edge_fill_weight > 0:
            objective_terms.append(-sum(right_covered_lengths) * weights.right_edge_fill_weight)

        if objective_terms:
            model.Minimize(sum(objective_terms))

        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = self.timeout_seconds
        solver.parameters.num_search_workers = scfg.num_search_workers
        solver.parameters.random_seed = scfg.random_seed

        status = solver.Solve(model)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            raise self._diagnose_infeasibility(spec, solver.StatusName(status))

        solved_rooms: list[SolvedRoom] = []
        staircases: list[StaircaseSpec] = []
        tread_units = catalog.style.stair_tread_units
        for req in spec.rooms:
            rv = rvars[req.id]
            rx = int(solver.Value(rv.x))
            ry = int(solver.Value(rv.y))
            rw = int(solver.Value(rv.w))
            rl = int(solver.Value(rv.l))
            cfg = catalog.get(req.type)
            label_name = req.label or cfg.label_prefix or req.type.value.upper()
            full_label = f"{label_name}\n{format_dimension_pair(rw, rl)}"
            _, pref_zones = self.rules_engine.effective_zones(req)
            solved_rooms.append(
                SolvedRoom(
                    id=req.id,
                    type=req.type,
                    category=cfg.category,
                    label=full_label,
                    x=rx,
                    y=ry,
                    width=rw,
                    length=rl,
                    zones=pref_zones,
                )
            )
            if req.type == RoomType.STAIRCASE:
                staircases.append(StaircaseSpec(room_id=req.id, tread_units=tread_units))

        layout = SolvedLayout(
            plot_width=plot_w,
            plot_length=plot_l,
            external_wall_thickness=ext_t,
            internal_wall_thickness=int_t,
            open_sides=list(spec.open_sides),
            floor=spec.floor,
            title=spec.title,
            rooms=solved_rooms,
            relationships=topology.relationships,
            staircases=staircases,
            metadata={"solver_status": solver.StatusName(status)},
        )
        return shape_layout_voids(spec, layout, self.rules_engine, allow_dim_relax=(not hard_dim_cap))

    @staticmethod
    def _add_touch_disjunction(
        model: cp_model.CpModel,
        a: _RoomVars,
        b: _RoomVars,
        prefix: str,
        gap: int,
        min_span: int,
        plot_w: int,
        plot_l: int,
        indicator: cp_model.IntVar,
        sep_literals: tuple[cp_model.IntVar, cp_model.IntVar, cp_model.IntVar, cp_model.IntVar] | None = None,
    ) -> None:
        tl = model.NewBoolVar(f"{prefix}_tl")
        tr = model.NewBoolVar(f"{prefix}_tr")
        ta = model.NewBoolVar(f"{prefix}_ta")
        tb = model.NewBoolVar(f"{prefix}_tb")

        if sep_literals is not None:
            b_left, b_right, b_above, b_below = sep_literals
            model.AddImplication(tl, b_left)
            model.AddImplication(tr, b_right)
            model.AddImplication(ta, b_above)
            model.AddImplication(tb, b_below)

        model.Add(a.x + a.w + gap == b.x).OnlyEnforceIf(tl)
        model.Add(b.x + b.w + gap == a.x).OnlyEnforceIf(tr)
        model.Add(a.y + a.l + gap == b.y).OnlyEnforceIf(ta)
        model.Add(b.y + b.l + gap == a.y).OnlyEnforceIf(tb)

        ov_y = model.NewIntVar(-plot_l, plot_l, f"{prefix}_ovy")
        model.Add(ov_y <= a.y + a.l - b.y)
        model.Add(ov_y <= b.y + b.l - a.y)
        model.Add(ov_y <= a.l)
        model.Add(ov_y <= b.l)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tl)
        model.Add(ov_y >= min_span).OnlyEnforceIf(tr)

        ov_x = model.NewIntVar(-plot_w, plot_w, f"{prefix}_ovx")
        model.Add(ov_x <= a.x + a.w - b.x)
        model.Add(ov_x <= b.x + b.w - a.x)
        model.Add(ov_x <= a.w)
        model.Add(ov_x <= b.w)
        model.Add(ov_x >= min_span).OnlyEnforceIf(ta)
        model.Add(ov_x >= min_span).OnlyEnforceIf(tb)

        model.AddBoolOr([tl, tr, ta, tb]).OnlyEnforceIf(indicator)

    @staticmethod
    def _forbid_shared_wall_unless_indicator(
        model: cp_model.CpModel,
        a: _RoomVars,
        b: _RoomVars,
        sep_gap: int,
        prefix: str,
        allow_touch_ind: cp_model.IntVar,
    ) -> None:
        """Enforce >= sep_gap separation (or disjoint perpendicular spans) unless allow_touch_ind == 1."""
        no_touch = allow_touch_ind.Not()

        nv1 = model.NewBoolVar(f"{prefix}_nv1")
        nv2 = model.NewBoolVar(f"{prefix}_nv2")
        nv3 = model.NewBoolVar(f"{prefix}_nv3")
        nv4 = model.NewBoolVar(f"{prefix}_nv4")
        model.Add(a.x + a.w + sep_gap <= b.x).OnlyEnforceIf(nv1)
        model.Add(b.x + b.w + sep_gap <= a.x).OnlyEnforceIf(nv2)
        model.Add(a.y + a.l <= b.y).OnlyEnforceIf(nv3)
        model.Add(b.y + b.l <= a.y).OnlyEnforceIf(nv4)
        model.AddBoolOr([nv1, nv2, nv3, nv4]).OnlyEnforceIf(no_touch)

        nh1 = model.NewBoolVar(f"{prefix}_nh1")
        nh2 = model.NewBoolVar(f"{prefix}_nh2")
        nh3 = model.NewBoolVar(f"{prefix}_nh3")
        nh4 = model.NewBoolVar(f"{prefix}_nh4")
        model.Add(a.y + a.l + sep_gap <= b.y).OnlyEnforceIf(nh1)
        model.Add(b.y + b.l + sep_gap <= a.y).OnlyEnforceIf(nh2)
        model.Add(a.x + a.w <= b.x).OnlyEnforceIf(nh3)
        model.Add(b.x + b.w <= a.x).OnlyEnforceIf(nh4)
        model.AddBoolOr([nh1, nh2, nh3, nh4]).OnlyEnforceIf(no_touch)

    def _diagnose_infeasibility(self, spec: PlotSpec, status_name: str) -> SolverError:
        """Translate raw CP-SAT failure into an actionable architectural explanation."""
        catalog = self.rules_engine.catalog
        ext_t = catalog.external_wall_thickness
        internal_w = max(0, spec.width - 2 * ext_t)
        internal_l = max(0, spec.length - 2 * ext_t)
        open_set = set(spec.open_sides)
        open_names = ", ".join(s.value for s in spec.open_sides) or "none"

        open_perimeter = (
            (internal_w if PlotSide.FRONT in open_set else 0)
            + (internal_w if PlotSide.REAR in open_set else 0)
            + (internal_l if PlotSide.LEFT in open_set else 0)
            + (internal_l if PlotSide.RIGHT in open_set else 0)
        )

        vent_rooms = [
            r for r in spec.rooms
            if catalog.get(r.type).requires_natural_light or catalog.get(r.type).requires_ventilation
        ]
        has_sky_open = any(catalog.get(r.type).is_open_to_sky for r in spec.rooms)
        present_types = {r.type for r in spec.rooms}
        active_anchor_type = next(
            (rt for rt in catalog.solver_config.front_anchored_room_types if rt in present_types),
            None,
        )
        front_porches = [r for r in spec.rooms if active_anchor_type is not None and r.type == active_anchor_type]

        def _min_edge(req) -> int:
            cfg = catalog.get(req.type)
            if not req.allow_dimension_flex and req.target_width and req.target_length:
                return min(req.target_width, req.target_length) if req.allow_rotation else req.target_width
            return min(cfg.minimum_width, cfg.minimum_length)

        min_frontage = sum(_min_edge(r) for r in vent_rooms) + sum(_min_edge(r) for r in front_porches)

        if catalog.openings.enforce_window_constraints and not has_sky_open and vent_rooms and min_frontage > open_perimeter:
            names = ", ".join(r.id for r in vent_rooms)
            return SolverError(
                f"Cannot give outside windows to all {len(vent_rooms)} spaces ({names}) with only [{open_names}] open and no O.T.S.: "
                f"they need {format_imperial(min_frontage, compact=True)} of open frontage, but only "
                f"{format_imperial(open_perimeter, compact=True)} is open (for example: add 'ots' or check Rear/Left/Right).",
                code="INSUFFICIENT_OPEN_PERIMETER_WITHOUT_OTS",
                suggestions=("add_ots", "enable_rear"),
            )

        if catalog.openings.enforce_window_constraints and not has_sky_open and len(open_set) == 1 and len(vent_rooms) >= 3:
            names = ", ".join(r.id for r in vent_rooms)
            return SolverError(
                f"Cannot connect {len(vent_rooms)} daylight rooms ({names}) plus lobby doors along one "
                f"[{open_names}] wall ({format_imperial(open_perimeter, compact=True)}) without an O.T.S. shaft "
                "(for example: add 'ots' to your rooms or enable Rear/Left/Right).",
                code="SINGLE_OPEN_SIDE_VENTILATION_DEADLOCK",
                suggestions=("add_ots", "enable_rear"),
            )

        min_area = 0
        for r in spec.rooms:
            cfg = catalog.get(r.type)
            w = r.target_width if (not r.allow_dimension_flex and r.target_width) else cfg.minimum_width
            l = r.target_length if (not r.allow_dimension_flex and r.target_length) else cfg.minimum_length
            min_area += w * l
        plot_area = internal_w * internal_l
        if min_area > plot_area:
            return SolverError(
                f"Rooms need at least {round(units_to_sqft(min_area, 1), 1)} sq.ft, which exceeds the usable "
                f"{round(units_to_sqft(plot_area, 1), 1)} sq.ft interior (for example: remove one room or increase plot size).",
                code="PLOT_AREA_EXCEEDED",
            )

        return SolverError(
            f"Could not arrange all {len(spec.rooms)} rooms and required doorways inside "
            f"{format_imperial(spec.width, compact=True)} × {format_imperial(spec.length, compact=True)} without overlap "
            f"(for example: add a central 'lobby', reduce one room, or increase plot size). (status={status_name})",
            code="SOLVER_INFEASIBLE",
        )

"""Universal Post-Solve Void Absorption & Sliver Flattening.

Turns trapped leftover space into clean floor area without hardcoding:
- Pass 1: Narrow slivers (< min_extension_width_units) flatten/widen adjacent
  rectangular rooms so walls stay straight rather than forming skinny zig-zags.
- Pass 2: Usable pockets (>= min_extension_width_units) adjacent to allowed
  shape-flexible spaces (Hall, Lobby, Living Room, Porch, Lawn, Verandah)
  are absorbed as L-shaped/stepped wings in SolvedRoom.rects, while preserving
  SolvedRoom.(x, y, width, length) as the labeled main core rectangle.
- Pass 3: Any remaining full-edge rectangular gap between non-flexible rooms is
  mopped up cleanly when room proportions and rules allow.
"""

from __future__ import annotations

from shapely.geometry import box
from shapely.ops import unary_union

from floorplan_gen.rules.engine import ArchitecturalRulesEngine, _shared_wall_span
from floorplan_gen.schema import PlotSide, PlotSpec, RoomRect, RoomRequirement, RoomType, SolvedLayout, SolvedRoom
from floorplan_gen.units import format_dimension_pair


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
    outer_sliver_delta: int = 0,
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
            # Option A: allow <= outer_edge_sliver_relax_units extension to snap flush to outer wall while blocking full-width hogging
            inner_w = max(1, layout.plot_width - 2 * layout.external_wall_thickness)
            slack = max(
                scfg.outer_edge_sliver_relax_units if 0 < outer_sliver_delta <= scfg.outer_edge_sliver_relax_units else 0,
                hole_cap_slack,
            )
            eff_ratio_cap = min(int(inner_w * 0.78), ratio_cap + slack) if slack > 0 else ratio_cap
            if cand_w > eff_ratio_cap:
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
                if side == "right":
                    limit = plot_w - ext_t
                    for orc in all_other_rects:
                        if orc.y < rc.y2 + int_t and orc.y2 > rc.y - int_t and orc.x >= rc.x2:
                            limit = min(limit, orc.x - int_t)
                    delta = limit - rc.x2
                    if delta <= 0:
                        continue
                    if max_expand_step is not None and delta > max_expand_step:
                        continue
                    cand = RoomRect(x=rc.x, y=rc.y, width=rc.width + delta, length=rc.length)
                elif side == "left":
                    limit = ext_t
                    for orc in all_other_rects:
                        if orc.y < rc.y2 + int_t and orc.y2 > rc.y - int_t and orc.x2 <= rc.x:
                            limit = max(limit, orc.x2 + int_t)
                    delta = rc.x - limit
                    if delta <= 0:
                        continue
                    if max_expand_step is not None and delta > max_expand_step:
                        continue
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

                touches_outer_x = (
                    (side == "right" and cand.x2 == plot_w - ext_t)
                    or (side == "left" and cand.x == ext_t)
                )
                if not _within_room_size_limits(
                    room,
                    req,
                    cand.width,
                    cand.length,
                    rules_engine,
                    allow_trap_relax=(max_expand_step is None and not only_open_to_sky),
                    layout=layout,
                    allow_dim_relax=allow_dim_relax,
                    outer_sliver_delta=(delta if touches_outer_x else 0),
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

    if not flex_types:
        return

    interior_poly = box(ext_t, ext_t, plot_w - ext_t, plot_l - ext_t)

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
        min_perim = min(min_ext, scfg.min_perimeter_wing_width_units)

        def _is_outer_edge_void(vr: RoomRect) -> bool:
            return (
                vr.x <= ext_t + int_t
                or vr.x2 >= plot_w - ext_t - int_t
                or vr.y <= ext_t + int_t
            )

        void_rects = [
            vr
            for vr in _decompose_polygon_to_rects(leftover)
            if (
                (vr.width >= min_ext and vr.length >= min_ext)
                or (_is_outer_edge_void(vr) and vr.width >= min_perim and vr.length >= min_perim)
            )
        ]
        if not void_rects:
            break

        # Prioritize outer-wall pockets and largest pockets first
        void_rects.sort(key=lambda v: (0 if _is_outer_edge_void(v) else 1, -(v.width * v.length)))
        attached_any = False

        for vr in void_rects:
            req_bridge_span = min_perim if _is_outer_edge_void(vr) else min_ext
            best_candidate: tuple[tuple[int, int, int, int], SolvedRoom, list[RoomRect]] | None = None
            for room in layout.rooms:
                if room.type not in flex_types:
                    continue
                for hrc in room.all_rects:
                    new_rects = _try_bridge_rect(
                        hrc,
                        vr,
                        int_t,
                        req_bridge_span,
                        layout,
                        room.id,
                        open_arch_neighbors.get(room.id, set()),
                    )
                    if new_rects is None:
                        continue
                    if _bridge_violates_gap(room, new_rects, layout, rules_engine):
                        continue
                    # Score: outer-edge pocket first, full-edge flush match, hub/porch priority, bridge span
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
                    score = (1 if _is_outer_edge_void(vr) else 0, full_flush, hub_pref, span)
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
        # Handle smallest/corner notches and pockets cleanly first
        void_rects.sort(key=lambda v: (v.width * v.length))
        absorbed = False

        for vr in void_rects:
            # Tier 1: Seamless wing absorption into Lobby / Living / Porch (cap Porch to 1 clean L-wing)
            min_usable_wing = 72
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

"""Centralized Architectural Rules Engine.

Separates mandatory constraints from preferred/soft architectural guidelines
and validates both input specifications and solved layouts.
"""

from __future__ import annotations

from floorplan_gen.rules.catalog import RoomCatalog
from floorplan_gen.rules.relationships import infer_default_relationships
from floorplan_gen.rules.zoning import evaluate_zone_bounds
from floorplan_gen.schema import (
    PlotSide,
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomRuleConfig,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    ValidationReport,
    ZoneName,
    ZonesConfig,
)
from floorplan_gen.units import format_imperial, units_to_sqft


class ArchitecturalRulesEngine:
    """Evaluates room dimensions, zoning, relationships, and ventilation rules."""

    def __init__(
        self,
        catalog: RoomCatalog | None = None,
        zone_config: ZonesConfig | None = None,
    ) -> None:
        self.catalog = catalog or RoomCatalog.from_file()
        self.zone_config = zone_config or self.catalog.zones

    def effective_room_bounds(self, req: RoomRequirement) -> tuple[int, int, RoomRuleConfig]:
        """Return (min_width, min_length, rule_config) for a RoomRequirement."""
        cfg = self.catalog.get(req.type)
        min_w = req.min_width if req.min_width is not None else cfg.minimum_width
        min_l = req.min_length if req.min_length is not None else cfg.minimum_length
        return min_w, min_l, cfg

    def effective_width_plot_cap(
        self,
        cfg: RoomRuleConfig,
        plot_width: int,
        ext_t: int,
        min_w: int,
        min_l: int,
        room_count: int,
    ) -> int | None:
        """Return snapped max horizontal width for `cfg` on wide plots, or None."""
        scfg = self.catalog.solver_config
        if cfg.max_width_plot_ratio is None or room_count < 4:
            return None
        if plot_width < scfg.full_width_split_min_plot_width:
            return None
        inner_w = max(1, plot_width - 2 * ext_t)
        snap = max(1, scfg.snap_units)
        raw = int((inner_w * cfg.max_width_plot_ratio) // snap) * snap
        cap = max(min_w, min_l, raw)
        return cap if cap < inner_w else None

    def resolved_relationships(self, spec: PlotSpec) -> list[RelationshipRule]:
        """Return explicit + inferred architectural relationship rules."""
        return infer_default_relationships(spec, catalog=self.catalog)

    def effective_zones(self, req: RoomRequirement) -> tuple[list[ZoneName], list[ZoneName]]:
        """Return (mandatory_zones, preferred_zones) combining room overrides & catalog."""
        cfg = self.catalog.get(req.type)
        mandatory = list(req.mandatory_zones or cfg.mandatory_zones)
        preferred = list(req.preferred_zones or cfg.preferred_zones)
        return mandatory, preferred

    def validate_input_spec(self, spec: PlotSpec) -> ValidationReport:
        """Check plot feasibility, required building components, and target room minimums."""
        report = ValidationReport()

        if not spec.rooms:
            report.add_error(
                "EMPTY_ROOMS",
                "Please enter at least one room (for example: '2 bedrooms, kitchen, lobby, toilet, porch').",
            )
            return report

        if not spec.open_sides:
            report.add_error(
                "NO_OPEN_SIDES",
                "At least one exterior plot side must be open to air/road (for example: check 'Front' for a road-facing row house).",
            )

        tmpl = self.catalog.relationship_templates
        circulation_types = set(tmpl.hub_types) | set(tmpl.reception_types) | set(tmpl.entrance_types)
        types_present = {r.type for r in spec.rooms}
        if circulation_types and not (types_present & circulation_types):
            report.add_warning(
                "NO_CIRCULATION_HUB",
                "No central Lobby, Hall, or Porch was included, so rooms connect directly through one another "
                "(for example: adding 'lobby' gives bedrooms and kitchen a shared hallway).",
            )

        total_min_area = 0
        for req in spec.rooms:
            min_w, min_l, _ = self.effective_room_bounds(req)
            if req.target_width is not None and req.target_length is not None:
                fits_direct = req.target_width >= min_w and req.target_length >= min_l
                fits_rotated = req.target_width >= min_l and req.target_length >= min_w
                if not (fits_direct or fits_rotated):
                    report.add_error(
                        "BELOW_MIN_DIMENSIONS",
                        f"Room '{req.id}' size ({format_imperial(req.target_width)} × "
                        f"{format_imperial(req.target_length)}) is too small to be usable — minimum is "
                        f"{format_imperial(min_w)} × {format_imperial(min_l)} "
                        f"(for example: set '{req.id}' to at least {format_imperial(min_w)} × {format_imperial(min_l)}).",
                        [req.id],
                    )
                if req.target_width > spec.width or req.target_length > spec.length:
                    report.add_error(
                        "EXCEEDS_PLOT_DIM",
                        f"Room '{req.id}' size ({format_imperial(req.target_width)} × "
                        f"{format_imperial(req.target_length)}) is larger than the entire "
                        f"{format_imperial(spec.width, compact=True)} × {format_imperial(spec.length, compact=True)} plot "
                        "(for example: shrink that room or use a wider/deeper plot).",
                        [req.id],
                    )
                total_min_area += req.target_width * req.target_length
            else:
                total_min_area += min_w * min_l

        plot_area = spec.width * spec.length
        if total_min_area > plot_area:
            report.add_error(
                "AREA_EXCEEDS_PLOT",
                f"Combined room areas ({round(units_to_sqft(total_min_area, 1), 1)} sq.ft) cannot fit inside the "
                f"{round(units_to_sqft(plot_area, 1), 1)} sq.ft plot because walls also take space "
                "(for example: remove one room or increase plot size).",
            )

        room_ids = {r.id for r in spec.rooms}
        for rel in spec.relationships:
            if rel.source not in room_ids or rel.target not in room_ids:
                report.add_error(
                    "UNKNOWN_REL_ROOM",
                    f"Connection '{rel.source} → {rel.target}' refers to a room not in the room list "
                    "(for example: verify spelling like 'bedroom_1').",
                )

        return report

    def validate_solved_layout(
        self,
        spec: PlotSpec,
        layout: SolvedLayout,
    ) -> ValidationReport:
        """Validate a solved layout against all architectural rules (mandatory vs preferred)."""
        report = ValidationReport()
        room_map: dict[str, SolvedRoom] = {r.id: r for r in layout.rooms}
        req_map: dict[str, RoomRequirement] = {r.id: r for r in spec.rooms}
        solver_cfg = self.catalog.solver_config

        # 1. Missing required rooms
        for req in spec.rooms:
            if req.id not in room_map:
                report.add_error(
                    "MISSING_ROOM",
                    f"Requested room '{req.id}' is missing from the solved layout.",
                    [req.id],
                )

        # 2. Plot boundaries & minimum/requested dimensions
        for room in layout.rooms:
            if room.x < 0 or room.y < 0 or room.x2 > layout.plot_width or room.y2 > layout.plot_length:
                report.add_error(
                    "OUT_OF_PLOT_BOUNDS",
                    f"Room '{room.id}' extends outside the {format_imperial(layout.plot_width, compact=True)} × "
                    f"{format_imperial(layout.plot_length, compact=True)} plot boundary "
                    "(for example: reduce its width/length or enable flex).",
                    [room.id],
                )
            req = req_map.get(room.id)
            if req:
                min_w, min_l, _ = self.effective_room_bounds(req)
                fits_direct = room.width >= min_w and room.length >= min_l
                fits_rotated = room.width >= min_l and room.length >= min_w
                if not (fits_direct or fits_rotated):
                    report.add_error(
                        "SOLVED_BELOW_MIN",
                        f"Room '{room.id}' solved to {format_imperial(room.width)} × "
                        f"{format_imperial(room.length)}, which is smaller than its minimum usable size "
                        f"{format_imperial(min_w)} × {format_imperial(min_l)} "
                        "(for example: remove a room or try a larger plot).",
                        [room.id],
                    )
                if not req.allow_dimension_flex:
                    if req.target_width is not None and req.target_length is not None:
                        allowed_pairs = {(req.target_width, req.target_length)}
                        if req.allow_rotation:
                            allowed_pairs.add((req.target_length, req.target_width))
                        if (room.width, room.length) not in allowed_pairs:
                            report.add_error(
                                "DIMENSION_MODIFIED",
                                f"Room '{room.id}' changed from requested {format_imperial(req.target_width)} × "
                                f"{format_imperial(req.target_length)} to {format_imperial(room.width)} × "
                                f"{format_imperial(room.length)} without flex enabled (for example: pass --flex to allow fitting).",
                                [room.id],
                            )
                    else:
                        if req.target_width is not None and room.width != req.target_width:
                            report.add_error(
                                "DIMENSION_MODIFIED",
                                f"Room '{room.id}' width changed from requested {format_imperial(req.target_width)} "
                                f"to {format_imperial(room.width)} without flex enabled.",
                                [room.id],
                            )
                        if req.target_length is not None and room.length != req.target_length:
                            report.add_error(
                                "DIMENSION_MODIFIED",
                                f"Room '{room.id}' length changed from requested {format_imperial(req.target_length)} "
                                f"to {format_imperial(room.length)} without flex enabled.",
                                [room.id],
                            )

                mandatory_zones, preferred_zones = self.effective_zones(req)
                cy = (room.y + room.y2) // 2
                for z in mandatory_zones:
                    z_min, z_max = evaluate_zone_bounds(z, layout.plot_length, self.zone_config)
                    if not (z_min <= cy <= z_max):
                        report.add_error(
                            "MANDATORY_ZONE_VIOLATION",
                            f"Room '{room.id}' could not stay in the required {z.value} part of the plot "
                            "(for example: a porch must stay at the front entrance).",
                            [room.id],
                        )
                if preferred_zones:
                    in_any_pref = any(
                        evaluate_zone_bounds(z, layout.plot_length, self.zone_config)[0]
                        <= cy
                        <= evaluate_zone_bounds(z, layout.plot_length, self.zone_config)[1]
                        for z in preferred_zones
                    )
                    if not in_any_pref:
                        pref_str = "/".join(z.value for z in preferred_zones)
                        report.add_warning(
                            "PREFERRED_ZONE_MISS",
                            f"Room '{room.id}' was shifted outside its typical {pref_str} zone so all doors and rooms could fit "
                            "(for example: moving a store or toilet toward the side/front to avoid blocking hallway doors).",
                            [room.id],
                        )

        # 3. Pairwise overlap check
        rooms_list = layout.rooms
        for i in range(len(rooms_list)):
            a = rooms_list[i]
            for j in range(i + 1, len(rooms_list)):
                b = rooms_list[j]
                if a.x < b.x2 and a.x2 > b.x and a.y < b.y2 and a.y2 > b.y:
                    report.add_error(
                        "ROOM_OVERLAP",
                        f"Rooms '{a.id}' and '{b.id}' overlap each other instead of sitting side-by-side with a wall.",
                        [a.id, b.id],
                    )

        # 4. Relationship physical contact check
        min_door_overlap = self.catalog.service_door_width
        min_adj_overlap = solver_cfg.min_adjacency_overlap_units
        for rel in layout.relationships:
            if rel.source not in room_map or rel.target not in room_map:
                continue
            ra = room_map[rel.source]
            rb = room_map[rel.target]
            shared_len = _shared_wall_span(ra, rb, layout.internal_wall_thickness)
            req_span = (
                rel.min_opening_width
                if rel.min_opening_width is not None
                else (
                    min_door_overlap
                    if rel.relationship in {RelationshipType.DOOR_CONNECTION, RelationshipType.OPEN_ARCH_CONNECTION}
                    else min_adj_overlap
                )
            )
            if shared_len < req_span:
                if rel.relationship == RelationshipType.VENTILATION_CONNECTION:
                    msg = (
                        f"'{ra.id}' could not share a {format_imperial(req_span)}+ vent wall with '{rb.id}' "
                        f"(shared wall: {format_imperial(shared_len)}), so '{ra.id}' ventilates elsewhere instead "
                        "(for example: move toilet near an open exterior side or enlarge the O.T.S.)."
                    )
                elif rel.relationship in {RelationshipType.DOOR_CONNECTION, RelationshipType.OPEN_ARCH_CONNECTION}:
                    msg = (
                        f"Walkway between '{ra.id}' and '{rb.id}' needs at least {format_imperial(req_span)} of shared wall "
                        f"to fit a door/arch, but only {format_imperial(shared_len)} overlaps "
                        "(for example: give those rooms more shared wall length)."
                    )
                else:
                    msg = (
                        f"'{ra.id}' and '{rb.id}' prefer at least {format_imperial(req_span)} of shared adjacency "
                        f"(currently {format_imperial(shared_len)})."
                    )
                if rel.mandatory:
                    report.add_error("RELATIONSHIP_UNSATISFIED", msg, [ra.id, rb.id])
                else:
                    report.add_warning("PREFERRED_REL_UNSATISFIED", msg, [ra.id, rb.id])

        # 5. Ventilation & natural light check strictly on open_sides or O.T.S./open provider
        min_vent_span = solver_cfg.min_ventilation_overlap_units
        vent_providers = [
            r for r in layout.rooms if self.catalog.get(r.type).provides_ventilation
        ]
        open_str = ", ".join(s.value.title() for s in layout.open_sides) or "none"
        for room in layout.rooms:
            cfg = self.catalog.get(room.type)
            if not (cfg.requires_natural_light or cfg.requires_ventilation):
                continue
            touches_open_ext = _touches_open_exterior(
                room,
                layout.plot_width,
                layout.plot_length,
                layout.external_wall_thickness,
                layout.open_sides,
            )
            touches_open_space = any(
                _shared_wall_span(room, vp, layout.internal_wall_thickness) >= min_vent_span
                for vp in vent_providers
                if vp.id != room.id
            )
            if not (touches_open_ext or touches_open_space):
                msg = (
                    f"'{room.id}' has no window/exterior vent because only [{open_str}] is open and '{room.id}' "
                    "is surrounded by interior rooms or closed neighbor walls "
                    "(for example: check Rear/Left/Right if open on your plot, or keep fewer rooms along the Front/O.T.S.)."
                )
                if self.catalog.openings.enforce_window_constraints:
                    report.add_error("VENTILATION_MISSING", msg, [room.id])
                else:
                    report.add_warning("VENTILATION_MISSING", msg, [room.id])

        # 6. Warn if tight/impossible plot forced same-type or paired restricted rooms to share a wall
        non_adj_types = set(self.catalog.relationship_templates.non_adjacent_same_types)
        non_adj_pairs = {
            (a, b) for a, b in self.catalog.relationship_templates.non_adjacent_pairs
        } | {
            (b, a) for a, b in self.catalog.relationship_templates.non_adjacent_pairs
        }
        for i in range(len(rooms_list)):
            ra = rooms_list[i]
            for j in range(i + 1, len(rooms_list)):
                rb = rooms_list[j]
                is_same = rb.type == ra.type and ra.type in non_adj_types
                is_pair = (ra.type, rb.type) in non_adj_pairs
                if not is_same and not is_pair:
                    continue
                span = _shared_wall_span(ra, rb, layout.internal_wall_thickness)
                if span > 0:
                    code = "SAME_TYPE_SHARED_WALL" if is_same else "NON_ADJACENT_PAIR_SHARED_WALL"
                    report.add_warning(
                        code,
                        f"'{ra.id}' and '{rb.id}' share a {format_imperial(span)} wall because the plot was too tight "
                        f"to place them in separate areas (for example: use a slightly larger plot or add another room between them).",
                        [ra.id, rb.id],
                    )

        return report


def _shared_wall_span(a: SolvedRoom, b: SolvedRoom, wall_t: int) -> int:
    """Return total shared parallel overlap length across component rectangles (gap 0 or wall_t)."""
    allowed_gaps = {0, wall_t}
    total = 0
    for ra in a.all_rects:
        for rb in b.all_rects:
            if abs(rb.x - ra.x2) in allowed_gaps or abs(ra.x - rb.x2) in allowed_gaps:
                overlap_y = min(ra.y2, rb.y2) - max(ra.y, rb.y)
                if overlap_y > 0:
                    total += overlap_y
            if abs(rb.y - ra.y2) in allowed_gaps or abs(ra.y - rb.y2) in allowed_gaps:
                overlap_x = min(ra.x2, rb.x2) - max(ra.x, rb.x)
                if overlap_x > 0:
                    total += overlap_x
    return total


def _touches_open_exterior(
    room: SolvedRoom,
    plot_w: int,
    plot_l: int,
    ext_t: int,
    open_sides: list[PlotSide],
) -> bool:
    """True only if any component rect of room sits on a side listed in open_sides."""
    tol = {0, ext_t}
    open_set = set(open_sides)
    for rc in room.all_rects:
        if (
            (PlotSide.LEFT in open_set and rc.x in tol)
            or (PlotSide.RIGHT in open_set and (plot_w - rc.x2) in tol)
            or (PlotSide.REAR in open_set and rc.y in tol)
            or (PlotSide.FRONT in open_set and (plot_l - rc.y2) in tol)
        ):
            return True
    return False

"""Centralized Architectural Rules Engine.

Separates mandatory constraints from preferred/soft architectural guidelines
and validates both input specifications and solved layouts.
"""

from __future__ import annotations

from floorplan_gen.rules.catalog import RoomCatalog
from floorplan_gen.rules.relationships import infer_default_relationships
from floorplan_gen.rules.zoning import ZoneConfig, evaluate_zone_bounds
from floorplan_gen.schema import (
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
)
from floorplan_gen.units import format_imperial


class ArchitecturalRulesEngine:
    """Evaluates room dimensions, zoning, relationships, and ventilation rules."""

    def __init__(
        self,
        catalog: RoomCatalog | None = None,
        zone_config: ZoneConfig | None = None,
    ) -> None:
        self.catalog = catalog or RoomCatalog.from_file()
        self.zone_config = zone_config or ZoneConfig()

    def effective_room_bounds(self, req: RoomRequirement) -> tuple[int, int, RoomRuleConfig]:
        """Return (min_width, min_length, rule_config) for a RoomRequirement."""
        cfg = self.catalog.get(req.type)
        min_w = req.min_width if req.min_width is not None else cfg.minimum_width
        min_l = req.min_length if req.min_length is not None else cfg.minimum_length
        return min_w, min_l, cfg

    def resolved_relationships(self, spec: PlotSpec) -> list[RelationshipRule]:
        """Return explicit + inferred architectural relationship rules."""
        return infer_default_relationships(spec)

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
            report.add_error("EMPTY_ROOMS", "PlotSpec must define at least one room.")
            return report

        # Required building components check: must have at least one habitable/circulation entry
        types_present = {r.type for r in spec.rooms}
        if not (types_present & {RoomType.LOBBY, RoomType.LIVING_ROOM, RoomType.CORRIDOR, RoomType.DRAWING_ROOM, RoomType.PORCH}):
            report.add_warning(
                "NO_CIRCULATION_HUB",
                "Plan has no Lobby, Living Room, Corridor, Drawing Room, or Porch entry hub.",
            )

        total_min_area = 0
        for req in spec.rooms:
            min_w, min_l, cfg = self.effective_room_bounds(req)
            if req.target_width is not None and req.target_length is not None:
                # Allow 90-degree orientation flexibility when checking min_width/min_length
                fits_direct = req.target_width >= min_w and req.target_length >= min_l
                fits_rotated = req.target_width >= min_l and req.target_length >= min_w
                if not (fits_direct or fits_rotated):
                    report.add_error(
                        "BELOW_MIN_DIMENSIONS",
                        f"Room {req.id!r} ({format_imperial(req.target_width)} x "
                        f"{format_imperial(req.target_length)}) is smaller than configured "
                        f"minimum ({format_imperial(min_w)} x {format_imperial(min_l)}).",
                        [req.id],
                    )
                if req.target_width > spec.width or req.target_length > spec.length:
                    report.add_error(
                        "EXCEEDS_PLOT_DIM",
                        f"Room {req.id!r} target size exceeds plot dimensions "
                        f"{format_imperial(spec.width)} x {format_imperial(spec.length)}.",
                        [req.id],
                    )
                total_min_area += req.target_width * req.target_length
            else:
                total_min_area += min_w * min_l

        plot_area = spec.width * spec.length
        if total_min_area > plot_area:
            report.add_error(
                "AREA_EXCEEDS_PLOT",
                f"Sum of required room areas ({total_min_area} sq half-in) exceeds "
                f"plot area ({plot_area} sq half-in).",
            )

        # Verify all referenced relationship IDs exist
        room_ids = {r.id for r in spec.rooms}
        for rel in spec.relationships:
            if rel.source not in room_ids or rel.target not in room_ids:
                report.add_error(
                    "UNKNOWN_REL_ROOM",
                    f"Relationship references unknown room ID: {rel.source!r} -> {rel.target!r}.",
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

        # 1. Missing required rooms
        for req in spec.rooms:
            if req.id not in room_map:
                report.add_error("MISSING_ROOM", f"Required room {req.id!r} missing from layout.", [req.id])

        # 2. Plot boundaries & minimum/requested dimensions
        for room in layout.rooms:
            if room.x < 0 or room.y < 0 or room.x2 > layout.plot_width or room.y2 > layout.plot_length:
                report.add_error(
                    "OUT_OF_PLOT_BOUNDS",
                    f"Room {room.id!r} extends outside plot boundaries.",
                    [room.id],
                )
            req = req_map.get(room.id)
            if req:
                min_w, min_l, cfg = self.effective_room_bounds(req)
                fits_direct = room.width >= min_w and room.length >= min_l
                fits_rotated = room.width >= min_l and room.length >= min_w
                if not (fits_direct or fits_rotated):
                    report.add_error(
                        "SOLVED_BELOW_MIN",
                        f"Room {room.id!r} solved to {format_imperial(room.width)} x "
                        f"{format_imperial(room.length)}, below minimum.",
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
                                f"Room {room.id!r} dimensions ({room.width}x{room.length}) != "
                                f"requested ({req.target_width}x{req.target_length}).",
                                [room.id],
                            )
                    else:
                        if req.target_width is not None and room.width != req.target_width:
                            report.add_error(
                                "DIMENSION_MODIFIED",
                                f"Room {room.id!r} width {room.width} != requested {req.target_width}.",
                                [room.id],
                            )
                        if req.target_length is not None and room.length != req.target_length:
                            report.add_error(
                                "DIMENSION_MODIFIED",
                                f"Room {room.id!r} length {room.length} != requested {req.target_length}.",
                                [room.id],
                            )

                # Zone validation (mandatory vs preferred)
                mandatory_zones, preferred_zones = self.effective_zones(req)
                cy = (room.y + room.y2) // 2
                for z in mandatory_zones:
                    z_min, z_max = evaluate_zone_bounds(z, layout.plot_length, self.zone_config, layout.orientation)
                    if not (z_min <= cy <= z_max):
                        report.add_error(
                            "MANDATORY_ZONE_VIOLATION",
                            f"Room {room.id!r} center Y={cy} violates mandatory zone {z.value}.",
                            [room.id],
                        )
                if preferred_zones:
                    in_any_pref = any(
                        evaluate_zone_bounds(z, layout.plot_length, self.zone_config, layout.orientation)[0]
                        <= cy
                        <= evaluate_zone_bounds(z, layout.plot_length, self.zone_config, layout.orientation)[1]
                        for z in preferred_zones
                    )
                    if not in_any_pref:
                        report.add_warning(
                            "PREFERRED_ZONE_MISS",
                            f"Room {room.id!r} sits outside preferred zones {[z.value for z in preferred_zones]}.",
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
                        f"Rooms {a.id!r} and {b.id!r} overlap.",
                        [a.id, b.id],
                    )

        # 4. Relationship physical contact check
        min_door_overlap = self.catalog.service_door_width
        for rel in layout.relationships:
            if rel.source not in room_map or rel.target not in room_map:
                continue
            ra = room_map[rel.source]
            rb = room_map[rel.target]
            shared_len = _shared_wall_span(ra, rb, layout.internal_wall_thickness)
            req_span = (
                rel.min_opening_width
                if rel.min_opening_width is not None
                else (min_door_overlap if rel.relationship in {RelationshipType.DOOR_CONNECTION, RelationshipType.OPEN_ARCH_CONNECTION} else 24)
            )
            if shared_len < req_span:
                msg = (
                    f"Relationship {rel.relationship.value} ({ra.id} <-> {rb.id}) "
                    f"has insufficient shared span ({shared_len} < {req_span})."
                )
                if rel.mandatory:
                    report.add_error("RELATIONSHIP_UNSATISFIED", msg, [ra.id, rb.id])
                else:
                    report.add_warning("PREFERRED_REL_UNSATISFIED", msg, [ra.id, rb.id])

        # 5. Ventilation & natural light check (exterior boundary or adjacent to O.T.S./open provider)
        vent_providers = [
            r for r in layout.rooms if self.catalog.get(r.type).provides_ventilation
        ]
        for room in layout.rooms:
            cfg = self.catalog.get(room.type)
            if not (cfg.requires_natural_light or cfg.requires_ventilation):
                continue
            touches_ext = _touches_exterior(
                room, layout.plot_width, layout.plot_length, layout.external_wall_thickness
            )
            touches_open_space = any(
                _shared_wall_span(room, vp, layout.internal_wall_thickness) >= 24
                for vp in vent_providers
                if vp.id != room.id
            )
            if not (touches_ext or touches_open_space):
                report.add_error(
                    "VENTILATION_MISSING",
                    f"Room {room.id!r} requires light/ventilation but touches neither exterior nor an open/O.T.S. space.",
                    [room.id],
                )

        return report


def _shared_wall_span(a: SolvedRoom, b: SolvedRoom, wall_t: int) -> int:
    """Return shared parallel overlap length if rooms share a wall (gap 0 or wall_t)."""
    allowed_gaps = {0, wall_t}
    # Vertical shared wall (a left of b or b left of a)
    if abs(b.x - a.x2) in allowed_gaps or abs(a.x - b.x2) in allowed_gaps:
        overlap_y = min(a.y2, b.y2) - max(a.y, b.y)
        if overlap_y > 0:
            return overlap_y
    # Horizontal shared wall (a above b or b above a)
    if abs(b.y - a.y2) in allowed_gaps or abs(a.y - b.y2) in allowed_gaps:
        overlap_x = min(a.x2, b.x2) - max(a.x, b.x)
        if overlap_x > 0:
            return overlap_x
    return 0


def _touches_exterior(room: SolvedRoom, plot_w: int, plot_l: int, ext_t: int) -> bool:
    """True if room clear boundary sits at plot edge or inset by external wall thickness."""
    tol = {0, ext_t}
    return (
        room.x in tol
        or room.y in tol
        or (plot_w - room.x2) in tol
        or (plot_l - room.y2) in tol
    )

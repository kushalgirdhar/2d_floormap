"""Architectural rules catalog, zoning, relationships, rules engine, and prompt parser."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Any

from models import (
    WALKABLE_RELATIONSHIPS,
    OpeningsConfig,
    PlotSide,
    PlotSpec,
    RelationshipRule,
    RelationshipTemplatesConfig,
    RelationshipType,
    RoomAliasRule,
    RoomCategory,
    RoomRequirement,
    RoomRuleConfig,
    RoomType,
    SolverConfig,
    SolvedLayout,
    SolvedRoom,
    StyleConfig,
    ValidationReport,
    ZoneName,
    ZonesConfig,
    format_imperial,
    parse_dimension_pair,
    units_to_sqft,
)


# ==============================================================================
# CATALOG
# ==============================================================================

def _resolve_default_rules_path() -> Path:
    return Path(__file__).resolve().parent / "default_rules.json"


DEFAULT_RULES_PATH = _resolve_default_rules_path()


class RoomCatalog:
    """Single source of truth for configurable room rules, solver params, openings, and style."""

    def __init__(self, config_data: dict[str, Any]) -> None:
        self.raw_config = config_data
        walls = config_data.get("walls", {})
        dataset_cfg = config_data.get("dataset", {})

        self.external_wall_thickness: int = int(walls.get("external_wall_thickness", 18))
        self.internal_wall_thickness: int = int(walls.get("internal_wall_thickness", 9))
        self.open_edge_thickness: int = int(walls.get("open_edge_thickness", 0))
        self.open_threshold_thickness: int = int(walls.get("open_threshold_thickness", 2))

        self.openings = OpeningsConfig(**config_data.get("openings", {}))
        self.zones = ZonesConfig(**config_data.get("zones", {}))
        self.solver_config = SolverConfig(**config_data.get("solver", {}))
        self.style = StyleConfig(**config_data.get("style", {}))

        # Backwards-compatible convenience attributes backed by self.openings
        self.room_door_width: int = self.openings.room_door_width
        self.service_door_width: int = self.openings.service_door_width
        self.main_door_width: int = self.openings.main_door_width
        self.arch_opening_width: int = self.openings.arch_opening_width
        self.door_jamb_margin: int = self.openings.door_jamb_margin
        self.window_width: int = self.openings.window_width
        self.kitchen_window_width: int = self.openings.kitchen_window_width
        self.ventilator_width: int = self.openings.ventilator_width

        self.default_dataset_paths: list[str] = list(
            dataset_cfg.get("default_paths", ["dataset_518.json", "dataset_200_clean.json"])
        )
        self.ignored_non_room_tokens: set[str] = {
            self._normalize_text(tok) for tok in config_data.get("ignored_non_room_tokens", [])
        }
        self.aliases: list[RoomAliasRule] = [
            RoomAliasRule(**item) for item in config_data.get("aliases", [])
        ]
        self.relationship_templates = RelationshipTemplatesConfig(
            **config_data.get("relationships", {})
        )

        self._rooms: dict[RoomType, RoomRuleConfig] = {}
        for key, spec in config_data.get("rooms", {}).items():
            room_type = RoomType(key)
            self._rooms[room_type] = RoomRuleConfig(**spec)

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_RULES_PATH) -> "RoomCatalog":
        with Path(path).open("r", encoding="utf-8") as f:
            return cls(json.load(f))

    @classmethod
    def with_overrides(
        cls,
        room_overrides: dict[str, dict[str, Any]] | None = None,
        base_path: Path | str = DEFAULT_RULES_PATH,
    ) -> "RoomCatalog":
        with Path(base_path).open("r", encoding="utf-8") as f:
            data = json.load(f)
        if room_overrides:
            for rtype, patch in room_overrides.items():
                data.setdefault("rooms", {}).setdefault(rtype, {}).update(patch)
        return cls(data)

    @staticmethod
    def _normalize_text(text: str) -> str:
        cleaned = text.strip().lower().replace("_", " ")
        return re.sub(r"\s+", " ", cleaned)

    def is_ignored_non_room_token(self, raw_name: str) -> bool:
        return self._normalize_text(raw_name) in self.ignored_non_room_tokens

    def resolve_room_alias(self, raw_name: str) -> tuple[RoomType, str]:
        """Resolve a user or dataset room name using config-driven aliases."""
        norm = self._normalize_text(raw_name)
        stripped = re.sub(r"\s*\d+'\s*[xX×]\s*\d+'?\s*$", "", norm).strip()
        stripped = re.sub(r"\s*\([^)]*\)\s*$", "", stripped).strip()
        stripped = re.sub(r"[-\s]+\d+$", "", stripped).strip()
        singular = (
            stripped[:-1]
            if stripped.endswith("s") and not stripped.endswith(("ots", "dress", "ss"))
            else stripped
        )

        candidates: list[str] = []
        for c in (norm, stripped, singular):
            if c and c not in candidates:
                candidates.append(c)

        for cand in candidates:
            for rule in self.aliases:
                if rule.alias == cand:
                    return rule.room_type, rule.label

        punct_candidates = [re.sub(r"[.\s]+", "", c) for c in candidates]
        for pc in punct_candidates:
            for rule in self.aliases:
                if re.sub(r"[.\s]+", "", rule.alias) == pc:
                    return rule.room_type, rule.label

        raise ValueError(
            f"Unrecognized room name: {raw_name!r}. Allowed room types: "
            "'bedroom', 'porch', 'kitchen', 'living room', 'dining room', 'store', "
            "'toilet', 'pooja', 'ots', 'lobby', 'stairs'."
        )

    def resolve_default_dataset_path(self, explicit_path: Path | str | None = None) -> Path:
        """Resolve dataset path from explicit override or configured default paths."""
        if explicit_path is not None:
            return Path(explicit_path)
        for rel in self.default_dataset_paths:
            p = Path(rel)
            if p.exists():
                return p
        return Path(self.default_dataset_paths[0])

    def door_tag_for_width(self, door_width: int) -> str:
        for rule in self.openings.door_tags:
            if rule.max_width is None or door_width <= rule.max_width:
                return rule.tag
        return "D1"

    def get(self, room_type: RoomType) -> RoomRuleConfig:
        if room_type not in self._rooms:
            raise KeyError(f"RoomType {room_type.value!r} not configured in RoomCatalog.")
        return self._rooms[room_type]

    def category_of(self, room_type: RoomType) -> RoomCategory:
        return self.get(room_type).category

    def rooms_in_category(self, category: RoomCategory) -> list[RoomType]:
        return [rt for rt, cfg in self._rooms.items() if cfg.category == category]

    def ventilation_provider_types(self) -> set[RoomType]:
        return {rt for rt, cfg in self._rooms.items() if cfg.provides_ventilation}

    def preferred_zones_for(self, room_type: RoomType) -> list[ZoneName]:
        return list(self.get(room_type).preferred_zones)


# ==============================================================================
# ZONING
# ==============================================================================

ZoneConfig = ZonesConfig


def evaluate_zone_bounds(
    zone: ZoneName,
    plot_length: int,
    config: ZonesConfig | None = None,
) -> tuple[int, int]:
    """Return inclusive (min_y, max_y) in integer half-inch units for a zone."""
    cfg = config or ZonesConfig()
    band_map = {
        ZoneName.REAR: cfg.rear_band,
        ZoneName.CENTRAL: cfg.central_band,
        ZoneName.FRONT: cfg.front_band,
        ZoneName.PRIVATE: cfg.private_band,
        ZoneName.PUBLIC: cfg.public_band,
        ZoneName.SERVICE: cfg.service_band,
    }
    low_f, high_f = band_map[zone]
    return int(round(low_f * plot_length)), int(round(high_f * plot_length))


# ==============================================================================
# RELATIONSHIPS
# ==============================================================================

def _find_ordered(rooms: list[RoomRequirement], types: list[RoomType]) -> list[RoomRequirement]:
    out: list[RoomRequirement] = []
    for rt in types:
        out.extend(r for r in rooms if r.type == rt)
    return out


def infer_default_relationships(
    spec: PlotSpec,
    catalog: "RoomCatalog | None" = None,
) -> list[RelationshipRule]:
    """Generate config-driven default architectural relationships.

    Explicit relationships on PlotSpec always take precedence and are never overridden.
    """
    active_catalog = catalog or RoomCatalog.from_file()
    tmpl = active_catalog.relationship_templates

    explicit_pairs = {tuple(sorted((r.source, r.target))) for r in spec.relationships}
    walkable_pairs = {
        tuple(sorted((r.source, r.target)))
        for r in spec.relationships
        if r.relationship in WALKABLE_RELATIONSHIPS
    }
    existing_pairs = {
        (tuple(sorted((r.source, r.target))), r.relationship) for r in spec.relationships
    }
    rules: list[RelationshipRule] = list(spec.relationships)

    def _add(src: str, dst: str, rel: RelationshipType, mandatory: bool = True) -> None:
        if src == dst:
            return
        pair = tuple(sorted((src, dst)))
        if pair in explicit_pairs:
            return
        # Never stack two walkable openings (e.g. both OPEN_ARCH and DOOR) on the same room pair
        if rel in WALKABLE_RELATIONSHIPS and pair in walkable_pairs:
            return
        key = (pair, rel)
        if key not in existing_pairs:
            existing_pairs.add(key)
            if rel in WALKABLE_RELATIONSHIPS:
                walkable_pairs.add(pair)
            rules.append(
                RelationshipRule(source=src, target=dst, relationship=rel, mandatory=mandatory)
            )

    rooms = spec.rooms
    if not rooms:
        return rules

    by_id = {r.id: r for r in rooms}
    entrances = _find_ordered(rooms, tmpl.entrance_types)
    receptions = _find_ordered(rooms, tmpl.reception_types)
    hubs = _find_ordered(rooms, tmpl.hub_types)

    primary_labels = {lbl.upper() for lbl in tmpl.primary_hub_labels}
    preferred_hub = next(
        (
            h
            for h in hubs
            if (h.label or "").upper() in primary_labels or h.id.lower().startswith("hall")
        ),
        None,
    )
    primary_entrance = entrances[0] if entrances else None
    primary_reception = receptions[0] if receptions else None
    primary_hub = preferred_hub or (hubs[0] if hubs else None)
    spine_anchor = primary_hub or primary_reception or primary_entrance or rooms[0]

    # 1. Main circulation spine: Entrance -> Reception -> Primary Hub (Hall)
    if primary_entrance and primary_reception:
        _add(primary_entrance.id, primary_reception.id, RelationshipType.DOOR_CONNECTION, mandatory=True)
    if primary_reception and primary_hub:
        _add(primary_reception.id, primary_hub.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=True)
    elif primary_entrance and primary_hub:
        _add(primary_entrance.id, primary_hub.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

    # 2. Secondary entrances, receptions, and hubs stay connected to the primary hub/spine
    connected_spine: set[str] = {
        rid
        for rid in (
            primary_entrance.id if primary_entrance else None,
            primary_reception.id if primary_reception else None,
            primary_hub.id if primary_hub else None,
        )
        if rid
    }
    if primary_entrance:
        for extra_ent in entrances[1:]:
            anchor = primary_hub if primary_hub is not None else primary_entrance
            _add(anchor.id, extra_ent.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=True)
            connected_spine.add(extra_ent.id)

    for extra_rec in receptions[1:]:
        anchor = primary_hub or primary_reception
        if anchor:
            _add(anchor.id, extra_rec.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=True)
            connected_spine.add(extra_rec.id)

    lobby_door_hubs = set(tmpl.lobby_door_hub_types)
    has_lobby_hub = primary_hub is not None and primary_hub.type == RoomType.LOBBY
    if primary_hub:
        for extra_hub in hubs:
            if extra_hub.id != primary_hub.id:
                hub_rel = RelationshipType.OPEN_ARCH_CONNECTION
                if primary_hub.type == RoomType.LOBBY and extra_hub.type in lobby_door_hubs:
                    hub_rel = RelationshipType.DOOR_CONNECTION
                _add(primary_hub.id, extra_hub.id, hub_rel, mandatory=True)
                connected_spine.add(extra_hub.id)

    # Prefer primary_hub (e.g. Hall) ahead of secondary hubs when resolving parent_priority
    ordered_candidates = (
        [primary_hub] + [r for r in rooms if r.id != primary_hub.id]
        if primary_hub is not None
        else rooms
    )

    # 3. Config-driven attachment rules for functional/leaf spaces
    type_seen_count: dict[RoomType, int] = {}
    used_parents_by_child_type: dict[RoomType, list[str]] = {}
    used_partners_by_child_type: dict[RoomType, list[str]] = {}

    open_arch_child_parent_pairs = set(tmpl.open_arch_child_parent_pairs)

    for req in rooms:
        if req.id in connected_spine:
            continue

        cfg = active_catalog.get(req.type)
        att_rule = tmpl.attachments.get(req.type)
        occ_idx = type_seen_count.get(req.type, 0)
        type_seen_count[req.type] = occ_idx + 1

        partner_type = tmpl.wall_partner_rules.get(req.type)
        partners = (
            [r for r in ordered_candidates if r.type == partner_type and r.id != req.id]
            if partner_type is not None
            else []
        )

        parent: RoomRequirement | None = None
        if req.attached_to and req.attached_to in by_id and req.attached_to != req.id:
            parent = by_id[req.attached_to]
        elif occ_idx >= 1 and partners:
            # Spread 2nd+ toilets/rooms into distinct bedrooms/partner rooms rather than crowding Lobby
            used_p = used_partners_by_child_type.get(req.type, [])
            parent = next((p for p in partners if p.id not in used_p), None)
            if parent is None:
                parent = partners[occ_idx % len(partners)]
            used_partners_by_child_type.setdefault(req.type, []).append(parent.id)
        elif att_rule:
            all_cands: list[RoomRequirement] = []
            for ptype in att_rule.parent_priority:
                for cand in ordered_candidates:
                    if cand.type == ptype and cand.id != req.id and cand not in all_cands:
                        all_cands.append(cand)
            if occ_idx >= 1 and req.type in tmpl.non_adjacent_same_types and len(all_cands) > 1:
                used_parents = used_parents_by_child_type.get(req.type, [])
                parent = next((c for c in all_cands if c.id not in used_parents), None)
                if parent is None:
                    parent = all_cands[occ_idx % len(all_cands)]
            elif all_cands:
                parent = all_cands[0]

        if parent is None and cfg.requires_access and req.id != spine_anchor.id:
            if req.type == RoomType.PUJA and spine_anchor.type in {RoomType.BEDROOM, RoomType.TOILET}:
                parent = next(
                    (c for c in ordered_candidates if c.type in {RoomType.DINING_ROOM, RoomType.LOBBY, RoomType.LIVING_ROOM, RoomType.KITCHEN}),
                    None,
                )
            else:
                parent = spine_anchor

        if parent is not None:
            used_parents_by_child_type.setdefault(req.type, []).append(parent.id)
            rel_type = att_rule.relationship if att_rule else RelationshipType.DOOR_CONNECTION
            is_mand = att_rule.mandatory if att_rule else True
            if parent.type == RoomType.LOBBY and req.type in lobby_door_hubs:
                rel_type = RelationshipType.DOOR_CONNECTION
            elif (req.type, parent.type) in open_arch_child_parent_pairs and not has_lobby_hub:
                rel_type = RelationshipType.OPEN_ARCH_CONNECTION
            _add(parent.id, req.id, rel_type, mandatory=is_mand)

            # Option A: common 1st toilet opens to Lobby/Hall while preferring to share a wall with a bedroom
            if partners and parent.type != partner_type:
                used_p = used_partners_by_child_type.get(req.type, [])
                partner = next((p for p in partners if p.id not in used_p), partners[0])
                used_partners_by_child_type.setdefault(req.type, []).append(partner.id)
                _add(partner.id, req.id, RelationshipType.ADJACENCY, mandatory=False)

    # 4. Configured optional ventilation pairs (e.g. Toilet/Bath <-> O.T.S.)
    for src_type, dst_type in tmpl.ventilation_pairs:
        src_rooms = [r for r in rooms if r.type == src_type]
        dst_rooms = [r for r in rooms if r.type == dst_type]
        if src_rooms and dst_rooms:
            _add(src_rooms[0].id, dst_rooms[0].id, RelationshipType.VENTILATION_CONNECTION, mandatory=False)

    return rules


# ==============================================================================
# ARCHITECTURAL RULES ENGINE
# ==============================================================================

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


# ==============================================================================
# INPUT PARSER
# ==============================================================================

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

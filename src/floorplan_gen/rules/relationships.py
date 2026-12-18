"""Config-driven room relationship rules separating physical access from adjacency & ventilation."""

from __future__ import annotations

from typing import TYPE_CHECKING

from floorplan_gen.schema import (
    WALKABLE_RELATIONSHIPS,
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomType,
)

if TYPE_CHECKING:
    from floorplan_gen.rules.catalog import RoomCatalog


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
    from floorplan_gen.rules.catalog import RoomCatalog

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

    has_lobby_hub = primary_hub is not None and primary_hub.type == RoomType.LOBBY
    if primary_hub:
        lobby_door_types = set(tmpl.lobby_door_hub_types)
        for extra_hub in hubs:
            if extra_hub.id != primary_hub.id:
                rel_t = (
                    RelationshipType.DOOR_CONNECTION
                    if (has_lobby_hub and extra_hub.type in lobby_door_types)
                    else RelationshipType.OPEN_ARCH_CONNECTION
                )
                _add(primary_hub.id, extra_hub.id, rel_t, mandatory=True)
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
            if parent.type == RoomType.LOBBY and req.type in set(tmpl.lobby_door_hub_types):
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

"""Room relationship rules separating physical access from adjacency & ventilation."""

from __future__ import annotations

from floorplan_gen.schema import (
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomType,
)


def _find_by_types(rooms: list[RoomRequirement], types: tuple[RoomType, ...]) -> list[RoomRequirement]:
    return [r for r in rooms if r.type in types]


def infer_default_relationships(spec: PlotSpec) -> list[RelationshipRule]:
    """Generate default architectural relationship rules when not explicitly specified.

    Explicit relationships on PlotSpec always take precedence and are preserved.
    """
    explicit_pairs = {tuple(sorted((r.source, r.target))) for r in spec.relationships}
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
        key = (pair, rel)
        if key not in existing_pairs:
            existing_pairs.add(key)
            rules.append(
                RelationshipRule(source=src, target=dst, relationship=rel, mandatory=mandatory)
            )

    rooms = spec.rooms
    hubs = _find_by_types(rooms, (RoomType.LOBBY, RoomType.LIVING_ROOM, RoomType.CORRIDOR))
    dinings = _find_by_types(rooms, (RoomType.DINING_ROOM,))
    porches = _find_by_types(rooms, (RoomType.PORCH, RoomType.VERANDAH))
    drawings = _find_by_types(rooms, (RoomType.DRAWING_ROOM,))
    ots_rooms = _find_by_types(rooms, (RoomType.OTS,))
    bedrooms = _find_by_types(rooms, (RoomType.BEDROOM,))
    kitchens = _find_by_types(rooms, (RoomType.KITCHEN,))
    toilets = _find_by_types(rooms, (RoomType.TOILET, RoomType.BATHROOM))
    stores = _find_by_types(rooms, (RoomType.STORE,))
    pujas = _find_by_types(rooms, (RoomType.PUJA,))
    wardrobes = _find_by_types(rooms, (RoomType.WARDROBE,))
    stairs = _find_by_types(rooms, (RoomType.STAIRCASE,))
    utilities = _find_by_types(rooms, (RoomType.UTILITY, RoomType.BALCONY))

    primary_hub = hubs[0] if hubs else (dinings[0] if dinings else (drawings[0] if drawings else None))

    # Entrance flow: Porch/Verandah -> Drawing Room / Primary Hub
    if porches:
        entrance = porches[0]
        if drawings:
            _add(entrance.id, drawings[0].id, RelationshipType.DOOR_CONNECTION, mandatory=True)
            if primary_hub and primary_hub.id != drawings[0].id:
                _add(drawings[0].id, primary_hub.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=False)
                _add(entrance.id, primary_hub.id, RelationshipType.DOOR_CONNECTION, mandatory=False)
        elif primary_hub:
            _add(entrance.id, primary_hub.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

        for extra_porch in porches[1:]:
            _add(entrance.id, extra_porch.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=False)

    # Bedrooms connect to hub/corridor
    for bed in bedrooms:
        target = next((r for r in rooms if r.id == bed.attached_to), None) or primary_hub
        if target:
            _add(target.id, bed.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

    # Kitchen connects to dining or hub
    for kitchen in kitchens:
        target = dinings[0] if dinings else primary_hub
        if target:
            rel_type = (
                RelationshipType.OPEN_ARCH_CONNECTION
                if target.type == RoomType.DINING_ROOM
                else RelationshipType.DOOR_CONNECTION
            )
            _add(target.id, kitchen.id, rel_type, mandatory=True)

    # Dining connects to hub
    for dining in dinings:
        if hubs:
            _add(hubs[0].id, dining.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=True)

    # Toilets / Bathrooms: either attached to bedroom or accessible from hub
    for idx, toilet in enumerate(toilets):
        attached = next((r for r in rooms if r.id == toilet.attached_to), None)
        if attached:
            _add(attached.id, toilet.id, RelationshipType.DOOR_CONNECTION, mandatory=True)
        elif primary_hub:
            _add(primary_hub.id, toilet.id, RelationshipType.DOOR_CONNECTION, mandatory=True)
        if ots_rooms and idx == 0:
            _add(toilet.id, ots_rooms[0].id, RelationshipType.VENTILATION_CONNECTION, mandatory=False)

    # Wardrobes attach to bedroom or bath
    for w in wardrobes:
        target = next((r for r in rooms if r.id == w.attached_to), None) or (bedrooms[0] if bedrooms else primary_hub)
        if target:
            _add(target.id, w.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

    # Store attaches to kitchen, lobby, or explicitly attached_to
    for s in stores:
        target = (
            next((r for r in rooms if r.id == s.attached_to), None)
            or (kitchens[0] if kitchens else primary_hub)
        )
        if target:
            _add(target.id, s.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

    # Puja attaches to dining or hub
    for p in pujas:
        target = (
            next((r for r in rooms if r.id == p.attached_to), None)
            or (dinings[0] if dinings else primary_hub)
        )
        if target:
            _add(target.id, p.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

    # Staircase connects to hub or porch
    for st in stairs:
        target = primary_hub or (porches[0] if porches else None)
        if target:
            _add(target.id, st.id, RelationshipType.OPEN_ARCH_CONNECTION, mandatory=True)

    # Utility / Balcony connects to hub or kitchen
    for util in utilities:
        target = primary_hub or (kitchens[0] if kitchens else (bedrooms[0] if bedrooms else None))
        if target:
            _add(target.id, util.id, RelationshipType.DOOR_CONNECTION, mandatory=True)

    return rules

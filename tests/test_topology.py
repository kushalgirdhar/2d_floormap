"""Unit tests for NetworkX TopologyBuilder (walkability vs adjacency/ventilation)."""

from floorplan_gen.rules import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomType,
)
from floorplan_gen.topology import TopologyBuilder
from floorplan_gen.units import feet_to_units


def test_topology_builds_walkable_and_full_graphs():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="porch", type=RoomType.PORCH),
            RoomRequirement(id="lobby", type=RoomType.LOBBY),
            RoomRequirement(id="bed_1", type=RoomType.BEDROOM),
            RoomRequirement(id="toilet_1", type=RoomType.TOILET),
            RoomRequirement(id="ots", type=RoomType.OTS),
        ],
        relationships=[
            RelationshipRule(source="porch", target="lobby", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="bed_1", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="toilet_1", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="toilet_1", target="ots", relationship=RelationshipType.VENTILATION_CONNECTION),
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert report.is_valid
    assert plan.entry_room_ids == ["porch"]
    assert plan.unreachable_room_ids == []
    # O.T.S. is in full_graph (ventilation edge) but NOT walkable_graph
    assert plan.full_graph.has_edge("toilet_1", "ots")
    assert not plan.walkable_graph.has_edge("toilet_1", "ots")


def test_ventilation_only_edge_does_not_grant_physical_access():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY),
            RoomRequirement(id="toilet_1", type=RoomType.TOILET),
        ],
        relationships=[
            RelationshipRule(
                source="lobby",
                target="toilet_1",
                relationship=RelationshipType.VENTILATION_CONNECTION,
            )
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert not report.is_valid
    assert "toilet_1" in plan.unreachable_room_ids
    assert any(e.code == "ROOM_UNREACHABLE" for e in report.errors)


def test_drawing_room_connects_to_hub_without_porch():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(45),
        length=feet_to_units(45),
        rooms=[
            RoomRequirement(id="drawing_room", type=RoomType.DRAWING_ROOM),
            RoomRequirement(id="hall", type=RoomType.LOBBY),
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM),
            RoomRequirement(id="kitchen", type=RoomType.KITCHEN),
            RoomRequirement(id="toilet", type=RoomType.TOILET),
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert report.is_valid, [e.message for e in report.errors]
    assert plan.entry_room_ids == ["drawing_room"]
    assert plan.walkable_graph.has_edge("drawing_room", "hall")


def test_corridor_and_multi_hub_stay_connected():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(30),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="porch", type=RoomType.PORCH),
            RoomRequirement(id="foyer", type=RoomType.LOBBY, label="FOYER"),
            RoomRequirement(id="hall", type=RoomType.LOBBY, label="HALL"),
            RoomRequirement(id="living", type=RoomType.LIVING_ROOM),
            RoomRequirement(id="passage", type=RoomType.CORRIDOR),
            RoomRequirement(id="bed_1", type=RoomType.BEDROOM),
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert report.is_valid, [e.message for e in report.errors]
    assert plan.unreachable_room_ids == []


def test_minimal_plan_without_hall_connects_cleanly():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(15),
        length=feet_to_units(30),
        rooms=[
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM),
            RoomRequirement(id="kitchen", type=RoomType.KITCHEN),
            RoomRequirement(id="toilet", type=RoomType.TOILET),
            RoomRequirement(id="staircase", type=RoomType.STAIRCASE),
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert report.is_valid, [e.message for e in report.errors]
    assert plan.unreachable_room_ids == []


def test_hall_is_primary_hub_with_no_duplicate_walkable_edges():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(40),
        length=feet_to_units(80),
        rooms=[
            RoomRequirement(id="porch", type=RoomType.PORCH),
            RoomRequirement(id="lobby", type=RoomType.LOBBY, label="LOBBY"),
            RoomRequirement(id="lobby_2", type=RoomType.LOBBY, label="HALL"),
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM),
            RoomRequirement(id="kitchen", type=RoomType.KITCHEN),
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert report.is_valid, [e.message for e in report.errors]
    # Primary hub is HALL (lobby_2), so bedroom_1 and kitchen attach to lobby_2
    assert plan.walkable_graph.has_edge("lobby_2", "bedroom_1")
    assert plan.walkable_graph.has_edge("lobby_2", "kitchen")
    # Never stack both OPEN_ARCH_CONNECTION and DOOR_CONNECTION between lobby and lobby_2
    pair_rels = [
        r.relationship
        for r in plan.relationships
        if {r.source, r.target} == {"lobby", "lobby_2"}
    ]
    assert len(pair_rels) == 1


def test_option_a_toilet_wiring_and_bedroom_wall_partner():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY),
            RoomRequirement(id="bedroom_1", type=RoomType.BEDROOM),
            RoomRequirement(id="bedroom_2", type=RoomType.BEDROOM),
            RoomRequirement(id="toilet_1", type=RoomType.TOILET),
            RoomRequirement(id="toilet_2", type=RoomType.TOILET),
        ],
    )
    plan, report = TopologyBuilder(engine).build(spec)
    assert report.is_valid, [e.message for e in report.errors]
    # Option A: toilet_1 opens into lobby AND has soft adjacency to bedroom_1
    assert plan.walkable_graph.has_edge("lobby", "toilet_1")
    assert any(
        r.relationship == RelationshipType.ADJACENCY and {r.source, r.target} == {"bedroom_1", "toilet_1"}
        for r in plan.relationships
    )
    # 2nd toilet spreads to bedroom_2 instead of crowding lobby
    assert plan.walkable_graph.has_edge("bedroom_2", "toilet_2")

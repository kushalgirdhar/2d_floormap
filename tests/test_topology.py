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

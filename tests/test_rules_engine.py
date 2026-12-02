"""Unit tests for the Architectural Rules Engine and NetworkX TopologyBuilder."""

from floorplan_gen.rules import ArchitecturalRulesEngine, RoomCatalog
from floorplan_gen.schema import (
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    RoomCategory,
)
from floorplan_gen.topology import TopologyBuilder
from floorplan_gen.units import feet_to_units


def test_rules_engine_catches_below_minimum_dimensions():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=160, target_length=180),
            RoomRequirement(id="bed_tiny", type=RoomType.BEDROOM, target_width=100, target_length=100),
        ],
    )
    report = engine.validate_input_spec(spec)
    assert not report.is_valid
    assert any(e.code == "BELOW_MIN_DIMENSIONS" for e in report.errors)


def test_configurable_catalog_override():
    custom_catalog = RoomCatalog.with_overrides({"bedroom": {"minimum_width": 240, "minimum_length": 240}})
    engine = ArchitecturalRulesEngine(catalog=custom_catalog)
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY),
            RoomRequirement(id="bed_1", type=RoomType.BEDROOM, target_width=216, target_length=240),
        ],
    )
    report = engine.validate_input_spec(spec)
    assert not report.is_valid
    assert any(e.code == "BELOW_MIN_DIMENSIONS" for e in report.errors)


def test_adjacency_does_not_satisfy_walkability():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY),
            RoomRequirement(id="bed_1", type=RoomType.BEDROOM),
        ],
        relationships=[
            RelationshipRule(
                source="lobby",
                target="bed_1",
                relationship=RelationshipType.ADJACENCY,
                mandatory=True,
            )
        ],
    )
    builder = TopologyBuilder(engine)
    plan, report = builder.build(spec)
    assert not report.is_valid
    assert "bed_1" in plan.unreachable_room_ids
    assert any(e.code == "ROOM_UNREACHABLE" for e in report.errors)


def test_solved_layout_overlap_and_dimension_modification_rejected():
    engine = ArchitecturalRulesEngine()
    spec = PlotSpec(
        width=feet_to_units(25),
        length=feet_to_units(50),
        rooms=[
            RoomRequirement(id="lobby", type=RoomType.LOBBY, target_width=200, target_length=200),
            RoomRequirement(id="bed_1", type=RoomType.BEDROOM, target_width=240, target_length=260),
        ],
    )
    layout = SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(50),
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="lobby",
                type=RoomType.LOBBY,
                category=RoomCategory.CIRCULATION,
                label="LOBBY",
                x=18,
                y=18,
                width=200,
                length=200,
            ),
            SolvedRoom(
                id="bed_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM",
                x=150,  # Overlaps lobby!
                y=18,
                width=230,  # Silently modified from 240!
                length=260,
            ),
        ],
        relationships=[],
    )
    report = engine.validate_solved_layout(spec, layout)
    codes = {e.code for e in report.errors}
    assert "ROOM_OVERLAP" in codes
    assert "DIMENSION_MODIFIED" in codes

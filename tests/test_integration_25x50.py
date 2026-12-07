"""Integration test on a 25 x 50 ft Indian residential plot referencing floorplan_000378."""

from pathlib import Path

from floorplan_gen.exporter import FloorPlanPipeline
from floorplan_gen.schema import (
    PlotSpec,
    RelationshipRule,
    RelationshipType,
    RoomRequirement,
    RoomType,
)
from floorplan_gen.units import feet_inches_to_units, feet_to_units


def test_integration_25x50_full_program(tmp_path: Path):
    """Verify full 9-stage pipeline on a 25' x 50' plot with all 11 residential spaces."""
    spec = PlotSpec(
        id="integration_25x50",
        width=feet_to_units(25),
        length=feet_to_units(50),
        title="25' x 50' GROUND FLOOR PLAN",
        rooms=[
            RoomRequirement(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                label="BED ROOM",
                target_width=feet_inches_to_units(10, 9),
                target_length=feet_inches_to_units(13, 9),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="bedroom_2",
                type=RoomType.BEDROOM,
                label="BED ROOM",
                target_width=feet_inches_to_units(12, 0),
                target_length=feet_inches_to_units(13, 9),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="store",
                type=RoomType.STORE,
                label="STORE",
                target_width=feet_inches_to_units(7, 0),
                target_length=feet_inches_to_units(6, 6),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="toilet_1",
                type=RoomType.TOILET,
                label="TOILET",
                target_width=feet_inches_to_units(5, 0),
                target_length=feet_inches_to_units(6, 6),
                attached_to="bedroom_2",
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="ots",
                type=RoomType.OTS,
                label="O.T.S.",
                target_width=feet_inches_to_units(6, 0),
                target_length=feet_inches_to_units(4, 6),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="toilet_2",
                type=RoomType.TOILET,
                label="TOILET",
                target_width=feet_inches_to_units(6, 0),
                target_length=feet_inches_to_units(6, 0),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="lobby",
                type=RoomType.LOBBY,
                label="LOBBY",
                target_width=feet_inches_to_units(9, 9),
                target_length=feet_inches_to_units(10, 10.5),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="kitchen",
                type=RoomType.KITCHEN,
                label="KITCHEN",
                target_width=feet_inches_to_units(7, 0),
                target_length=feet_inches_to_units(10, 6),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="living_room",
                type=RoomType.LIVING_ROOM,
                label="LIVING ROOM",
                target_width=feet_inches_to_units(12, 0),
                target_length=feet_inches_to_units(11, 0),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="staircase",
                type=RoomType.STAIRCASE,
                label="STAIRCASE",
                target_width=feet_inches_to_units(7, 0),
                target_length=feet_inches_to_units(10, 0),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="porch",
                type=RoomType.PORCH,
                label="PORCH",
                target_width=feet_inches_to_units(11, 0),
                target_length=feet_inches_to_units(15, 0),
                allow_dimension_flex=True,
            ),
            RoomRequirement(
                id="dining_room",
                type=RoomType.DINING_ROOM,
                label="DINING ROOM",
                target_width=feet_inches_to_units(9, 0),
                target_length=feet_inches_to_units(8, 0),
                allow_dimension_flex=True,
            ),
        ],
        relationships=[
            RelationshipRule(source="porch", target="living_room", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="living_room", target="lobby", relationship=RelationshipType.OPEN_ARCH_CONNECTION),
            RelationshipRule(source="lobby", target="dining_room", relationship=RelationshipType.OPEN_ARCH_CONNECTION),
            RelationshipRule(source="lobby", target="bedroom_1", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="bedroom_2", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="kitchen", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="toilet_2", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="lobby", target="staircase", relationship=RelationshipType.OPEN_ARCH_CONNECTION),
            RelationshipRule(source="bedroom_2", target="toilet_1", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="bedroom_1", target="store", relationship=RelationshipType.DOOR_CONNECTION),
            RelationshipRule(source="toilet_2", target="ots", relationship=RelationshipType.VENTILATION_CONNECTION, mandatory=False),
        ],
    )

    pipeline = FloorPlanPipeline(timeout_seconds=15.0)
    result = pipeline.run(spec)
    assert len(result.layout.rooms) == 12
    assert len(result.artifacts.model.doors) >= 8
    assert len(result.artifacts.model.windows) >= 3
    assert len(result.symbols.stairs) >= 1

    exported = pipeline.export_all(result, out_dir=tmp_path, stem="plan_25x50")
    assert exported["svg"].exists()
    assert exported["png"].exists()
    assert exported["pdf"].exists()
    assert exported["dxf"].exists()

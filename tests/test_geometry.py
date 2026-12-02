"""Unit tests for Shapely GeometryBuilder, shared walls, openings, and GeometryValidationGate."""

import pytest

from floorplan_gen.geometry import GeometryBuilder
from floorplan_gen.rules import ArchitecturalRulesEngine
from floorplan_gen.schema import (
    DoorOpening,
    RelationshipRule,
    RelationshipType,
    RoomCategory,
    RoomType,
    SolvedLayout,
    SolvedRoom,
    WallKind,
)
from floorplan_gen.units import feet_to_units
from floorplan_gen.validation import ValidationGateError, validate_geometry_gate


def _sample_two_room_layout() -> SolvedLayout:
    return SolvedLayout(
        plot_width=feet_to_units(25),
        plot_length=feet_to_units(25),
        external_wall_thickness=18,
        internal_wall_thickness=9,
        rooms=[
            SolvedRoom(
                id="lobby",
                type=RoomType.LOBBY,
                category=RoomCategory.CIRCULATION,
                label="LOBBY\n10'-0\"X12'-0\"",
                x=18,
                y=18,
                width=240,
                length=288,
            ),
            SolvedRoom(
                id="bedroom_1",
                type=RoomType.BEDROOM,
                category=RoomCategory.ENCLOSED,
                label="BED ROOM\n10'-0\"X12'-0\"",
                x=18 + 240 + 9,  # Exact 4.5" (9-unit) internal wall gap
                y=18,
                width=240,
                length=288,
            ),
        ],
        relationships=[
            RelationshipRule(
                source="lobby",
                target="bedroom_1",
                relationship=RelationshipType.DOOR_CONNECTION,
            )
        ],
    )


def test_shared_wall_is_deduplicated_and_door_fits():
    engine = ArchitecturalRulesEngine()
    layout = _sample_two_room_layout()
    artifacts = GeometryBuilder(engine).build(layout)

    shared_walls = [w for w in artifacts.model.walls if w.kind == WallKind.SHARED]
    assert len(shared_walls) == 1
    assert set(shared_walls[0].room_ids) == {"lobby", "bedroom_1"}
    assert shared_walls[0].thickness == 9

    assert len(artifacts.model.doors) == 1
    assert artifacts.model.doors[0].wall_id == shared_walls[0].id
    assert len(artifacts.model.windows) >= 1

    report = validate_geometry_gate(artifacts.model)
    assert report.is_valid


def test_geometry_gate_rejects_door_outside_wall():
    engine = ArchitecturalRulesEngine()
    artifacts = GeometryBuilder(engine).build(_sample_two_room_layout())
    bad_door = DoorOpening(
        id="D_BAD",
        wall_id=artifacts.model.walls[0].id,
        width=9999,
        position_along_wall=0,
        x1=0,
        y1=0,
        x2=9999,
        y2=9,
        opening_direction="east",
        connected_rooms=("lobby", "bedroom_1"),
    )
    artifacts.model.doors.append(bad_door)
    with pytest.raises(ValidationGateError) as exc:
        validate_geometry_gate(artifacts.model)
    assert any(e.code == "DOOR_OUTSIDE_WALL" for e in exc.value.report.errors)
